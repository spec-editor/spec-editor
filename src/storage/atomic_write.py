"""Single atomic file write helper for every caller under ``src/``.



``mkstemp`` next to the target file, the caller writes into that temp file,
then ``os.replace`` lands it atomically over the target — the file either
appears whole or not at all. On any failure the temp file is removed.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-523")


@contextlib.contextmanager
def atomic_write(
    path: Path,
    *,
    prefix: str = "tmp-",
    suffix: str | None = None,
    replace: bool = True,
) -> Iterator[Path]:
    """Yield a temp file path next to ``path`` for the caller to write into.

    On successful exit from the ``with`` block, ``os.replace(tmp, path)``
    lands the temp file at ``path`` when ``replace`` is true (the default).
    Pass ``replace=False`` when the caller lands the temp file itself (e.g.
    via ``os.link`` for a create-only write) — the temp file is then the
    caller's responsibility once the block exits without error.

    On any exception raised inside the block (including a failed
    ``os.replace``), the temp file is removed before the exception
    propagates.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_suffix = path.suffix if suffix is None else suffix
    fd, tmp_name = tempfile.mkstemp(
        prefix=prefix, suffix=tmp_suffix, dir=str(path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        yield tmp_path
        if replace:
            os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def atomic_write_text(
    path: Path,
    text: str,
    *,
    prefix: str = "tmp-",
    suffix: str | None = None,
    encoding: str = "utf-8",
) -> None:
    """Atomically write ``text`` to ``path`` (see :func:`atomic_write`)."""
    with atomic_write(path, prefix=prefix, suffix=suffix) as tmp_path:
        tmp_path.write_text(text, encoding=encoding)


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    prefix: str = "tmp-",
    suffix: str | None = None,
) -> None:
    """Atomically write ``data`` to ``path`` (see :func:`atomic_write`)."""
    with atomic_write(path, prefix=prefix, suffix=suffix) as tmp_path:
        tmp_path.write_bytes(data)
