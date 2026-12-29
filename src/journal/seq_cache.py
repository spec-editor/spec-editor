"""Process-local memo for journal-derived read models, keyed by the journal seq.

Every journal-folded answer (``projection_get``'s folded projection state,
``gates_pending``'s folded gate requests) is a pure function of the journal
prefix it was folded from. So while :meth:`JournalReader.last_seq` is
unchanged, re-reading and re-folding the journal cannot produce a different
answer — it only burns time. This module holds the last answer per
``(project, key)`` together with the seq it was folded at and hands it back
until a new event lands.

``last_seq()`` reads backwards from the end of the newest month file in
bounded blocks (:mod:`src.journal.tail_io`), so the hit path costs well under
a millisecond regardless of journal size — against ~120 ms for a
``delivery_state`` fold and ~210 ms for a full ``gate/decision`` scan of a
100 MB journal, both of which grow with the journal while this does not.

The memo lives in the MCP server process only (a fresh process starts empty),
and it is keyed by the *resolved* project path so the same project reached
under two path spellings shares one entry.

``fingerprint`` covers the inputs that are NOT the journal: ``gates_pending``
also reads the answered-questions file, so a question answered without any
journal event still has to invalidate. See
:func:`~src.journal.seq_cache.file_fingerprint`.

Values are handed out by reference, not copied — a 500 KiB projection state
per call would defeat the point. Callers must treat what they get back as
read-only.

:func:`cached_events` is the one in-process event store behind every
kind-filtered journal read: each hot-window event is decoded and held once,
indexed by kind, whatever combinations of kinds are asked for.




"""

from __future__ import annotations

import bisect
import heapq
import os
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from src.journal.reader import HOT_WINDOW_DAYS, JournalReader, _ts_lt, hot_window_since
from src.tracing import implements, implements_module

implements_module("REQ-049", "COM-517", "COM-1228")


#: A fold that took at least this long is reused for ``min_age_s`` after the
#: seq moved (see :func:`cached_by_seq`).
SLOW_BUILD_S = 1.0

# (resolved project path, key) -> (last_seq, fingerprint, value, built_at, build_s)
_ENTRIES: dict[tuple[str, str], tuple[int, Any, Any, float, float]] = {}
_LOCK = threading.Lock()
_INVALIDATION_LISTENERS: list[Callable[[str | None, str | None], None]] = []


def register_invalidation_listener(
    callback: Callable[[str | None, str | None], None],
) -> None:
    """Register ``callback(resolved_project, key)`` invoked by :func:`invalidate`."""
    if callback not in _INVALIDATION_LISTENERS:
        _INVALIDATION_LISTENERS.append(callback)


@implements(
    "COM-2038.run_continuous_validation",
    note="a forked child gets a fresh lock.",
    silent=True,
)
def _reinit_after_fork_in_child() -> None:
    """"""
    global _LOCK
    _LOCK = threading.Lock()


os.register_at_fork(after_in_child=_reinit_after_fork_in_child)


def file_fingerprint(path: str | Path) -> tuple[int, int] | None:
    """``(mtime_ns, size)`` of ``path``, or ``None`` when it does not exist.

    A cheap stand-in for "has this non-journal input changed" in a
    :func:`cached_by_seq` ``fingerprint``.
    """
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


#: project path spelling -> its resolved form (COM-1714: thousands of memo reads per sweep).
_RESOLVED: dict[str, str] = {}


def _resolved(project_path: str | Path) -> str:
    spelling = str(project_path)
    resolved = _RESOLVED.get(spelling)
    if resolved is None:
        resolved = _RESOLVED[spelling] = str(Path(project_path).resolve())
    return resolved


#: (resolved project, thread id) -> that thread's store connection, while a
#: :func:`sweep_seq_reads` block is open.
_SWEEP_SEQ_CONNS: ContextVar[dict[tuple[str, int], sqlite3.Connection] | None] = (
    ContextVar("sweep_seq_conns", default=None)
)
_MAX_SEQ_SQL = "SELECT COALESCE(MAX(seq), 0) FROM journal_events"


