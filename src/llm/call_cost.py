"""What one gateway call cost, priced from the model registry."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.providers import model_registry_service
from src.providers.base import LLMUsage
from src.providers.pricing import PriceTable
from src.tracing import implements, implements_module

implements_module("COM-1991")


@implements("COM-1991")
def price_call_cost(
    response: Any, model: str | None, project_path: str | Path | None = None
) -> float | None:
    """``cost_usd`` of one call: the registry price of ``model`` times the
    call's tokens by kind.

    A provider-reported cost above 0 wins. Otherwise a priced model with token
    usage is priced from the registry; no price, no usage or an unpriceable
    usage is ``None`` (unavailable, distinguishable from 0), never ``0``.


    """
    reported = getattr(response, "cost_usd", None)
    if reported:
        return float(reported)
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    try:
        return PriceTable.load(project_path).estimate_cost(model, usage)
    except Exception:
        return None


@implements("COM-2337")
def equivalent_cost(
    model: str | None,
    fields: dict[str, Any],
    project_path: str | Path | None = None,
    effort: str | None = None,
) -> float | None:
    """The call's tokens priced at the list price of ``model``.

    Unlike :func:`price_call_cost` a provider-reported ``cost_usd`` plays no
    part: a subscription call that paid 0.0 still has a comparable price.
    When ``effort`` is supplied and declared on the model's registry record,
    its effort multiplier scales the list price. ``None`` (not 0) when the
    model has no list price, the call has no usage or the usage cannot be
    priced.


    """
    prompt = fields.get("prompt_tokens")
    completion = fields.get("completion_tokens")
    if prompt is None and completion is None:
        return None
    try:
        usage = LLMUsage(
            prompt_tokens=prompt or 0,
            completion_tokens=completion or 0,
            cache_read_tokens=fields.get("cache_read_tokens") or 0,
            cache_write_tokens=fields.get("cache_write_tokens") or 0,
        )
        base = PriceTable.load(project_path).estimate_cost(model, usage)
        if base is None:
            return None
        effort_level = effort.strip() if isinstance(effort, str) else ""
        if effort_level:
            registry = model_registry_service.registry_service(project_path).snapshot()
            record = registry.canonical(model)
            if record is not None and record.supports_effort(effort_level):
                return base * record.effort_multiplier(effort_level)
        return base
    except Exception:
        return None
