"""One helper to journal an LLM call made outside ``BaseAgent``.

``BaseAgent.run`` journals every call it makes (``src/agents/base.py``), but
some core flows (e.g. the methodology generator) and some plugin-owned ones
call ``provider.complete()`` directly — until 1.2.x those calls (and their
cost) never reached the journal. Payload keys mirror ``BaseAgent`` so
``agent_stats``/``run_tree`` fold them the same way; the provider's own
``cost_usd`` (e.g. Claude Code's ``total_cost_usd``) wins over the price-table
estimate when present.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.agents.role_alias import fold_role
from src.providers.model_registry_service import canonical_model_id
from src.tracing import emit_op_event, implements


@implements("COM-639")
def response_cost_usd(
    response: Any, model_name: str | None, project_path: str | Path | None = None
) -> float:
    """``response.cost_usd`` when the provider reported it, else the cost policy.

    The estimate is the ``provider_selection`` point's (COM-639); without a
    plugin the core does no cost accounting and answers ``0.0``.


    """
    reported = getattr(response, "cost_usd", None)
    if reported is not None:
        return float(reported)
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0.0
    try:
        from src.extensions.registry import get_extension

        return float(
            get_extension("provider_selection").estimate_cost(
                model_name, usage, project_path
            )
            or 0.0
        )
    except Exception:
        return 0.0


def _sum_metric(values: list[Any]) -> int | float | None:
    """Sum of the reported values; ``None`` (not 0) when none was reported."""
    reported = [v for v in values if v is not None]
    return sum(reported) if reported else None


def _in_run(event: Any, run_id: str, start: str | None, end: str | None) -> bool:
    if run_id in (event.run_id, event.parent_run_id):
        return True
    if event.run_id:
        return False
    return bool(start and end and start <= event.ts <= end)


def _call_cache_tokens(call: dict[str, Any]) -> int | float | None:
    direct = call.get("cache_tokens")
    if direct is not None:
        return direct
    parts = [call.get("cache_read_tokens"), call.get("cache_write_tokens")]
    reported = [v for v in parts if v is not None]
    return sum(reported) if reported else None


def _call_effective_cost(call: dict[str, Any]) -> int | float | None:
    direct = call.get("cost_usd")
    if direct is not None:
        return direct
    return call.get("equivalent_cost_usd")


@implements("COM-699", "COM-736", note="an ack reads only the hot window.")
def attach_run_log(
    project_path: str | Path | None,
    payload: dict[str, Any],
    *,
    task_id: str,
    run_id: str,
    run_start: str | None = None,
    run_end: str | None = None,
) -> dict[str, Any]:
    """Return ``payload`` with a ``run_log`` block for a ``task/done|failed`` event.

    Totals are the sum of the ``llm/call-finished`` events of this task's own
    run: a call belongs to it when its ``run_id`` or ``parent_run_id`` (the
    worker's run) is ``run_id`` or, lacking
    a ``run_id``, its ``ts`` lies within ``run_start``..``run_end``. Calls of
    another run never count, even with the same task id. A run with no calls gets a zero-call block; a
    metric no call reported stays ``None``. An existing ``run_log`` keeps
    its extra keys (usage, tool_calls, ...); the totals win when there are
    calls, and the provider's own values stand when none was journalled.


    """
    from src.journal.reader import JournalReader, hot_window_since

    calls: list[dict[str, Any]] = []
    if project_path:
        try:
            calls = [
                e.payload
                for e in JournalReader(project_path).iter_events(
                    kinds=["llm/call-finished"],
                    since_ts=hot_window_since(project_path=project_path),
                )
                if _in_run(e, run_id, run_start, run_end)
            ]
        except Exception:  # a journal read failure must not lose the event
            calls = []
    raw_existing = payload.get("run_log")
    existing = dict(raw_existing) if isinstance(raw_existing, dict) else {}
    last = calls[-1] if calls else {}
    prompt_tokens = _sum_metric([c.get("prompt_tokens") for c in calls])
    completion_tokens = _sum_metric([c.get("completion_tokens") for c in calls])
    cache_read_tokens = _sum_metric([c.get("cache_read_tokens") for c in calls])
    cache_write_tokens = _sum_metric([c.get("cache_write_tokens") for c in calls])
    cache_tokens = _sum_metric([_call_cache_tokens(c) for c in calls])
    equivalent_cost_usd = _sum_metric([c.get("equivalent_cost_usd") for c in calls])
    total_cost_usd = _sum_metric([_call_effective_cost(c) for c in calls])
    totals: dict[str, Any] = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cache_tokens": cache_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "total_cost_usd": total_cost_usd,
        "equivalent_cost_usd": equivalent_cost_usd,
        "num_turns": len(calls),
        "model": last.get("model"),
        "effort": last.get("effort"),
        "account_id": last.get("account_id"),
    }
    usage_totals = {
        k: v
        for k, v in (
            ("prompt_tokens", prompt_tokens),
            ("completion_tokens", completion_tokens),
            ("cache_tokens", cache_tokens),
            ("cache_read_tokens", cache_read_tokens),
            ("cache_write_tokens", cache_write_tokens),
        )
        if v is not None
    }
    if calls and usage_totals and not existing.get("usage"):
        totals["usage"] = usage_totals
    block = {**existing, **totals} if calls else {**totals, **existing}
    return {**payload, "run_log": block}


@implements("COM-699", "ENT-008")
def emit_llm_call(
    project_path: str | Path,
    *,
    agent: str,
    provider: Any,
    response: Any,
    duration_ms: int,
    status: str = "ok",
    elements: list[str] | None = None,
) -> float:
    """Journal ``llm/call-finished`` for a direct ``provider.complete()`` call.

    Returns the cost that was recorded. Never raises (a journal failure must
    not break the caller's work).


    """
    try:
        raw_model = getattr(provider, "model", None) or getattr(
            provider, "_model", None
        )
        model_name = canonical_model_id(
            raw_model,
            project_path,
            provider=getattr(provider, "provider_key", None)
            or getattr(provider, "PROVIDER_KEY", None),
        )
        usage = getattr(response, "usage", None)
        cost = response_cost_usd(response, model_name, project_path)
        from src.llm.call_cost import equivalent_cost

        effort = getattr(provider, "effort", None)
        equivalent = equivalent_cost(
            model_name,
            {
                key: getattr(usage, key, None)
                for key in (
                    "prompt_tokens",
                    "completion_tokens",
                    "cache_read_tokens",
                    "cache_write_tokens",
                )
            },
            project_path,
            effort=effort,
        )
        emit_op_event(
            "llm/call-finished",
            "info",
            "llm/call-finished",
            {
                "model": model_name,
                "effort": effort,
                "role": fold_role(agent),
                "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
                "cache_read_tokens": getattr(usage, "cache_read_tokens", 0) or 0,
                "cache_write_tokens": getattr(usage, "cache_write_tokens", 0) or 0,
                "cost_usd": cost,
                "equivalent_cost_usd": equivalent,
                "duration_ms": int(duration_ms),
                "status": status,
                "has_tool_calls": False,
                "attempt": 1,
            },
            project_path=str(project_path),
            agent=agent,
            elements=elements or [],
            element_id="COM-699",
            delivery=True,
            operation="llm/call-finished",
            outcome="ok",
        )
        return cost
    except Exception:
        return 0.0


@implements("COM-2340")
def usage_by_element(project_path: str | Path) -> dict[str, dict[str, Any]]:
    """Tokens, cost and call time per element from ``llm/call-finished`` events.

    ``{element: {"tokens", "cost_usd", "time_s"}}``; a metric no call reported
    is ``None``, never 0. ``cost_usd`` is the recorded (equivalent) cost.


    """
    from src.journal.reader import JournalReader

    acc: dict[str, list[dict[str, Any]]] = {}
    for e in JournalReader(project_path).iter_events(kinds=["llm/call-finished"]):
        for el in e.elements or []:
            acc.setdefault(el, []).append(e.payload or {})
    out: dict[str, dict[str, Any]] = {}
    for el, calls in acc.items():
        tokens = [
            None
            if c.get("prompt_tokens") is None and c.get("completion_tokens") is None
            else (c.get("prompt_tokens") or 0) + (c.get("completion_tokens") or 0)
            for c in calls
        ]
        ms = _sum_metric([c.get("duration_ms") for c in calls])
        out[el] = {
            "tokens": _sum_metric(tokens),
            "cost_usd": _sum_metric([c.get("cost_usd") for c in calls]),
            "time_s": None if ms is None else round(ms / 1000, 1),
        }
    return out


@implements("COM-2338")
def usage_sums(
    project_path: str | Path,
    *,
    source: str | None = None,
    element: str | None = None,
) -> dict[str, Any]:
    """Tokens and equivalent cost of a source or an element, summed per task,
    plan, element and source from the ``llm/call-finished`` events.

    Every call counts: analysis, verify and failed attempts alike. A call
    belongs to the element or source when the event lists it, or carries the
    source as ``source_id``. A metric no call reported is ``None``, not 0.


    """
    from src.journal.reader import JournalReader

    if bool(source) == bool(element):
        raise ValueError("exactly one of source or element is required")
    wanted = source or element
    calls: list[tuple[list[str], dict[str, Any]]] = []
    for e in JournalReader(project_path).iter_events(kinds=["llm/call-finished"]):
        payload = e.payload or {}
        els = list(e.elements or [])
        if wanted in els or (source and payload.get("source_id") == source):
            calls.append((els, payload))

    def fold(group: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "calls": len(group),
            "prompt_tokens": _sum_metric([c.get("prompt_tokens") for c in group]),
            "completion_tokens": _sum_metric(
                [c.get("completion_tokens") for c in group]
            ),
            "cache_tokens": _sum_metric([c.get("cache_tokens") for c in group]),
            "cost_usd": _sum_metric([c.get("cost_usd") for c in group]),
            "equivalent_cost_usd": _sum_metric(
                [c.get("equivalent_cost_usd") for c in group]
            ),
        }

    def grouped(keys_of: Any) -> dict[str, dict[str, Any]]:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for els, payload in calls:
            for key in keys_of(els, payload):
                buckets.setdefault(key, []).append(payload)
        return {k: fold(v) for k, v in sorted(buckets.items())}

    def field(name: str) -> Any:
        return lambda _els, p: [str(p[name])] if p.get(name) else []

    return {
        "source": source,
        "element": element,
        "total": fold([p for _, p in calls]),
        "per_task": grouped(field("task_id")),
        "per_plan": grouped(field("plan_id")),
        "per_element": grouped(lambda els, _p: els),
        "per_source": grouped(field("source_id")),
    }


def sum_usage(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum usage blocks key by key; ``None`` when no part reported the key."""
    return {
        k: _sum_metric([p.get(k) for p in parts])
        for k in ("tokens", "cost_usd", "time_s")
    }
