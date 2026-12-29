"""ProjectionCache — persists folded projection state and resumes incrementally."""

from __future__ import annotations

import contextlib
import copy
import gc
import json
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Iterable, Iterator
from contextvars import ContextVar
from pathlib import Path
from types import FrameType
from typing import Any

from src.journal import store
from src.journal.models import JournalEvent
from src.journal.native_streams import iter_events as _native_journal_iter
from src.journal.native_streams import source_policy as _native_source_policy
from src.journal.projections.base import Projection, apply
from src.journal.projections.read_view import read_view, sealed
from src.journal.reader import JournalReader, hot_window_since
from src.tracing import implements, implements_module
from src.utils.lock_waits import WAIT_OWNER, NamedLock, awaiting_lock, waits_for_thread

implements_module(
    "COM-2221",
    "COM-2755",
    note="THE ORDER OF THE WRITER GATE AND THE SHARED LOCKS, stated once.",
)


#: (resolved project path, key) -> (state, last_seq): the live folded state.
#: The writer keeps its folded state (COM-2127); readers without a writer
#: take up newer stored checkpoints (COM-2759).
_LIVE: dict[tuple[str, str], tuple[dict[str, Any], int]] = {}
_READ_VIEWS: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any], int]] = {}
#: Tracks ``(state_obj, rows_seq)`` for large projections so ``take_up_stored_state``
#: can adopt meta-only checkpoints without re-reading/decoding thousands of unchanged rows.
_LIVE_ROWS_SEQ: dict[tuple[str, str], tuple[dict[str, Any], int]] = {}
_LIVE_LOCK = threading.Lock()
# (project, key) -> (meta row text, {(section, row_key): hash(row text)}) of the rows of a
# large projection as this process last read or wrote them (operator 20.11, SRC-BUG-1718).
_ROW_SNAPSHOTS: dict[tuple[str, str], tuple[str, dict[tuple[str, str], int]]] = {}
_ROW_SNAPSHOTS_LOCK = threading.Lock()
# (project, key) -> (meta row text, {(section, row_key): row value as last saved}). Valid only
# while its meta text equals the row snapshot's; lets a save find the changed rows by value
# comparison and serialize only those (COM-2690, E1).
_ROW_VALUES: dict[tuple[str, str], tuple[str, dict[tuple[str, str], Any]]] = {}
# (project, key) -> (meta row text, state a read loaded). A read copies nothing (COM-2870);
# the writer takes the row values from this state before it first folds into it.
_ROW_PENDING: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
#: (project, key) -> what the last save of a large projection wrote: data rows written and
#: removed, whether only the meta row moved, and its transactions (COM-2300).
_LAST_SAVE: dict[tuple[str, str], dict[str, Any]] = {}
#: One fold/save lock per projection: a sweep writing one projection never
#: blocks a read of another (SRC-BUG-1378). ``_LIVE_LOCK`` only guards the dict.
_KEY_LOCKS: dict[tuple[str, str], NamedLock] = {}


def _key_lock(live_key: tuple[str, str]) -> NamedLock:
    with _LIVE_LOCK:
        lock = _KEY_LOCKS.get(live_key)
        if lock is None:
            name = f"projection:{live_key[1]}"
            lock = _KEY_LOCKS[live_key] = NamedLock(name, threading.RLock())
        return lock


#: True inside an engine sweep or a duty pass: no projection is saved there.
_SAVES_FORBIDDEN: ContextVar[bool] = ContextVar(
    "projection_saves_forbidden", default=False
)
_WRITER_LOCK = threading.RLock()
_WRITER_ACTIVITY = threading.Condition()
_READ_PASSES = 0
_WRITING = False
_WRITER_DEPTH: ContextVar[int] = ContextVar("projection_writer_depth", default=0)

#   1. the projection writer gate (_projection_writer / wait_for_writer_gate) comes FIRST;
#   2. only then a caller's own shared lock (the open-work scan lock, a plan activity
#      lock, ...), then the per-key lock, then _WRITER_LOCK.
# A thread never waits for the gate while it holds a lock that an engine sweep or a duty
# pass takes: it enters the gate first, or releases that lock before it waits. Every
# gate wait is bounded (COM-2756); no caller carries a local workaround.
GATE_WAIT_FLOOR_S = 1.0  # the least a gate wait may be allowed (COM-2756)
GATE_WAIT_SWEEP_FACTOR = (
    2.0  # a wait may be this many longest measured sweeps (COM-2756)
)
_PASS_LONGEST_S = 0.0  # the longest sweep / duty pass measured in this process
_WRITER_HOLDER = ""  # who holds the gate for a save: thread and place
_PASS_HOLDERS: dict[int, str] = {}  # threads inside a sweep or duty pass -> place
# COM-2756: each pass -> (its thread, its lock-wait owner); the passes that waited for a
# gate waiter are not measured, so a deadlock episode never raises the limit.
_PASS_THREADS: dict[object, tuple[int, object | None]] = {}
_PASS_LENGTHENED: set[object] = set()


@implements("COM-2756", note="a bounded gate wait ran out; the caller skips its save.")
class WriterGateWaitExpiredError(RuntimeError):
    """"""


def _place() -> str:
    """Thread name and the first caller frame outside this module."""
    frame: FrameType | None = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    where = f"{frame.f_code.co_filename}:{frame.f_lineno}" if frame is not None else "?"
    return f"{threading.current_thread().name} at {where}"


@implements("COM-2756", note="the gate wait limit, from the longest measured sweep.")
def writer_gate_wait_limit_s() -> float:
    """"""
    return max(GATE_WAIT_FLOOR_S, GATE_WAIT_SWEEP_FACTOR * _PASS_LONGEST_S)


@implements("COM-436", "COM-2756", note="the writer gate and who keeps it shut.")
def writer_gate_holders() -> dict[str, Any]:
    """"""
    with _WRITER_ACTIVITY:
        holders = list(_PASS_HOLDERS.values())
        if _WRITING and _WRITER_HOLDER:
            holders.append(_WRITER_HOLDER)
    return {
        "awaited_lock": "projection-writer-gate",
        "holder": "; ".join(holders) or None,
    }


@implements(
    "COM-2756", note="a pass whose thread waits, directly or through a lock, for"
)
def _mark_passes_waiting_for(waiter: int) -> None:
    """
    the gate waiter ``waiter`` was lengthened by that gate wait; it is not measured.

    Called before the waiter returns, while it still holds the locks such a pass waits
    for, so the pass cannot end (and be measured) before it is marked."""
    with _WRITER_ACTIVITY:
        passes = list(_PASS_THREADS.items())
    lengthened = [
        key for key, (ident, owner) in passes if waits_for_thread(ident, owner, waiter)
    ]
    if lengthened:
        with _WRITER_ACTIVITY:
            _PASS_LENGTHENED.update(key for key in lengthened if key in _PASS_THREADS)


@implements(
    "COM-2756",
    "COM-2755",
    "COM-436",
    note="take the gate, waiting at most the measured limit.; the wait is visible to the sweep watchdog.",
)
def wait_for_writer_gate(
    project_path: str | Path | None = None, *, pass_gate: bool = False
) -> bool:
    """

    ``pass_gate`` registers a sweep / duty pass (waits only for a save in flight).
    True when the gate is held (the caller releases it); False when the wait
    expired, after one ``projection/writer-gate-wait-expired`` event naming both
    threads' places. The caller then returns without a save.
    """
    global _WRITING, _WRITER_HOLDER, _READ_PASSES
    limit = writer_gate_wait_limit_s()
    me = _place()
    holder = None
    with _WRITER_ACTIVITY:
        if pass_gate:
            _READ_PASSES += 1

        def is_open() -> bool:
            return not _WRITING and (pass_gate or not _READ_PASSES)

        blocked = not is_open()
        ok = not blocked
        if blocked:
            with awaiting_lock(
                "projection-writer-gate", lambda: writer_gate_holders()["holder"]
            ):
                ok = _WRITER_ACTIVITY.wait_for(is_open, limit)
        if ok and not pass_gate:
            _WRITING = True
            _WRITER_HOLDER = me
        if not ok:
            holder = writer_gate_holders()["holder"]
    if blocked:
        _mark_passes_waiting_for(threading.get_ident())
    if ok:
        return True
    try:
        from src.tracing import emit_op_event

        emit_op_event(
            "projection/writer-gate-wait-expired",
            "warning",
            f"projection writer gate wait over {limit:.1f} s; the save is skipped",
            {
                "limit_s": limit,
                "waiter": me,
                "holder": holder,
                "lock": "projection-writer-gate",
            },
            project_path=str(project_path) if project_path else None,
            element_id="COM-2756",
            delivery=True,
            operation="projection/writer-gate-wait-expired",
            outcome="expired",
        )
    except Exception:
        pass
    return False


