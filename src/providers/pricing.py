"""Model price table for LLM cost estimation (``agent_stats.cost_usd``).

TUNABLE, LIST PRICES, NOT BILLING TRUTH — see ``data/llm_prices.yaml``'s own
header comment. This module only turns (model id, :class:`LLMUsage`) into a
best-effort USD estimate for trace/dashboard purposes; it is never a source
of truth for actual billing.

Precedence (lowest to highest):
  1. bundled ``data/llm_prices.yaml`` defaults
  2. project ``local.yaml: llm_prices: {...}`` override
  3. the calling agent's own resolved ``LLMRoute.price`` (passed to
     :meth:`PriceTable.load` as ``route=``)
"""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel

from src.config._data_path import data_path
from src.providers.base import LLMUsage

if TYPE_CHECKING:
    from src.agents.registry import LLMRoute


class ModelPrice(BaseModel):
    """USD price per 1,000,000 tokens for one model (or glob pattern)."""

    input_per_m: float
    output_per_m: float
    cache_read_per_m: float | None = None


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    """Best-effort YAML->dict load; never raises, "" on any problem."""
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


class PriceTable:
    """Model-id/glob -> :class:`ModelPrice`, with fnmatch lookup and a
    ``"default"`` fallback entry.

    See the module docstring for the merge precedence :meth:`load` applies.
    """

    def __init__(
        self,
        entries: dict[str, ModelPrice],
        route_price: tuple[str, ModelPrice] | None = None,
    ) -> None:
        self._entries = dict(entries)
        # A specific (model_id, price) pair from the calling agent's own
        # LLMRoute.price — checked before any glob in `_entries` (see
        # entry_for). Exact-match only: it overrides pricing for exactly
        # the route's own model, not a family of models.
        self._route_price = route_price

    # -- construction -----------------------------------------------------

    @classmethod
    def load(
        cls,
        project_path: str | Path | None = None,
        *,
        route: LLMRoute | None = None,
    ) -> PriceTable:
        """Build the merged table for one project (and, optionally, one
        resolved agent ``route``).

        Never raises — any malformed source (bundled file, project
        override, or route price) is skipped rather than propagated, so a
        broken price table can never break cost estimation callers; it
        just falls back to fewer/no entries (see :meth:`estimate_cost`'s
        own ``None``-on-no-entry contract).
        """
        merged: dict[str, dict[str, Any]] = dict(
            _load_yaml_dict(data_path("llm_prices.yaml"))
        )

        if project_path is not None:
            local_yaml = Path(project_path) / "local.yaml"
            overrides = _load_yaml_dict(local_yaml).get("llm_prices")
            if isinstance(overrides, dict):
                for key, price_raw in overrides.items():
                    if isinstance(price_raw, dict):
                        merged[key] = {**merged.get(key, {}), **price_raw}

        entries: dict[str, ModelPrice] = {}
        for key, raw in merged.items():
            if not isinstance(raw, dict):
                continue
            try:
                entries[str(key)] = ModelPrice(**raw)
            except Exception:
                continue

        route_price: tuple[str, ModelPrice] | None = None
        route_price_raw = getattr(route, "price", None) if route is not None else None
        if isinstance(route_price_raw, dict):
            try:
                route_price = (route.model, ModelPrice(**route_price_raw))
            except Exception:
                route_price = None

        return cls(entries, route_price)

    # -- lookup -------------------------------------------------------------

    def entry_for(self, model: str | None) -> ModelPrice | None:
        """Resolve the price entry for ``model``.

        Order: the route's own price override (exact match only) -> the
        first glob in the merged table that matches ``model`` (tried both
        as given and, if it contains a ``"<provider>/"`` prefix, with that
        prefix stripped) -> the table's ``"default"`` entry -> ``None``.
        """
        if model:
            if self._route_price is not None and self._route_price[0] == model:
                return self._route_price[1]

            candidates = [model]
            if "/" in model:
                candidates.append(model.split("/", 1)[1])

            for key, price in self._entries.items():
                if key == "default":
                    continue
                if any(fnmatch.fnmatch(candidate, key) for candidate in candidates):
                    return price

        return self._entries.get("default")

    def estimate_cost(self, model: str | None, usage: LLMUsage) -> float | None:
        """USD cost estimate for one LLM call's ``usage``.

        ``None`` only when no entry — model-specific or ``"default"`` —
        could be resolved (i.e. the table has no ``"default"`` and
        ``model`` matched nothing).

        Cache-read tokens are priced at ``cache_read_per_m`` when the
        matched entry defines one, else at the plain ``input_per_m`` rate.
        ``usage.prompt_tokens`` is assumed to already include
        ``cache_read_tokens`` (true for every provider shape
        ``src.providers.litellm_provider.extract_usage`` supports), so the
        non-cached portion billed at ``input_per_m`` is
        ``prompt_tokens - cache_read_tokens``.
        """
        entry = self.entry_for(model)
        if entry is None:
            return None

        cache_read = max(usage.cache_read_tokens, 0)
        prompt_billable = max(usage.prompt_tokens - cache_read, 0)
        cache_rate = (
            entry.cache_read_per_m
            if entry.cache_read_per_m is not None
            else entry.input_per_m
        )
        cost = (
            prompt_billable * entry.input_per_m
            + cache_read * cache_rate
            + max(usage.completion_tokens, 0) * entry.output_per_m
        )
        return cost / 1_000_000