@contextmanager
@implements("COM-1714")
def sweep_seq_reads() -> Iterator[None]:
    """Inside the block :func:`cached_by_seq` reads the journal seq straight
    from each thread's store connection, instead of reopening the store for
    every one of the thousands of memo reads an engine sweep makes. The seq is
    still exact: every commit, of any process, is seen.


    """
    from src.journal.projections.cache import projection_saves_forbidden

    token = _SWEEP_SEQ_CONNS.set({})
    try:
        with projection_saves_forbidden():  # COM-2690: no projection save in a sweep
            yield
    finally:
        _SWEEP_SEQ_CONNS.reset(token)


#: (resolved project, pinned head seq) while inside :func:`pin_journal_head`.
_PINNED_HEAD: ContextVar[tuple[str, int] | None] = ContextVar(
    "seq_cache_pinned_head", default=None
)


def _last_seq(project_path: str | Path, resolved: str) -> int:
    pinned = _PINNED_HEAD.get()
    if pinned is not None and pinned[0] == resolved:
        return pinned[1]
    conns = _SWEEP_SEQ_CONNS.get()
    if conns is None:
        return JournalReader(project_path).last_seq()
    key = (resolved, threading.get_ident())
    conn = conns.get(key)
    if conn is not None:
        try:
            return conn.execute(_MAX_SEQ_SQL).fetchone()[0]
        except sqlite3.Error:
            conns.pop(key, None)  # handle closed or store replaced: reopen below
    last_seq = JournalReader(project_path).last_seq()
    from src.journal import store

    try:
        conn = store.seq_connection(project_path)
    except Exception:
        conn = None
    if conn is not None:
        conns[key] = conn
    return last_seq


def cached_by_seq(
    project_path: str | Path,
    key: str,
    build: Callable[[], Any],
    *,
    fingerprint: Any = None,
    min_age_s: float = 0.0,
) -> Any:
    """Return the memoized value for ``key``, rebuilding it only if it is stale.

    Stale means the journal's ``last_seq`` moved, or ``fingerprint``
    changed, or nothing is memoized yet. ``build`` is called outside the
    lock: two callers racing on the same cold key both fold (correct, just
    redundant), which is preferable to serialising every reader behind one
    long fold.

    ``min_age_s``: an entry whose fold took ``SLOW_BUILD_S`` or more is still
    reused for that long after the seq moved (same fingerprint), so a live
    project whose journal moves every second does not refold on every call.
    Cheap folds keep the strict seq check.
    """
    resolved = _resolved(project_path)
    last_seq = _last_seq(project_path, resolved)
    entry_key = (resolved, key)

    with _LOCK:
        entry = _ENTRIES.get(entry_key)
    if entry is not None and entry[1] == fingerprint:
        fresh = entry[0] == last_seq
        slow_and_young = (
            min_age_s > 0
            and entry[4] >= SLOW_BUILD_S
            and time.monotonic() - entry[3] < min_age_s
        )
        if fresh or slow_and_young:
            return entry[2]

    started = time.monotonic()
    value = build()
    built = time.monotonic()
    with _LOCK:
        _ENTRIES[entry_key] = (last_seq, fingerprint, value, built, built - started)
    return value


def invalidate(project_path: str | Path | None = None, key: str | None = None) -> None:
    """Drop memoized entries — the whole memo, one project, or one key.

    Only needed where something bypasses the seq check: tests, and a
    project reloaded in place by the MCP server.
    """
    resolved = str(Path(project_path).resolve()) if project_path is not None else None
    with _LOCK:
        for entry_key in [
            k
            for k in _ENTRIES
            if (resolved is None or k[0] == resolved) and (key is None or k[1] == key)
        ]:
            del _ENTRIES[entry_key]
        for store_key in [k for k in _STORES if resolved is None or k == resolved]:
            if key is None:
                del _STORES[store_key]
    for cb in list(_INVALIDATION_LISTENERS):
        try:
            cb(resolved, key)
        except Exception:
            pass