#: True while a reader folds events in memory (``save=False``).
_READ_FOLD: ContextVar[bool] = ContextVar("projection_read_fold", default=False)


@implements("COM-2690", note="True inside a read's in-memory fold, which journals")
def folding_for_read() -> bool:
    """
    nothing; only a save reports what its fold found."""
    return _READ_FOLD.get()


@contextlib.contextmanager
def _fold_mode(save: bool) -> Iterator[None]:
    token = _READ_FOLD.set(not save)
    try:
        yield
    finally:
        _READ_FOLD.reset(token)


@contextlib.contextmanager
@implements(
    "COM-2690",
    note="the engine sweep and the duty pass (duty_snapshot included) never save a projection.",
)
def projection_saves_forbidden() -> Iterator[None]:
    """"""
    global _READ_PASSES, _PASS_LONGEST_S
    if _SAVES_FORBIDDEN.get():
        yield
        return
    token = _SAVES_FORBIDDEN.set(True)
    # Announce the pass before waiting: it takes priority over the next save.
    # A save already in flight finishes before the pass touches its live state.
    # COM-2756: the wait is bounded; _READ_PASSES is raised either way.
    started = time.perf_counter()
    with _WRITER_ACTIVITY:
        blocked = _WRITING
    wait_for_writer_gate(pass_gate=True)
    entered = time.perf_counter()
    ident = threading.get_ident()
    this_pass = object()  # COM-2756: this pass, even when another shares its thread
    with _WRITER_ACTIVITY:
        _PASS_HOLDERS[ident] = _place()
        _PASS_THREADS[this_pass] = (ident, WAIT_OWNER.get())
    try:
        if blocked:
            from src.journal.projections import report_projection_writer_wait

            report_projection_writer_wait(entered - started)
        yield
    finally:
        with _WRITER_ACTIVITY:
            _READ_PASSES -= 1
            _PASS_HOLDERS.pop(ident, None)
            _PASS_THREADS.pop(this_pass, None)
            if this_pass in _PASS_LENGTHENED:  # COM-2756: lengthened by a gate wait
                _PASS_LENGTHENED.discard(this_pass)
            else:
                _PASS_LONGEST_S = max(_PASS_LONGEST_S, time.perf_counter() - entered)
            _WRITER_ACTIVITY.notify_all()
        _SAVES_FORBIDDEN.reset(token)


@implements("COM-1477", note="False inside the engine sweep and the duty pass,")
def projection_saves_allowed() -> bool:
    """
    where a memoising caller must read with ``save=False``."""
    return not _SAVES_FORBIDDEN.get()


@contextlib.contextmanager
@implements(
    "COM-2690",
    "REQ-476",
    "COM-2755",
    "COM-2756",
    note="one saver, outside sweep and duty contexts.",
)
def _projection_writer(project_path: str | Path | None = None) -> Iterator[None]:
    """

    Warm-up, explicit rebuilds and consolidation use this same writer. The gate
    wait is bounded; an expired wait raises WriterGateWaitExpiredError (journaled).
    """
    global _WRITING
    if _SAVES_FORBIDDEN.get():
        raise RuntimeError(
            "projections are saved only by the projection writer, "
            "outside the engine sweep and the duty pass"
        )
    depth = _WRITER_DEPTH.get()
    if depth == 0 and not wait_for_writer_gate(project_path):
        raise WriterGateWaitExpiredError("projection writer gate wait expired")
    token = _WRITER_DEPTH.set(depth + 1)
    try:
        with _WRITER_LOCK:
            yield
    finally:
        _WRITER_DEPTH.reset(token)
        if depth == 0:
            with _WRITER_ACTIVITY:
                _WRITING = False
                _WRITER_ACTIVITY.notify_all()


FOLD_CHUNK = 10_000  # gc.collect(0) every this many folded events (COM-992)
BATCH_ROWS = 1_000  # rows per statement of a batched save (COM-2300)
BATCH_SECONDS = (
    0.5  # a write transaction is committed after this long (COM-2300, <= 1 s)
)
READ_BATCH_ROWS = (
    10_000  # rows fetched per connection-lock hold on a full read (COM-2221)
)
_UNREADABLE = object()  # the version of a snapshot file that cannot be read


@implements("COM-2300", note="save_changed_rows: the rows a save wrote are reported.")
def take_last_save(project_path: str | Path, key: str) -> dict[str, Any]:
    """What the last save of large projection ``key`` wrote, forgotten once taken.

    ``rows_written`` and ``rows_removed`` count data rows (never the meta row),
    ``meta_only`` is true when nothing but the meta row moved, ``full_rewrite``
    when every row was replaced, and ``transactions`` / ``max_transaction_ms``
    describe the write transactions. Empty when nothing was saved since.
    """
    with _ROW_SNAPSHOTS_LOCK:
        return _LAST_SAVE.pop((os.path.realpath(str(project_path)), key), {})


def _record_save(
    snap_key: tuple[str, str],
    *,
    rows_written: int,
    rows_removed: int,
    full_rewrite: bool,
    transaction_ms: list[float],
) -> None:
    with _ROW_SNAPSHOTS_LOCK:
        _LAST_SAVE[snap_key] = {
            "rows_written": rows_written,
            "rows_removed": rows_removed,
            "meta_only": not full_rewrite and rows_written == 0 and rows_removed == 0,
            "full_rewrite": full_rewrite,
            "transactions": len(transaction_ms),
            "max_transaction_ms": round(max(transaction_ms, default=0.0), 1),
        }


@implements("COM-179")
def _shape_matches(initial: dict[str, Any], state: dict[str, Any]) -> bool:
    """Whether a cached ``state`` still matches ``projection.initial()``'s shape.

    Folding is additive — a top-level key ``initial()`` declares is never
    removed by :meth:`Projection.fold` — so every such key must still be
    present in ``state``, and a declared ``"version"`` marker must match
    exactly. A cache saved under an earlier, incompatible shape of the same
    key fails one of these and is discarded rather than handed to ``fold``,
    which is what turned a stale ``task_records`` cache into a
    ``KeyError: 'task_records'`` before this check existed.


    """
    if any(top_key not in state for top_key in initial):
        return False
    if "version" in initial and state.get("version") != initial["version"]:
        return False
    return True


@implements("COM-1046")
def _report_rebuild(project_path: Path, key: str, phase: str, folded: int) -> None:
    """Journal one ``projection/rebuild`` event: phase and events folded so far."""
    with contextlib.suppress(Exception):
        from src.tracing import emit_op_event

        emit_op_event(
            "projection/rebuild",
            "info",
            f"projection {key} rebuild {phase}: {folded} events folded",
            {"projection": key, "phase": phase, "folded": folded},
            project_path=str(project_path),
            element_id="COM-1046",
            delivery=True,
            operation="projection/rebuild",
            outcome="ok",
        )


_TS_REPORTED: set[tuple[str, int]] = set()
_MISSING_REPORTED: set[tuple[str, str]] = set()


@implements("COM-377")
def compare_projection_folds(
    projection: Projection,
    events: Iterable[JournalEvent],
    project_path: Path | None = None,
) -> bool:
    """Guard: a cold fold and a tail-resumed fold of ``events`` agree.

    Both folds run in seq (append) order; nothing is reordered. The first
    event whose ``ts`` is earlier than its predecessor's is journaled once as
    ``journal/ts-out-of-order`` ``{seq, ts}`` (ts is display only, COM-377).


    """
    ordered = sorted(events, key=lambda e: e.seq)
    cold = apply(projection, ordered, projection.initial())
    mid = len(ordered) // 2
    tail = apply(
        projection,
        ordered[mid:],
        apply(projection, ordered[:mid], projection.initial()),
    )
    previous = ""
    for event in ordered:
        if project_path is not None and event.ts < previous:
            key = (str(project_path), event.seq)
            if key not in _TS_REPORTED:
                _TS_REPORTED.add(key)
                with contextlib.suppress(Exception):
                    from src.tracing import emit_op_event

                    emit_op_event(
                        "journal/ts-out-of-order",
                        "warning",
                        f"event seq {event.seq} has ts {event.ts} before its predecessor",
                        {"seq": event.seq, "ts": event.ts},
                        project_path=str(project_path),
                        element_id="COM-377",
                        delivery=True,
                        operation="journal/ts-out-of-order",
                    )
            break
        previous = event.ts
    return json.dumps(cold, sort_keys=True, default=str) == json.dumps(
        tail, sort_keys=True, default=str
    )


