"""JournalWriter — append-only, cross-process-safe writer for journal events.

Events are appended to ``<project>/journal/<YYYY-MM>.jsonl`` (one file per
UTC month of the event's ``ts``), one JSON object per line. ``seq`` is a
single monotonically increasing counter across *all* month files: it is
derived from the last VALID line of the newest month file on first use,
and re-checked against the target month file's tail under an exclusive
``fcntl.flock`` on every append, so multiple processes (or multiple
:class:`JournalWriter` instances in the same process) never hand out
duplicate or decreasing sequence numbers.

Recovery contract: a "last valid seq" scan reads a file's lines from the
end and returns the ``seq`` of the first line that parses as JSON with an
integer ``seq`` field. A truncated/corrupt trailing line (e.g. from a
process that crashed mid-write) is skipped, not fatal — the next append
resumes at (last valid seq) + 1, and the corrupt line is left in place
for the reader to skip and count.

Performance note: re-deriving a file's tail seq by reading and parsing
its whole contents on every single append would make bulk writing
quadratic (each append re-scans everything written so far). Instead each
:class:`JournalWriter` instance remembers, per month file, the file size
right after its own last write to it. On the next append targeting that
file, if the size on disk still matches, nothing else has appended to it
since, so the remembered ``seq`` is still exactly its tail — no re-read
needed. Only when the size differs (another writer/process/instance
appended since) does it fall back to
:func:`~src.journal.tail_io.last_valid_seq_in_file`.
This is still checked under the exclusive lock on every append, so
correctness under concurrent writers is unaffected — only the redundant
re-scan in the common single-writer case is skipped.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.journal.models import JournalEvent, check_privacy, now_ts
from src.journal.tail_io import last_valid_seq_in_file

_MONTH_FILE_RE = re.compile(r"^\d{4}-\d{2}\.jsonl$")


class JournalWriter:
    """Appends :class:`JournalEvent` records to the project's journal."""

    def __init__(
        self,
        project_path: str | Path,
        *,
        fsync: bool = False,
        on_first_append: Callable[[JournalWriter], None] | None = None,
    ) -> None:
        """
        Args:
            project_path: the project whose ``journal/`` directory to append to.
            fsync: fsync after every write.
            on_first_append: called once, with this writer, immediately before
                the first event it writes — and never if it writes none. Used
                by :func:`src.journal.get_journal` to put the plugin-set
                fingerprint at the head of a journal without making the mere
                act of *obtaining* a writer touch the file. That distinction
                matters: a read-only server resolves a writer it then never
                uses, and must leave the journal untouched.
        """
        self._project_path = Path(project_path)
        self._journal_dir = self._project_path / "journal"
        self._lock_path = self._journal_dir / ".lock"
        self._fsync = fsync
        self._on_first_append = on_first_append
        # Lazily derived on first append; kept in memory afterwards.
        self._last_seq: int | None = None
        # month_file -> (size in bytes, seq) right after our own last write
        # to it — lets _tail_seq_locked skip re-scanning when unchanged.
        self._file_tail_cache: dict[Path, tuple[int, int]] = {}

    # ── Public API ──

    def append(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        run_id: str | None = None,
        parent_run_id: str | None = None,
        agent: str | None = None,
        elements: Iterable[str] = (),
        env: str | None = None,
        ts: str | None = None,
    ) -> JournalEvent:
        """Validate, stamp, and append one event. Returns the written event."""
        # One-shot, and cleared *before* the callback runs: the callback
        # appends through this same writer, so leaving it armed would recurse.
        hook, self._on_first_append = self._on_first_append, None
        if hook is not None:
            hook(self)

        payload = dict(payload) if payload else {}
        elements_list = list(elements)
        ts = ts or now_ts()

        # Validate before touching any file or consuming a sequence number.
        check_privacy(kind, payload)
        trial_event = JournalEvent(
            seq=1,
            ts=ts,
            kind=kind,
            run_id=run_id,
            parent_run_id=parent_run_id,
            agent=agent,
            elements=elements_list,
            env=env,
            payload=payload,
        )

        self._journal_dir.mkdir(parents=True, exist_ok=True)
        month_file = self._month_file_for_ts(ts)

        with self._locked():
            seq = self._next_seq_locked(month_file)
            event = trial_event.model_copy(update={"seq": seq})
            line = json.dumps(
                event.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")
            )
            with open(month_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                if self._fsync:
                    os.fsync(f.fileno())
            self._last_seq = seq
            self._file_tail_cache[month_file] = (month_file.stat().st_size, seq)

        return event

    def close(self) -> None:
        """No-op; present for symmetry with reader/queue-style resources."""

    def __enter__(self) -> JournalWriter:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ── Internals ──

    def _month_file_for_ts(self, ts: str) -> Path:
        month = ts[:7]  # "YYYY-MM" — ts is always a UTC ISO-8601 string
        return self._journal_dir / f"{month}.jsonl"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._journal_dir.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _next_seq_locked(self, month_file: Path) -> int:
        """Must be called while holding the exclusive lock.

        Combines our in-memory high-water mark (seeded once from a full
        directory scan) with a cheap re-check of the target month file's
        tail, so a write from another writer/process since our last
        append is always picked up.
        """
        if self._last_seq is None:
            self._last_seq = self._scan_last_seq()
        tail_seq = self._tail_seq_locked(month_file)
        return max(self._last_seq, tail_seq) + 1

    def _tail_seq_locked(self, month_file: Path) -> int:
        """Return ``month_file``'s tail seq, avoiding a re-scan when possible.

        Must be called while holding the exclusive lock. If this instance
        wrote to ``month_file`` before and its size on disk still matches
        what it was right after that write, no other writer/process has
        touched it since — the seq we recorded then is still its exact
        tail, so we can skip re-reading it entirely. Otherwise (first time
        touching this file, or its size changed) fall back to the bounded
        tail scan.
        """
        try:
            current_size = month_file.stat().st_size
        except OSError:
            self._file_tail_cache.pop(month_file, None)
            return 0
        cached = self._file_tail_cache.get(month_file)
        if cached is not None and cached[0] == current_size:
            return cached[1]
        return last_valid_seq_in_file(month_file)

    def _scan_last_seq(self) -> int:
        files = _month_files(self._journal_dir)
        if not files:
            return 0
        return last_valid_seq_in_file(files[-1])


# ── Module helpers ──


def _month_files(journal_dir: Path) -> list[Path]:
    """Existing ``*.jsonl`` month files, sorted ascending by name (= by month)."""
    if not journal_dir.is_dir():
        return []
    entries = journal_dir.iterdir()
    matches = (p for p in entries if p.is_file() and _MONTH_FILE_RE.match(p.name))
    return sorted(matches, key=lambda p: p.name)
