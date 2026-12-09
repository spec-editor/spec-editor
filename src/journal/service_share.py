"""Service-event share of one window of the journal.


``llm/role-fallback`` at most 1 per run, and together under 10 % of all events.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from src.journal.models import JournalEvent, now_ts
from src.tracing import implements, implements_module

implements_module(
    "REQ-074", note="``agent/heartbeat`` at most 1 per minute per process,"
)


HEARTBEAT = "agent/heartbeat"
ROLE_FALLBACK = "llm/role-fallback"
MAX_SERVICE_SHARE = 0.10

#: Minimum seconds between two ``agent/heartbeat`` journal writes per role in one process.
HEARTBEAT_MIN_INTERVAL_S = 60.0
#: (project, role) -> monotonic time of the last journaled heartbeat (this process).
_HEARTBEAT_WRITTEN: dict[tuple[str, str], float] = {}
#: (project, role) -> ``now_ts()`` of the last liveness signal, journaled or not.
_LAST_SIGNAL: dict[tuple[str, str], str] = {}


def _signal_key(role: str, project_path: str | Path | None) -> tuple[str, str]:
    """The throttle key: the journal a heartbeat lands in plus its role.

    Each project has its own journal, so a heartbeat written to project A's
    journal says nothing about a worker of the same role in project B — keying
    by role alone kept B's worker out of its journal for a whole minute, and
    the engine's auto-start watchdog then called it dead (COM-175)."""
    if project_path is None:
        from src.journal.context import get_run_context

        project_path = get_run_context()["project_path"] or os.environ.get(
            "SPEC_EDITOR_PROJECT"
        )
    if not project_path:
        return ("", role)
    try:
        return (str(Path(project_path).resolve()), role)
    except OSError:
        return (str(project_path), role)


@implements("COM-175")
def last_heartbeat_signal(
    role: str, project_path: str | Path | None = None
) -> str | None:
    """Time of ``role``'s most recent liveness signal in this process, for
    ``project_path`` (default: the journal context's project).

    """
    return _LAST_SIGNAL.get(_signal_key(role, project_path))


@implements("COM-715", note="record a liveness signal for ``role``; journal")
def emit_agent_heartbeat(
    role: str, payload: dict[str, Any] | None = None, *, monotonic: float | None = None
) -> bool | None:
    """
    ``agent/heartbeat`` only if none was journaled by this process for the
    same project in the last :data:`HEARTBEAT_MIN_INTERVAL_S`. The first
    signal always writes. Suppressed signals only update the in-memory
    last-signal time, which the next written event carries as
    ``last_signal_ts``."""
    from src.journal.store import dropped_events_last_hour, dropped_kinds_last_hour
    from src.tracing import emit_op_event

    now = time.monotonic() if monotonic is None else monotonic
    key = _signal_key(role, None)
    _LAST_SIGNAL[key] = now_ts()
    last = _HEARTBEAT_WRITTEN.get(key)
    if last is not None and now - last < HEARTBEAT_MIN_INTERVAL_S:
        return None
    _HEARTBEAT_WRITTEN[key] = now
    emit_op_event(
        HEARTBEAT,
        "info",
        HEARTBEAT,
        {
            **(payload or {}),
            "role": role,
            "pid": os.getpid(),
            "dropped_log_records_last_hour": dropped_events_last_hour(),  # COM-955
            "dropped_kinds_last_hour": dropped_kinds_last_hour(),  # COM-955
            "last_signal_ts": _LAST_SIGNAL[key],
        },
        element_id="COM-715",
        telemetry=True,  # queued, retried, spilled like delivery (COM-1147)
        operation=HEARTBEAT,
        outcome="ok",
    )
    return True


def service_event_report(events: Iterable[JournalEvent]) -> dict[str, Any]:
    """Count the service events of ``events`` against the REQ-074 limits."""
    total = 0
    service = 0
    per_minute: Counter[tuple[Any, str]] = Counter()
    per_run: Counter[str | None] = Counter()
    for ev in events:
        total += 1
        if ev.kind == HEARTBEAT:
            service += 1
            per_minute[(ev.payload.get("pid"), ev.ts[:16])] += 1
        elif ev.kind == ROLE_FALLBACK:
            service += 1
            per_run[ev.run_id] += 1
    share = service / total if total else 0.0
    max_hb = max(per_minute.values(), default=0)
    max_fb = max(per_run.values(), default=0)
    return {
        "total": total,
        "service": service,
        "share": share,
        "max_heartbeat_per_minute_per_process": max_hb,
        "max_role_fallback_per_run": max_fb,
        "ok": share < MAX_SERVICE_SHARE and max_hb <= 1 and max_fb <= 1,
    }
