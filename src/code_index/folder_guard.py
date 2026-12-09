"""What the code-reading tools of a run may read: its code folder, no secrets.

A tool that reads one requested file calls :func:`guard_code_folder_read` and
opens the path it returns. A tool that walks the folder (search, symbols) asks
:func:`may_read` before it opens each file, so its results hold nothing read
from a refused one.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-2826")

#: File names (matched lower-cased) of .env files, keys and certificates.
SECRET_FILE_PATTERNS = (
    # environment files
    ".env",
    ".env.*",
    "*.env",
    ".envrc",
    # private keys and key stores
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ecdsa_sk",
    "id_ed25519",
    "id_ed25519_sk",
    "*.key",
    "*.pem",
    "*.p8",
    "*.p12",
    "*.pfx",
    "*.ppk",
    "*.jks",
    "*.keystore",
    # certificates
    "*.crt",
    "*.cer",
    "*.der",
    "*.p7b",
    "*.p7c",
)

# Enough for the first line of a PEM block, whatever the file is called.
_HEAD_BYTES = 128


class CodeReadRefusedError(ValueError):
    """The requested path is outside the code folder or holds secrets."""


def _has_secret_name(path: Path) -> bool:
    name = path.name.lower()
    return any(fnmatchcase(name, pattern) for pattern in SECRET_FILE_PATTERNS)


def _has_pem_secret(path: Path) -> bool:
    """Whether a regular file opens with a PEM key or certificate block."""
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        head = handle.read(_HEAD_BYTES)
    first_line = head.removeprefix(b"\xef\xbb\xbf").lstrip().split(b"\n", 1)[0]
    return first_line.startswith(b"-----BEGIN ") and (
        b"PRIVATE KEY" in first_line or b"CERTIFICATE" in first_line
    )


def _check(code_dir: str | Path, file_path: str | Path) -> tuple[Path, str]:
    """``(resolved path, "")`` when readable, else ``(path, refusal reason)``."""
    requested = Path(file_path)
    try:
        root = Path(code_dir).resolve()
        resolved = (root / requested).resolve()
        if not resolved.is_relative_to(root):
            return resolved, "File is outside the code directory"
        if resolved.is_symlink():
            return resolved, "File cannot be checked"
        # Both names count: a link may hide a secret target behind its own name.
        if (
            _has_secret_name(requested)
            or _has_secret_name(resolved)
            or _has_pem_secret(resolved)
        ):
            return resolved, "File holds secrets and is never read"
    except (OSError, RuntimeError, ValueError):
        # A link loop or an unreadable file cannot be shown to be safe.
        return requested, "File cannot be checked"
    return resolved, ""


def may_read(code_dir: str | Path, file_path: str | Path) -> bool:
    """Whether a walking tool may open ``file_path`` (relative to ``code_dir``)."""
    return not _check(code_dir, file_path)[1]


@implements("COM-2826.guard_code_folder_read", "COM-2826", read_only=True)
def guard_code_folder_read(code_dir: str | Path, file_path: str | Path) -> Path:
    """The resolved path to read, or :class:`CodeReadRefusedError`.

    A path that does not exist is returned when it lies inside the folder and
    is not secret by name, so the reader reports "not found" itself.

    """
    resolved, reason = _check(code_dir, file_path)
    if reason:
        raise CodeReadRefusedError(f"{reason}: {file_path}")
    return resolved
