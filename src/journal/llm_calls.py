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

from src.journal.context import emit as journal_emit


def response_cost_usd(response: Any, model_name: str | None) -> float:
    """``response.cost_usd`` when the provider reported it, else the price table."""
    reported = getattr(response, "cost_usd", None)
    if reported is not None:
        return float(reported)
    try:
        from src.providers.pricing import PriceTable

        usage = getattr(response, "usage", None)
        if usage is None:
            return 0.0
        return float(PriceTable.load().estimate_cost(model_name, usage) or 0.0)
    except Exception:
        return 0.0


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
        model_name = getattr(provider, "model", None) or getattr(provider, "_model", None)
        usage = getattr(response, "usage", None)
        cost = response_cost_usd(response, model_name)
        journal_emit(
            "llm/call-finished",
            {
                "model": model_name,
                "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
                "cache_read_tokens": getattr(usage, "cache_read_tokens", 0) or 0,
                "cache_write_tokens": getattr(usage, "cache_write_tokens", 0) or 0,
                "cost_usd": cost,
                "duration_ms": int(duration_ms),
                "status": status,
                "has_tool_calls": False,
                "attempt": 1,
            },
            project_path=str(project_path),
            agent=agent,
            elements=elements or [],
        )
        return cost
    except Exception:
        return 0.0
