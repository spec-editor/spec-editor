"""Lightweight per-month-file index for fast ``min_seq``-based skipping.

Stored at ``<project>/journal/.index/<month>.json``. Rebuilt lazily —
whenever a month file's size no longer matches what the cached index was
built from — by a single forward pass over that file. That pass is cheap:
it pulls only the ``seq`` field of each line via :func:`json.loads`, never
constructing a full :class:`~src.journal.models.JournalEvent`.

The index holds ``first_seq``/``last_seq`` (so a whole file can be skipped
by :class:`~src.journal.reader.JournalReader` when it is entirely below a
requested ``min_seq``) and a sparse offset table — one
``(line_number, byte_offset)`` pair every 1000 lines — used to seek close
to a target ``seq`` instead of scanning from the start of the file. The
offset lookup is approximate (line number and ``seq`` are not guaranteed
1:1 when a line was skipped as corrupt); callers must still filter
returned events by ``seq >= min_seq``.

Building/consulting this index is only worthwhile when ``min_seq`` can
actually skip something; callers should skip calling
:func:`load_or_build_index` entirely for a full scan (``min_seq`` unset or
``<= 1``), since a full scan touches every file/line anyway.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_INDEX_BLOCK = 1000


@dataclass(frozen=True)
class FileIndex:
    size: int
    first_seq: int
    last_seq: int
    line_count: int
    offsets: list[tuple[int, int]]  # (line_no, byte_offset) every _INDEX_BLOCK lines


def index_path(journal_dir: Path, month_file: Path) -> Path:
    return journal_dir / ".index" / f"{month_file.stem}.json"


def load_or_build_index(journal_dir: Path, month_file: Path) -> FileIndex | None:
    """Return the cached index for ``month_file``, rebuilding it if stale.

    A cached index is considered valid as long as its recorded ``size``
    still matches the file's current size on disk (append-only files only
    grow, so a size match means nothing has changed since the index was
    built). Returns ``None`` if ``month_file`` does not exist.
    """
    try:
        size = month_file.stat().st_size
    except OSError:
        return None

    path = index_path(journal_dir, month_file)
    cached = _load(path)
    if cached is not None and cached.size == size:
        return cached

    built = _build(month_file, size)
    _save(path, built)
    return built


def offset_for_min_seq(index: FileIndex, min_seq: int) -> int:
    """Best-effort byte offset to start scanning ``index``'s file from.

    Uses the sparse offset table plus the file's ``first_seq`` to
    approximate which ~1000-line block contains ``min_seq``.
    """
    best = 0
    for line_no, byte_offset in index.offsets:
        approx_seq = index.first_seq + line_no
        if approx_seq <= min_seq:
            best = byte_offset
        else:
            break
    return best


# ── Internals ──


def _load(path: Path) -> FileIndex | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    try:
        return FileIndex(
            size=int(raw["size"]),
            first_seq=int(raw["first_seq"]),
            last_seq=int(raw["last_seq"]),
            line_count=int(raw["line_count"]),
            offsets=[(int(a), int(b)) for a, b in raw["offsets"]],
        )
    except (KeyError, TypeError, ValueError):
        return None


def _save(path: Path, index: FileIndex) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "size": index.size,
        "first_seq": index.first_seq,
        "last_seq": index.last_seq,
        "line_count": index.line_count,
        "offsets": [[a, b] for a, b in index.offsets],
    }
    text = json.dumps(record, separators=(",", ":"))
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def _build(path: Path, size: int) -> FileIndex:
    first_seq = 0
    last_seq = 0
    seen_first = False
    line_count = 0
    offsets: list[tuple[int, int]] = []
    with open(path, "rb") as f:
        offset = 0
        for raw_line in f:
            if line_count % _INDEX_BLOCK == 0:
                offsets.append((line_count, offset))
            stripped = raw_line.strip()
            if stripped:
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError:
                    obj = None
                if isinstance(obj, dict) and isinstance(obj.get("seq"), int):
                    if not seen_first:
                        first_seq = obj["seq"]
                        seen_first = True
                    last_seq = obj["seq"]
            offset += len(raw_line)
            line_count += 1
    return FileIndex(
        size=size,
        first_seq=first_seq,
        last_seq=last_seq,
        line_count=line_count,
        offsets=offsets,
    )
