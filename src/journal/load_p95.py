"""p95 of the tools a time x media screen calls at load, over a time window.

Reads the ``mcp/tool_called`` events of one project's journal and reports the
95th percentile of ``duration_ms`` for economy_get, pool_records_get,
agent_health, inbox, list_all_elements and run_metrics. A tool with no call in the window reports ``None``,
never 0. Used by the release check, which runs it on blue and on the candidate.


"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.journal.reader import JournalReader
from src.journal.tool_usage import TOOL_CALLED, _percentile
from src.tracing import implements_module

implements_module("REQ-099")


LOAD_TOOLS = (
    "economy_get",
    "pool_records_get",
    "agent_health",
    "inbox",
    "list_all_elements",
    "run_metrics",
)
WINDOW_MINUTES = 30
BUDGET_MS = 2000.0


def load_tool_p95(
    project_path: str | Path,
    *,
    now: datetime | None = None,
    window_minutes: int = WINDOW_MINUTES,
) -> dict[str, Any]:
    """``{tool: {calls, p95_ms, ok}}`` for the load tools over the last window."""
    end = now or datetime.now(UTC)
    since = (end - timedelta(minutes=window_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    until = end.strftime("%Y-%m-%dT%H:%M:%SZ")
    durations: dict[str, list[float]] = {tool: [] for tool in LOAD_TOOLS}
    for ev in JournalReader(Path(project_path)).iter_events(
        since_ts=since, until_ts=until
    ):
        payload = ev.payload or {}
        tool = payload.get("tool")
        if (
            ev.kind == TOOL_CALLED
            and tool in durations
            and payload.get("duration_ms") is not None
        ):
            durations[tool].append(float(payload["duration_ms"]))
    out: dict[str, Any] = {}
    for tool, values in durations.items():
        p95 = _percentile(values, 0.95)
        out[tool] = {
            "calls": len(values),
            "p95_ms": p95,
            "ok": p95 is None or p95 <= BUDGET_MS,
        }
    return out
