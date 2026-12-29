"""The journal reader API over the WAL store and its attached cold archive.

JSONL is an explicit migration input or export, never a reader source.





"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from src.journal import store
from src.journal.models import JournalEvent
from src.journal.native_streams import source_policy as _native_source_policy
from src.tracing import implements, implements_module

implements_module("COM-2136", "COM-2137", "COM-3235", "MOD-004.read_journal", "REQ-010")


HOT_WINDOW_DAYS = 3

#: Events decoded per page when iter_events streams a wide read.
ITER_PAGE_SIZE = 5000


def _utc_dt(ts: str):
    from datetime import UTC, datetime

    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _ts_lt(left: str, right: str) -> bool:
    """Compare two ISO-8601 UTC timestamps, handling mixed ``+00:00`` and ``Z``."""
    if left.endswith("Z") and right.endswith("Z") and len(left) == len(right):
        return left < right
    left_dt, right_dt = _utc_dt(left), _utc_dt(right)
    if left_dt is not None and right_dt is not None:
        return left_dt < right_dt
    return left < right


@implements("COM-736", "COM-1402")
def hot_window_since(
    days: int = HOT_WINDOW_DAYS,
    project_path: str | Path | None = None,
) -> str:
    """Start of the hot window in UTC.

    When ``project_path`` is given and its live journal store holds rows,
    aligns with the live store's oldest ``ts`` whenever the byte bound
    trimmed the hot store narrower than ``days``; falls back to ``days``
    (``HOT_WINDOW_DAYS``) when ``project_path`` is omitted or the live store
    is empty or absent.
    """
    from datetime import UTC, datetime, timedelta

    day = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%d")
    fallback = f"{day}T00:00:00.000Z"
    if project_path is None:
        return fallback
    oldest = store.oldest_live_ts(project_path)
    if not oldest:
        return fallback
    return oldest if _ts_lt(fallback, oldest) else fallback


@implements("COM-2137", "COM-1402", "REQ-099", "COM-3112", "COM-3235")
def read_events(project_path: str | Path, **filters: Any) -> list:
    """Read matching live and cold rows in append order, with global limits.

    Both sides narrow and limit in SQL before decoding any rows.



    """
    for key in ("kinds", "seqs"):
        if filters.get(key) is not None:
            filters[key] = tuple(filters[key])
    head, tail = filters.get("head"), filters.get("tail")
    if head is not None and head <= 0 or tail is not None and tail <= 0:
        return []
    archived = store.load_archived_events(project_path, **filters)
    live = store.load_events(project_path, **filters)
    as_dicts = filters.get("as_dicts", False)
    by_seq = {
        (e["seq"] if as_dicts else e.seq): e  # type: ignore[union-attr, index]  # as_dicts selects the dict form
        for e in archived + live
    }
    events = [by_seq[seq] for seq in sorted(by_seq)]
    if tail is not None:
        return events[-tail:]
    return events[:head] if head is not None else events


@implements("COM-2137", "COM-3235")
class JournalReader:
    """One reader for engine, projections and tools."""

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)

    @implements("COM-734", "COM-2137", "COM-3112")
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
        """Yield matching events in seq order."""
        kinds_set = set(kinds) if kinds is not None else None
        if kinds_set and min_seq is None and since_ts is None and until_ts is None:
            from src.journal.seq_cache import (
                UNCACHED_HIGH_VOLUME_KINDS,
                cached_events_if_complete,
            )

            if not (kinds_set & UNCACHED_HIGH_VOLUME_KINDS):
                events = cached_events_if_complete(
                    self._project_path, tuple(sorted(kinds_set))
                )
                if events is not None:
                    for event in events:
                        if run_id is not None and event.run_id != run_id:
                            continue
                        if agent is not None and event.agent != agent:
                            continue
                        if element is not None and element not in event.elements:
                            continue
                        if until_ts is not None and event.ts > until_ts:
                            continue
                        yield event
                    return
        # Bounded pages by seq: the whole journal is never held at once.
        cursor = min_seq
        while True:
            page = read_events(
                self._project_path,
                kinds=kinds_set,
                run_id=run_id,
                agent=agent,
                element=element,
                since_ts=since_ts,
                until_ts=until_ts,
                min_seq=cursor,
                head=ITER_PAGE_SIZE,
            )
            yield from page
            if len(page) < ITER_PAGE_SIZE:
                return
            cursor = page[-1].seq + 1
            del page

    @implements("COM-1760", "COM-1833")
    def events_by_kind(self, kinds: Iterable[str]) -> Iterator[JournalEvent]:
        """Every event of ``kinds``, archive included, in seq order.

        Served by the per-kind index of the live journal and of the archive, so
        only events of those kinds are read, never the whole journal.
        """
        kinds_tuple = tuple(kinds)
        if not kinds_tuple:
            return iter(())
        return self.iter_events(kinds=kinds_tuple, min_seq=0)

    @implements("COM-2868")
    def read_account_calls(
        self, account_ids: Iterable[str], *, since_ts: str
    ) -> list[JournalEvent]:
        """The model-call events of ``account_ids`` since ``since_ts``.

        Narrowed by account in SQL, archive included; nothing enters the
        shared event cache. No account, no read.
        """
        return store.load_account_calls(
            self._project_path, account_ids, since_ts=since_ts
        )

    @implements("REQ-099")
    def window(self, **filters: Any) -> list[JournalEvent]:
        """Matching rows with SQL limits."""
        return read_events(self._project_path, **filters)

    @implements("COM-463")
    def events_by_seqs(self, seqs: Iterable[int]) -> list[JournalEvent]:
        """Fetch exact sequences, including cold history."""
        targets = set(seqs)
        return read_events(self._project_path, seqs=targets) if targets else []

    def tail(self, n: int) -> list[JournalEvent]:
        return self.window(tail=n) if n > 0 else []

    @implements("COM-3235", silent=True)
    def last_seq(self) -> int:
        last = store.last_seq(self._project_path)
        if last:
            return last
        events = self.tail(1)
        return events[-1].seq if events else 0

    @implements("COM-2137")
    def size(self) -> tuple[int, int]:
        """Active count and watermark for continuity."""
        conn = store.connect(self._project_path, create=False)
        if conn is None:
            return 0, 0
        return conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM journal_events"
        ).fetchone()

    @implements("COM-2137")
    def element_outcome_seqs(
        self,
        outcome_kinds: Iterable[str],
        sweep_kinds: Iterable[str],
        min_seq: int = 1,
        *,
        elements: Iterable[str] | None = None,
    ) -> dict[str, tuple[int, int]]:
        """Per element (newest outcome seq, newest non-sweep seq), one SQL aggregate."""
        return store.element_outcome_seqs(
            self._project_path, outcome_kinds, sweep_kinds, min_seq, elements=elements
        )

    def _use_store(self) -> bool:
        return True


#: Readers held per process, least recently used evicted past the limit.
READER_CACHE_LIMIT = 32
_READERS: OrderedDict[str, JournalReader] = OrderedDict()
_READERS_LOCK = threading.Lock()


@implements("COM-2038.run_continuous_validation", silent=True)
def _reinit_after_fork_in_child() -> None:
    """

    A forked validation child gets a fresh lock and its own readers.
    """
    global _READERS_LOCK
    _READERS_LOCK = threading.Lock()
    _READERS.clear()


os.register_at_fork(after_in_child=_reinit_after_fork_in_child)


@implements("COM-2221", "COM-3235")
def shared_reader(
    project_path: str | Path, *, limit: int | None = None
) -> JournalReader:
    """The one reader per project for every worker and ack in this process.

    The cache is bounded: past ``limit`` (default :data:`READER_CACHE_LIMIT`)
    the least recently used file's reader is dropped.
    """
    key = str(Path(project_path).resolve())
    cap = max(1, READER_CACHE_LIMIT if limit is None else limit)
    with _READERS_LOCK:
        reader = _READERS.get(key)
        if reader is None:
            reader = _READERS[key] = JournalReader(key)
        _READERS.move_to_end(key)
        while len(_READERS) > cap:
            _READERS.popitem(last=False)
        return reader


_native_source_policy(
    JournalReader.iter_events,
    "934b3ff6e86ef7300a4e3ce3ca2d8377ca5b73d7e05cc601ebb4d4ee1b0e93c7",
    "934b3ff6e86ef7300a4e3ce3ca2d8377ca5b73d7e05cc601ebb4d4ee1b0e93c7",
)
