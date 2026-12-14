#!/usr/bin/env python3
"""Read-only KPI report comparing coding models from runtime/events.db.

Measures per-(provider, model) coding performance over a time window:
- runs, coder_ok, coder_ok_pct
- verified_tasks, verified_passed, task_success_pct
- fresh_prompt_tokens, cache_read_tokens, completion_tokens, total_tokens, avg_tokens_per_run
- metered_cost_usd, effective_cost_usd, cost_per_ok_run_usd
- p50_duration_s, p90_duration_s

Usage::

    .venv/bin/python scripts/model_kpis.py --since-hours 24
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path


@dataclass
class _ModelStats:
    provider: str
    model: str
    runs: int = 0
    coder_ok: int = 0
    verified_tasks: int = 0
    verified_passed: int = 0
    prompt_tokens: int = 0
    cache_read_tokens: int = 0
    completion_tokens: int = 0
    metered_cost_usd: float = 0.0
    effective_cost_usd: float = 0.0
    durations_s: list[float] = field(default_factory=list)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * pct
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _parse_ts(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def collect_model_kpis(
    project_path: Path,
    *,
    since_hours: float = 24.0,
) -> list[dict]:
    """Aggregate per-model coding KPIs from ``runtime/events.db``."""
    db_path = project_path / "runtime" / "events.db"
    if not db_path.is_file():
        return []

    cutoff_dt = datetime.now(UTC) - timedelta(hours=since_hours)
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%S")
    lookback_iso = (cutoff_dt - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = list(
            conn.execute(
                "SELECT seq, ts, data FROM journal_events WHERE ts >= ? ORDER BY seq ASC",
                (lookback_iso,),
            )
        )
    finally:
        conn.close()

    # Track per-(task_id, seq) attempt lifecycle for coding role.
    active_starts: dict[str, dict] = {}
    closed_runs: set[str] = set()
    finished_attempts: list[dict] = []
    verdicts_by_task_attempt: dict[tuple[str, int], str] = {}
    latest_verdict_by_task: dict[str, str] = {}
    last_call_by_run: dict[str, dict] = {}

    for _seq, ts, raw_data in rows:
        try:
            ev = json.loads(raw_data)
        except Exception:
            continue
        kind = ev.get("kind") or ""
        payload = ev.get("payload") or {}
        agent = ev.get("agent") or ""
        run_id = str(ev.get("run_id") or payload.get("run_id") or "")
        task_id = str(payload.get("task_id") or run_id or "")

        if kind == "run/start" and agent == "coding":
            key = run_id or task_id
            closed_runs.discard(key)
            active_starts[key] = {
                "task_id": task_id,
                "run_id": run_id,
                "attempt": int(payload.get("attempt") or 1),
                "provider": str(payload.get("provider") or ""),
                "model": str(payload.get("model") or ""),
                "start_ts": _parse_ts(ts),
                "call": None,
            }
        elif kind == "llm/call-finished" and (
            payload.get("role") == "coding" or agent == "coding"
        ):
            call_info = {
                "provider": str(payload.get("provider") or ""),
                "model": str(payload.get("model") or ""),
                "attempt": int(payload.get("attempt") or 1),
                "prompt_tokens": int(payload.get("prompt_tokens") or 0),
                "cache_read_tokens": int(payload.get("cache_read_tokens") or 0),
                "completion_tokens": int(payload.get("completion_tokens") or 0),
                "cost_usd": payload.get("cost_usd"),
                "equivalent_cost_usd": payload.get("equivalent_cost_usd"),
                "duration_ms": payload.get("duration_ms"),
            }
            key = run_id or task_id
            last_call_by_run[key] = call_info
            if key in active_starts:
                active_starts[key]["call"] = call_info
        elif kind == "run/end" and agent == "coding":
            key = run_id or task_id
            start_rec = active_starts.pop(key, None)
            if start_rec is None and key in closed_runs:
                # Skip duplicate terminal run/end events (e.g. post-completion cancel on restart).
                continue
            closed_runs.add(key)
            call_info = (start_rec or {}).get("call") or last_call_by_run.pop(key, None)
            if str(ts or "") < cutoff_iso:
                continue

            provider = str(
                (call_info or {}).get("provider")
                or (start_rec or {}).get("provider")
                or payload.get("provider")
                or ""
            )
            model = str(
                (call_info or {}).get("model")
                or (start_rec or {}).get("model")
                or payload.get("model")
                or ""
            )
            if not provider or not model:
                err_text = str(payload.get("error") or "")
                if "account pool" in err_text or "unusable or parked" in err_text:
                    provider = provider or "pre-call"
                    model = model or "no_pool_account"
                else:
                    provider = provider or "pre-call"
                    model = model or "unattributed"
            attempt = int(
                (start_rec or {}).get("attempt")
                or (call_info or {}).get("attempt")
                or payload.get("attempt")
                or 1
            )
            duration_s: float | None = None
            if call_info and isinstance(call_info.get("duration_ms"), (int, float)):
                duration_s = float(call_info["duration_ms"]) / 1000.0
            elif start_rec and start_rec.get("start_ts") is not None:
                end_ts = _parse_ts(ts)
                if end_ts is not None:
                    duration_s = max(0.0, end_ts - start_rec["start_ts"])

            finished_attempts.append(
                {
                    "task_id": task_id,
                    "attempt": attempt,
                    "provider": provider,
                    "model": model,
                    "status": str(payload.get("status") or ""),
                    "call": call_info,
                    "duration_s": duration_s,
                }
            )
        elif kind == "task/verify":
            v_task = str(payload.get("task_id") or "")
            v_attempt = int(payload.get("attempt") or 1)
            verdict = str(payload.get("verdict") or "")
            if v_task and verdict:
                verdicts_by_task_attempt[(v_task, v_attempt)] = verdict
                latest_verdict_by_task[v_task] = verdict

    stats_map: dict[tuple[str, str], _ModelStats] = {}
    for item in finished_attempts:
        key = (item["provider"], item["model"])
        st = stats_map.get(key)
        if st is None:
            st = _ModelStats(provider=item["provider"], model=item["model"])
            stats_map[key] = st
        st.runs += 1
        if item["status"] == "ok":
            st.coder_ok += 1
        if item["duration_s"] is not None:
            st.durations_s.append(float(item["duration_s"]))

        call = item["call"]
        if call is not None:
            st.prompt_tokens += int(call["prompt_tokens"])
            st.cache_read_tokens += int(call["cache_read_tokens"])
            st.completion_tokens += int(call["completion_tokens"])
            raw_cost = call.get("cost_usd")
            eq_cost = call.get("equivalent_cost_usd")
            if isinstance(raw_cost, (int, float)):
                st.metered_cost_usd += float(raw_cost)
                st.effective_cost_usd += float(raw_cost)
            elif isinstance(eq_cost, (int, float)):
                st.effective_cost_usd += float(eq_cost)

        t_id = item["task_id"]
        att = item["attempt"]
        verdict = verdicts_by_task_attempt.get((t_id, att)) or latest_verdict_by_task.get(t_id)
        if verdict:
            st.verified_tasks += 1
            if verdict == "pass":
                st.verified_passed += 1

    out: list[dict] = []
    for key in sorted(stats_map):
        st = stats_map[key]
        fresh_prompt = max(st.prompt_tokens - st.cache_read_tokens, 0)
        total_tokens = st.prompt_tokens + st.completion_tokens
        sorted_dur = sorted(st.durations_s)
        out.append(
            {
                "provider": st.provider,
                "model": st.model,
                "runs": st.runs,
                "coder_ok": st.coder_ok,
                "coder_ok_pct": round(100.0 * st.coder_ok / st.runs, 1) if st.runs else 0.0,
                "verified_tasks": st.verified_tasks,
                "verified_passed": st.verified_passed,
                "task_success_pct": (
                    round(100.0 * st.verified_passed / st.verified_tasks, 1)
                    if st.verified_tasks
                    else None
                ),
                "fresh_prompt_tokens": fresh_prompt,
                "cache_read_tokens": st.cache_read_tokens,
                "completion_tokens": st.completion_tokens,
                "total_tokens": total_tokens,
                "avg_tokens_per_run": round(total_tokens / st.runs) if st.runs else 0,
                "metered_cost_usd": round(st.metered_cost_usd, 4),
                "effective_cost_usd": round(st.effective_cost_usd, 4),
                "cost_per_ok_run_usd": (
                    round(st.effective_cost_usd / st.coder_ok, 4) if st.coder_ok else None
                ),
                "p50_duration_s": round(statistics.median(sorted_dur), 1) if sorted_dur else 0.0,
                "p90_duration_s": round(_percentile(sorted_dur, 0.90), 1) if sorted_dur else 0.0,
            }
        )
    return out


def _format_table(rows: list[dict]) -> str:
    if not rows:
        return "No coding runs found in the requested window."
    headers = [
        "provider",
        "model",
        "runs",
        "ok",
        "ok%",
        "ver_ok/tot",
        "ver%",
        "total_tok",
        "avg_tok",
        "metered$",
        "eff$",
        "eff$/ok",
        "p50s",
        "p90s",
    ]
    lines = [" | ".join(headers), " | ".join(["---"] * len(headers))]
    for r in rows:
        ver_str = f"{r['verified_passed']}/{r['verified_tasks']}" if r["verified_tasks"] else "-"
        ver_pct = f"{r['task_success_pct']}%" if r["task_success_pct"] is not None else "-"
        eff_ok = f"${r['cost_per_ok_run_usd']:.4f}" if r["cost_per_ok_run_usd"] is not None else "-"
        lines.append(
            " | ".join(
                [
                    r["provider"],
                    r["model"],
                    str(r["runs"]),
                    str(r["coder_ok"]),
                    f"{r['coder_ok_pct']}%",
                    ver_str,
                    ver_pct,
                    f"{r['total_tokens']:,}",
                    f"{r['avg_tokens_per_run']:,}",
                    f"${r['metered_cost_usd']:.4f}",
                    f"${r['effective_cost_usd']:.4f}",
                    eff_ok,
                    f"{r['p50_duration_s']}s",
                    f"{r['p90_duration_s']}s",
                ]
            )
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-model coding KPI summary from events.db")
    parser.add_argument("--project-path", default=".", help="Project root (default: .)")
    parser.add_argument("--since-hours", type=float, default=24.0, help="Lookback window in hours (default: 24)")
    parser.add_argument("--json", action="store_true", help="Print JSON output instead of Markdown table")
    args = parser.parse_args(argv)

    project = Path(args.project_path).resolve()
    rows = collect_model_kpis(project, since_hours=args.since_hours)
    if args.json:
        print(json.dumps({"since_hours": args.since_hours, "models": rows}, indent=2))
    else:
        print(f"Coding model KPIs (last {args.since_hours:g}h, project={project}):\n")
        print(_format_table(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
