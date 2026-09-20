"""Low-level backward/tail file reading shared by the journal writer and reader.

Finding the last valid ``seq`` in a month file, or fetching the last N lines
for :meth:`~src.journal.reader.JournalReader.tail`, must not require loading
the whole file into memory when the file is large (a journal can grow to
hundreds of thousands of lines). :func:`read_tail_lines` reads fixed-size
blocks backwards from EOF until enough non-blank lines are collected (or the
start of the file is reached); :func:`last_valid_seq_in_file` builds on it to
find the last VALID (parseable, integer-``seq``) line cheaply in the common
case where only the very last line might be truncated/corrupt.
"""

from __future__ import annotations

import json
from pathlib import Path

_DEFAULT_CHUNK_SIZE = 65536
# A truncated/corrupt trailing line is normally a single line (a process
# crashed mid-write); this bounded window covers that case without reading
# the whole file. Wider corruption/gaps fall back to a full scan.
_LAST_SEQ_TAIL_LINES = 64


def read_tail_lines(
    path: Path, min_lines: int, chunk_size: int = _DEFAULT_CHUNK_SIZE
) -> list[str]:
    """Return at least ``min_lines`` trailing non-empty lines of ``path``.

    Lines are returned oldest-first (i.e. in on-disk order). Reads
    backwards in ``chunk_size`` blocks — never the whole file — until
    either enough non-blank lines have been collected or the start of the
    file is reached. Returns every available line if the file has fewer
    than ``min_lines`` non-blank lines. Returns ``[]`` if ``min_lines`` is
    not positive.
    """
    if min_lines <= 0:
        return []
    with open(path, "rb") as f:
        f.seek(0, 2)  # SEEK_END
        pos = f.tell()
        buffer = b""
        while pos > 0:
            nonempty = sum(1 for chunk in buffer.split(b"\n") if chunk.strip())
            if nonempty > min_lines:
                break
            read_size = min(chunk_size, pos)
            pos -= read_size
            f.seek(pos)
            buffer = f.read(read_size) + buffer
        parts = buffer.split(b"\n")
        if pos > 0:
            # We stopped before reaching byte 0: the first fragment may be
            # a partial line continuing further back in the file.
            parts = parts[1:]
    lines = [p.decode("utf-8", errors="replace") for p in parts if p.strip()]
    return lines[-min_lines:] if len(lines) > min_lines else lines


def last_valid_seq_in_file(path: Path) -> int:
    """Return the ``seq`` of the last VALID (parseable, integer-``seq``) line.

    Tries a bounded tail window first (cheap — avoids reading the whole
    file for the common case of at most a single corrupt/truncated
    trailing line); falls back to a full-file scan only when that window
    contains no valid line at all. Returns 0 if the file is missing,
    empty, or has no valid lines.
    """
    try:
        lines = read_tail_lines(path, _LAST_SEQ_TAIL_LINES)
    except OSError:
        return 0
    seq = _scan_for_last_valid_seq(lines)
    if seq is not None:
        return seq
    if not lines:
        return 0
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    return _scan_for_last_valid_seq(raw.splitlines()) or 0


def _scan_for_last_valid_seq(lines: list[str]) -> int | None:
    """Scan ``lines`` (oldest-first) from the end for the last valid ``seq``."""
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("seq"), int):
            return obj["seq"]
    return None
