"""AssetStore — content-addressed, write-once storage for binary blobs.

Sibling of :class:`~src.storage.blobs.BlobStore` (text, element versions),
for binary payloads that don't belong in a markdown-oriented blob store —
today that's exactly one thing: a plugin-owned screenshot asset (see
docs/PLUGINS.md). Every such asset is stored once under::

    <project>/journal/assets/<sha256[:2]>/<sha256>.<ext>

addressed by the sha256 hex digest of its raw bytes. Two identical
assets (the same screenshot, captured twice) share one asset file.

Deliberately separate from ``BlobStore``: that store's paths and API are
text-in/text-out (``str`` — frontmatter+body, UTF-8), and its sha256 is
over UTF-8 text bytes. This store is bytes-in/bytes-out with an explicit
extension component in the path (so ``GET /assets/<sha>`` can find *a*
file for a given digest without the caller repeating the extension —
see :meth:`get`, which globs for it).

Honors the same kill switch as :class:`~src.storage.blobs.BlobStore`
(``SPEC_EDITOR_JOURNAL=0``): when disabled, :meth:`put` writes nothing and
returns ``None``.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

# Conservative allow-list for the on-disk extension: lowercase alnum only,
# 1-8 chars. A caller-supplied ext outside this shape is coerced to "bin"
# rather than rejected — this is a storage detail, not user input to
# validate strictly (the real content-type comes from sniffing the bytes'
# magic number, e.g. in the /assets/<sha> HTTP handler).
_SAFE_EXT_PATTERN = re.compile(r"^[a-z0-9]{1,8}$")


def _sanitize_ext(ext: str) -> str:
    ext = (ext or "").lstrip(".").lower()
    return ext if _SAFE_EXT_PATTERN.match(ext) else "bin"


class AssetStore:
    """Write-once, content-addressed store for one project's binary assets."""

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)
        self._assets_dir = self._project_path / "journal" / "assets"

    @property
    def enabled(self) -> bool:
        """False when ``SPEC_EDITOR_JOURNAL=0`` — mirrors :class:`BlobStore`."""
        return os.environ.get("SPEC_EDITOR_JOURNAL", "").strip() != "0"

    def put(self, data: bytes, ext: str = "bin") -> str | None:
        """Store ``data`` (if not already present) and return its sha256 hex digest.

        Write-once, same dedup semantics as ``BlobStore.put``: an existing
        file for this digest (any extension) is left as-is. ``ext`` (no
        leading dot, e.g. ``"png"``) is sanitized to a safe filename
        component; an unrecognized/unsafe value is stored as ``"bin"``.
        Returns ``None`` without writing anything when :attr:`disabled
        <enabled>`.
        """
        if not self.enabled:
            return None

        digest = self.hash_of(data)
        safe_ext = _sanitize_ext(ext)
        shard_dir = self._assets_dir / digest[:2]

        existing = self._existing_path(digest)
        if existing is not None:
            return digest  # dedup: identical bytes already stored

        path = shard_dir / f"{digest}.{safe_ext}"
        shard_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            suffix=f".{safe_ext}", prefix="asset-", dir=str(shard_dir)
        )
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp_path, path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise
        return digest

    def get(self, sha: str) -> tuple[bytes, str] | None:
        """Return ``(data, ext)`` for ``sha``, or ``None`` if no such asset exists.

        ``ext`` is recovered from whichever file the digest was stored
        under (no leading dot) — callers don't need to remember it.
        """
        path = self._existing_path(sha)
        if path is None:
            return None
        try:
            return path.read_bytes(), path.suffix.lstrip(".")
        except OSError:
            return None

    def exists(self, sha: str) -> bool:
        """True if an asset for ``sha`` (any extension) is present on disk."""
        return self._existing_path(sha) is not None

    @staticmethod
    def hash_of(data: bytes) -> str:
        """The sha256 hex digest :meth:`put` would use for ``data``."""
        return hashlib.sha256(data).hexdigest()

    def _existing_path(self, sha: str) -> Path | None:
        shard_dir = self._assets_dir / sha[:2]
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