#: High-volume operational telemetry kinds that must never accumulate unbounded
#: multi-day histories in process-local RAM. ``JournalReader.iter_events``
#: streams them paged instead of routing through :func:`cached_events`, and
#: direct ``cached_events`` callers retain at most ``HIGH_VOLUME_KIND_CAP``
#: newest events per kind.
UNCACHED_HIGH_VOLUME_KINDS: frozenset[str] = frozenset(
    {
        "mcp/tool_called",
        "server/project_mismatch",
        "agent/heartbeat",
        "run/heartbeat",
        "kpi/value",
        "op/finished",
        "worker/permit-acquired",
    }
)

#: Per-kind and total event caps in ``_EventStore`` so process-local RSS stays
#: bounded regardless of journal write volume.
MAX_EVENTS_PER_KIND = max(
    500, int(os.environ.get("SPEC_EDITOR_SEQ_CACHE_MAX_PER_KIND", "10000"))
)
HIGH_VOLUME_KIND_CAP = max(
    200, int(os.environ.get("SPEC_EDITOR_SEQ_CACHE_HIGH_VOL_CAP", "2000"))
)
MAX_TOTAL_EVENTS = max(
    2000, int(os.environ.get("SPEC_EDITOR_SEQ_CACHE_MAX_TOTAL", "40000"))
)


class _EventStore:
    """One project's decoded hot-window events, indexed by kind.

    Every held event is in exactly one ``by_kind`` list, so a request for any
    combination of kinds is answered from the same objects.
    """

    def __init__(self) -> None:
        self.by_kind: dict[str, list] = {}  # kind -> events in seq order
        self.read_seq: dict[str, int] = {}  # kind -> last journal seq read for it
        self.folded: dict[str, dict[str, int]] = {}  # kind -> {count, last_seq}
        self.lru: OrderedDict[str, None] = OrderedDict()  # least -> most recent
        self.capped_kinds: set[str] = set()  # kinds truncated by per-kind cap
        self.cutoff = ""  # hot-window start the lists were last trimmed to
        self.cold_lock = threading.Lock()  # one hot-window read per kind at a time


_STORES: dict[str, _EventStore] = {}

#: ``cache_stats`` sizes at most this many events per kind and scales up.
_SIZE_SAMPLE = 32


def _fold(store: _EventStore, kind: str, event: Any) -> None:
    state = store.folded.setdefault(kind, {"count": 0, "last_seq": 0})
    state["count"] += 1
    state["last_seq"] = max(state["last_seq"], event.seq)


def _trim(store: _EventStore, cutoff: str) -> None:
    """Fold and drop the held events that left the hot window (COM-1228).

    The window start moves once a day, so this is a no-op on every other call.
    """
    if store.cutoff == cutoff:
        return
    for kind, held in store.by_kind.items():
        keep = []
        for event in held:
            if _ts_lt(event.ts, cutoff):
                _fold(store, kind, event)
            else:
                keep.append(event)
        held[:] = keep
    store.cutoff = cutoff


def _kind_cap(kind: str) -> int:
    return (
        HIGH_VOLUME_KIND_CAP
        if kind in UNCACHED_HIGH_VOLUME_KINDS
        else MAX_EVENTS_PER_KIND
    )


def _enforce_caps(store: _EventStore, protected: set[str]) -> None:
    """Enforce per-kind and total event caps under ``_LOCK``.

    Drops oldest events past ``_kind_cap(kind)`` (folding them into
    ``store.folded``) and evicts least-recently-used non-protected kinds if the
    store still exceeds ``MAX_TOTAL_EVENTS``.
    """
    for kind in protected:
        store.lru[kind] = None
        store.lru.move_to_end(kind)
    for kind, held in list(store.by_kind.items()):
        cap = _kind_cap(kind)
        if len(held) > cap:
            excess = len(held) - cap
            for ev in held[:excess]:
                _fold(store, kind, ev)
            del held[:excess]
            store.capped_kinds.add(kind)
    total = sum(len(held) for held in store.by_kind.values())
    if total <= MAX_TOTAL_EVENTS:
        return
    for kind in list(store.lru.keys()):
        if total <= MAX_TOTAL_EVENTS:
            break
        if kind in protected:
            continue
        held = store.by_kind.pop(kind, [])
        store.read_seq.pop(kind, None)
        store.lru.pop(kind, None)
        store.capped_kinds.discard(kind)
        if held:
            total -= len(held)


