"""Per role x tool usage of the MCP tools, next to tokens and $.

Counts two kinds of records into the same role x tool figures: the
``mcp/tool_called`` events of the dispatcher and the tool calls the coding
provider recorded into the coder/tester transcripts under
``logs/llm-runs/<role>/``. Tokens and $ come from the ``llm/call-finished``
events (per window) and from the ``run_log`` of ``task/done|failed`` events
(per task). A figure that is not available is ``None``, never 0.


"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from src.journal.reader import JournalReader
from src.tracing import implements, implements_module

implements_module("COM-1048")


TOOL_CALLED = "mcp/tool_called"
_TRANSCRIPT_ROLES = ("coder", "tester")
_TOP_ELEMENTS = 10


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(pct * (len(ordered) - 1)))]


def _parse_ts(ts: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def _in_window(ts: Any, since: str, until: str | None) -> bool:
    moment, lo = _parse_ts(ts), _parse_ts(since)
    if moment is None or lo is None:
        return False
    hi = _parse_ts(until) if until else None
    return moment >= lo and (hi is None or moment < hi)


def _transcript_records(project_path: Path, since: str, until: str | None):
    """Tool calls the coding provider wrote into coder/tester transcripts."""
    for role in _TRANSCRIPT_ROLES:
        for path in sorted((project_path / "logs" / "llm-runs" / role).glob("*.jsonl")):
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict) or not _in_window(
                    rec.get("ts"), since, until
                ):
                    continue
                base = {
                    "role": rec.get("role") or role,
                    "run_id": rec.get("run_id") or path.stem,
                    "task_id": rec.get("task_id") or "",
                }
                if rec.get("kind") == "tool":
                    yield {
                        **base,
                        "tool": rec.get("tool") or "",
                        "duration_ms": rec.get("duration_ms") or None,
                        "ok": rec.get("ok", True),
                        "element": None,
                        "kind": None,
                    }
                elif rec.get("tool_use"):
                    # A tool_use block of a coder/tester CLI session (COM-1050).
                    yield {
                        **base,
                        "tool": rec["tool_use"],
                        "duration_ms": None,
                        "ok": True,
                        "element": None,
                        "kind": None,
                    }
                else:
                    for call in rec.get("tool_calls") or []:
                        if isinstance(call, dict) and call.get("name"):
                            yield {
                                **base,
                                "tool": call["name"],
                                "duration_ms": None,
                                "ok": call.get("result") != "error",
                                "element": call.get("element_id"),
                                "kind": None,
                            }


@implements("COM-1048")
def tool_usage(
    project_path: str | Path, *, since: str, until: str | None = None
) -> dict[str, Any]:
    """Calls per role x tool for ``[since, until)``, per window and per task."""
    project = Path(project_path)
    records: list[dict[str, Any]] = []
    tokens: dict[str, int | None] = {}
    cost: dict[str, float | None] = {}
    task_cost: dict[str, dict[str, Any]] = {}
    top_reads: Counter[str] = Counter()

    def add(table: dict, key: str, value: Any) -> None:
        if value is None:
            table.setdefault(key, None)
        else:
            table[key] = (table.get(key) or 0) + value

    try:
        events = JournalReader(project).iter_events(since_ts=since, until_ts=until)
        for ev in events:
            p = ev.payload or {}
            if ev.kind == TOOL_CALLED:
                records.append(
                    {
                        "role": p.get("role") or ev.agent or "",
                        "tool": p.get("tool") or "",
                        "task_id": p.get("task_id") or "",
                        "run_id": p.get("run_id") or ev.run_id or "",
                        "duration_ms": p.get("duration_ms"),
                        "ok": p.get("ok", True),
                        "kind": p.get("kind"),
                        "element": ev.elements[0] if ev.elements else None,
                    }
                )
            elif ev.kind == "llm/call-finished":
                role = p.get("role") or ev.agent or ""
                toks = None
                if (
                    p.get("prompt_tokens") is not None
                    or p.get("completion_tokens") is not None
                ):
                    toks = (p.get("prompt_tokens") or 0) + (
                        p.get("completion_tokens") or 0
                    )
                add(tokens, role, toks)
                add(cost, role, p.get("cost_usd"))
            elif ev.kind in ("task/done", "task/failed"):
                log = p.get("run_log") or {}
                if not isinstance(log, dict):
                    continue
                tid = str(p.get("task_id") or ev.run_id or "")
                t = log.get("prompt_tokens"), log.get("completion_tokens")
                task_cost[tid] = {
                    "tokens": None if t == (None, None) else (t[0] or 0) + (t[1] or 0),
                    "cost_usd": log.get("total_cost_usd"),
                    "confirmed": ev.kind == "task/done",
                }
    except Exception:  # no journal yet -> empty, not an error
        pass
    records.extend(_transcript_records(project, since, until))

    pairs: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        pairs[(rec["role"], rec["tool"])].append(rec)
        if rec.get("kind") == "read" and rec.get("element"):
            top_reads[rec["element"]] += 1

    def figures(recs: list[dict[str, Any]]) -> dict[str, Any]:
        durs = [
            float(r["duration_ms"]) for r in recs if r.get("duration_ms") is not None
        ]
        known = [r for r in recs if r.get("kind") in ("read", "write")]
        reads = sum(1 for r in known if r["kind"] == "read")
        return {
            "calls": len(recs),
            "errors": sum(1 for r in recs if not r.get("ok", True)),
            "p50_ms": _percentile(durs, 0.5),
            "p95_ms": _percentile(durs, 0.95),
            "read_share": reads / len(known) if known else None,
            "write_share": (len(known) - reads) / len(known) if known else None,
        }

    rows = [{"role": r, "tool": t, **figures(v)} for (r, t), v in sorted(pairs.items())]
    by_role: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_role[rec["role"]].append(rec)
    roles = [
        {
            "role": role,
            **figures(recs),
            "tokens": tokens.get(role),
            "cost_usd": cost.get(role),
        }
        for role, recs in sorted(by_role.items())
    ]
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        if rec.get("task_id"):
            by_task[rec["task_id"]].append(rec)
    tasks = []
    for tid, recs in sorted(by_task.items()):
        fig = figures(recs)
        spent = task_cost.get(tid, {})
        tasks.append(
            {
                "task_id": tid,
                "calls": fig["calls"],
                "reads": sum(1 for r in recs if r.get("kind") == "read"),
                "tokens": spent.get("tokens"),
                "cost_usd": spent.get("cost_usd"),
                "confirmed": spent.get("confirmed"),
            }
        )
    return {
        "since": since,
        "until": until,
        "total_calls": len(records),
        "tools": rows,
        "roles": roles,
        "tasks": tasks,
        "top_elements": [
            {"element": e, "reads": n} for e, n in top_reads.most_common(_TOP_ELEMENTS)
        ],
    }
