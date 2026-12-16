"""Anonymized first-run funnel and pipeline health summary from the project journal.

Computes a closed-field summary containing only timestamps, durations,
event-kind counts, view-id counts, sanitized error signatures, product
version, and OS/arch platform. No project text (titles, element content,
file paths, prompts, logins, or host names) ever enters the summary.
"""

from __future__ import annotations

import platform
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.journal.reader import JournalReader
from src.tracing import implements, implements_module

implements_module("COM-3077")


INIT_STEP_KINDS: frozenset[str] = frozenset(
    {
        "funnel/init-completed",
        "first_run/init",
        "first_run/init-completed",
    }
)

MCP_CONNECTED_STEP_KINDS: frozenset[str] = frozenset(
    {
        "funnel/mcp-connected",
        "first_run/mcp-connected",
        "mcp/client-connected",
    }
)

POOL_CHECKED_STEP_KINDS: frozenset[str] = frozenset(
    {
        "funnel/pool-checked",
        "funnel/pool-accepted",
        "funnel/pool-refused",
        "first_run/pool-checked",
        "first_run/pool-accepted",
        "first_run/pool-refused",
    }
)

UI_VIEW_STEP_KINDS: frozenset[str] = frozenset(
    {
        "funnel/ui-view",
        "funnel/ui-view-opened",
        "first_run/ui-view",
        "first_run/ui-view-opened",
        "ui/view-opened",
    }
)

ERROR_SIGNATURE_KINDS: frozenset[str] = frozenset(
    {
        "error/signature",
        "funnel/error-signature",
        "runtime/error-signature",
        "error/unhandled",
    }
)

STALL_AND_FAILURE_KINDS: frozenset[str] = frozenset(
    {
        # Stalls
        "delivery/idle-pipeline-detected",
        "delivery/idle-pipeline-unresolved",
        "delivery/environment-stall-requeued",
        "delivery/blocked-element-unresolved",
        "delivery/plan-parked",
        "delivery/wave-blocked",
        "delivery/stale-runs",
        "delivery/ack-missing",
        "engine/stalled-plan-resumed",
        "plan/stall-remedy",
        "run/loop_stopped",
        "loop/down",
        "provider/rate_limited",
        "provider/surge_trip",
        "provider/pause_extended",
        "pool/account-unusable",
        # Failures
        "task/failed",
        "run/aborted",
        "loop/start-failed",
        "plugins/load-failed",
        "run/transcript-write-failed",
        "duty/action-failed",
        "delivery/task-not-implemented",
        "delivery/task-preflight-refused",
        "delivery/task-launch-escalated",
        "delivery/failed-task-remedy-exhausted",
        "delivery/failed-task-next-action-missing",
        "delivery/analysis-retries-exhausted",
        "delivery/deploy-retries-exhausted",
        "delivery/deploy-incident-opened",
        "delivery/deploy-incident-escalated",
        "delivery/deploy-incident-paused",
        "delivery/budget-cap-reached",
        "delivery/budget-attempts-exhausted",
        "delivery/budget-escalated",
        "delivery/incident",
        "incident/cpu-degraded",
        "plan/transition-refused",
        "commit/blocked",
        "ops/verify-tree-cleanup-failed",
    }
)

_VIEW_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_PLATFORM_TOKEN_RE = re.compile(r"[^a-z0-9_]+")


