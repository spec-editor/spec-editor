"""BlobStore — content-addressed, write-once storage for element version text.

Phase 6.1a (``Product/v1-design-and-plan.md`` lines ~520-593): every version
of an element's raw markdown text (frontmatter + body, exactly as written to
disk) is stored once under::

    <project>/journal/blobs/<sha256[:2]>/<sha256>.md

addressed by the sha256 hex digest of its UTF-8 bytes. Two versions with
identical text (a no-op edit, or the same content produced independently)
share one blob — the digest dedups automatically, no separate dedup table
needed.

Honors the same kill switch as the journal (``SPEC_EDITOR_JOURNAL=0``, see
:func:`src.journal.get_journal`): when disabled, :meth:`put` computes
nothing and writes nothing, returning ``None`` — mirroring how a disabled
journal returns no writer at all rather than a writer that silently drops
events.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path


class BlobStore:
    """Write-once, content-addressed store for one project's element versions."""

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)
        self._blobs_dir = self._project_path / "journal" / "blobs"

    @property
    def enabled(self) -> bool:
        """False when ``SPEC_EDITOR_JOURNAL=0`` — mirrors :func:`get_journal`."""
        return os.environ.get("SPEC_EDITOR_JOURNAL", "").strip() != "0"

    def put(self, text: str, suffix: str = ".md") -> str | None:
        """Store ``text`` (if not already present) and return its sha256 hex digest.

        Write-once: if a blob for this digest already exists on disk, no
        write happens — the existing (necessarily byte-identical) blob is
        left as-is and the digest is returned immediately (dedup).
        Returns ``None`` without writing anything when the store is
        :attr:`disabled <enabled>`.

        ``suffix`` (default ``".md"``, unchanged from before) picks the
        stored file's extension — e.g. ``".json"`` for a plugin-owned
        state snapshot. It is part of the on-disk path (see
        :meth:`_path_for`), so a caller that stores a blob with a
        non-default suffix must pass the same ``suffix`` back to
        :meth:`get`/:meth:`exists` to find it again.
        """
        if not self.enabled:
            return None

        digest = self.hash_of(text)
        path = self._path_for(digest, suffix)
        if path.is_file():
            return digest  # dedup: identical content already stored

        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            suffix=suffix, prefix="blob-", dir=str(path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp_path, path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise
        return digest

    def get(self, sha: str, suffix: str = ".md") -> str | None:
        """Return the stored text for ``sha``, or ``None`` if no such blob exists.

        ``suffix`` must match the one passed to :meth:`put` when the blob
        was written (default ``".md"``).
        """
        try:
            return self._path_for(sha, suffix).read_text(encoding="utf-8")
        except OSError:
            return None

    def exists(self, sha: str, suffix: str = ".md") -> bool:
        """True if a blob for ``sha`` (with this ``suffix``) is present on disk."""
        return self._path_for(sha, suffix).is_file()

    @staticmethod
    def hash_of(text: str) -> str:
        """The sha256 hex digest :meth:`put` would use for ``text``."""
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _path_for(self, sha: str, suffix: str = ".md") -> Path:
        return self._blobs_dir / sha[:2] / f"{sha}{suffix}"