#: The six largest projections: stored as indexed ``projection_rows``, one row
#: per entry of each top-level mapping, with only the current version kept.
#:
# Operator hotfix 24.11 (SRC-BUG-1861): keys made large after build 2cd0b0f9. The pinned build
# still reads them from their JSON slot, and a stand runs this code on the live database, so
# their slot is kept until a build that reads rows is the pinned one. Deleting it made every
# read of delivery_state on the live server a full fold from the archive (sweeps of 200-440 s).
JSON_SLOT_KEPT_KEYS = frozenset({"card_details", "delivery_state"})

LARGE_PROJECTION_KEYS = frozenset(
    {
        "task_records",
        "run_metrics",
        "run_tree",
        "pipeline_metrics",
        "gate_requests",
        "element_versions",
        # COM-2722: the card reads these two by key while card rows lag.
        "card_details",
        "delivery_state",
    }
)
_HOT_WINDOW_KEYS = frozenset({"task_records", "run_metrics"})
_META_SECTION = ""


@implements("COM-2221")
def _cold_hot_window_keys(
    conn: sqlite3.Connection, key: str, cutoff_json: str
) -> tuple[set[str], set[str]]:
    """Task and plan keys in ``projection_rows`` older than ``cutoff_json``."""
    old_tasks: set[str] = set()
    cur = conn.execute(
        "SELECT row_key FROM projection_rows "
        "WHERE key = 'task_records' AND section = 'task_last_ts' AND data < ?",
        (cutoff_json,),
    )
    while batch := cur.fetchmany(READ_BATCH_ROWS):
        old_tasks.update(row[0] for row in batch)
    old_plans: set[str] = set()
    if key == "task_records" and old_tasks:
        cur = conn.execute(
            "SELECT row_key FROM projection_rows "
            "WHERE key = 'task_records' AND section = 'plan_last_ts' AND data < ?",
            (cutoff_json,),
        )
        while batch := cur.fetchmany(READ_BATCH_ROWS):
            old_plans.update(row[0] for row in batch)
    return old_tasks, old_plans


@implements(
    "COM-2221", "REQ-010", "COM-2733", note="remove superseded JSON projection slots."
)
@_projection_writer()
def drop_superseded_projection_versions(
    project_path: str | Path | sqlite3.Connection,
) -> int:
    """

    Delete every ``<key>.v<version>`` slot and the unversioned JSON slot when
    current indexed rows exist. The current table rows stay untouched. Returns
    the number of slots removed.
    """
    own = not isinstance(project_path, sqlite3.Connection)
    conn: sqlite3.Connection | None = (
        store.projection_connect(project_path, create=False)
        if not isinstance(project_path, sqlite3.Connection)
        else project_path
    )
    if conn is None:
        return 0
    removed = 0
    for key in LARGE_PROJECTION_KEYS - JSON_SLOT_KEPT_KEYS:
        cur = conn.execute(
            "DELETE FROM journal_projections WHERE slot LIKE ? ESCAPE '\\' "
            "OR (slot = ? AND EXISTS (SELECT 1 FROM projection_rows "
            "WHERE key = ? AND section = ? AND row_key = ''))",
            (key.replace("_", "\\_") + ".v%", key, key, _META_SECTION),
        )
        removed += cur.rowcount
    if own:
        conn.commit()
    return removed


@implements("COM-2225")
@_projection_writer()
def migrate_projection_tables(project_path: str | Path) -> dict[str, int]:
    """Build the row tables of the large projections and drop superseded versions.

    A large projection still kept as one JSON slot is rewritten as its
    ``projection_rows``; then :func:`drop_superseded_projection_versions`
    runs. This is a migration step before a candidate serves, so the first
    sweep and tool calls build and drop nothing. A re-run changes nothing.
    Returns ``{"built": <projections converted>, "dropped": <slots removed>}``.


    """
    conn = store.projection_connect(project_path, create=False)
    if conn is None:
        return {"built": 0, "dropped": 0}
    built = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        cache = ProjectionCache(project_path)
        for key in sorted(LARGE_PROJECTION_KEYS):
            row = conn.execute(
                "SELECT data FROM journal_projections WHERE slot = ?", (key,)
            ).fetchone()
            if row is None:
                continue
            try:
                record = json.loads(row[0])
            except json.JSONDecodeError:
                record = None
            if (
                isinstance(record, dict)
                and record.get("key") == key
                and isinstance(record.get("state"), dict)
                and isinstance(record.get("last_seq"), int)
                and record["last_seq"] > cache.stored_last_seq(key)
            ):
                cache._save_rows(conn, key, record["state"], record["last_seq"])
                built += 1
            elif key not in JSON_SLOT_KEPT_KEYS:
                conn.execute("DELETE FROM journal_projections WHERE slot = ?", (key,))
        dropped = drop_superseded_projection_versions(conn)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return {"built": built, "dropped": dropped}


@implements("COM-2221")
def read_projection_rows(
    project_path: str | Path, key: str, section: str, row_keys: Iterable[str]
) -> dict[str, Any]:
    """Only the named rows of ``section`` of a large projection, by query."""
    conn = store.projection_connect(project_path, create=False)
    if conn is None:
        return {}
    wanted = list(row_keys)
    found: dict[str, Any] = {}
    for start in range(0, len(wanted), 500):
        chunk = wanted[start : start + 500]
        marks = ",".join("?" * len(chunk))
        for row_key, data in conn.execute(
            "SELECT row_key, data FROM projection_rows "
            f"WHERE key = ? AND section = ? AND row_key IN ({marks})",
            (key, section, *chunk),
        ):
            found[row_key] = json.loads(data)
    return found


