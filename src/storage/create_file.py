"""Create-only element file write: cannot replace an existing file."""

import os
from pathlib import Path

from src.storage.atomic_write import atomic_write
from src.tracing import implements_module

implements_module("COM-520", "COM-523")


def create_element_file_from_tmp(tmp_path: str, path: Path) -> None:
    """Land the already-written temp file ``tmp_path`` at ``path`` as a new file.

    Uses ``os.link`` rather than ``os.replace``: a hard link fails with
    ``FileExistsError`` when ``path`` is already occupied instead of
    silently overwriting it. The temp file is always removed afterwards,
    whether the link succeeds or the target turns out to already exist.

    Raises:
        ElementFilePathExistsError: a file already exists at ``path``. The
            existing file's content is left untouched.
    """
    from src.storage.models import ElementFilePathExistsError

    try:
        os.link(tmp_path, path)
    except FileExistsError:
        raise ElementFilePathExistsError(str(path))
    finally:
        os.unlink(tmp_path)


def create_element_file(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` as a brand-new file (see module docstring).

    Convenience wrapper around :func:`create_element_file_from_tmp` for
    callers that don't already have a rendered temp file.
    """
    with atomic_write(
        path, prefix="spec-new-", suffix=".md", replace=False
    ) as tmp_path:
        tmp_path.write_text(text, encoding="utf-8")
        create_element_file_from_tmp(str(tmp_path), path)
