"""Lightweight per-day-file index for fast ``min_seq``-based skipping.

Stored at ``<project>/journal/.index/<day>.json``. Rebuilt lazily —
whenever a day file shrank or was replaced (a grown file is only
extended from the saved size, COM-382) — by a single forward pass over that file. That pass is cheap:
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

import io
import json
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.storage.atomic_write import atomic_write
from src.tracing import implements, implements_module

implements_module("COM-431", "COM-382", "COM-383", "COM-732")


_INDEX_BLOCK = 1000

#: Indexes held per process, least recently used file evicted past the limit.
#:
INDEX_CACHE_LIMIT = 64
# file path -> (file size, mtime_ns, index) as of the last indexing
_CACHE: OrderedDict[str, tuple[int, int, FileIndex]] = OrderedDict()
_CACHE_LOCK = threading.Lock()


@implements(
    "COM-2038.run_continuous_validation",
    note="a forked child gets a fresh lock.",
    silent=True,
)
def _reinit_after_fork_in_child() -> None:
    """"""
    global _CACHE_LOCK
    _CACHE_LOCK = threading.Lock()


os.register_at_fork(after_in_child=_reinit_after_fork_in_child)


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
        stat = month_file.stat()
    except OSError:
        return None
    size = stat.st_size

    key = str(month_file)
    with _CACHE_LOCK:
        held = _CACHE.get(key)
        if held is not None and held[0] == size and held[1] == stat.st_mtime_ns:
            _CACHE.move_to_end(key)  # unchanged since it was indexed
            return held[2]
    built = _load_or_build(journal_dir, month_file, size)
    with _CACHE_LOCK:
        _CACHE[key] = (size, stat.st_mtime_ns, built)
        _CACHE.move_to_end(key)
        while len(_CACHE) > max(1, INDEX_CACHE_LIMIT):
            _CACHE.popitem(last=False)
    return built


def cached_index_files() -> list[str]:
    """Journal files whose index is held in memory, least recently used first."""
    with _CACHE_LOCK:
        return list(_CACHE)


def _load_or_build(journal_dir: Path, month_file: Path, size: int) -> FileIndex:
    path = index_path(journal_dir, month_file)
    cached = _load(path)
    if cached is not None and cached.size == size:
        return cached

    # Operator hotfix 2026-09-27 (SRC-BUG-146): the file is append-only, so
    # when it merely grew, index only the new tail instead of re-parsing the
    # whole month (96 MB / 264k lines, ~2 s, on every projection read while
    # the pipeline appends events every second).
    if cached is not None and 0 < cached.size < size:
        extended = _extend(month_file, cached, size)
        if extended is not None:
            _save(path, extended)
            return extended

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
    # operator hotfix 2026-09-28 (SRC-BUG-146): two processes (server + execution
    # loop) save the index concurrently; a shared tmp name made one of them lose
    # the file under os.replace ("No such file or directory: ...json.tmp").
    # A per-pid name was still shared by threads of one process (seen live:
    # ".json.55480.tmp" vanished under os.replace), so the tmp file is unique
    # per call (mkstemp, inside atomic_write).
    try:
        with atomic_write(path, prefix=f"{path.name}.", suffix=".tmp") as tmp_path:
            tmp_path.write_text(text, encoding="utf-8")
    except FileNotFoundError:
        # Lost a race with an equivalent save from another thread/process:
        # the index on disk is as fresh as ours.
        pass


def _extend(path: Path, cached: FileIndex, size: int) -> FileIndex | None:
    """Index the bytes appended after ``cached.size`` (same walk as ``_build``).

    Returns ``None`` when the cached size does not sit on a line boundary
    (an index built while a line was being written), so the caller falls
    back to a full rebuild. A trailing partial line is left for next time.
    """
    with open(path, "rb") as f:
        f.seek(cached.size - 1)
        if f.read(1) != b"\n":
            return None
        data = f.read(size - cached.size)
    if not data.endswith(b"\n"):
        cut = data.rfind(b"\n")
        if cut < 0:
            return cached
        data = data[: cut + 1]
        size = cached.size + len(data)
    first_seq = cached.first_seq
    last_seq = cached.last_seq
    seen_first = cached.line_count > 0
    line_count = cached.line_count
    offsets = list(cached.offsets)
    offset = cached.size
    for raw_line in io.BytesIO(data):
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


def _build(path: Path, size: int) -> FileIndex:
    first_seq = 0
    last_seq = 0
    seen_first = False
    line_count = 0
    offsets: list[tuple[int, int]] = []
    with open(path, "rb") as f:
        offset = 0
        # Read exactly ``size`` bytes so the recorded size matches what was
        # indexed even when the writer appends while we walk (SRC-BUG-146).
        for raw_line in io.BytesIO(f.read(size)):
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
