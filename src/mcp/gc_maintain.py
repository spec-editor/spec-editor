"""Cyclic-GC management for the MCP server process.




Long-lived model/projection objects are frozen (``gc.freeze()``) after
start-up warm-up and after every projection rebuild, thresholds are raised,
and generation-2 collections run only when no request is in progress.
"""

from __future__ import annotations

import contextlib
import gc
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

from src.mcp.startup_waits import bounded_lock
from src.tracing import implements, implements_module

implements_module("COM-975", "COM-976", note="func:`gc_stats` feeds ``agent_health``.")


_T = TypeVar("_T")

THRESHOLDS = (100_000, 50, 50)
IDLE_AFTER_S = 2.0
FULL_COLLECT_INTERVAL_S = 300.0
FULL_COLLECT_MIN_GROWTH = 0.10

_LOCK = threading.Lock()
_in_flight = 0
_last_activity = time.monotonic()
_gc_seconds = 0.0
_gc_started: float | None = None
_started_at = time.monotonic()
_callback_installed = False
_full_count = 0
_full_seconds = 0.0
_full_freed = 0
_last_full_at: float | None = None
_gen2_after_full = 0

# Raised once, at import — never inside a fold.
gc.set_threshold(*THRESHOLDS)


def _gc_callback(phase: str, info: dict) -> None:
    global _gc_seconds, _gc_started, _full_count, _full_seconds, _full_freed
    if phase == "start":
        _gc_started = time.perf_counter()
    elif _gc_started is not None:
        spent = time.perf_counter() - _gc_started
        _gc_seconds += spent
        _gc_started = None
        if info.get("generation") == 2:
            _full_count += 1
            _full_seconds += spent
            _full_freed += info.get("collected", 0)


@implements("COM-1542")
def install() -> None:
    """Install the GC timing hook once."""
    global _callback_installed
    with bounded_lock(_LOCK, "gc_maintain._LOCK (install)"):
        if not _callback_installed:
            gc.callbacks.append(_gc_callback)
            _callback_installed = True


def freeze() -> int:
    """Move every live object to the permanent generation; return its size."""
    gc.freeze()
    return gc.get_freeze_count()


@implements("COM-992")
def startup_fold(fold: Callable[[], _T]) -> _T:  # noqa: UP047
    """Run the initial journal fold with the collector disabled, then freeze
    the loaded objects and enable the collector again.

    ``ProjectionCache.get`` runs an explicit ``gc.collect(0)`` every ~10 000
    folded events, so memory stays bounded while the automatic collector is off.
    The freeze happens before the caller binds the port, so the long-lived
    model and projection objects are out of the collector's view from the
    first request on.


    """
    install()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        return fold()
    finally:
        freeze()
        if was_enabled:
            gc.enable()


@implements(
    "COM-993", "COM-2300", note="save_changed_rows: the rows written are journalled."
)
def report_projection_restore(
    project_path: Any,
    key: str,
    *,
    restored_from_seq: int,
    tail_events: int,
    fold_ms: float,
    full_fold: bool,
    read_ms: float = 0.0,
    write_ms: float = 0.0,
    gc_ms: float = 0.0,
    lock_wait_ms: float = 0.0,
    **save: Any,
) -> None:
    """Journal one ``projection/restore`` event per projection: the seq it was
    restored from, the tail events folded on top, the fold time and whether
    it fell back to a full fold.

    ``save`` is what the restore's save of a large projection wrote
    (:func:`src.journal.projections.cache.take_last_save`): rows written and
    removed, whether only the meta row moved, and its transactions (COM-2300).
    """
    if project_path is None:
        return
    with contextlib.suppress(Exception):
        from src.tracing import emit_op_event

        emit_op_event(
            "projection/restore",
            "info",
            f"projection {key} restored from seq {restored_from_seq}",
            {
                "projection": key,
                "restored_from_seq": restored_from_seq,
                "tail_events": tail_events,
                "fold_ms": fold_ms,
                "fold_s": round(fold_ms / 1000, 3),
                "full_fold": full_fold,
                "read_ms": read_ms,
                "write_ms": write_ms,
                "gc_ms": gc_ms,
                "lock_wait_ms": lock_wait_ms,
                **save,
            },
            project_path=str(project_path),
            element_id="COM-993",
            delivery=True,
            operation="projection/restore",
            outcome="ok",
        )


