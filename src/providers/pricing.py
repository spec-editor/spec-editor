"""What a call cost, priced from the one file that states a price.

Estimating ``agent_stats.cost_usd`` for traces and dashboards needs a rate
per token; the cost policy of the ``cycle`` plugin (COM-123) reads the same
rates to compare accounts with. Both used to read a price table of their own
(``data/llm_prices.yaml``, ``local.yaml: llm_prices:``, a per-agent
``llm.price:``), which made four places where a rate could be written and
three where it could go stale.

There is now one: the ``llm.models`` registry (ENT-008,
``config/llm.models.yaml``), read through
:class:`~model_router.ModelRegistryService`. This module only *looks a
model up in it*: it states no rate, carries no default and keeps no bundled
table, so a model the registry does not declare has no price here either —
:meth:`PriceTable.estimate_cost` answers ``None`` rather than inventing a
number, exactly as the registry's absence rule says it should.

The rates are the record's own, i.e. the model at multiplier 1. An effort
level scales them, and the scaling is applied where the effort is actually
known — :func:`model_router.cost.attempt_cost`, which prices one attempt
at the rung it ran on.


"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, model_validator

from src.providers import model_registry, model_registry_service
from src.providers.base import LLMUsage
from src.tracing import implements, implements_module

implements_module("ENT-008")


@implements("ENT-008")
class ModelPrice(BaseModel):
    """USD price per 1,000,000 tokens for one model, as the registry states it.

    The four rates ``llm.models`` declares: input and output (required),
    cache read and cache write (optional; a missing one is derived by the
    registry's own rule, FIE-036). Cache tokens are billed only at these
    cache rates, stated or derived, never at the input rate.


    """

    input_per_m: float
    output_per_m: float
    cache_read_per_m: float | None = None
    cache_write_per_m: float | None = None

    @model_validator(mode="before")
    @classmethod
    @implements("FIE-036")
    def _derive_cache_rates(cls, data: Any) -> Any:
        """Fill a missing cache rate the way the registry record does.

        The rule lives in the core registry's
        ``PricePerMillion._derive_cache_rates``.


        """
        return model_registry.PricePerMillion._derive_cache_rates(data)  # type: ignore[operator]

    @implements("ENT-008")
    def cost_of(self, usage: LLMUsage) -> float:
        """USD cost of one call's ``usage`` at this price.

        ``usage.prompt_tokens`` is assumed to already include the cache read
        and cache write tokens (true for every provider shape
        ``src.providers.litellm_provider.extract_usage`` supports), so those
        are taken out of it and billed at their own rates; the rest is input.
        Cache tokens with no cache rate (none stated, no registry rule to
        derive one) are unpriceable: :class:`ValueError`, never the input rate.


        """
        cache_read = max(usage.cache_read_tokens, 0)
        cache_write = max(usage.cache_write_tokens, 0)
        plain = max(usage.prompt_tokens - cache_read - cache_write, 0)
        for tokens, rate, name in (
            (cache_read, self.cache_read_per_m, "cache_read_per_m"),
            (cache_write, self.cache_write_per_m, "cache_write_per_m"),
        ):
            if tokens and rate is None:
                raise ValueError(f"{name} is unset: cache tokens cannot be priced")
        cost = (
            plain * self.input_per_m
            + cache_read * (self.cache_read_per_m or 0.0)
            + cache_write * (self.cache_write_per_m or 0.0)
            + max(usage.completion_tokens, 0) * self.output_per_m
        )
        return cost / 1_000_000


class PriceTable:
    """The registry's prices, keyed the several ways callers spell a model.

    Built by :meth:`load` from ``config/llm.models.yaml``: one entry per
    record under its registry id, under the provider's own model id and
    under its declared tier aliases and provider-qualified names, because a
    caller may hold any of them. There is no ``"default"`` — an
    unknown model is unpriced, not cheap.
    """

    def __init__(self, entries: dict[str, ModelPrice]) -> None:
        self._entries = dict(entries)

    # -- construction -----------------------------------------------------

    @classmethod
    @implements("ENT-008", note="use the registry's name precedence for prices too.")
    def load(cls, project_path: str | Path | None = None) -> PriceTable:
        """The prices ``project_path``'s registry declares right now.

        Never raises: a project with no registry (or one that does not
        parse) has no prices here, and every lookup answers ``None`` — cost
        estimation is a reader of the configuration, so it must not be the
        thing that fails on a broken one. The router itself does fail on it,
        loudly, before any money is spent.
        """
        entries: dict[str, ModelPrice] = {}
        try:
            registry = model_registry_service.registry_service(project_path).snapshot()
        except (
            model_registry.ModelRegistryError,
            OSError,
        ):
            return cls(entries)
        prices = {}
        for record in registry.models:
            price = ModelPrice(
                input_per_m=record.price.input_per_m,
                output_per_m=record.price.output_per_m,
                cache_read_per_m=record.price.cache_read_per_m,
                cache_write_per_m=record.price.cache_write_per_m,
            )
            prices[record.id] = price

        for record in registry.models:
            for name in record.names:
                for key in (name, *(f"{name}/{effort}" for effort in record.efforts)):
                    resolved = registry.canonical(key)
                    if resolved is not None:
                        entries[key] = prices[resolved.id]
        return cls(entries)

    # -- lookup -------------------------------------------------------------

    @implements("ENT-008", "REQ-010")
    def entry_for(self, model: str | None) -> ModelPrice | None:
        """The registry's price for ``model``, or ``None`` if it declares none.

        Provider-qualified names and effort suffixes must be declared by
        the registry. Stripping arbitrary prefixes or suffixes could price
        a model the registry rejects, including one under another provider.



        """
        if not model:
            return None
        return self._entries.get(model.strip())

    def estimate_cost(self, model: str | None, usage: LLMUsage) -> float | None:
        """USD cost estimate for one LLM call's ``usage``.

        ``None`` when the registry declares no such model — the absence of a
        record is an answer ("not available for routing"), so it is reported
        as no estimate rather than as a zero bill.
        """
        entry = self.entry_for(model)
        return None if entry is None else entry.cost_of(usage)