def _sync_store(
    project_path: str | Path, wanted: tuple[str, ...]
) -> tuple[_EventStore, dict[int, Any]]:
    resolved = _resolved(project_path)
    reader = JournalReader(project_path)
    last_seq = _last_seq(project_path, resolved)
    cutoff = hot_window_since()
    unstored: dict[int, Any] = {}
    wanted_set = set(wanted)

    def read(seen: int, since_ts: str | None, group: list[str]) -> None:
        if seen == 0 and len(group) == 1 and group[0] in UNCACHED_HIGH_VOLUME_KINDS:
            from src.journal.reader import read_events

            fresh = sorted(
                read_events(
                    project_path,
                    kinds=group,
                    since_ts=since_ts,
                    tail=HIGH_VOLUME_KIND_CAP,
                ),
                key=lambda e: e.seq,
            )
        else:
            fresh = sorted(
                reader.iter_events(kinds=group, min_seq=seen + 1, since_ts=since_ts),
                key=lambda e: e.seq,
            )
        with _LOCK:
            if (
                seen == 0
                and len(group) == 1
                and group[0] in UNCACHED_HIGH_VOLUME_KINDS
                and len(fresh) >= HIGH_VOLUME_KIND_CAP
            ):
                store.capped_kinds.add(group[0])
            for event in fresh:
                if event.seq > last_seq:
                    unstored[event.seq] = event
                elif event.seq <= store.read_seq.get(event.kind, 0):
                    continue  # a racing caller already holds it
                elif _ts_lt(event.ts, cutoff):
                    _fold(store, event.kind, event)
                else:
                    store.by_kind.setdefault(event.kind, []).append(event)
            for kind in group:
                store.read_seq[kind] = max(store.read_seq.get(kind, 0), last_seq)
            _enforce_caps(store, wanted_set)

    with _LOCK:
        store = _STORES.setdefault(resolved, _EventStore())
        _trim(store, cutoff)
        has_cold = any(kind not in store.read_seq for kind in wanted)
    if has_cold:
        # Never-read kinds share one read of the hot window, and it runs once
        # per process: a caller racing on a cold kind waits for that read and
        # then finds the kind held.
        from src.journal import store as _journal_store

        has_pending = bool(
            _journal_store._pending.get(_journal_store._pending_key(project_path))
        )
        with store.cold_lock:
            with _LOCK:
                cold = [kind for kind in wanted if kind not in store.read_seq]
                if cold and last_seq == 0 and not has_pending:
                    for kind in cold:
                        store.read_seq[kind] = 0
                    cold = []
            if cold:
                high_vol = [k for k in cold if k in UNCACHED_HIGH_VOLUME_KINDS]
                normal = [k for k in cold if k not in UNCACHED_HIGH_VOLUME_KINDS]
                since_hot = hot_window_since(project_path=project_path)
                if normal:
                    read(0, since_hot, normal)
                for k in high_vol:
                    read(0, since_hot, [k])
    with _LOCK:
        # the other kinds: one tail read per seq they stopped at
        behind: dict[int, list[str]] = {}
        for kind in wanted:
            seen = store.read_seq.get(kind, 0)
            if seen < last_seq:
                behind.setdefault(seen, []).append(kind)
        if not behind:
            _enforce_caps(store, wanted_set)
    for seen, group in behind.items():
        read(seen, None, group)
    return store, unstored


@contextmanager
@implements("REQ-409", silent=True)
def pin_journal_head(
    project_path: str | Path, prefetch: tuple[str, ...] = ()
) -> Iterator[int]:
    """Read ``last_seq`` once, prefetch ``prefetch`` kinds in one query, and reuse that head."""
    resolved = _resolved(project_path)
    head = JournalReader(project_path).last_seq()
    token = _PINNED_HEAD.set((resolved, head))
    try:
        if prefetch:
            _sync_store(project_path, tuple(dict.fromkeys(prefetch)))
        yield head
    finally:
        _PINNED_HEAD.reset(token)


