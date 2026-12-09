"""Tests for the LLM price table (src/providers/pricing.py).

Covers: entry_for's lookup (exact key, no guessed provider or effort,
no ``"default"``), the four rates of an ``llm.models``
record with cache tokens billed only at their own rates (ENT-008), and
PriceTable.load() answering an empty table when the project has no registry.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.providers.base import LLMUsage
from src.providers.pricing import ModelPrice, PriceTable


def _price(input_per_m: float, output_per_m: float) -> ModelPrice:
    return ModelPrice(
        input_per_m=input_per_m,
        output_per_m=output_per_m,
        cache_read_per_m=input_per_m / 10,
        cache_write_per_m=input_per_m * 1.25,
    )


# ──────────────────────────────────────────────────────────────────
# entry_for: exact match, no guessed provider or effort, no default
# ──────────────────────────────────────────────────────────────────


class TestEntryFor:
    def test_exact_key_match(self):
        table = PriceTable({"gpt-4o": _price(2.5, 10.0)})
        entry = table.entry_for("gpt-4o")
        assert entry is not None
        assert entry.input_per_m == 2.5

    def test_undeclared_provider_prefix_is_not_guessed(self):
        table = PriceTable({"deepseek-chat": _price(0.14, 0.28)})
        assert table.entry_for("deepseek/deepseek-chat") is None

    def test_undeclared_effort_suffix_is_not_guessed(self):
        table = PriceTable({"opus": _price(1.5, 7.5)})
        assert table.entry_for("opus/high") is None

    def test_unmatched_model_is_unpriced(self):
        table = PriceTable({"gpt-4o": _price(2.5, 10.0), "default": _price(1.0, 3.0)})
        assert table.entry_for("some-unknown-model-id") is None

    def test_none_model_returns_none(self):
        table = PriceTable({"gpt-4o": _price(2.5, 10.0)})
        assert table.entry_for(None) is None


# ──────────────────────────────────────────────────────────────────
# estimate_cost: four rates, unknown model, no entry at all
# ──────────────────────────────────────────────────────────────────


class TestEstimateCost:
    """ENT-008 — four rates; cache tokens only at their own rates."""

    PRICE = ModelPrice(
        input_per_m=10.0,
        output_per_m=20.0,
        cache_read_per_m=1.0,
        cache_write_per_m=12.5,
    )

    def test_cache_read_and_write_priced_at_their_own_rates(self):
        table = PriceTable({"m": self.PRICE})
        usage = LLMUsage(
            prompt_tokens=1000,
            completion_tokens=500,
            cache_read_tokens=200,
            cache_write_tokens=300,
        )
        cost = table.estimate_cost("m", usage)
        # 500 plain * 10 + 200 read * 1 + 300 write * 12.5 + 500 out * 20
        assert cost == pytest.approx(
            (500 * 10 + 200 * 1 + 300 * 12.5 + 500 * 20) / 1_000_000
        )

    def test_a_price_without_cache_rates_derives_them(self):
        price = ModelPrice(input_per_m=10.0, output_per_m=20.0)
        assert price.cache_read_per_m == pytest.approx(1.0)
        assert price.cache_write_per_m == pytest.approx(12.5)

    def test_cache_rates_are_available_in_core_without_a_plugin(self):
        price = ModelPrice(input_per_m=10.0, output_per_m=20.0)
        assert price.cache_read_per_m == 1.0 and price.cache_write_per_m == 12.5
        assert price.cost_of(LLMUsage(prompt_tokens=100)) == pytest.approx(
            1000 / 1_000_000
        )
        assert price.cost_of(
            LLMUsage(prompt_tokens=100, cache_read_tokens=50)
        ) == pytest.approx(550 / 1_000_000)

    def test_zero_usage_is_zero_cost(self):
        table = PriceTable({"m": self.PRICE})
        assert table.estimate_cost("m", LLMUsage()) == 0.0

    def test_unknown_model_is_unpriced(self):
        table = PriceTable({"m": self.PRICE})
        usage = LLMUsage(prompt_tokens=1_000_000, completion_tokens=1_000_000)
        assert table.estimate_cost("totally-unknown", usage) is None

    def test_no_entry_at_all_returns_none(self):
        table = PriceTable({})
        usage = LLMUsage(prompt_tokens=100, completion_tokens=50)
        assert table.estimate_cost("anything", usage) is None


# ──────────────────────────────────────────────────────────────────
# PriceTable.load: the llm.models registry and nothing else
# ──────────────────────────────────────────────────────────────────


class TestPriceTableLoad:
    def test_a_project_without_a_registry_has_no_prices(self, tmp_path: Path):
        (tmp_path / "local.yaml").write_text(
            "llm_prices:\n  gpt-4o:\n    input_per_m: 111.0\n    output_per_m: 222.0\n",
            encoding="utf-8",
        )
        table = PriceTable.load(tmp_path)
        assert table.entry_for("gpt-4o") is None
