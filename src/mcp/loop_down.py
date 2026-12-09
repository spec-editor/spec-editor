"""The control server declares a silent execution loop down (COM-941)."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-941")


#: The loop beats at least this often (COM-940); 3 missed beats mean down.
HEARTBEAT_INTERVAL_SECONDS = 60
MISSED_BEATS = 3
_LOOP_KINDS = ("loop/started", "loop/heartbeat", "loop/stopped", "loop/down", "loop/up")
#: How far back the watch reads: a loop is declared down within minutes, so older events never matter.
LOOKBACK_HOURS = 6


@implements("COM-1584", "COM-1815")
def _pid_of(payload: dict[str, Any]) -> Any:
    """Loop events carry the loop's pid in ``pid`` only (REQ-010: no alternate field)."""
    return payload.get("pid")


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


@implements("MOD-011.detect_loop_down", "COM-941", "COM-2328")
def detect_loop_down(
    project_path: str | Path,
    *,
    interval: float = HEARTBEAT_INTERVAL_SECONDS,
    now: datetime | None = None,
    pid_alive: Callable[[Any], bool] | None = None,
) -> bool:
    """Emit ``loop/down`` once for the current loop pid when its process is gone
    or after 3 missed heartbeats, abort its unfinished runs and mark the loop
    down for the pipeline status answer. Runs whose agent already reported
    done (a ``run/gates`` event) are spared, not aborted (COM-2328). A pid that beats again after
    ``loop/down`` gets ``loop/up`` and the marker is cleared.
    True when the loop was declared down by this call.




    """
    from src.journal.reader import JournalReader
    from src.journal.writer import JournalWriter

    now = now or datetime.now(UTC)
    pid_alive = pid_alive or _pid_alive
    # Only loop events in the recent window: the watch runs every 30 s, and reading the
    # whole journal each time cost 2.6 s per call (3.7 CPU-s a minute in an idle server, 24.10).
    since = (now - timedelta(hours=LOOKBACK_HOURS)).strftime("%Y-%m-%dT%H:%M:%S")
    reader = JournalReader(project_path)
    loop_events = list(reader.iter_events(kinds=_LOOP_KINDS, since_ts=since))
    current = next((e for e in reversed(loop_events) if e.kind == "loop/started"), None)
    if current is None:
        # A long-lived loop's start may already be outside the watch window.
        current = next(
            (e for e in reversed(loop_events) if e.kind == "loop/heartbeat"), None
        )
    if current is None:
        return False
    pid = _pid_of(current.payload)
    if pid is None:
        return False
    marker = Path(project_path) / ".spec-editor" / "loop_down.json"
    last = next(
        (
            e
            for e in reversed(loop_events)
            if e.kind == "loop/heartbeat"
            and _pid_of(e.payload) == pid
            and e.seq >= current.seq
        ),
        current,
    )
    down = next(
        (
            e
            for e in reversed(loop_events)
            if e.kind == "loop/down" and _pid_of(e.payload) == pid
        ),
        None,
    )
    beat_at = datetime.fromisoformat(last.ts.replace("Z", "+00:00"))
    stale = now - beat_at >= timedelta(seconds=interval * MISSED_BEATS)
    if down is not None:
        if last.kind == "loop/heartbeat" and last.seq > down.seq and not stale:
            if not any(
                e.kind == "loop/up" and _pid_of(e.payload) == pid and e.seq > down.seq
                for e in loop_events
            ):
                JournalWriter(project_path).append(
                    "loop/up", {"pid": pid}, elements=["COM-941"]
                )
            marker.unlink(missing_ok=True)
        return False
    if not stale and pid_alive(pid):
        marker.unlink(missing_ok=True)
        return False

    owned: dict[str, Any] = {}
    for e in reader.iter_events(
        kinds=("run/start", "run/gates", "run/end", "run/aborted"), since_ts=since
    ):
        if not e.run_id:
            continue
        if e.kind == "run/start" and e.payload.get("loop_pid") == pid:
            owned[e.run_id] = e
        elif e.kind == "run/gates":
            # The agent reported done and the run reached its gates (COM-2328):
            # spare it, its gates resume and the agent work is not redone.
            owned.pop(e.run_id, None)
        elif e.kind in ("run/end", "run/aborted"):
            owned.pop(e.run_id, None)

    writer = JournalWriter(project_path)
    writer.append(
        "loop/down", {"pid": pid, "missed_beats": MISSED_BEATS}, elements=["COM-941"]
    )
    for run_id, start in owned.items():
        carried = {
            key: start.payload[key]
            for key in ("task_id", "attempt", "plan_id", "role", "coding_mode")
            if key in start.payload
        }
        writer.append(
            "run/aborted",
            {**carried, "reason": "loop_down", "outcome": "failed", "loop_pid": pid},
            run_id=run_id,
            parent_run_id=start.parent_run_id,
            agent=start.agent,
            elements=list(start.elements),
        )
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"pid": pid, "ts": now.isoformat()}), encoding="utf-8")
    return True


@implements("MOD-011.detect_loop_down", "COM-941", "REQ-215")
def start_loop_down_watch(
    project_path: str | Path,
    *,
    interval: float = HEARTBEAT_INTERVAL_SECONDS,
    poll: float | None = None,
    detect: Callable[..., bool] | None = None,
) -> Callable[[], None]:
    """Run :func:`detect_loop_down` on a daemon thread; return the stop handle.
    Calling it ends the thread, and no further ``loop/down`` is emitted.




    """
    stop = threading.Event()
    check = detect or detect_loop_down
    wait = poll if poll is not None else max(interval / 2, 0.01)

    def _watch() -> None:
        while not stop.wait(wait):
            try:
                if not stop.is_set():
                    check(project_path, interval=interval)
            except Exception:
                pass

    thread = threading.Thread(target=_watch, name="loop-down-watch", daemon=True)
    thread.start()

    def _stop() -> None:
        stop.set()
        if thread is not threading.current_thread():
            thread.join()

    return _stop