@implements("COM-993")
def report_snapshot_mismatch(
    project_path: Any, key: str, snapshot_version: Any, expected_version: Any
) -> None:
    """Journal an explicit ``projection/snapshot-mismatch`` event."""
    if project_path is None:
        return
    with contextlib.suppress(Exception):
        from src.tracing import emit_op_event

        emit_op_event(
            "projection/snapshot-mismatch",
            "warning",
            f"projection {key} snapshot version {snapshot_version} != {expected_version}",
            {
                "projection": key,
                "snapshot_version": snapshot_version,
                "expected_version": expected_version,
            },
            project_path=str(project_path),
            element_id="COM-993",
            delivery=True,
            operation="projection/snapshot-mismatch",
        )


#: Start-up phases journalled as ``server/starting``, in order (COM-981).
STARTUP_PHASES = ("schema_check", "journal_fold", "projections", "bind")


@contextlib.contextmanager
@implements("COM-981", "COM-2299")
def report_startup_phase(project_path: Any, phase: str) -> Iterator[None]:
    """Journal one ``server/starting`` event with the phase name and duration.

    Recorded as a delivery event, so it reaches the project journal whatever
    the element's trace level, and the progress of a start is visible before
    the port is bound. The duration is the payload's ``duration_s`` (seconds).

    """
    started = time.perf_counter()
    try:
        yield
    finally:
        duration_s = round(time.perf_counter() - started, 3)
        if project_path is not None:
            with contextlib.suppress(Exception):
                from src.tracing import emit_op_event

                emit_op_event(
                    "server/starting",
                    "info",
                    f"server start-up phase {phase}",
                    {"phase": phase, "duration_s": duration_s},
                    project_path=str(project_path),
                    element_id="COM-981",
                    delivery=True,
                    operation="server/starting",
                    outcome="ok",
                )


def request_started() -> None:
    global _in_flight
    with _LOCK:
        _in_flight += 1


def request_finished() -> None:
    global _in_flight, _last_activity
    with _LOCK:
        _in_flight = max(0, _in_flight - 1)
        _last_activity = time.monotonic()


def _gen2_size() -> int:
    return len(gc.get_objects(generation=2))


def collect_if_idle(
    idle_after_s: float = IDLE_AFTER_S,
    min_interval_s: float | None = None,
    min_growth: float | None = None,
) -> bool:
    """Run a generation-2 collection only when no request is in progress, at
    most once per ``min_interval_s`` and only if generation 2 grew by at least
    ``min_growth`` since the previous full collection."""
    global _last_full_at, _gen2_after_full
    interval = FULL_COLLECT_INTERVAL_S if min_interval_s is None else min_interval_s
    growth = FULL_COLLECT_MIN_GROWTH if min_growth is None else min_growth
    with _LOCK:
        now = time.monotonic()
        if _in_flight or now - _last_activity < idle_after_s:
            return False
        if _last_full_at is not None:
            if now - _last_full_at < interval:
                return False
            if _gen2_size() < _gen2_after_full * (1 + growth):
                return False
    gc.collect(2)
    with _LOCK:
        _last_full_at = time.monotonic()
        _gen2_after_full = _gen2_size()
    return True


def gc_maintain(action: str = "freeze") -> dict[str, Any]:
    """``freeze`` (start-up / after rebuild) or ``idle`` (idle collection)."""
    if action == "idle":
        return {"collected": collect_if_idle(), "frozen": gc.get_freeze_count()}
    install()
    return {"frozen": freeze(), "threshold": list(gc.get_threshold())}


def gc_stats() -> dict[str, Any]:
    """Per-generation collections/collected counts and time spent in GC."""
    stats = gc.get_stats()
    wall = max(time.monotonic() - _started_at, 1e-9)
    return {
        "generations": [
            {
                "generation": i,
                "collections": s.get("collections", 0),
                "collected": s.get("collected", 0),
            }
            for i, s in enumerate(stats)
        ],
        "time_in_gc_s": _gc_seconds,
        "gc_time_ratio": _gc_seconds / wall,
        "full_collections": {
            "count": _full_count,
            "total_s": _full_seconds,
            "objects_freed": _full_freed,
        },
        "frozen_objects": gc.get_freeze_count(),
    }