@implements("REQ-409", silent=True)
def cached_events_stamp(
    project_path: str | Path, kinds: tuple[str, ...]
) -> tuple[int, int]:
    """``(max_seq, count)`` of hot-window ``kinds`` events without copying or merging."""
    wanted = tuple(dict.fromkeys(kinds))
    store, unstored = _sync_store(project_path, wanted)
    with _LOCK:
        max_seq = 0
        count = 0
        for kind in wanted:
            held = store.by_kind.get(kind)
            if held:
                count += len(held)
                if held[-1].seq > max_seq:
                    max_seq = held[-1].seq
        if unstored:
            wanted_set = set(wanted)
            for seq, event in unstored.items():
                if event.kind in wanted_set:
                    count += 1
                    if seq > max_seq:
                        max_seq = seq
    return max_seq, count


@implements("REQ-409", silent=True)
def cached_events_tail(
    project_path: str | Path, kinds: tuple[str, ...], after_seq: int
) -> tuple[int, list]:
    """``(max_seq, tail)`` of hot-window ``kinds`` events with ``seq > after_seq``."""
    wanted = tuple(dict.fromkeys(kinds))
    store, unstored = _sync_store(project_path, wanted)
    with _LOCK:
        max_seq = 0
        tail_lists: list[list] = []
        for kind in wanted:
            held = store.by_kind.get(kind)
            if not held:
                continue
            kind_max = held[-1].seq
            if kind_max > max_seq:
                max_seq = kind_max
            if kind_max <= after_seq:
                continue
            if after_seq <= 0:
                tail_lists.append(list(held))
            else:
                idx = bisect.bisect_right(held, after_seq, key=lambda e: e.seq)
                if idx < len(held):
                    tail_lists.append(held[idx:])
        if unstored:
            wanted_set = set(wanted)
            extra = [
                unstored[seq]
                for seq in sorted(unstored)
                if unstored[seq].kind in wanted_set
            ]
            if extra:
                if extra[-1].seq > max_seq:
                    max_seq = extra[-1].seq
                extra_tail = [e for e in extra if e.seq > after_seq]
                if extra_tail:
                    tail_lists.append(extra_tail)
    if not tail_lists:
        return max_seq, []
    if len(tail_lists) == 1:
        return max_seq, tail_lists[0]
    return max_seq, list(heapq.merge(*tail_lists, key=lambda e: e.seq))


@implements("REQ-409", silent=True)
def cached_events_latest(
    project_path: str | Path, kinds: tuple[str, ...]
) -> Any | None:
    """Newest hot-window event across ``kinds`` without copying or merging."""
    wanted = tuple(dict.fromkeys(kinds))
    store, unstored = _sync_store(project_path, wanted)
    latest = None
    with _LOCK:
        for kind in wanted:
            held = store.by_kind.get(kind)
            if held and (latest is None or held[-1].seq > latest.seq):
                latest = held[-1]
        if unstored:
            wanted_set = set(wanted)
            for event in unstored.values():
                if event.kind in wanted_set and (
                    latest is None or event.seq > latest.seq
                ):
                    latest = event
    return latest


@implements("REQ-409", silent=True)
def tail_if_warm(
    project_path: str | Path, kinds: tuple[str, ...], after_seq: int, head: int
) -> list | None:
    """Return ``kinds`` events past ``after_seq`` from memory when already synced to ``head``."""
    if head <= 0:
        return None
    resolved = _resolved(project_path)
    wanted = tuple(dict.fromkeys(kinds))
    with _LOCK:
        store = _STORES.get(resolved)
        if store is None:
            return None
        if any(store.read_seq.get(kind, 0) < head for kind in wanted):
            return None
        tail_lists: list[list] = []
        for kind in wanted:
            held = store.by_kind.get(kind)
            if not held or held[-1].seq <= after_seq:
                continue
            idx = bisect.bisect_right(held, after_seq, key=lambda e: e.seq)
            if idx < len(held):
                tail_lists.append(held[idx:])
    if not tail_lists:
        return []
    if len(tail_lists) == 1:
        return tail_lists[0]
    return list(heapq.merge(*tail_lists, key=lambda e: e.seq))