@implements("COM-2136")
class ProjectionCache:
    """

    Caches a projection's folded state in the ``journal_projections`` table of the journal database (COM-2136).

        This is the on-disk snapshot only. The in-process memo is not kept here:
        :func:`src.journal.projections.load_projection` wraps it in
        :func:`src.journal.seq_cache.cached_by_seq` (COM-517), the one incremental
        journal read cache.
    """

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)
        self.last_restore: dict[str, Any] = {}
        self.mismatch: tuple[Any, Any] | None = None
        #: key -> state version of another build's file found at the live path.
        self._foreign: dict[str, Any] = {}
        #: start and durations of the write transactions of the save in progress (COM-2300)
        self._transaction_started = time.monotonic()
        self._transaction_ms: list[float] = []

    @implements("COM-2690", note="fold the missing tail without saving or journaling.")
    def read_projection_in_memory(
        self, projection: Projection, reader: JournalReader
    ) -> dict[str, Any]:
        """"""
        return self.get(projection, reader, save=False)

    @implements("COM-2759", note="a reader without a writer adopts a newer checkpoint.")
    def take_up_stored_state(
        self,
        projection: Projection,
        live_key: tuple[str, str],
        live: tuple[dict[str, Any], int],
    ) -> tuple[dict[str, Any], int]:
        """

        Check the cursor before loading rows; a read snapshot keeps the loaded
        cursor and rows consistent with one another. No database write is made.
        """
        from src.journal.projections import _WRITERS

        writer = _WRITERS.get(live_key[0])
        if writer is not None and writer[0].is_alive() and not writer[1].is_set():
            return live
        if self.stored_last_seq(projection.key) <= live[1]:
            return live
        with store.projection_read_snapshot(self._project_path) as conn:
            if conn is None:
                return live
            stored_rows_seq: int | None = None
            if projection.key in LARGE_PROJECTION_KEYS:
                meta_row = conn.execute(
                    "SELECT data FROM projection_rows WHERE key = ? AND section = ? "
                    "AND row_key = ''",
                    (projection.key, _META_SECTION),
                ).fetchone()
                if meta_row is not None:
                    try:
                        meta = json.loads(meta_row[0])
                    except (json.JSONDecodeError, TypeError, ValueError):
                        meta = None
                    if isinstance(meta, dict):
                        stored_seq = meta.get("last_seq")
                        stored_state = meta.get("state")
                        raw_rows_seq = meta.get("rows_seq")
                        if isinstance(raw_rows_seq, int):
                            stored_rows_seq = raw_rows_seq
                        sections = meta.get("sections")
                        live_sections = [
                            k for k, v in live[0].items() if isinstance(v, dict)
                        ]
                        tracked = _LIVE_ROWS_SEQ.get(live_key)
                        rows_unchanged = (
                            isinstance(stored_state, dict)
                            and stored_state.get("version") == live[0].get("version")
                            and sections == live_sections
                            and (
                                (
                                    stored_state.get("seq") is not None
                                    and stored_state.get("seq") == live[0].get("seq")
                                )
                                or (
                                    stored_rows_seq is not None
                                    and tracked is not None
                                    and tracked[0] is live[0]
                                    and tracked[1] == stored_rows_seq
                                )
                            )
                        )
                        if (
                            isinstance(stored_seq, int)
                            and stored_seq > live[1]
                            and isinstance(stored_state, dict)
                            and rows_unchanged
                        ):
                            updated = {**live[0], **stored_state}
                            _LIVE[live_key] = (updated, stored_seq)
                            if stored_rows_seq is not None:
                                _LIVE_ROWS_SEQ[live_key] = (updated, stored_rows_seq)
                            return updated, stored_seq
            stored = self._load(projection, conn=conn)
        if stored[1] > live[1]:
            _LIVE[live_key] = stored
            if stored_rows_seq is not None:
                _LIVE_ROWS_SEQ[live_key] = (stored[0], stored_rows_seq)
            return stored
        return live

    @implements(
        "COM-377",
        "COM-2221",
        "COM-2690",
        note="refresh_projection: an unchanged journal; an up-to-date live state is returned without any lock,; fold missing events in memory for a read.",
    )
    def get(
        self,
        projection: Projection,
        reader: JournalReader,
        *,
        cold_since_ts: str | None = None,
        cold_min_seq: int | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        """

        With ``save=False`` (a reader, COM-2690) the missing events are folded
        in memory into a copy and returned: no journal DB write, no change to
        the kept live state. ``save=True`` is the projection writer and is
        refused inside a sweep or a duty pass.

        A missing, corrupt, key-mismatched, or shape-mismatched (see
        :func:`_shape_matches`) cache file is treated as empty: folding
        restarts from ``projection.initial()`` over the full event stream.

        The cache file is left untouched when there are no new events to
        fold in (nothing changed), rather than being unconditionally
        rewritten on every call.

        ``cold_min_seq`` opts a lifetime aggregate into a sequence-ordered
        bootstrap including archived events. Otherwise the existing hot
        time window applies. The bound is used only when rebuilding.


        watermark (one bounded tail read) means the journal is not read at
        all; otherwise only the tail past the cached ``last_seq`` is folded.
        """
        if save and _SAVES_FORBIDDEN.get():
            raise RuntimeError(
                f"projection {projection.key!r} is saved only by the projection writer, "
                "outside the engine sweep and the duty pass"
            )
        for_project = getattr(projection, "for_project", None)
        if for_project is not None:
            projection = for_project(self._project_path)
        live_key = (str(self._project_path.resolve()), projection.key)

        # rebuild or re-parse.
        live = _LIVE.get(live_key)
        if (
            live is not None
            and reader.last_seq() <= live[1]
            and _shape_matches(projection.initial(), live[0])
            and (not save or self.stored_last_seq(projection.key) >= live[1])
        ):
            self.mismatch = None
            self.last_restore = {
                "restored_from_seq": live[1],
                "tail_events": 0,
                "fold_ms": 0.0,
                "full_fold": live[1] == 0,
            }
            return live[0]
        waited = time.perf_counter()
        with contextlib.ExitStack() as stack:
            if save:
                # COM-2755: the gate comes before the key lock; COM-2756: the wait is
                # bounded. Expired: fold in memory, the writer thread saves later.
                try:
                    stack.enter_context(_projection_writer(self._project_path))
                except WriterGateWaitExpiredError:
                    save = False
            stack.enter_context(_key_lock(live_key))
            lock_wait_ms = round((time.perf_counter() - waited) * 1000, 1)
            state = self._get_locked(
                projection, reader, live_key, cold_since_ts, cold_min_seq, save
            )
            self.last_restore["lock_wait_ms"] = lock_wait_ms
            return state

    @implements("REQ-399")
    def committed(self, projection: Projection) -> dict[str, Any]:
        """The last committed state, read without folding, saving or any lock.

        A separate WAL snapshot also avoids schema initialization on a cold
        connection and the live state a writer may currently be mutating.


        """
        with store.projection_read_snapshot(self._project_path) as conn:
            if conn is None:
                return projection.initial()
            with _fold_mode(False):
                return self._load(projection, conn=conn)[0]

    @implements(
        "COM-1045",
        "COM-2127",
        "REQ-410",
        "COM-2690",
        "COM-2299",
        "COM-2221",
        "COM-2734",
        "COM-2870",
        "COM-2868",
        "COM-2871",
        note="a memo of another build's state version is; no checkpoint re-read: fold only the tail.; a tail that changed no row moves only the meta row.; fold a copy, keeping the writer's live state.; the rows just assembled stay as the live state; the incident (and the journal's",
    )
    def _get_locked(
        self,
        projection: Projection,
        reader: JournalReader,
        live_key: tuple[str, str],
        cold_since_ts: str | None,
        cold_min_seq: int | None,
        save: bool = True,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        self.mismatch = None
        live = _LIVE.get(live_key)
        slot_missing = False

        # not this build's: it loads its own kept state instead.
        if (
            live is not None
            and reader.last_seq() >= live[1]
            and _shape_matches(projection.initial(), live[0])
        ):
            read_started = time.perf_counter()
            if not save:
                with _fold_mode(save):
                    live = self.take_up_stored_state(projection, live_key, live)
            state, cached_last_seq = live
            read_ms = round((time.perf_counter() - read_started) * 1000, 1)
        else:
            read_started = time.perf_counter()
            slot_missing = save and not self.slot_exists(projection.key)
            with _fold_mode(save):
                state, cached_last_seq = self._load(projection)
            read_ms = round((time.perf_counter() - read_started) * 1000, 1)
        if save:
            self._keep_pending_row_values(projection.key)
        # The fold may mutate ``state`` in place: keep its content seq now.
        content_seq = state.get("seq")
        self.last_restore = {
            "restored_from_seq": cached_last_seq,
            "tail_events": 0,
            "fold_ms": 0.0,
            "full_fold": cached_last_seq == 0,
            "read_ms": read_ms,
            "write_ms": 0.0,
            "gc_ms": 0.0,
        }
        store.wait_for_own_events(self._project_path)
        if reader.last_seq() <= cached_last_seq:
            if save and self.stored_last_seq(projection.key) < cached_last_seq:
                self._save(projection, state, cached_last_seq)
            _LIVE[live_key] = (state, cached_last_seq)
            return state
        read_base = state
        if not save:
            # at their own seq, so the writer's save never assembles them again.
            _LIVE.setdefault(live_key, (state, cached_last_seq))
            # Resume the read's folded copy while its writer checkpoint is kept.
            view = _READ_VIEWS.get(live_key)
            if (
                view is not None
                and view[0] is state
                and cached_last_seq <= view[2] <= reader.last_seq()
                and _shape_matches(projection.initial(), view[1])
            ):
                state, cached_last_seq = view[1:]
                self.last_restore["restored_from_seq"] = cached_last_seq
                self.last_restore["full_fold"] = cached_last_seq == 0
                if reader.last_seq() <= cached_last_seq:
                    return state
        rebuild = cached_last_seq == 0
        if slot_missing and rebuild:
            # first-append fingerprint) is journaled before the fold, so the
            # saved rows cover it and a row read right after the save finds the
            # projection current instead of a journal head past its rows.
            self._report_missing_slot(projection.key)
        fold_head = reader.last_seq()
        if cold_min_seq is not None and cold_since_ts is not None:
            raise ValueError("Choose cold_min_seq or cold_since_ts, not both")
        if rebuild and cold_since_ts is None and cold_min_seq is None:
            # COM-1046: a rebuild from scratch starts at the hot-window
            # boundary (the archive edge), never at the first event ever.
            cold_since_ts = hot_window_since(project_path=self._project_path)
        if rebuild:
            # COM-990: no snapshot — fold the hot window only.
            events = (
                _native_journal_iter(reader, min_seq=cold_min_seq)
                if cold_min_seq is not None
                else _native_journal_iter(reader, since_ts=cold_since_ts)
            )
        else:
            events = _native_journal_iter(reader, min_seq=cached_last_seq + 1)

        saw_new_event = False
        count = 0

        def _counting(evs: Iterable[JournalEvent]) -> Iterator[JournalEvent]:
            nonlocal saw_new_event, count
            for event in evs:
                if event.seq > fold_head:
                    continue
                saw_new_event = True
                count += 1
                yield event
                if count % FOLD_CHUNK == 0:
                    gc_started = time.perf_counter()
                    gc.collect(0)
                    self.last_restore["gc_ms"] = round(
                        self.last_restore["gc_ms"]
                        + (time.perf_counter() - gc_started) * 1000,
                        1,
                    )
                    if rebuild and save:
                        _report_rebuild(
                            self._project_path, projection.key, "progress", count
                        )

        native_result = None
        native_recipe = getattr(projection, "native_recipe", None)
        # A native fold serializes the whole state: a read never hands it a kept one.
        if callable(native_recipe) and (save or rebuild):
            from src.journal.native import project as native_project

            query: dict[str, Any] = {"archive": True}
            if not rebuild:
                query["min_seq"] = cached_last_seq + 1
            elif cold_min_seq is not None:
                query["min_seq"] = cold_min_seq
            else:
                query["since_ts"] = cold_since_ts
            encode = getattr(projection, "native_encode", lambda value: value)
            native_result = native_project(
                self._project_path, native_recipe(), encode(state), query
            )
        if native_result is None:
            if not save:
                state = read_view(state)
            with _fold_mode(save):
                state = apply(projection, _counting(events), state)
        else:
            folded, count, pending = native_result
            decode = getattr(projection, "native_decode", lambda value: value)
            state = decode(folded)
            saw_new_event = count > 0
            if rebuild and save:
                for folded_count in range(FOLD_CHUNK, count + 1, FOLD_CHUNK):
                    _report_rebuild(
                        self._project_path, projection.key, "progress", folded_count
                    )
            with _fold_mode(save):
                state = apply(projection, _counting(pending), state)
        if save and rebuild and count >= FOLD_CHUNK:
            # Journaled only for a rebuild long enough to report progress: the
            # events bump the journal seq, so a small rebuild stays silent.
            _report_rebuild(self._project_path, projection.key, "done", count)
        self.last_restore["tail_events"] = count
        self.last_restore["fold_ms"] = round((time.perf_counter() - started) * 1000, 1)
        if not save:
            state = sealed(state)
            _READ_VIEWS[live_key] = (
                read_base,
                state,
                state.get("last_seq", cached_last_seq),
            )
            return state
        if not saw_new_event:
            _LIVE[live_key] = (state, cached_last_seq)
            return state

        new_last_seq = state.get("last_seq", cached_last_seq)
        if not isinstance(new_last_seq, int):
            new_last_seq = cached_last_seq
        _LIVE[live_key] = (state, new_last_seq)

        write_started = time.perf_counter()
        if not (
            not rebuild
            and self._cache_path(projection.key) in LARGE_PROJECTION_KEYS
            and isinstance(content_seq, int)
            and state.get("seq") == content_seq
            and self._save_meta(projection.key, state, new_last_seq)
        ):
            self._save(projection, state, new_last_seq)
        self.last_restore["write_ms"] = round(
            (time.perf_counter() - write_started) * 1000, 1
        )
        return state

    @implements(
        "COM-2734", note="one incident per missing slot, naming the projection."
    )
    def _report_missing_slot(self, key: str) -> None:
        """"""
        report_key = (str(self._project_path.resolve()), key)
        if report_key in _MISSING_REPORTED:
            return
        _MISSING_REPORTED.add(report_key)
        with contextlib.suppress(Exception):
            from src.tracing import emit_op_event

            emit_op_event(
                "projection/missing-slot",
                "warning",
                f"projection {key} had no stored state: folding it from the journal and saving it",
                {"projection": key},
                project_path=str(self._project_path),
                element_id="COM-2734",
                delivery=True,
                operation="projection/missing-slot",
            )

    @implements(
        "COM-2133", "COM-2736", note="entries only the old state holds (events pruned"
    )
    @_projection_writer()
    def rebuild(self, projection: Projection, reader: JournalReader) -> dict[str, Any]:
        """Fold the projection from the journal's first event, replacing the kept state."""
        for_project = getattr(projection, "for_project", None)
        if for_project is not None:
            projection = for_project(self._project_path)
        live_key = (str(self._project_path.resolve()), projection.key)
        with _key_lock(live_key):
            previous, previous_seq = self._load(projection)
            state = apply(
                projection,
                _native_journal_iter(reader, min_seq=0),
                projection.initial(),
            )
            # from the archive) are kept, and the difference is reported.
            kept: dict[str, int] = {}
            if previous_seq > 0:
                for section, old in previous.items():
                    new = state.get(section)
                    if isinstance(old, dict) and isinstance(new, dict):
                        absent = [k for k in old if k not in new]
                        for k in absent:
                            new[k] = old[k]
                        if absent:
                            kept[section] = len(absent)
            if kept:
                with contextlib.suppress(Exception):
                    from src.tracing import emit_op_event

                    emit_op_event(
                        "projection/rebuild-difference",
                        "warning",
                        f"projection {projection.key} rebuild kept entries the archive "
                        f"no longer holds: {kept}",
                        {"projection": projection.key, "kept": kept},
                        project_path=str(self._project_path),
                        element_id="COM-2736",
                        delivery=True,
                        operation="projection/rebuild-difference",
                    )
            last_seq = state.get("last_seq", 0)
            if not isinstance(last_seq, int):
                last_seq = 0
            _LIVE[live_key] = (state, last_seq)
            self._save(projection, state, last_seq)
            return state

    @implements("COM-2177")
    @_projection_writer()
    def rebuild_all(
        self, projections: Iterable[Projection], reader: JournalReader
    ) -> dict[str, dict[str, Any]]:
        """Fold every projection in ONE pass over the journal, or keep its state.

        Imported states resume at their own ``last_seq``. Every projection
        shares one stream starting at the earliest checkpoint, including
        projections without a checkpoint.


        @implements fold_projections_once
        """
        result: dict[str, dict[str, Any]] = {}
        projections = [
            p.for_project(self._project_path) if hasattr(p, "for_project") else p
            for p in projections
        ]
        if not projections:
            return result
        root = str(self._project_path.resolve())
        with contextlib.ExitStack() as stack:
            for key in sorted(p.key for p in projections):
                stack.enter_context(_key_lock((root, key)))
            loaded = {p.key: self._load(p) for p in projections}
            states = {key: state for key, (state, _) in loaded.items()}
            marks = {key: last_seq for key, (_, last_seq) in loaded.items()}
            last_seq = min(marks.values())
            for event in _native_journal_iter(reader, min_seq=last_seq + 1):
                last_seq = event.seq
                for projection in projections:
                    if event.seq > marks[projection.key]:
                        states[projection.key] = projection.fold(
                            states[projection.key], event
                        )
            for projection in projections:
                state = states[projection.key]
                finalize = getattr(projection, "finalize", None)
                if finalize is not None and last_seq > marks[projection.key]:
                    state = finalize(state)
                watermark = max(last_seq, marks[projection.key])
                _LIVE[(str(self._project_path.resolve()), projection.key)] = (
                    state,
                    watermark,
                )
                self._save(projection, state, watermark)
                result[projection.key] = state
        return result

    # ── Internals ──

    def _cache_path(self, key: str) -> str:
        """Slot (row) holding the live state of ``key``."""
        return key

    def _version_path(self, key: str, version: Any) -> str:
        """Slot where another build's state ``version`` of ``key`` is kept."""
        return f"{key}.v{version}"

    def _slot_text(
        self, slot: str, *, conn: sqlite3.Connection | None = None
    ) -> str | None:
        if conn is None:
            conn = store.projection_connect(self._project_path, create=False)
        if conn is None:
            return None
        if slot in LARGE_PROJECTION_KEYS:
            record = self._rows_record(conn, slot)
            if record is not None:
                return json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        row = conn.execute(
            "SELECT data FROM journal_projections WHERE slot = ?", (slot,)
        ).fetchone()
        return row[0] if row else None

    @implements("COM-2225")
    def _slot_record(self, slot: str, *, conn: sqlite3.Connection | None = None) -> Any:
        """The parsed record kept in ``slot``; None when there is none.

        The rows of a large projection are assembled straight into the record,
        never encoded to text and parsed back, so a first sweep decodes each
        row once and stays within 3x the blue's CPU.
        """
        if conn is None:
            conn = store.projection_connect(self._project_path, create=False)
        if conn is None:
            return None
        if slot in LARGE_PROJECTION_KEYS:
            record = self._rows_record(conn, slot)
            if record is not None:
                return record
        row = conn.execute(
            "SELECT data FROM journal_projections WHERE slot = ?", (slot,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    @implements("COM-2690", note="the first save after a restart also encodes")
    def _rows_record(self, conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
        """The record assembled from the rows of ``key``; their snapshot is kept."""
        snapshot: dict[str, Any] = {}
        record = self._assemble_rows(conn, key, snapshot=snapshot)
        if record is not None:
            # only changed entries. Keep independent values before a fold mutates them;
            # a read leaves that copy to the writer (COM-2870).
            values = None if folding_for_read() else _row_values(record["state"])
            snap_key = self._snapshot_key(key)
            meta = snapshot["meta"]
            with _ROW_SNAPSHOTS_LOCK:
                _ROW_SNAPSHOTS[snap_key] = (meta, snapshot["rows"])
                _ROW_PENDING.pop(snap_key, None)
                if values is not None:
                    _ROW_VALUES[snap_key] = (meta, values)
                elif _ROW_VALUES.get(snap_key, ("",))[0] != meta:
                    _ROW_VALUES.pop(snap_key, None)
                    _ROW_PENDING[snap_key] = (meta, record["state"])
        return record

    @implements("COM-2870", "COM-2690", note="the writer copies what a read loaded.")
    def _keep_pending_row_values(self, key: str) -> None:
        """Take the row values of a state a read loaded, before a fold mutates it."""
        snap_key = self._snapshot_key(key)
        with _ROW_SNAPSHOTS_LOCK:
            pending = _ROW_PENDING.pop(snap_key, None)
            snap = _ROW_SNAPSHOTS.get(snap_key)
        if pending is None or snap is None or snap[0] != pending[0]:
            return
        values = _row_values(pending[1])
        with _ROW_SNAPSHOTS_LOCK:
            _ROW_VALUES[snap_key] = (pending[0], values)

    @implements("COM-2221")
    def stored_last_seq(self, key: str) -> int:
        """``last_seq`` of the stored rows of ``key`` (0 when none)."""
        conn = store.projection_connect(self._project_path, create=False)
        if conn is None:
            return 0
        if key not in LARGE_PROJECTION_KEYS:
            row = conn.execute(
                "SELECT data FROM journal_projections WHERE slot = ?", (key,)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT data FROM projection_rows WHERE key = ? AND section = ? "
                "AND row_key = ''",
                (key, _META_SECTION),
            ).fetchone()
        if not row:
            return 0
        try:
            return int(json.loads(row[0])["last_seq"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return 0

    @implements("COM-2221")
    def slot_exists(self, slot: str) -> bool:
        """Whether ``slot`` holds a snapshot, read without assembling its rows.

        Operator hotfix 23.11 (warm-up): the start-up restore asked
        ``_slot_text(slot) is None``, which assembles every row of a large
        projection and encodes it to text only to test for presence (18 of the
        39 s of a restore on a copy of the live journal).
        """
        conn = store.projection_connect(self._project_path, create=False)
        if conn is None:
            return False
        if (
            slot in LARGE_PROJECTION_KEYS
            and conn.execute(
                "SELECT 1 FROM projection_rows WHERE key = ? AND section = ? "
                "AND row_key = '' LIMIT 1",
                (slot, _META_SECTION),
            ).fetchone()
        ):
            return True
        return (
            conn.execute(
                "SELECT 1 FROM journal_projections WHERE slot = ? LIMIT 1", (slot,)
            ).fetchone()
            is not None
        )

    @implements("COM-2221")
    def stored_meta(self, key: str) -> tuple[int, Any]:
        """``last_seq`` and state version of the stored rows of ``key``, from the
        meta row alone; ``(0, None)`` when there is none."""
        conn = store.projection_connect(self._project_path, create=False)
        if conn is None:
            return 0, None
        row = conn.execute(
            "SELECT data FROM projection_rows WHERE key = ? AND section = ? "
            "AND row_key = ''",
            (key, _META_SECTION),
        ).fetchone()
        if not row:
            return 0, None
        record = json.loads(row[0])
        state = record.get("state")
        version = state.get("version") if isinstance(state, dict) else None
        return int(record.get("last_seq") or 0), version

    @implements("COM-2299")
    def restore_projection_rows(self, key: str) -> tuple[bool, int, Any]:
        """``(has_snapshot, last_seq, version)`` of a large projection from its
        meta row, one query; no row is assembled and none is encoded to text.

        The rows themselves are read once afterwards, by ``load_projection``
        through :meth:`_assemble_rows`, straight into the state.
        """
        if key not in LARGE_PROJECTION_KEYS:
            return self.slot_exists(self._cache_path(key)), 0, None
        conn = store.projection_connect(self._project_path, create=False)
        if conn is None:
            return False, 0, None
        row = conn.execute(
            "SELECT data FROM projection_rows WHERE key = ? AND section = ? "
            "AND row_key = ''",
            (key, _META_SECTION),
        ).fetchone()
        if not row:
            return self.slot_exists(self._cache_path(key)), 0, None
        record = json.loads(row[0])
        state = record.get("state")
        version = state.get("version") if isinstance(state, dict) else None
        return True, int(record.get("last_seq") or 0), version

    @staticmethod
    @implements("COM-2221", note="read_rows_lock_per_batch")
    def _assemble_rows(
        conn: sqlite3.Connection, key: str, *, snapshot: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """The record rebuilt from the ``projection_rows`` of ``key``.

        With ``snapshot`` the meta row text and the hash of every row text are kept
        there, for the delta save of :meth:`_save`. Rows are fetched
        ``READ_BATCH_ROWS`` at a time, so the connection lock is taken once per
        batch, never once per row, and a concurrent writer is not starved.
        """
        meta = conn.execute(
            "SELECT data FROM projection_rows WHERE key = ? AND section = ? "
            "AND row_key = ''",
            (key, _META_SECTION),
        ).fetchone()
        if meta is None:
            return None
        record = json.loads(meta[0])
        state = record["state"]
        for section in record.get("sections", ()):
            state[section] = {}
        hashes: dict[tuple[str, str], int] = {}
        old_tasks: set[str] = set()
        old_plans: set[str] = set()
        if key in _HOT_WINDOW_KEYS:
            cutoff_json = json.dumps(hot_window_since())
            old_tasks, old_plans = _cold_hot_window_keys(conn, key, cutoff_json)
        cursor = conn.execute(
            "SELECT section, row_key, data FROM projection_rows "
            "WHERE key = ? AND section != ?",
            (key, _META_SECTION),
        )
        while batch := cursor.fetchmany(READ_BATCH_ROWS):
            for section, row_key, data in batch:
                if (
                    old_tasks
                    and section in ("task_records", "task_last_ts")
                    and row_key in old_tasks
                ) or (
                    old_plans
                    and section in ("plan_index", "plan_last_ts")
                    and row_key in old_plans
                ):
                    continue
                state[section][row_key] = json.loads(data)
                hashes[(section, row_key)] = hash(data)
        if snapshot is not None:
            snapshot["meta"] = meta[0]
            snapshot["rows"] = hashes
        return record

    @implements("COM-1045")
    def _load(
        self, projection: Projection, *, conn: sqlite3.Connection | None = None
    ) -> tuple[dict[str, Any], int]:
        """The cached state and its ``last_seq``.

        A file of another state version belongs to another build (the previous
        or the next revision): :meth:`_save` keeps it beside the live one
        under its version instead of overwriting it, and this build's own kept
        file is read here when there is one, so a promotion followed by a
        rollback restores, not rebuilds.


        """
        path = self._cache_path(projection.key)
        state, last_seq = self._read(path, projection, conn=conn)
        if self.mismatch is None:
            # A candidate can pre-fold its version beside an older, valid live
            # snapshot of that same version. Use the fresher cursor on promotion.
            own = self._version_path(
                projection.key, projection.initial().get("version")
            )
            if own != path:
                own_state, own_seq = self._read(own, projection, conn=conn)
                valid = self.mismatch is None
                self.mismatch = None  # an invalid sidecar does not invalidate live
                if valid and own_seq > last_seq:
                    return own_state, own_seq
            return state, last_seq
        found, expected = self.mismatch
        self._foreign[projection.key] = found
        mismatch = self.mismatch
        self.mismatch = None
        state, last_seq = self._read(
            self._version_path(projection.key, expected), projection, conn=conn
        )
        if last_seq == 0:
            self.mismatch = mismatch
        return state, last_seq

    @implements(
        "REQ-400", "COM-179", note="display readers must name an unreadable part."
    )
    def _read(
        self,
        path: str,
        projection: Projection,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> tuple[dict[str, Any], int]:
        try:
            raw = self._slot_record(path, conn=conn)
            if raw is None:
                return projection.initial(), 0
        except (sqlite3.Error, json.JSONDecodeError):
            if conn is not None:
                raise
            return projection.initial(), 0

        if not isinstance(raw, dict) or raw.get("key") != projection.key:
            return projection.initial(), 0

        state = raw.get("state")
        last_seq = raw.get("last_seq")
        if not isinstance(state, dict) or not isinstance(last_seq, int):
            return projection.initial(), 0

        if not _shape_matches(projection.initial(), state):
            initial = projection.initial()
            if "version" in initial and state.get("version") != initial["version"]:
                self.mismatch = (state.get("version"), initial["version"])
            return initial, 0

        # Nested per-entry buckets lacking keys of the blank bucket are
        # back-filled here, so fold never sees a bucket of an older shape.

        backfill = getattr(projection, "backfill", None)
        if callable(backfill):
            state = backfill(state)
        return state, last_seq

    def _version_at(self, path: str) -> Any:
        """The state version stored in slot ``path`` now; a sentinel when unreadable."""
        try:
            return json.loads(self._slot_text(path) or "")["state"].get("version")
        except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
            return _UNREADABLE

    @_projection_writer()
    @implements(
        "COM-2690",
        "COM-1045",
        note="serialize changed entries against saved row values; key large-table saves on target slot.",
    )
    def _save(
        self, projection: Projection, state: dict[str, Any], last_seq: int
    ) -> None:
        """"""
        # The write transaction makes the version swap and the write one step
        # across processes: no lock sidecar file is needed.
        # Operator change 2026-11-20 (SRC-BUG-1718, owner decision 1b): the rows of a large
        # projection are serialized BEFORE the write lock is taken. Encoding 256k rows
        # inside BEGIN IMMEDIATE held the journal write lock for 100-986 s under GIL
        # contention and stalled every other journal writer.
        # Second step of the same change: when the stored meta row is exactly the one this
        # process last read or wrote, only the changed and removed rows are written (a delta
        # computed before the lock); any other meta means another writer saved since, and
        # every row is replaced as before.
        key = projection.key
        slot = self._cache_path(key)
        # COM-2690 (E1): when this process holds the values it last saved, the changed rows
        # are found by comparing values and only those are serialized; an unchanged
        # projection costs no serialization. Without them every row is serialized once.
        large = slot in LARGE_PROJECTION_KEYS
        prepared: list[tuple[str, str, str, str]] | None = None
        snap_key = self._snapshot_key(key)
        delta = None
        new_hashes: dict[tuple[str, str], int] = {}
        new_values: dict[tuple[str, str], Any] | None = None
        meta_text = ""
        if large:
            meta_text = _meta_text(key, state, last_seq, rows_seq=last_seq)
            with _ROW_SNAPSHOTS_LOCK:
                snap = _ROW_SNAPSHOTS.get(snap_key)
                held = _ROW_VALUES.get(snap_key)
            if snap is not None and held is not None and held[0] == snap[0]:
                old_meta, old_hashes = snap
                old_values = held[1]
                current = {
                    (section, str(row_key)): value
                    for section, rows in state.items()
                    if isinstance(rows, dict)
                    for row_key, value in rows.items()
                }
                removed = [
                    (key, s, rk) for (s, rk) in old_hashes.keys() - current.keys()
                ]
                changed = [
                    (
                        key,
                        s,
                        rk,
                        json.dumps(v, ensure_ascii=False, separators=(",", ":")),
                    )
                    for (s, rk), v in current.items()
                    if (s, rk) not in old_values or old_values[(s, rk)] != v
                ]
                if not removed and not changed:
                    try:
                        prev_meta = json.loads(old_meta)
                        prev_rows_seq = prev_meta.get(
                            "rows_seq", prev_meta.get("last_seq")
                        )
                    except (json.JSONDecodeError, TypeError, ValueError):
                        prev_rows_seq = None
                    if isinstance(prev_rows_seq, int):
                        meta_text = _meta_text(
                            key, state, last_seq, rows_seq=prev_rows_seq
                        )
                new_hashes = {k: h for k, h in old_hashes.items() if k in current}
                new_values = {k: v for k, v in old_values.items() if k in current}
                for t in changed:
                    new_hashes[(t[1], t[2])] = hash(t[3])
                    new_values[(t[1], t[2])] = copy.deepcopy(current[(t[1], t[2])])
                delta = (old_meta, removed, changed)
            else:
                prepared = self._serialize_rows(key, state)
                new_hashes = {(t[1], t[2]): hash(t[3]) for t in prepared}
        conn = store.projection_connect(self._project_path)
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        self._transaction_started = time.monotonic()
        self._transaction_ms = []
        written = (0, 0, True)
        try:
            if large:
                stored = conn.execute(
                    "SELECT data FROM projection_rows WHERE key = ? AND section = ? "
                    "AND row_key = ''",
                    (key, _META_SECTION),
                ).fetchone()
                if delta is not None and stored is not None and stored[0] == delta[0]:
                    self._foreign.pop(key, None)
                    self._save_changed_rows(conn, key, delta[1], delta[2], meta_text)
                    written = (len(delta[2]), len(delta[1]), False)
                else:
                    # Another writer saved since (or no values held): replace every row.
                    if prepared is None:
                        prepared = self._serialize_rows(key, state)
                        new_hashes = {(t[1], t[2]): hash(t[3]) for t in prepared}
                    new_values = None
                    self._save_rows(conn, key, state, last_seq, prepared)
                    written = (len(prepared), 0, True)
            else:
                self._save_locked(conn, projection, state, last_seq)
        except BaseException:
            conn.rollback()
            with _ROW_SNAPSHOTS_LOCK:
                _ROW_SNAPSHOTS.pop(snap_key, None)
                _ROW_VALUES.pop(snap_key, None)
            raise
        conn.commit()
        self._transaction_ms.append(
            (time.monotonic() - self._transaction_started) * 1000
        )
        if large:
            if new_values is None:  # full rewrite: keep the values the rows now hold
                new_values = _row_values(state)
            with _ROW_SNAPSHOTS_LOCK:
                _ROW_PENDING.pop(snap_key, None)
                _ROW_SNAPSHOTS[snap_key] = (meta_text, new_hashes)
                _ROW_VALUES[snap_key] = (meta_text, new_values)
            _record_save(
                snap_key,
                rows_written=written[0],
                rows_removed=written[1],
                full_rewrite=written[2],
                transaction_ms=self._transaction_ms,
            )

    @implements("COM-2300", note="save_changed_rows: short batched transactions.")
    def _save_changed_rows(
        self,
        conn: sqlite3.Connection,
        key: str,
        removed: list[tuple[str, str, str]],
        changed: list[tuple[str, str, str, str]],
        meta_text: str,
    ) -> None:
        """Write only the changed and removed rows, in short batched transactions.

        The caller has opened the first ``BEGIN IMMEDIATE``. Whenever the open
        transaction has lasted ``BATCH_SECONDS`` it is committed, which
        releases the write lock, and a new one is begun, so no transaction
        lasts longer than one second and another writer gets in between
        batches. The meta row moves last, in the final batch.
        """
        deadline = time.monotonic() + BATCH_SECONDS

        def _pause() -> None:
            nonlocal deadline
            if time.monotonic() >= deadline:
                conn.commit()
                ended = time.monotonic()
                self._transaction_ms.append((ended - self._transaction_started) * 1000)
                conn.execute("BEGIN IMMEDIATE")
                self._transaction_started = deadline = time.monotonic()
                deadline += BATCH_SECONDS

        for start in range(0, len(removed), BATCH_ROWS):
            conn.executemany(
                "DELETE FROM projection_rows WHERE key = ? AND section = ? "
                "AND row_key = ?",
                removed[start : start + BATCH_ROWS],
            )
            _pause()
        for start in range(0, len(changed), BATCH_ROWS):
            conn.executemany(
                "INSERT OR REPLACE INTO projection_rows VALUES (?, ?, ?, ?)",
                changed[start : start + BATCH_ROWS],
            )
            _pause()
        conn.execute(
            "UPDATE projection_rows SET data = ? WHERE key = ? AND section = ? "
            "AND row_key = ''",
            (meta_text, key, _META_SECTION),
        )
        if key not in JSON_SLOT_KEPT_KEYS:
            conn.execute("DELETE FROM journal_projections WHERE slot = ?", (key,))

    def _snapshot_key(self, key: str) -> tuple[str, str]:
        return (os.path.realpath(str(self._project_path)), key)

    @implements("COM-1045")
    def _save_locked(
        self,
        conn: sqlite3.Connection,
        projection: Projection,
        state: dict[str, Any],
        last_seq: int,
    ) -> None:
        slot = self._cache_path(projection.key)
        if slot in LARGE_PROJECTION_KEYS:
            self._save_rows(conn, projection.key, state, last_seq)
            return
        # Re-read even if _load saw our own version: the other build may have
        # saved since then. Preserve the version actually in the slot, never
        # the one remembered at load time (SRC-BUG-735 / COM-1045).
        self._foreign.pop(projection.key, None)
        found = self._version_at(slot)
        if found is not _UNREADABLE and found != state.get("version"):
            conn.execute(
                "INSERT OR REPLACE INTO journal_projections (slot, data) "
                "SELECT ?, data FROM journal_projections WHERE slot = ?",
                (self._version_path(projection.key, found), slot),
            )
        record = {"key": projection.key, "last_seq": last_seq, "state": state}
        text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        conn.execute(
            "INSERT OR REPLACE INTO journal_projections (slot, data) VALUES (?, ?)",
            (slot, text),
        )

    @staticmethod
    def _serialize_rows(
        key: str, state: dict[str, Any]
    ) -> list[tuple[str, str, str, str]]:
        """The ``projection_rows`` tuples of ``key`` for ``state``, encoded up front."""
        return [
            (
                key,
                section,
                str(row_key),
                json.dumps(value, ensure_ascii=False, separators=(",", ":")),
            )
            for section, rows in state.items()
            if isinstance(rows, dict)
            for row_key, value in rows.items()
        ]

    @implements("COM-2221")
    def _save_rows(
        self,
        conn: sqlite3.Connection,
        key: str,
        state: dict[str, Any],
        last_seq: int,
        prepared: list[tuple[str, str, str, str]] | None = None,
    ) -> None:
        """Replace the rows of ``key``.

        Superseded versions are dropped by :func:`migrate_projection_tables`
        before a candidate serves, never here in a sweep (COM-2225).
        """
        self._foreign.pop(key, None)
        rows = prepared if prepared is not None else self._serialize_rows(key, state)
        if key == "task_records":
            cutoff_json = json.dumps(hot_window_since())
            conn.execute(
                "DELETE FROM projection_rows WHERE key = 'task_records' "
                "AND NOT ("
                "(section IN ('task_records', 'task_last_ts') AND row_key IN ("
                "SELECT row_key FROM projection_rows "
                "WHERE key = 'task_records' AND section = 'task_last_ts' AND data < ?"
                ")) OR "
                "(section IN ('plan_index', 'plan_last_ts') AND row_key IN ("
                "SELECT row_key FROM projection_rows "
                "WHERE key = 'task_records' AND section = 'plan_last_ts' AND data < ?"
                ")))",
                (cutoff_json, cutoff_json),
            )
        elif key == "run_metrics":
            cutoff_json = json.dumps(hot_window_since())
            conn.execute(
                "DELETE FROM projection_rows WHERE key = 'run_metrics' "
                "AND NOT ("
                "section = 'task_records' AND row_key IN ("
                "SELECT row_key FROM projection_rows "
                "WHERE key = 'task_records' AND section = 'task_last_ts' AND data < ?"
                "))",
                (cutoff_json,),
            )
        else:
            conn.execute("DELETE FROM projection_rows WHERE key = ?", (key,))
        conn.execute(
            "INSERT OR REPLACE INTO projection_rows VALUES (?, ?, '', ?)",
            (key, _META_SECTION, _meta_text(key, state, last_seq, rows_seq=last_seq)),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO projection_rows VALUES (?, ?, ?, ?)", rows
        )
        if key not in JSON_SLOT_KEPT_KEYS:
            conn.execute("DELETE FROM journal_projections WHERE slot = ?", (key,))

    @implements("REQ-410")
    @_projection_writer()
    def _save_meta(self, key: str, state: dict[str, Any], last_seq: int) -> bool:
        """Move only the meta row of ``key`` to ``last_seq``; its rows stay.

        For a large projection whose ``seq`` (the last event that changed its
        content) did not move: an unrelated writer's events then cost one
        row, not a rewrite of every row. False, with nothing written, unless
        the stored rows are this state's version at this ``seq`` and not
        newer — the caller then saves every row.


        """
        conn = store.projection_connect(self._project_path)
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        began = time.monotonic()
        try:
            row = conn.execute(
                "SELECT data FROM projection_rows WHERE key = ? AND section = ? "
                "AND row_key = ''",
                (key, _META_SECTION),
            ).fetchone()
            stored = json.loads(row[0]) if row else None
            if (
                stored is None
                or stored["last_seq"] > last_seq
                or stored["state"].get("seq") != state.get("seq")
                or stored["state"].get("version") != state.get("version")
            ):
                conn.rollback()
                return False
            prev_rows_seq = stored.get("rows_seq", stored["last_seq"])
            new_meta = _meta_text(
                key,
                state,
                last_seq,
                rows_seq=prev_rows_seq if isinstance(prev_rows_seq, int) else last_seq,
            )
            conn.execute(
                "UPDATE projection_rows SET data = ? WHERE key = ? AND section = ? "
                "AND row_key = ''",
                (new_meta, key, _META_SECTION),
            )
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        _record_save(
            self._snapshot_key(key),
            rows_written=0,
            rows_removed=0,
            full_rewrite=False,
            transaction_ms=[(time.monotonic() - began) * 1000],
        )
        # The rows did not change: a snapshot taken from exactly the old meta row stays
        # valid under the new one; any other snapshot is dropped.
        with _ROW_SNAPSHOTS_LOCK:
            snap = _ROW_SNAPSHOTS.get(self._snapshot_key(key))
            if snap is not None and row is not None and snap[0] == row[0]:
                _ROW_SNAPSHOTS[self._snapshot_key(key)] = (new_meta, snap[1])
                held = _ROW_VALUES.get(self._snapshot_key(key))
                if held is not None and held[0] == snap[0]:
                    _ROW_VALUES[self._snapshot_key(key)] = (new_meta, held[1])
            else:
                _ROW_SNAPSHOTS.pop(self._snapshot_key(key), None)
                _ROW_VALUES.pop(self._snapshot_key(key), None)
        return True


def _row_values(state: dict[str, Any]) -> dict[tuple[str, str], Any]:
    """An independent copy of every row value of a large projection's ``state``."""
    return {
        (section, str(row_key)): copy.deepcopy(value)
        for section, rows in state.items()
        if isinstance(rows, dict)
        for row_key, value in rows.items()
    }


def _meta_text(
    key: str,
    state: dict[str, Any],
    last_seq: int,
    *,
    rows_seq: int | None = None,
) -> str:
    """The meta row of a large projection: its scalars and section names."""
    meta = {k: v for k, v in state.items() if not isinstance(v, dict)}
    sections = [k for k, v in state.items() if isinstance(v, dict)]
    record: dict[str, Any] = {
        "key": key,
        "last_seq": last_seq,
        "state": meta,
        "sections": sections,
    }
    if rows_seq is not None:
        record["rows_seq"] = rows_seq
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    ProjectionCache.get,
    "a8f9b0d69ddbe160c60d7640732e2d1bbd02e2d13a6fd782e2c17970b6ec16db",
    "63fac3d19269f8ccf2dc633c52db2ce6cf6861e88d130eb9a7e4d4d9a85f8bc2",
)
