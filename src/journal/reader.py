"""JournalReader — read-only iteration over append-only journal event files.

Reads ``<project>/journal/<YYYY-MM>.jsonl`` files in ascending name (=
chronological) order, yielding lines in the order they were written.
Malformed lines (bad JSON, or JSON that fails :class:`JournalEvent`
validation) are skipped and counted in ``self.skipped_lines`` rather than
raising — a partially-corrupt journal must still be readable.

Performance notes:
  - ``tail()``/``last_seq()`` read backwards from the end of the newest
    file(s) in bounded blocks (:mod:`src.journal.tail_io`) rather than
    parsing whole files, so they stay fast regardless of journal size.
  - ``iter_events(min_seq=...)`` consults a per-file sparse index
    (:mod:`src.journal.index`) to skip whole files that are entirely
    below ``min_seq`` and to seek close to ``min_seq`` within the file
    that contains it, instead of scanning from the start of the journal.
    This is only engaged for ``min_seq > 1``: a full scan (``min_seq``
    unset, or ``1``, meaning "from the very start") touches every file
    anyway, so consulting/building the index would be pure overhead.
  - When filtering by ``kinds``, lines are pre-filtered by a cheap raw
    substring check before the more expensive ``json.loads`` +
    :class:`JournalEvent` validation — most events are typically not of
    the kind(s) being searched for.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from src.journal.index import load_or_build_index, offset_for_min_seq
from src.journal.models import JournalEvent
from src.journal.tail_io import read_tail_lines

_MONTH_FILE_RE = re.compile(r"^\d{4}-\d{2}\.jsonl$")


class JournalReader:
    """Reads and filters :class:`JournalEvent` records from a project's journal."""

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)
        self._journal_dir = self._project_path / "journal"
        self.skipped_lines: int = 0

    # ── Public API ──

    def iter_events(
        self,
        *,
        kinds: Iterable[str] | None = None,
        run_id: str | None = None,
        agent: str | None = None,
        element: str | None = None,
        since_ts: str | None = None,
        until_ts: str | None = None,
        min_seq: int | None = None,
    ) -> Iterator[JournalEvent]:
        """Yield events oldest-to-newest across month files, matching all filters."""
        kinds_set = set(kinds) if kinds is not None else None
        kind_needles = _kind_needles(kinds_set) if kinds_set else None
        # Only worth consulting/building the per-file index when min_seq can
        # actually skip something; a full scan (min_seq unset or <= 1) has
        # to touch every file regardless, so don't pay the index-build cost.
        use_index = min_seq is not None and min_seq > 1

        for path in self._month_files():
            month = path.stem  # "YYYY-MM"
            if since_ts is not None and month < since_ts[:7]:
                continue
            if until_ts is not None and month > until_ts[:7]:
                continue

            start_offset = 0
            if use_index:
                index = load_or_build_index(self._journal_dir, path)
                if index is not None:
                    if index.last_seq < min_seq:
                        continue  # whole file behind min_seq (or has no valid events)
                    if index.first_seq < min_seq:
                        start_offset = offset_for_min_seq(index, min_seq)

            for event in self._parse_file(path, start_offset, kind_needles):
                if kinds_set is not None and event.kind not in kinds_set:
                    continue
                if run_id is not None and event.run_id != run_id:
                    continue
                if agent is not None and event.agent != agent:
                    continue
                if element is not None and element not in event.elements:
                    continue
                if since_ts is not None and event.ts < since_ts:
                    continue
                if until_ts is not None and event.ts > until_ts:
                    continue
                if min_seq is not None and event.seq < min_seq:
                    continue
                yield event

    def tail(self, n: int) -> list[JournalEvent]:
        """Return the last ``n`` events across all files, oldest to newest.

        Reads backwards from the end of the newest file(s) in bounded
        blocks (see :mod:`src.journal.tail_io`) and stops as soon as
        enough events have been collected, so it does not need to read —
        let alone parse — the whole journal.
        """
        if n <= 0:
            return []
        collected: list[JournalEvent] = []
        for path in reversed(self._month_files()):
            remaining = n - len(collected)
            events = self._tail_events(path, remaining)
            collected = events + collected
            if len(collected) >= n:
                break
        return collected[-n:]

    def last_seq(self) -> int:
        """Return the highest ``seq`` in the journal, or 0 if empty."""
        for path in reversed(self._month_files()):
            events = self._tail_events(path, 1)
            if events:
                return events[-1].seq
        return 0

    # ── Internals ──

    def _month_files(self) -> list[Path]:
        if not self._journal_dir.is_dir():
            return []
        entries = self._journal_dir.iterdir()
        matches = (p for p in entries if p.is_file() and _MONTH_FILE_RE.match(p.name))
        return sorted(matches, key=lambda p: p.name)

    def _parse_file(
        self,
        path: Path,
        start_offset: int = 0,
        kind_needles: tuple[bytes, ...] | None = None,
    ) -> Iterator[JournalEvent]:
        """Yield valid events in ``path``, optionally starting at a byte offset.

        ``start_offset`` is a best-effort seek (from the sparse per-file
        index) — it may land a little before the intended point but never
        after it, so callers must still apply their own ``seq``/filter
        checks. ``kind_needles``, if given, is a cheap raw-substring
        pre-filter applied before the (much more expensive) JSON parse +
        model validation.
        """
        try:
            with open(path, "rb") as f:
                if start_offset:
                    f.seek(start_offset)
                for raw_line in f:
                    line = raw_line.strip()
                    if not line:
                        continue
                    if kind_needles is not None and not any(
                        needle in line for needle in kind_needles
                    ):
                        continue
                    try:
                        raw = json.loads(line)
                        event = JournalEvent.model_validate(raw)
                    except Exception:
                        self.skipped_lines += 1
                        continue
                    yield event
        except OSError:
            return

    def _tail_events(self, path: Path, n: int) -> list[JournalEvent]:
        """Return up to the last ``n`` valid events in ``path``, oldest first.

        Reads a bounded tail window first (cheap in the common,
        uncorrupted case); if corruption ate into that window such that
        fewer than ``n`` valid events came out even though the file might
        hold more, widens the window and retries rather than silently
        under-returning.
        """
        if n <= 0:
            return []
        request = n
        while True:
            raw_lines = read_tail_lines(path, request)
            events: list[JournalEvent] = []
            skipped = 0
            for line in raw_lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    events.append(JournalEvent.model_validate(obj))
                except Exception:
                    skipped += 1
            if len(events) >= n or len(raw_lines) < request:
                # Either we have enough, or read_tail_lines already hit the
                # start of the file (nothing earlier to widen into).
                self.skipped_lines += skipped
                return events[-n:] if len(events) > n else events
            request *= 4


def _kind_needles(kinds: set[str]) -> tuple[bytes, ...]:
    """Raw-substring patterns to pre-filter lines before JSON-parsing them.

    Matches the writer's compact ``"kind":"..."`` (no spaces) as well as
    the spaced ``"kind": "..."`` form a plain ``json.dumps`` would produce,
    in case a line was written by something other than
    :class:`~src.journal.writer.JournalWriter`. A line that doesn't
    contain any of these patterns cannot possibly be one of ``kinds``, so
    it is safe to skip parsing it entirely; a line that does contain one
    is still fully parsed and re-checked normally (this is a pre-filter,
    never the authoritative check).
    """
    needles: list[bytes] = []
    for kind in kinds:
        encoded = kind.encode("utf-8")
        needles.append(b'"kind":"' + encoded + b'"')
        needles.append(b'"kind": "' + encoded + b'"')
    return tuple(needles)