@implements("COM-517", "COM-1228", "REQ-409", "COM-1402")
def cached_events_if_complete(
    project_path: str | Path, kinds: tuple[str, ...]
) -> list | None:
    """Return hot-window events for ``kinds`` unless any requested kind was capped.

    Returns ``None`` when at least one requested kind has been truncated by
    per-kind caps so full-scan callers (such as ``JournalReader.iter_events``)
    fall through to a bounded paged SQLite scan instead of silently dropping
    events.
    """
    wanted = tuple(dict.fromkeys(kinds))
    store, unstored = _sync_store(project_path, wanted)
    with _LOCK:
        if any(kind in store.capped_kinds for kind in wanted):
            return None
        lists = [held for kind in wanted if (held := store.by_kind.get(kind))]
        if unstored:
            lists.append([unstored[seq] for seq in sorted(unstored)])
        if not lists:
            return []
        if len(lists) == 1:
            return list(lists[0])
        return list(heapq.merge(*lists, key=lambda e: e.seq))


@implements("COM-517", "COM-1228", "REQ-409", "COM-1402")
def cached_events(project_path: str | Path, kinds: tuple[str, ...]) -> list:
    """All hot-window journal events of ``kinds`` in seq order.

    One in-process store per project holds each event once, indexed by kind,
    so overlapping kind sets return the same event objects and a new
    combination re-reads nothing already held. A kind is read once, from the
    start of the hot window (:func:`~src.journal.reader.hot_window_since`),
    and then only extended with the tail past the seq it was read at. Events
    older than the hot window are never held: one that leaves the window is
    folded into its kind's ``{count, last_seq}`` (:func:`folded_events`) and
    dropped, so the memory held depends on the window, not on the journal's
    age.

    An event past the journal's stored ``last_seq`` (a deferred one this
    process still queues, COM-844) is returned but not held: it is read again
    once it is stored.



    """
    wanted = tuple(dict.fromkeys(kinds))
    store, unstored = _sync_store(project_path, wanted)
    with _LOCK:
        lists = [held for kind in wanted if (held := store.by_kind.get(kind))]
        if unstored:
            lists.append([unstored[seq] for seq in sorted(unstored)])
        if not lists:
            return []
        if len(lists) == 1:
            return list(lists[0])
        return list(heapq.merge(*lists, key=lambda e: e.seq))


@implements("COM-1228")
def folded_events(project_path: str | Path, kind: str) -> dict[str, int]:
    """``{count, last_seq}`` of the ``kind`` events that left the hot window."""
    resolved = str(Path(project_path).resolve())
    with _LOCK:
        store = _STORES.get(resolved)
        state = store.folded.get(kind) if store is not None else None
        return dict(state) if state else {"count": 0, "last_seq": 0}


@implements("COM-517")
def cache_stats(project_path: str | Path | None = None) -> dict[str, Any]:
    """``{keys, events, bytes, hot_window_days, biggest_key, biggest_key_bytes}`` of the shared event store.

    ``keys`` is the number of kinds indexed and ``events`` the event objects
    held for them. ``bytes`` is their serialized size, estimated from an even
    sample of ``_SIZE_SAMPLE`` events per kind so the call stays cheap on a
    full hot window.


    """
    resolved = str(Path(project_path).resolve()) if project_path is not None else None
    cutoff = hot_window_since()
    keys = events = size = 0
    biggest: tuple[int, str] = (0, "")
    with _LOCK:
        for store_key, store in _STORES.items():
            if resolved is not None and store_key != resolved:
                continue
            _trim(store, cutoff)
            for kind, held in store.by_kind.items():
                keys += 1
                events += len(held)
                sample = held[:: max(1, len(held) // _SIZE_SAMPLE)]
                if sample:
                    sampled = sum(len(e.model_dump_json()) for e in sample)
                    kind_size = sampled * len(held) // len(sample)
                    size += kind_size
                    biggest = max(biggest, (kind_size, kind))
    return {
        "biggest_key": biggest[1] or None,
        "biggest_key_bytes": biggest[0],
        "keys": keys,
        "events": events,
        "bytes": size,
        "hot_window_days": HOT_WINDOW_DAYS,
    }
