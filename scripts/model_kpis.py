#!/usr/bin/env python3
"""Read-only KPI report comparing coding models from the unified journal (with legacy events.db fallback).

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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.tracing import implements

_LEARNING_KPI_KINDS = [
    "learning/rule-created",
    "learning/rule-injected",
    "learning/rollback",
    "learning/paused",
    "delegation/skill-choice",
    "skill/trial-started",
    "skill/trial-result",
    "skill/pinned-to-role",
    "skill/replay-verified",
    "run/start",
    "llm/call-finished",
    "run/end",
    "task/verify",
    "task/failed",
]

_SEVEN_DAYS_S = 7 * 86400.0
_OVERHEAD_GUARDRAIL_PCT = 5.0
_MICRO_SOURCE_CHAR_THRESHOLD = 150
_HYGIENE_REF_ATTR_KEYS = (
    "target",
    "targets",
    "context",
    "context_refs",
    "element_id",
    "element_ids",
    "component",
    "module",
    "file",
    "path",
    "refs",
    "references",
)
_HYGIENE_DELIVERY_REL_TYPES = frozenset(
    {
        "implemented_by",
        "delivered_by",
        "resolved_by",
        "covers",
        "verified_by",
        "realized_by",
    }
)
_HYGIENE_NON_FAILURE_CATEGORIES = frozenset({"", "pass", "ok", "none"})
_HYGIENE_NOISE_DUP_MARKERS = ("noise", "duplicate", "dup")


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
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return None


def _iter_kpi_events(
    project_path: Path, lookback_iso: str
) -> list[tuple[str, dict]]:
    """Read coding KPI events from the unified journal or legacy runtime/events.db."""
    repo_root = Path(__file__).resolve().parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from src.journal.reader import JournalReader
    from src.journal.store import is_unified_store

    if is_unified_store(project_path):
        events = JournalReader(project_path).iter_events(
            kinds=["run/start", "llm/call-finished", "run/end", "task/verify"],
            since_ts=lookback_iso,
        )
        return [
            (
                str(e.ts or ""),
                {
                    "kind": e.kind,
                    "agent": e.agent,
                    "run_id": e.run_id,
                    "payload": e.payload or {},
                },
            )
            for e in events
        ]

    db_path = project_path / "runtime" / "events.db"
    if not db_path.is_file():
        return []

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

    parsed: list[tuple[str, dict]] = []
    for _seq, ts, raw_data in rows:
        try:
            ev = json.loads(raw_data)
        except Exception:
            continue
        parsed.append((str(ts or ""), ev))
    return parsed


def collect_model_kpis(
    project_path: Path,
    *,
    since_hours: float = 24.0,
) -> list[dict]:
    """Aggregate per-model coding KPIs from the unified journal or legacy ``runtime/events.db``."""
    cutoff_dt = datetime.now(UTC) - timedelta(hours=since_hours)
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%S")
    lookback_iso = (cutoff_dt - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")

    events = _iter_kpi_events(project_path, lookback_iso)
    if not events:
        return []

    # Track per-(task_id, seq) attempt lifecycle for coding role.
    active_starts: dict[str, dict] = {}
    closed_runs: set[str] = set()
    finished_attempts: list[dict] = []
    verdicts_by_task_attempt: dict[tuple[str, int], str] = {}
    latest_verdict_by_task: dict[str, str] = {}
    last_call_by_run: dict[str, dict] = {}

    for ts, ev in events:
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


@implements("COM-3166")
def collect_learning_loop_kpis(
    project_path: Path,
    *,
    since_hours: float = 24.0,
) -> dict:
    """Compute Learning Loop Liveness and Impact KPIs from the unified journal."""
    from src.journal.reader import JournalReader
    from src.journal.store import is_unified_store

    if not is_unified_store(project_path):
        return {
            "since_hours": since_hours,
            "rule_captures": 0,
            "rule_injections": 0,
            "coding_runs": 0,
            "injection_rate_pct": None,
            "skill_used_runs": 0,
            "skill_utilization_rate_pct": None,
            "rollback_count": 0,
            "pause_count": 0,
            "tracked_rules_count": 0,
            "repeat_failure_count": 0,
            "repeat_failure_recurrence_rate_pct": None,
            "first_pass_ver_treatment_pct": None,
            "first_pass_ver_holdout_pct": None,
            "verified_elements": 0,
            "avg_retries_per_verified_element": None,
            "avg_tokens_per_verified_element": None,
            "reflection_tokens": 0,
            "total_conveyor_tokens": 0,
            "learning_overhead_ratio_pct": None,
            "overhead_within_guardrail": None,
            "avg_prompt_bloat_bytes": None,
        }

    cutoff_dt = datetime.now(UTC) - timedelta(hours=since_hours)
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%S")
    lookback_iso = (cutoff_dt - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")

    events = list(
        JournalReader(project_path).iter_events(
            kinds=_LEARNING_KPI_KINDS,
            since_ts=lookback_iso,
        )
    )

    rule_captures = 0
    rule_injections = 0
    coding_runs = 0
    skill_used_keys: set[str] = set()
    rollback_count = 0
    pause_count = 0

    rules_created: list[tuple[str, float]] = []
    recurred_rules: set[int] = set()
    failure_events: list[tuple[str, float]] = []

    treatment_tasks: set[str] = set()
    holdout_tasks: set[str] = set()
    prompt_bloat_bytes: list[int] = []

    treatment_fp_total = 0
    treatment_fp_ok = 0
    holdout_fp_total = 0
    holdout_fp_ok = 0

    verified_element_retries: dict[str, int] = {}
    verified_element_tasks: dict[str, str] = {}
    tokens_by_element: dict[str, int] = {}
    tokens_by_task: dict[str, int] = {}
    reflection_tokens = 0
    total_conveyor_tokens = 0

    skill_kinds = {
        "delegation/skill-choice",
        "skill/trial-started",
        "skill/trial-result",
        "skill/pinned-to-role",
        "skill/replay-verified",
    }

    for ev in events:
        ts_str = str(ev.ts or "")
        ts_num = _parse_ts(ts_str)
        in_window = ts_str >= cutoff_iso
        kind = ev.kind or ""
        agent = ev.agent or ""
        run_id = str(ev.run_id or "")
        payload = ev.payload or {}
        task_id = str(payload.get("task_id") or run_id or "")

        if kind == "learning/rule-created":
            if in_window:
                rule_captures += 1
            sig = str(payload.get("failure_signature") or payload.get("signature") or "")
            if sig and ts_num is not None:
                rules_created.append((sig, ts_num))
            continue

        if not in_window:
            continue

        if kind == "learning/rule-injected":
            rule_injections += 1
            cohort = str(payload.get("cohort") or payload.get("group") or "treatment").lower()
            if task_id:
                if cohort == "holdout":
                    holdout_tasks.add(task_id)
                else:
                    treatment_tasks.add(task_id)
            bloat = payload.get("prompt_bloat_bytes")
            if bloat is None:
                bloat = payload.get("bloat_bytes")
            if bloat is None:
                bloat = payload.get("bytes")
            if isinstance(bloat, (int, float)):
                prompt_bloat_bytes.append(int(bloat))
        elif kind == "learning/rollback":
            rollback_count += 1
        elif kind == "learning/paused":
            pause_count += 1
        elif kind in skill_kinds:
            key = run_id or task_id
            if key:
                skill_used_keys.add(key)
        elif kind == "run/end" and agent == "coding":
            coding_runs += 1
        elif kind == "llm/call-finished":
            tokens = int(payload.get("prompt_tokens") or 0) + int(
                payload.get("completion_tokens") or 0
            )
            total_conveyor_tokens += tokens
            role = str(payload.get("role") or agent or "")
            if role == "reflection" or agent == "reflection":
                reflection_tokens += tokens
            el_id = str(payload.get("element_id") or payload.get("element") or "")
            if el_id:
                tokens_by_element[el_id] = tokens_by_element.get(el_id, 0) + tokens
            if task_id:
                tokens_by_task[task_id] = tokens_by_task.get(task_id, 0) + tokens
        elif kind == "task/failed":
            sig = str(payload.get("failure_signature") or payload.get("signature") or "")
            if sig and ts_num is not None:
                failure_events.append((sig, ts_num))
        elif kind == "task/verify":
            verdict = str(payload.get("verdict") or "")
            attempt = int(payload.get("attempt") or 1)
            el_id = str(
                payload.get("element_id")
                or payload.get("element")
                or task_id
            )
            if verdict == "fail":
                sig = str(payload.get("failure_signature") or payload.get("signature") or "")
                if sig and ts_num is not None:
                    failure_events.append((sig, ts_num))
            if attempt == 1 and verdict in {"pass", "fail"}:
                cohort = str(payload.get("cohort") or payload.get("group") or "").lower()
                if not cohort:
                    if task_id in holdout_tasks:
                        cohort = "holdout"
                    elif task_id in treatment_tasks:
                        cohort = "treatment"
                if cohort == "holdout":
                    holdout_fp_total += 1
                    if verdict == "pass":
                        holdout_fp_ok += 1
                elif cohort == "treatment":
                    treatment_fp_total += 1
                    if verdict == "pass":
                        treatment_fp_ok += 1
            if verdict == "pass" and el_id:
                retries = max(attempt - 1, 0)
                prev = verified_element_retries.get(el_id)
                if prev is None or retries > prev:
                    verified_element_retries[el_id] = retries
                if task_id:
                    verified_element_tasks[el_id] = task_id

    for idx, (r_sig, r_ts) in enumerate(rules_created):
        for f_sig, f_ts in failure_events:
            if f_sig == r_sig and 0.0 <= (f_ts - r_ts) <= _SEVEN_DAYS_S:
                recurred_rules.add(idx)
                break

    tracked_rules_count = len(rules_created)
    repeat_failure_count = len(recurred_rules)
    repeat_failure_recurrence_rate_pct = (
        round(100.0 * repeat_failure_count / tracked_rules_count, 1)
        if tracked_rules_count
        else None
    )

    injection_rate_pct = (
        round(100.0 * rule_injections / coding_runs, 1) if coding_runs else None
    )
    skill_used_runs = len(skill_used_keys)
    skill_utilization_rate_pct = (
        round(100.0 * skill_used_runs / coding_runs, 1) if coding_runs else None
    )
    first_pass_ver_treatment_pct = (
        round(100.0 * treatment_fp_ok / treatment_fp_total, 1)
        if treatment_fp_total
        else None
    )
    first_pass_ver_holdout_pct = (
        round(100.0 * holdout_fp_ok / holdout_fp_total, 1)
        if holdout_fp_total
        else None
    )

    verified_elements = len(verified_element_retries)
    avg_retries_per_verified_element = (
        round(sum(verified_element_retries.values()) / verified_elements, 2)
        if verified_elements
        else None
    )
    if verified_elements:
        el_token_sum = 0
        matched_any = False
        for el_id in verified_element_retries:
            t_id = verified_element_tasks.get(el_id, el_id)
            tok = tokens_by_element.get(el_id) or tokens_by_task.get(t_id)
            if tok is not None:
                el_token_sum += tok
                matched_any = True
        if matched_any:
            avg_tokens_per_verified_element = round(el_token_sum / verified_elements)
        elif total_conveyor_tokens:
            avg_tokens_per_verified_element = round(
                total_conveyor_tokens / verified_elements
            )
        else:
            avg_tokens_per_verified_element = None
    else:
        avg_tokens_per_verified_element = None

    learning_overhead_ratio_pct = (
        round(100.0 * reflection_tokens / total_conveyor_tokens, 2)
        if total_conveyor_tokens
        else None
    )
    overhead_within_guardrail = (
        learning_overhead_ratio_pct < _OVERHEAD_GUARDRAIL_PCT
        if learning_overhead_ratio_pct is not None
        else None
    )
    avg_prompt_bloat_bytes = (
        round(sum(prompt_bloat_bytes) / len(prompt_bloat_bytes), 1)
        if prompt_bloat_bytes
        else None
    )

    return {
        "since_hours": since_hours,
        "rule_captures": rule_captures,
        "rule_injections": rule_injections,
        "coding_runs": coding_runs,
        "injection_rate_pct": injection_rate_pct,
        "skill_used_runs": skill_used_runs,
        "skill_utilization_rate_pct": skill_utilization_rate_pct,
        "rollback_count": rollback_count,
        "pause_count": pause_count,
        "tracked_rules_count": tracked_rules_count,
        "repeat_failure_count": repeat_failure_count,
        "repeat_failure_recurrence_rate_pct": repeat_failure_recurrence_rate_pct,
        "first_pass_ver_treatment_pct": first_pass_ver_treatment_pct,
        "first_pass_ver_holdout_pct": first_pass_ver_holdout_pct,
        "verified_elements": verified_elements,
        "avg_retries_per_verified_element": avg_retries_per_verified_element,
        "avg_tokens_per_verified_element": avg_tokens_per_verified_element,
        "reflection_tokens": reflection_tokens,
        "total_conveyor_tokens": total_conveyor_tokens,
        "learning_overhead_ratio_pct": learning_overhead_ratio_pct,
        "overhead_within_guardrail": overhead_within_guardrail,
        "avg_prompt_bloat_bytes": avg_prompt_bloat_bytes,
    }


@implements("COM-3166")
def format_learning_loop_table(metrics: dict) -> str:
    """Format Learning Loop Liveness and Impact KPIs as a Markdown table."""

    def _pct(val: float | None) -> str:
        return f"{val}%" if val is not None else "-"

    def _num(val: int | float | None) -> str:
        return f"{val:,}" if val is not None else "-"

    overhead_status = "-"
    if metrics.get("overhead_within_guardrail") is True:
        overhead_status = "ok (< 5%)"
    elif metrics.get("overhead_within_guardrail") is False:
        overhead_status = "exceeds guardrail (>= 5%)"

    rows = [
        ("Liveness", "Rule captures (learning/rule-created)", str(metrics.get("rule_captures", 0)), "-"),
        (
            "Liveness",
            "Injection rate (learning/rule-injected)",
            _pct(metrics.get("injection_rate_pct")),
            f"{metrics.get('rule_injections', 0)}/{metrics.get('coding_runs', 0)}",
        ),
        (
            "Liveness",
            "Skill utilization rate",
            _pct(metrics.get("skill_utilization_rate_pct")),
            f"{metrics.get('skill_used_runs', 0)}/{metrics.get('coding_runs', 0)}",
        ),
        (
            "Liveness",
            "Rollbacks / pauses",
            f"{metrics.get('rollback_count', 0)} / {metrics.get('pause_count', 0)}",
            "-",
        ),
        (
            "Impact",
            "Repeat-failure recurrence (7d)",
            _pct(metrics.get("repeat_failure_recurrence_rate_pct")),
            f"{metrics.get('repeat_failure_count', 0)}/{metrics.get('tracked_rules_count', 0)}",
        ),
        ("Impact", "1st-pass ver% (treatment)", _pct(metrics.get("first_pass_ver_treatment_pct")), "-"),
        ("Impact", "1st-pass ver% (holdout)", _pct(metrics.get("first_pass_ver_holdout_pct")), "-"),
        (
            "Impact",
            "Avg retries / verified element",
            _num(metrics.get("avg_retries_per_verified_element")),
            f"n={metrics.get('verified_elements', 0)}",
        ),
        (
            "Impact",
            "Avg tokens / verified element",
            _num(metrics.get("avg_tokens_per_verified_element")),
            f"n={metrics.get('verified_elements', 0)}",
        ),
        (
            "Impact",
            "Learning overhead ratio",
            _pct(metrics.get("learning_overhead_ratio_pct")),
            overhead_status,
        ),
        (
            "Impact",
            "Avg prompt-bloat bytes",
            _num(metrics.get("avg_prompt_bloat_bytes")),
            "-",
        ),
    ]
    lines = [
        "group | metric | value | note",
        "--- | --- | --- | ---",
    ]
    for group, name, val, note in rows:
        lines.append(f"{group} | {name} | {val} | {note}")
    return "\n".join(lines)


def _element_in_window(el, cutoff_ts: float, storage) -> bool:
    attrs = getattr(el, "attributes", None) or {}
    for key in ("created_at", "timestamp", "updated_at", "deprecated_at", "date"):
        ts_val = _parse_ts(str(attrs.get(key) or ""))
        if ts_val is not None:
            return ts_val >= cutoff_ts
    rel_path = (getattr(storage, "_index", None) or {}).get(getattr(el, "id", ""))
    if rel_path is not None:
        full_path = Path(storage._aspects_path) / rel_path
        try:
            return full_path.stat().st_mtime >= cutoff_ts
        except OSError:
            return False
    return True


def _source_has_target_or_context_ref(el) -> bool:
    if getattr(el, "parent", None):
        return True
    if getattr(el, "derived_from", None) or getattr(el, "covered_by", None):
        return True
    relationships = getattr(el, "relationships", None) or {}
    if any(bool(entries) for entries in relationships.values()):
        return True
    provenance = getattr(el, "provenance", None)
    if provenance is not None:
        if (
            getattr(provenance, "source", "")
            or getattr(provenance, "sources", None)
            or getattr(provenance, "symbol", "")
        ):
            return True
    attrs = getattr(el, "attributes", None) or {}
    for key in _HYGIENE_REF_ATTR_KEYS:
        val = attrs.get(key)
        if val:
            return True
    return False


def _source_is_owner_deprecated_noise_or_dup(el) -> bool:
    raw_status = getattr(el, "status", "")
    status = str(getattr(raw_status, "value", raw_status) or "").lower()
    if status != "deprecated":
        return False
    if getattr(el, "covered_by", None):
        return False
    relationships = getattr(el, "relationships", None) or {}
    if any(
        rel_type in _HYGIENE_DELIVERY_REL_TYPES and bool(entries)
        for rel_type, entries in relationships.items()
    ):
        return False
    attrs = getattr(el, "attributes", None) or {}
    if attrs.get("delivered") or attrs.get("implemented"):
        return False

    tags = [str(t).lower() for t in (getattr(el, "tags", None) or [])]
    reason_parts = [
        str(attrs.get(k) or "").lower()
        for k in ("deprecation_reason", "reason", "resolution", "close_reason", "disposition")
    ]
    combined = " ".join(tags + reason_parts)
    return any(marker in combined for marker in _HYGIENE_NOISE_DUP_MARKERS)


def _iter_attribution_events(
    project_path: Path, lookback_iso: str
) -> list[tuple[str, dict]]:
    """Read task/attributed events from the unified journal or legacy runtime/events.db."""
    from src.journal.reader import JournalReader
    from src.journal.store import is_unified_store

    if is_unified_store(project_path):
        events = JournalReader(project_path).iter_events(
            kinds=["task/attributed"],
            since_ts=lookback_iso,
        )
        return [
            (
                str(e.ts or ""),
                {
                    "kind": e.kind,
                    "agent": e.agent,
                    "run_id": e.run_id,
                    "payload": e.payload or {},
                },
            )
            for e in events
        ]

    db_path = project_path / "runtime" / "events.db"
    if not db_path.is_file():
        return []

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

    parsed: list[tuple[str, dict]] = []
    for _seq, ts, raw_data in rows:
        try:
            ev = json.loads(raw_data)
        except Exception:
            continue
        if ev.get("kind") == "task/attributed":
            parsed.append((str(ts or ""), ev))
    return parsed


@implements("COM-3171")
def collect_hygiene_kpis(
    project_path: Path,
    *,
    since_hours: float = 24.0,
) -> dict:
    """Compute Backlog & Spec Hygiene KPIs over the requested time window."""
    from src.storage.filesystem import FilesystemStorage

    cutoff_dt = datetime.now(UTC) - timedelta(hours=since_hours)
    cutoff_ts = cutoff_dt.timestamp()
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%S")
    lookback_iso = (cutoff_dt - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")

    storage = FilesystemStorage(project_path)
    recent_sources = 0
    micro_sources = 0
    owner_deprecated_sources = 0

    for summary in storage.list_aspect("sources"):
        try:
            el = storage.read_element(summary.id)
        except KeyError:
            continue
        if not _element_in_window(el, cutoff_ts, storage):
            continue
        recent_sources += 1
        body = (getattr(el, "content", None) or "").strip()
        if len(body) < _MICRO_SOURCE_CHAR_THRESHOLD or not _source_has_target_or_context_ref(el):
            micro_sources += 1
        if _source_is_owner_deprecated_noise_or_dup(el):
            owner_deprecated_sources += 1

    total_attributed_failures = 0
    brief_spec_failures = 0
    for ts, ev in _iter_attribution_events(project_path, lookback_iso):
        if str(ts or "") < cutoff_iso:
            continue
        payload = ev.get("payload") or {}
        verdict = str(payload.get("verdict") or "").lower()
        outcome = str(payload.get("outcome") or "").lower()
        category = str(payload.get("category") or "").lower()
        if verdict == "pass" or outcome == "pass" or category in _HYGIENE_NON_FAILURE_CATEGORIES:
            continue
        total_attributed_failures += 1
        if category == "brief_spec":
            brief_spec_failures += 1

    micro_source_ratio = (
        round(100.0 * micro_sources / recent_sources, 1) if recent_sources else None
    )
    brief_spec_rework_rate = (
        round(100.0 * brief_spec_failures / total_attributed_failures, 1)
        if total_attributed_failures
        else None
    )
    owner_deprecation_rate = (
        round(100.0 * owner_deprecated_sources / recent_sources, 1)
        if recent_sources
        else None
    )

    return {
        "since_hours": since_hours,
        "recent_sources": recent_sources,
        "micro_sources": micro_sources,
        "micro_source_ratio": micro_source_ratio,
        "owner_deprecated_sources": owner_deprecated_sources,
        "owner_deprecation_rate": owner_deprecation_rate,
        "total_attributed_failures": total_attributed_failures,
        "brief_spec_failures": brief_spec_failures,
        "brief_spec_rework_rate": brief_spec_rework_rate,
    }


@implements("COM-3171")
def format_hygiene_table(metrics: dict) -> str:
    """Format Backlog & Spec Hygiene KPIs as a Markdown table."""

    def _pct(val: float | None) -> str:
        return f"{val}%" if val is not None else "-"

    rows = [
        (
            "Backlog",
            "Micro-source ratio (<150 chars or missing refs)",
            _pct(metrics.get("micro_source_ratio")),
            f"{metrics.get('micro_sources', 0)}/{metrics.get('recent_sources', 0)}",
        ),
        (
            "Spec",
            "brief_spec rework rate",
            _pct(metrics.get("brief_spec_rework_rate")),
            f"{metrics.get('brief_spec_failures', 0)}/{metrics.get('total_attributed_failures', 0)}",
        ),
        (
            "Backlog",
            "Owner deprecation rate (noise/duplicate, no delivery)",
            _pct(metrics.get("owner_deprecation_rate")),
            f"{metrics.get('owner_deprecated_sources', 0)}/{metrics.get('recent_sources', 0)}",
        ),
    ]
    lines = [
        "group | metric | value | note",
        "--- | --- | --- | ---",
    ]
    for group, name, val, note in rows:
        lines.append(f"{group} | {name} | {val} | {note}")
    return "\n".join(lines)


def _iter_trace_closure_events(
    project_path: Path, lookback_iso: str
) -> list[tuple[str, dict[str, Any]]]:
    """Read trace-closure events from the unified journal or legacy runtime/events.db."""
    from src.journal.reader import JournalReader
    from src.journal.store import is_unified_store

    target_kinds = ["trace/evidence-attached", "ops/stall-trace-captured"]
    if is_unified_store(project_path):
        events = JournalReader(project_path).iter_events(
            kinds=target_kinds,
            since_ts=lookback_iso,
        )
        return [
            (
                str(e.ts or ""),
                {
                    "kind": e.kind,
                    "agent": e.agent,
                    "run_id": e.run_id,
                    "payload": e.payload or {},
                },
            )
            for e in events
        ]

    db_path = project_path / "runtime" / "events.db"
    if not db_path.is_file():
        return []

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

    parsed: list[tuple[str, dict[str, Any]]] = []
    for _seq, ts, raw_data in rows:
        try:
            ev = json.loads(raw_data)
        except Exception:
            continue
        if ev.get("kind") in target_kinds:
            parsed.append((str(ts or ""), ev))
    return parsed


def _is_stall_trace_task(
    path: Path,
    data: dict[str, Any],
    captured_task_ids: set[str],
) -> bool:
    task_id = str(data.get("task_id") or data.get("id") or path.stem)
    if task_id in captured_task_ids or task_id.startswith("sre-stall-"):
        return True
    payload = data.get("payload")
    payload_dict = payload if isinstance(payload, dict) else {}
    kind = str(data.get("kind") or payload_dict.get("kind") or "")
    source_kind = str(data.get("source_kind") or payload_dict.get("source_kind") or "")
    return kind == "stall_trace" or source_kind == "ops/stall-trace-captured"


def _count_sre_stall_trace_backlog(
    project_path: Path,
    captured_task_ids: set[str],
) -> dict[str, int]:
    sre_dir = project_path / "tasks" / "sre"
    pending = 0
    completed = 0
    seen_pending: set[str] = set()
    seen_completed: set[str] = set()

    for subdir_name, bucket in (
        ("pending", "pending"),
        ("in_progress", "pending"),
        ("done", "completed"),
        ("closed", "completed"),
    ):
        subdir = sre_dir / subdir_name
        if not subdir.is_dir():
            continue
        for entry in sorted(subdir.glob("*.json")):
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            if not _is_stall_trace_task(entry, data, captured_task_ids):
                continue
            task_id = str(data.get("task_id") or data.get("id") or entry.stem)
            if bucket == "pending":
                if task_id not in seen_pending:
                    seen_pending.add(task_id)
                    pending += 1
            else:
                if task_id not in seen_completed:
                    seen_completed.add(task_id)
                    completed += 1

    return {
        "pending": pending,
        "completed": completed,
        "total": pending + completed,
    }


@implements("COM-3178")
def collect_trace_closure_kpis(
    project_path: Path,
    *,
    since_hours: float = 24.0,
) -> dict[str, Any]:
    """Compute read-only trace-till-debug evidence and SRE stall-trace closure KPIs."""
    from src.storage.filesystem import FilesystemStorage

    cutoff_dt = datetime.now(UTC) - timedelta(hours=since_hours)
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%S")
    lookback_iso = (cutoff_dt - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")

    eligible_bugs = 0
    bugs_with_trace_evidence = 0

    if (project_path / "methodology.yaml").is_file():
        storage = FilesystemStorage(project_path)
        for summary in storage.list_aspect("sources"):
            if not summary.id.startswith("SRC-BUG-"):
                continue
            try:
                el = storage.read_element(summary.id)
            except KeyError:
                continue
            raw_status = getattr(el, "status", "")
            status = str(getattr(raw_status, "value", raw_status) or "").lower()
            attrs = getattr(el, "attributes", None) or {}
            reproduced = bool(attrs.get("reproduced"))
            if status == "deprecated" and not reproduced:
                continue
            eligible_bugs += 1
            trace_ev = attrs.get("trace_evidence")
            operations = (
                trace_ev.get("operations") if isinstance(trace_ev, dict) else None
            )
            if isinstance(operations, list) and len(operations) > 0:
                bugs_with_trace_evidence += 1

    trace_evidence_attachment_rate = (
        round(100.0 * bugs_with_trace_evidence / eligible_bugs, 1)
        if eligible_bugs
        else None
    )

    trace_evidence_attached_events = 0
    captured_task_ids: set[str] = set()
    for ts, ev in _iter_trace_closure_events(project_path, lookback_iso):
        kind = ev.get("kind") or ""
        payload = ev.get("payload") or {}
        if kind == "ops/stall-trace-captured":
            task_id = str(payload.get("task_id") or "")
            if task_id:
                captured_task_ids.add(task_id)
        elif kind == "trace/evidence-attached" and str(ts or "") >= cutoff_iso:
            trace_evidence_attached_events += 1

    sre_stall_trace_backlog = _count_sre_stall_trace_backlog(
        project_path, captured_task_ids
    )

    return {
        "since_hours": since_hours,
        "eligible_bugs": eligible_bugs,
        "bugs_with_trace_evidence": bugs_with_trace_evidence,
        "trace_evidence_attachment_rate": trace_evidence_attachment_rate,
        "trace_evidence_attached_events": trace_evidence_attached_events,
        "sre_stall_trace_backlog": sre_stall_trace_backlog,
    }


@implements("COM-3178")
def format_trace_closure_table(metrics: dict[str, Any]) -> str:
    """Format trace-till-debug and SRE stall-trace closure KPIs as a Markdown table."""

    def _pct(val: float | None) -> str:
        return f"{val}%" if val is not None else "-"

    backlog = metrics.get("sre_stall_trace_backlog") or {}
    pending = backlog.get("pending", 0)
    completed = backlog.get("completed", 0)
    total = backlog.get("total", pending + completed)
    since_hours = metrics.get("since_hours", 24.0)

    rows = [
        (
            "Trace",
            "Evidence attachment rate (SRC-BUG-*)",
            _pct(metrics.get("trace_evidence_attachment_rate")),
            f"{metrics.get('bugs_with_trace_evidence', 0)}/{metrics.get('eligible_bugs', 0)}",
        ),
        (
            "Trace",
            "Evidence attached events (trace/evidence-attached)",
            str(metrics.get("trace_evidence_attached_events", 0)),
            f"last {since_hours:g}h",
        ),
        (
            "SRE",
            "Stall-trace backlog (pending / completed)",
            f"{pending} / {completed}",
            f"total={total}",
        ),
    ]
    lines = [
        "group | metric | value | note",
        "--- | --- | --- | ---",
    ]
    for group, name, val, note in rows:
        lines.append(f"{group} | {name} | {val} | {note}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-model coding KPI summary from events.db")
    parser.add_argument("--project-path", default=".", help="Project root (default: .)")
    parser.add_argument("--since-hours", type=float, default=24.0, help="Lookback window in hours (default: 24)")
    parser.add_argument("--json", action="store_true", help="Print JSON output instead of Markdown table")
    args = parser.parse_args(argv)

    project = Path(args.project_path).resolve()
    rows = collect_model_kpis(project, since_hours=args.since_hours)
    learning_loop = collect_learning_loop_kpis(project, since_hours=args.since_hours)
    hygiene = collect_hygiene_kpis(project, since_hours=args.since_hours)
    trace_closure = collect_trace_closure_kpis(project, since_hours=args.since_hours)
    if args.json:
        print(
            json.dumps(
                {
                    "since_hours": args.since_hours,
                    "models": rows,
                    "learning_loop": learning_loop,
                    "hygiene": hygiene,
                    "trace_closure": trace_closure,
                },
                indent=2,
            )
        )
    else:
        print(f"Coding model KPIs (last {args.since_hours:g}h, project={project}):\n")
        print(_format_table(rows))
        print(f"\nLearning Loop KPIs (last {args.since_hours:g}h):\n")
        print(format_learning_loop_table(learning_loop))
        print(f"\nBacklog & Spec Hygiene KPIs (last {args.since_hours:g}h):\n")
        print(format_hygiene_table(hygiene))
        print(f"\nTrace-Till-Debug & SRE Closure KPIs (last {args.since_hours:g}h):\n")
        print(format_trace_closure_table(trace_closure))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
