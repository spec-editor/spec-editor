"""ContentStore — the one content-addressed, write-once store for text and bytes.



Content addressed by the sha256 hex digest of its bytes (UTF-8 encoding
for text) is stored once under::

    <project>/journal/<subdir>/<sha256[:2]>/<sha256><ext>

Two callers storing identical content (a no-op edit, the same screenshot
captured twice) share one file on disk — the digest dedups automatically.

One API, mode given by the call: :meth:`put` stores ``str`` in text mode
(fixed ``suffix``, default ``.md`` — element-version markdown, or JSON
snapshots via a custom suffix) or ``bytes`` in binary mode (an explicit,
sanitized ``ext`` component so ``GET /assets/<sha>`` can find the file
without the caller repeating the extension). :meth:`get`/:meth:`exists`
take the same ``mode`` to know which addressing scheme to look under.

Honors the same kill switch as the journal (``SPEC_EDITOR_JOURNAL=0``, see
:func:`src.journal.get_journal`): when disabled, :meth:`put` computes
nothing and writes nothing, returning ``None``.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Literal

from src.storage.atomic_write import atomic_write_bytes, atomic_write_text
from src.tracing import implements_module

implements_module("COM-524")


try:
    from spec_editor_core_bridge import content_store as _native_content
except ImportError:
    _native_content = None

Mode = Literal["text", "bytes"]

# Conservative allow-list for a binary entry's on-disk extension: lowercase
# alnum only, 1-8 chars. A caller-supplied ext outside this shape is coerced
# to "bin" rather than rejected — this is a storage detail, not user input to
# validate strictly (the real content-type comes from sniffing the bytes'
# magic number, e.g. in the /assets/<sha> HTTP handler).
_SAFE_EXT_PATTERN = re.compile(r"^[a-z0-9]{1,8}$")


def _sanitize_ext(ext: str) -> str:
    ext = (ext or "").lstrip(".").lower()
    return ext if _SAFE_EXT_PATTERN.match(ext) else "bin"


class ContentStore:
    """Write-once, content-addressed store for one project's blobs, text or bytes."""

    def __init__(self, project_path: str | Path, subdir: str = "blobs") -> None:
        self._project_path = Path(project_path)
        self._dir = self._project_path / "journal" / subdir

    @property
    def enabled(self) -> bool:
        """False when ``SPEC_EDITOR_JOURNAL=0`` — mirrors :func:`get_journal`."""
        return os.environ.get("SPEC_EDITOR_JOURNAL", "").strip() != "0"

    def put(
        self, data: str | bytes, *, suffix: str = ".md", ext: str = "bin"
    ) -> str | None:
        """Store ``data`` (if not already present) and return its sha256 hex digest.

        ``str`` is stored in text mode (path extension is ``suffix``,
        e.g. ``".json"`` for a plugin-owned state snapshot); ``bytes`` is
        stored in binary mode (path extension is the sanitized ``ext``,
        e.g. ``"png"``). Write-once: an existing file for this digest is
        left as-is (dedup). Returns ``None`` without writing anything when
        the store is :attr:`disabled <enabled>`.
        """
        if _native_content is not None and _native_content.enabled():
            return _native_content.put(self, data, suffix=suffix, ext=ext)
        if not self.enabled:
            return None

        digest = self.hash_of(data)
        if isinstance(data, str):
            path = self._text_path(digest, suffix)
            if path.is_file():
                return digest
            atomic_write_text(path, data, prefix="blob-", suffix=suffix)
        else:
            if self._existing_bytes_path(digest) is not None:
                return digest
            safe_ext = _sanitize_ext(ext)
            path = self._dir / digest[:2] / f"{digest}.{safe_ext}"
            atomic_write_bytes(path, data, prefix="blob-", suffix=f".{safe_ext}")
        return digest

    def get(
        self, sha: str, *, mode: Mode = "text", suffix: str = ".md"
    ) -> str | bytes | None:
        """Return the stored content for ``sha``, or ``None`` if no such entry exists.

        In text ``mode``, ``suffix`` must match the one passed to
        :meth:`put`. In bytes mode, the extension is recovered from
        whichever file the digest was stored under.
        """
        if _native_content is not None and _native_content.enabled():
            return _native_content.get(self, sha, mode=mode, suffix=suffix)
        if mode == "text":
            try:
                return self._text_path(sha, suffix).read_text(encoding="utf-8")
            except OSError:
                return None
        path = self._existing_bytes_path(sha)
        if path is None:
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def get_ext(self, sha: str) -> str | None:
        """The extension (no leading dot) a bytes-mode entry was stored under."""
        if _native_content is not None and _native_content.enabled():
            return _native_content.get_ext(self, sha)
        path = self._existing_bytes_path(sha)
        return path.suffix.lstrip(".") if path is not None else None

    def exists(self, sha: str, *, mode: Mode = "text", suffix: str = ".md") -> bool:
        """True if an entry for ``sha`` is present on disk in the given ``mode``."""
        if _native_content is not None and _native_content.enabled():
            return _native_content.exists(self, sha, mode=mode, suffix=suffix)
        if mode == "text":
            return self._text_path(sha, suffix).is_file()
        return self._existing_bytes_path(sha) is not None

    @staticmethod
    def hash_of(data: str | bytes) -> str:
        """The sha256 hex digest :meth:`put` would use for ``data``."""
        raw = data.encode("utf-8") if isinstance(data, str) else data
        return hashlib.sha256(raw).hexdigest()

    def _text_path(self, sha: str, suffix: str) -> Path:
        return self._dir / sha[:2] / f"{sha}{suffix}"

    def _existing_bytes_path(self, sha: str) -> Path | None:
        shard_dir = self._dir / sha[:2]
        if not shard_dir.is_dir():
            return None
        matches = sorted(shard_dir.glob(f"{sha}.*"))
        return matches[0] if matches else None


# ======================================================================
# Content-type sniffing (for GET /assets/<sha> — src/mcp/server.py)
# ======================================================================

_MAGIC_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"RIFF", "image/webp"),  # narrowed below (RIFF....WEBP)
    (b"%PDF-", "application/pdf"),
)


def sniff_content_type(data: bytes) -> str:
    """Best-effort ``Content-Type`` from a binary blob's magic bytes.

    Falls back to ``application/octet-stream`` for anything unrecognized
    — used by the ``GET /assets/<sha>`` handler instead of trusting a
    caller-supplied extension (screenshots are stored under an extension
    guessed from the SDK's ``data:`` URI, which is not itself trustworthy).
    """
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    for magic, content_type in _MAGIC_SIGNATURES:
        if magic == b"RIFF":
            continue  # handled above with the WEBP sub-check
        if data.startswith(magic):
            return content_type
    return "application/octet-stream"
