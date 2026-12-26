"""task_records projection — one ``task_record`` per attempt (MOD-017).

The journal already holds everything an attempt did: it started (``run/*``),
it may have failed (``task/failed``), the tester gave a verdict on it
(``task/verify`` — COM-246 — and ``evaluation/run``)
and a gate decided on it (``gate/decision``), an agent may have been composed
for it (``team/composed`` — COM-040), and the coder's run log came
back with what it cost. This projection is where those scattered facts become
the one row the cost layer learns from —
:class:`~src.task_data.task_record.TaskRecord`, published under ``(task_id, attempt)``
and nothing else.

Folding is idempotent by construction. :func:`~src.task_data.task_collector.record_from_event`
is a pure function of one event and
:func:`~src.task_data.task_record.merge_records` ignores what an incoming record does
not carry, so replaying a stream — a cache thrown away, a journal re-read, the
same event delivered twice — converges on exactly the same entry instead of a
second one beside it. That is the guarantee the projection exists to give:
running it again is never a way to end up with two rows for one attempt.

State shape::

    {
      "task_records": {task_id: {"attempts": {attempt (as str): <record>}}},
      "plan_index": {plan_id: [task_id, ...]},
      "plan_last_ts": {plan_id: ts},
      "task_last_ts": {task_id: ts},
      "last_seq": int,
      "seq": int,
    }

``plan_index`` groups the composite ``"<plan_id>::<task_id>"`` keys by plan,
so a reader bounded to one plan or task walks only its records instead of
scanning every task record (COM-378, :func:`records_for_plans`).
``plan_last_ts``/``task_last_ts`` hold the ts of the newest event folded
into a plan's/task's records, so a reader bounded to a time window skips
whole plans and tasks that went quiet before it (COM-378,
:func:`records_in_window`).

where ``<record>`` is a :class:`~src.task_data.task_record.TaskRecord` dumped by alias
(so the class group is spelled ``class``, as ENT-009 names it). That dump is
also the DTO every reader of the attempt history gets — the ``projection_get``
MCP tool (:mod:`src.mcp.journal_tools`) serves this state as it stands — so
the trial run of a newly picked skill reaches a reader as an ordinary attempt
row carrying ``skill_source`` and ``trial_run`` beside its ``attempt`` number
(COM-111), with nothing else to ask for.

Reading it back is what the rest of the cost layer does:
:func:`task_record_store` hands the records to the neighbour search
(:class:`~src.task_data.task_neighbours.NeighbourIndex`),
:func:`run_metrics_table` folds them into the class × arm table
(:func:`~src.task_data.run_metrics.run_metrics`), and :func:`records_by_class_key`
groups them by the classifier's key (:func:`~src.task_data.task_class.class_key`). The
projection decides nothing itself — which arm to pull next is read *from* this
table, never written into it.

The projection is registered and cached under the key ``task_records``.
``delivery_state`` is a different key entirely, owned by the plugin's
delivery-board projection (:mod:`src.journal.projections` documents the
split) — this module never reads or writes it. A cache folded before the
COM-111 fields existed keeps loading as well — a row without them is an
attempt that picked no skill and was not a trial run, which is what
:class:`~src.task_data.task_record.TaskRecord` defaults it to; the file-backed
history is brought up to the current schema by
:func:`~src.task_data.task_record.migrate_attempt_history`.



"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from src.journal.models import JournalEvent
from src.task_data.difficulty_policy import DifficultyPolicy
from src.task_data.run_metrics import (
    DEFAULT_MIN_OBSERVATIONS,
    RunMetricsTable,
    run_metrics,
)
from src.task_data.task_class import class_key
from src.task_data.task_collector import record_from_event
from src.task_data.task_record import TaskRecord, TaskRecordStore, merge_records
from src.tracing import implements, implements_module

implements_module("MOD-017", "COM-111", "COM-2889")


__all__ = [
    "TaskRecordsProjection",
    "composed_agents_for_task",
    "records_by_class_key",
    "records_for_plans",
    "records_in_window",
    "run_metrics_table",
    "stored_records",
    "task_record_store",
    "task_records_snapshot",
]

_T = TypeVar("_T")
logger = logging.getLogger(__name__)

#: A snapshot whose build took at least this long is reused this long after
#: the projection's seq moved — on a live project the seq moves every second.
SLOW_BUILD_S = 1.0
SNAPSHOT_MIN_AGE_S = 20.0

# (resolved project path, name) -> (projection seq, value, built_at, build_s)
_SNAPSHOTS: dict[tuple[str, str], tuple[tuple[int, Any], Any, float, float]] = {}
_SNAPSHOTS_LOCK = threading.Lock()
_SNAPSHOT_BUILD_LOCKS: dict[tuple[str, str], Any] = {}
_SNAPSHOT_REFRESHING: set[tuple[str, str]] = set()


class _ValidatedRecordsCache:
    """Per-project cache of validated ``TaskRecord`` objects updated incrementally."""

    __slots__ = (
        "lock",
        "raw_by_key",
        "records_by_key",
        "sorted_records",
        "synced_seq",
        "synced_state",
    )

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.raw_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        self.records_by_key: dict[tuple[str, str], TaskRecord] = {}
        self.sorted_records: list[TaskRecord] | None = None
        self.synced_seq: int | None = None
        self.synced_state: dict[str, Any] | None = None

    @implements("COM-2894")
    def sync_all(self, state: dict[str, Any]) -> list[TaskRecord]:
        with self.lock:
            seq = state.get("seq")
            if (
                self.sorted_records is not None
                and self.synced_state is state
                and self.synced_seq == seq
            ):
                return self.sorted_records
            tasks = state.get("task_records", {})
            raw_by_key = self.raw_by_key
            records_by_key = self.records_by_key
            changed = False
            seen = 0
            for task_id, task in tasks.items():
                for attempt_key, raw in task.get("attempts", {}).items():
                    seen += 1
                    key = (task_id, attempt_key)
                    prev_raw = raw_by_key.get(key)
                    if prev_raw is raw:
                        continue
                    if prev_raw is not None and prev_raw == raw:
                        raw_by_key[key] = raw
                        continue
                    raw_by_key[key] = raw
                    records_by_key[key] = TaskRecord.model_validate(raw)
                    changed = True
            if len(raw_by_key) > seen:
                for key in list(raw_by_key):
                    task_id, attempt_key = key
                    task = tasks.get(task_id)
                    if task is None or attempt_key not in task.get("attempts", {}):
                        raw_by_key.pop(key, None)
                        records_by_key.pop(key, None)
                        changed = True
            if self.sorted_records is None or changed:
                self.sorted_records = sorted(
                    records_by_key.values(), key=lambda record: record.key
                )
            self.synced_seq = seq
            self.synced_state = state
            return self.sorted_records

    @implements("COM-2894")
    def records_in_window(
        self, state: dict[str, Any], since_ts: str
    ) -> list[TaskRecord]:
        with self.lock:
            tasks = state.get("task_records", {})
            index = state.get("plan_index", {})
            task_ts = state.get("task_last_ts", {})
            raw_by_key = self.raw_by_key
            records_by_key = self.records_by_key
            mutated = False
            records: list[TaskRecord] = []
            for plan_id, plan_ts in state.get("plan_last_ts", {}).items():
                if plan_ts < since_ts:
                    continue
                for task_id in index.get(plan_id, ()):
                    if task_ts.get(task_id, "") < since_ts:
                        continue
                    task = tasks.get(task_id)
                    if task is None:
                        continue
                    for attempt_key, raw in task.get("attempts", {}).items():
                        key = (task_id, attempt_key)
                        prev_raw = raw_by_key.get(key)
                        if prev_raw is raw:
                            records.append(records_by_key[key])
                        elif prev_raw is not None and prev_raw == raw:
                            raw_by_key[key] = raw
                            records.append(records_by_key[key])
                        else:
                            rec = TaskRecord.model_validate(raw)
                            raw_by_key[key] = raw
                            records_by_key[key] = rec
                            mutated = True
                            records.append(rec)
            if mutated:
                self.sorted_records = None
                self.synced_seq = None
                self.synced_state = None
            return sorted(records, key=lambda record: record.key)


_VALIDATED_RECORDS: dict[str, _ValidatedRecordsCache] = {}


def _validated_records_cache(project_path: str | Path) -> _ValidatedRecordsCache:
    project_key = str(Path(project_path).resolve())
    with _SNAPSHOTS_LOCK:
        cache = _VALIDATED_RECORDS.get(project_key)
        if cache is None:
            cache = _ValidatedRecordsCache()
            _VALIDATED_RECORDS[project_key] = cache
        return cache


#: Bumped whenever :meth:`TaskRecordsProjection.initial`'s top-level shape
#: changes incompatibly. :class:`~src.journal.projections.cache.ProjectionCache`
#: compares a cached state's ``"version"`` against this before folding new
#: events into it, so a state folded under an older shape is discarded and
#: refolded from scratch instead of being fed into :meth:`fold`.
_STATE_VERSION = (
    8  # COM-2889: refold arm and task_class from flat payloads and later events.
)


class TaskRecordsProjection:
    """Folds run, failure, evaluation and gate events into task records.

    Published under the key ``task_records``, never ``delivery_state`` — that
    key belongs to the plugin's delivery-board projection
    (:mod:`src.journal.projections`).
    """

    key = "task_records"

    def __init__(self, *, difficulty_policy: DifficultyPolicy | None = None) -> None:
        self.difficulty_policy = difficulty_policy

    def initial(self) -> dict[str, Any]:
        return {
            "version": _STATE_VERSION,
            "task_records": {},
            "plan_index": {},
            "plan_last_ts": {},
            "task_last_ts": {},
            "last_seq": 0,
            "seq": 0,
        }

    @implements("COM-337", "COM-245", "COM-2889")
    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        record = record_from_event(event, difficulty_policy=self.difficulty_policy)
        if record is not None:
            plan_id = record.task_id.partition("::")[0]
            if record.task_id not in state["task_records"]:
                state["plan_index"].setdefault(plan_id, []).append(record.task_id)
            state["plan_last_ts"][plan_id] = event.ts
            state["task_last_ts"][record.task_id] = event.ts
            attempts = state["task_records"].setdefault(
                record.task_id, {"attempts": {}}
            )["attempts"]
            attempt_key = str(record.attempt)
            stored = attempts.get(attempt_key)
            if stored is not None:
                record = merge_records(TaskRecord.model_validate(stored), record)
            attempts[attempt_key] = record.model_dump(by_alias=True, mode="json")
            state["seq"] = event.seq
        state["last_seq"] = event.seq
        return state


# ── reading the projection ──


def stored_records(state: dict[str, Any]) -> list[TaskRecord]:
    """Every record of a folded state, in ``(task_id, attempt)`` order."""

    records = [
        TaskRecord.model_validate(record)
        for task in state.get("task_records", {}).values()
        for record in task.get("attempts", {}).values()
    ]
    return sorted(records, key=lambda record: record.key)


@implements("COM-378")
def records_for_plans(state: dict[str, Any], plan_ids: Any) -> list[TaskRecord]:
    """Records of the given plans only, through ``plan_index`` — no scan of
    the other plans' task records.


    """

    tasks = state.get("task_records", {})
    index = state.get("plan_index", {})
    records = [
        TaskRecord.model_validate(record)
        for plan_id in plan_ids
        for task_id in index.get(plan_id, ())
        for record in tasks.get(task_id, {}).get("attempts", {}).values()
    ]
    return sorted(records, key=lambda record: record.key)


@implements("COM-378")
@implements("COM-2894")
def records_in_window(
    state: dict[str, Any],
    since_ts: str,
    *,
    project_path: str | Path | None = None,
) -> list[TaskRecord]:
    """Records of the tasks with an event at or after ``since_ts`` only.

    Walks ``plan_last_ts`` → ``plan_index`` → ``task_last_ts``: a plan, or a
    task within it, whose newest event predates the window is skipped
    without validating any of its records, so the work is bounded by the
    window, not by every task record ever folded. When ``project_path`` is
    given, already-validated records are reused from the project's incremental
    record cache so unchanged records are not re-validated.


    """

    if project_path is not None:
        return _validated_records_cache(project_path).records_in_window(state, since_ts)

    tasks = state.get("task_records", {})
    index = state.get("plan_index", {})
    task_ts = state.get("task_last_ts", {})
    records = [
        TaskRecord.model_validate(record)
        for plan_id, plan_ts in state.get("plan_last_ts", {}).items()
        if plan_ts >= since_ts
        for task_id in index.get(plan_id, ())
        if task_ts.get(task_id, "") >= since_ts
        for record in tasks.get(task_id, {}).get("attempts", {}).values()
    ]
    return sorted(records, key=lambda record: record.key)


@implements("REQ-099", "REQ-409", "REQ-409.hold_screen_load_budget")
def _start_snapshot_refresh(
    project_path: str | Path,
    entry_key: tuple[str, str],
    build_lock: threading.Lock,
    inputs: Any,
    build: Callable[[dict[str, Any]], Any],
    load_projection: Callable[[str | Path, str], dict[str, Any]],
    inputs_fn: Callable[[], Any] | None = None,
) -> None:
    """Refresh a stale snapshot on one daemon thread; callers keep the cached copy."""
    with _SNAPSHOTS_LOCK:
        if entry_key in _SNAPSHOT_REFRESHING:
            return
        _SNAPSHOT_REFRESHING.add(entry_key)

    def _refresh() -> None:
        try:
            with build_lock:
                state = load_projection(project_path, TaskRecordsProjection.key)
                resolved_inputs = inputs_fn() if inputs_fn is not None else inputs
                target_key = (state["seq"], resolved_inputs)
                with _SNAPSHOTS_LOCK:
                    current = _SNAPSHOTS.get(entry_key)
                if current is not None and current[0] == target_key:
                    with _SNAPSHOTS_LOCK:
                        _SNAPSHOTS[entry_key] = (
                            current[0],
                            current[1],
                            time.monotonic(),
                            current[3],
                        )
                    return
                started = time.monotonic()
                value = build(state)
                built = time.monotonic()
                with _SNAPSHOTS_LOCK:
                    _SNAPSHOTS[entry_key] = (
                        target_key,
                        value,
                        built,
                        built - started,
                    )
        except Exception:
            logger.warning(
                "snapshot_refresh_failed key=%s", entry_key[1], exc_info=True
            )
        finally:
            with _SNAPSHOTS_LOCK:
                _SNAPSHOT_REFRESHING.discard(entry_key)

    try:
        threading.Thread(
            target=_refresh,
            name=f"snapshot-refresh:{entry_key[1]}",
            daemon=True,
        ).start()
    except BaseException:
        with _SNAPSHOTS_LOCK:
            _SNAPSHOT_REFRESHING.discard(entry_key)
        raise


@implements("COM-378")
@implements("REQ-099")
@implements("COM-2894")
@implements("REQ-409")
@implements("REQ-409.hold_screen_load_budget")
def task_records_snapshot(  # noqa: UP047
    project_path: str | Path,
    name: str,
    build: Callable[[dict[str, Any]], _T],
    *,
    inputs: Any = None,
    inputs_fn: Callable[[], Any] | None = None,
    stale_while_revalidate: bool = False,
    incremental: bool = False,
) -> _T:
    """``build(state)`` over the ``task_records`` state, memoized under
    ``name`` until that projection's own ``seq`` (the last event that changed a
    task record) changes — unrelated journal events keep hitting the cache.
    A slow build (``SLOW_BUILD_S``) is reused for ``SNAPSHOT_MIN_AGE_S`` after
    the seq moved, and refreshed in the background (stale-while-revalidate) once
    that window expires so callers never block on a slow projection load or
    rebuild. When ``stale_while_revalidate`` is true, any warm call returns the
    cached value immediately and revalidates in the background without blocking
    on ``load_projection`` or ``build``. When ``incremental`` is true
    (or when ``build`` is :func:`stored_records`), changed records are folded
    incrementally without re-validating unchanged records and without being
    held behind ``SNAPSHOT_MIN_AGE_S`` after a slow cold build. ``inputs``
    (or ``inputs_fn``, evaluated lazily during build/revalidation) states what
    ``build`` reads besides the task records: a different value rebuilds like a
    moved seq.

    The state is the shared loaded copy
    (:func:`~src.journal.projections.load_projection`), so every reader —
    ``economy_get``'s snapshot, ``pool_records_get``'s records — reuses one
    load. The value is shared: treat it as read-only.
    Concurrent readers of the same project and name share one rebuild;
    other snapshot keys can build independently.


    """

    from src.journal.projections import load_projection

    if build is stored_records:
        cache = _validated_records_cache(project_path)
        build = cache.sync_all  # type: ignore[assignment]
        incremental = True

    entry_key = (str(Path(project_path).resolve()), name)
    with _SNAPSHOTS_LOCK:
        entry = _SNAPSHOTS.get(entry_key)
        refreshing = entry_key in _SNAPSHOT_REFRESHING
        build_lock = _SNAPSHOT_BUILD_LOCKS.setdefault(entry_key, threading.Lock())

    if entry is not None and (
        refreshing
        or (
            not incremental
            and entry[3] >= SLOW_BUILD_S
            and time.monotonic() - entry[2] < SNAPSHOT_MIN_AGE_S
        )
    ):
        return entry[1]

    if entry is not None:
        if stale_while_revalidate or (not incremental and entry[3] >= SLOW_BUILD_S):
            _start_snapshot_refresh(
                project_path,
                entry_key,
                build_lock,
                inputs,
                build,
                load_projection,
                inputs_fn,
            )
            return entry[1]
        state = load_projection(project_path, TaskRecordsProjection.key)
        resolved_inputs = inputs_fn() if inputs_fn is not None else inputs
        target_key = (state["seq"], resolved_inputs)
        if entry[0] == target_key:
            return entry[1]

    with build_lock:
        with _SNAPSHOTS_LOCK:
            entry = _SNAPSHOTS.get(entry_key)
        if entry is not None and (
            not incremental
            and entry[3] >= SLOW_BUILD_S
            and time.monotonic() - entry[2] < SNAPSHOT_MIN_AGE_S
        ):
            return entry[1]
        if entry is not None and stale_while_revalidate:
            _start_snapshot_refresh(
                project_path,
                entry_key,
                build_lock,
                inputs,
                build,
                load_projection,
                inputs_fn,
            )
            return entry[1]
        state = load_projection(project_path, TaskRecordsProjection.key)
        resolved_inputs = inputs_fn() if inputs_fn is not None else inputs
        target_key = (state["seq"], resolved_inputs)
        if entry is not None and entry[0] == target_key:
            return entry[1]
        started = time.monotonic()
        value = build(state)
        built = time.monotonic()
        with _SNAPSHOTS_LOCK:
            _SNAPSHOTS[entry_key] = (
                target_key,
                value,
                built,
                built - started,
            )
        return value


def task_record_store(
    project_path: str | Path, *, path: str | Path | None = None
) -> TaskRecordStore:
    """The project's task records, as the store every reader takes.

    ``path`` backs the store with a JSONL file; without it the store is
    in-memory, which is what a reader wants — the journal is the durable copy.
    The records come from the shared loaded projection (COM-378).
    """

    store = TaskRecordStore(path)
    for record in task_records_snapshot(project_path, "stored_records", stored_records):
        store.upsert(record)
    return store


@implements("COM-040")
def composed_agents_for_task(project_path: str | Path, task_id: str) -> list[str]:
    """The agent-composition budget ``task_id`` has already spent — the ids
    of every agent composed for it, over all of its attempts (COM-040).

    This is the durable answer to the compose-before-escalate gate's "may I
    still compose for this task?": the budget lives in the task's own
    records (:attr:`~src.task_data.task_record.TaskRecord.composed_agents`, folded
    from ``team/composed``), so a gate pass that runs after an engine
    restart, or after the same ``task_failed`` event is delivered a second
    time, reads the spent budget rather than remembering it — and composes
    nothing. Empty when the task never spent it.

    ``task_id`` is the key the task's records are stored under, which for a
    delivery task is the composite ``"<plan_id>::<task_id>"``.


    """

    agents: list[str] = []
    for record in task_record_store(project_path).for_task(task_id):
        for agent in record.composed_agents:
            if agent not in agents:
                agents.append(agent)
    return agents


def records_by_class_key(records: list[TaskRecord]) -> dict[str, list[TaskRecord]]:
    """``records`` grouped by the classifier's key (COM-090)."""

    grouped: dict[str, list[TaskRecord]] = {}
    for record in records:
        grouped.setdefault(class_key(record.role, record.task_class), []).append(record)
    return grouped


def run_metrics_table(
    project_path: str | Path, *, min_observations: int = DEFAULT_MIN_OBSERVATIONS
) -> RunMetricsTable:
    """The class × arm table over the project's stored records (COM-092)."""

    return run_metrics(
        task_record_store(project_path).records(), min_observations=min_observations
    )