def _parse_ts(ts: Any) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _format_ts(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _sanitize_view_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or not _VIEW_ID_RE.match(cleaned):
        return None
    return cleaned


def _sanitize_version(value: Any, fallback: str = "0.0.0") -> str:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned and _VERSION_RE.match(cleaned):
            return cleaned
    return fallback


def _product_version() -> str:
    try:
        from src import __version__
    except Exception:
        return "0.0.0"
    return _sanitize_version(__version__, fallback="0.0.0")


def _platform_id() -> str:
    os_name = _PLATFORM_TOKEN_RE.sub("", (platform.system() or "unknown").lower())
    arch = _PLATFORM_TOKEN_RE.sub("", (platform.machine() or "unknown").lower())
    return f"{os_name or 'unknown'}-{arch or 'unknown'}"


def _extract_error_signature(
    payload: dict[str, Any], default_version: str
) -> tuple[str, str, int, str] | None:
    exc_type = (
        payload.get("exception_type") or payload.get("exc_type") or payload.get("type")
    )
    module = payload.get("module") or payload.get("product_module")
    raw_line = payload.get("line") if "line" in payload else payload.get("lineno")
    raw_version = payload.get("version") or payload.get("product_version")

    if not isinstance(exc_type, str) or not _IDENT_RE.match(exc_type.strip()):
        return None
    if not isinstance(module, str) or not _IDENT_RE.match(module.strip()):
        return None
    if isinstance(raw_line, bool) or not isinstance(raw_line, int) or raw_line <= 0:
        return None

    version = _sanitize_version(raw_version, fallback=default_version)
    return (exc_type.strip(), module.strip(), raw_line, version)


def _merge_interval_seconds(intervals: list[tuple[datetime, datetime]]) -> float:
    if not intervals:
        return 0.0
    ordered = sorted(intervals, key=lambda pair: pair[0])
    total = 0.0
    cur_start, cur_end = ordered[0]
    for start, end in ordered[1:]:
        if start <= cur_end:
            if end > cur_end:
                cur_end = end
        else:
            total += (cur_end - cur_start).total_seconds()
            cur_start, cur_end = start, end
    total += (cur_end - cur_start).total_seconds()
    return total


def _is_first_confirmed_event(kind: str, payload: dict[str, Any]) -> bool:
    if kind == "status/transition":
        return str(payload.get("new_status") or "").strip().lower() == "confirmed"
    if kind == "element/changed":
        return str(payload.get("status") or "").strip().lower() == "confirmed"
    return False


@implements("COM-3077")
def funnel_summary(project_path: str | Path) -> dict[str, Any]:
    """Compute an anonymized first-run funnel and pipeline summary from the journal."""
    project = Path(project_path)
    version = _product_version()
    plat = _platform_id()

    step_dts: dict[str, datetime | None] = {
        "init_completed": None,
        "mcp_connected": None,
        "pool_checked": None,
        "ui_view_opened": None,
        "first_confirmed_element": None,
    }
    stalls_and_failures: Counter[str] = Counter()
    views: Counter[str] = Counter()
    error_counts: Counter[tuple[str, str, int, str]] = Counter()
    run_starts: dict[str, datetime] = {}
    run_intervals: list[tuple[datetime, datetime]] = []

    def record_step(step_name: str, dt: datetime | None) -> None:
        if dt is None:
            return
        prev = step_dts[step_name]
        if prev is None or dt < prev:
            step_dts[step_name] = dt

    try:
        events = JournalReader(project).iter_events()
        for ev in events:
            kind = ev.kind
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            dt = _parse_ts(ev.ts)

            if kind in INIT_STEP_KINDS:
                record_step("init_completed", dt)
            elif kind in MCP_CONNECTED_STEP_KINDS:
                record_step("mcp_connected", dt)
            elif kind in POOL_CHECKED_STEP_KINDS:
                record_step("pool_checked", dt)
            elif kind in UI_VIEW_STEP_KINDS:
                record_step("ui_view_opened", dt)
                view_id = _sanitize_view_id(
                    payload.get("view_id") or payload.get("view") or payload.get("mode")
                )
                if view_id is not None:
                    views[view_id] += 1
            elif _is_first_confirmed_event(kind, payload):
                record_step("first_confirmed_element", dt)

            if kind in ERROR_SIGNATURE_KINDS:
                sig = _extract_error_signature(payload, version)
                if sig is not None:
                    error_counts[sig] += 1

            if kind in STALL_AND_FAILURE_KINDS:
                stalls_and_failures[kind] += 1

            if kind == "run/start" and ev.run_id and dt is not None:
                run_starts.setdefault(ev.run_id, dt)
            elif kind in ("run/end", "run/aborted") and dt is not None:
                start_dt = run_starts.pop(ev.run_id, None) if ev.run_id else None
                if start_dt is not None and dt >= start_dt:
                    run_intervals.append((start_dt, dt))
                else:
                    dur_s: float | None = None
                    raw_s = payload.get("duration_s")
                    raw_ms = payload.get("duration_ms")
                    if (
                        isinstance(raw_s, (int, float))
                        and not isinstance(raw_s, bool)
                        and raw_s > 0
                    ):
                        dur_s = float(raw_s)
                    elif (
                        isinstance(raw_ms, (int, float))
                        and not isinstance(raw_ms, bool)
                        and raw_ms > 0
                    ):
                        dur_s = float(raw_ms) / 1000.0
                    if dur_s is not None:
                        run_intervals.append((dt - timedelta(seconds=dur_s), dt))
    except Exception:
        # Project without a journal yet -> empty summary, not an error.
        pass

    pipeline_hours = round(_merge_interval_seconds(run_intervals) / 3600.0, 4)

    error_signatures = [
        {
            "exception_type": exc_type,
            "module": module,
            "line": line,
            "version": ver,
            "count": count,
        }
        for (exc_type, module, line, ver), count in sorted(error_counts.items())
    ]

    return {
        "steps": {
            key: (_format_ts(dt) if dt is not None else None)
            for key, dt in step_dts.items()
        },
        "pipeline_hours": pipeline_hours,
        "stalls_and_failures": dict(sorted(stalls_and_failures.items())),
        "views": dict(sorted(views.items())),
        "error_signatures": error_signatures,
        "version": version,
        "platform": plat,
    }


@implements("COM-3077")
def format_funnel_summary(summary: dict[str, Any]) -> str:
    """Format an anonymized funnel summary for human-readable CLI output."""
    lines: list[str] = [
        "Funnel summary",
        f"  version: {summary['version']}",
        f"  platform: {summary['platform']}",
        f"  pipeline_hours: {summary['pipeline_hours']}",
        "First-run steps:",
    ]
    for step, ts in summary["steps"].items():
        lines.append(f"  {step}: {ts or '-'}")

    lines.append("Stalls and failures:")
    if summary["stalls_and_failures"]:
        for kind, count in summary["stalls_and_failures"].items():
            lines.append(f"  {kind}: {count}")
    else:
        lines.append("  none")

    lines.append("Views:")
    if summary["views"]:
        for view_id, count in summary["views"].items():
            lines.append(f"  {view_id}: {count}")
    else:
        lines.append("  none")

    lines.append("Error signatures:")
    if summary["error_signatures"]:
        for sig in summary["error_signatures"]:
            lines.append(
                f"  {sig['exception_type']} @ {sig['module']}:{sig['line']} "
                f"(v{sig['version']}) x{sig['count']}"
            )
    else:
        lines.append("  none")

    return "\n".join(lines)
