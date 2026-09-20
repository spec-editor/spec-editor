"""Tests for the LLM price table (src/providers/pricing.py).

Covers: PriceTable.load()'s merge precedence (bundled data/llm_prices.yaml
< project local.yaml `llm_prices:` override < a resolved agent's own
LLMRoute.price), fnmatch glob lookup (with/without provider prefix, most
specific listed first wins), cache-read pricing (own rate, or falling back
to input_per_m), and the unknown-model -> "default" entry -> None fallback
chain.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.agents.registry import LLMRoute
from src.providers.base import LLMUsage
from src.providers.pricing import ModelPrice, PriceTable


def _write_local_yaml(tmp_path: Path, text: str) -> None:
    (tmp_path / "local.yaml").write_text(text, encoding="utf-8")


# ──────────────────────────────────────────────────────────────────
# entry_for: exact match, glob match, provider-prefix stripping, default
# ──────────────────────────────────────────────────────────────────


class TestEntryFor:
    def test_exact_key_match(self):
        table = PriceTable(
            {"gpt-4o": ModelPrice(input_per_m=2.5, output_per_m=10.0)}
        )
        entry = table.entry_for("gpt-4o")
        assert entry is not None
        assert entry.input_per_m == 2.5

    def test_glob_match(self):
        table = PriceTable(
            {"deepseek/*": ModelPrice(input_per_m=0.5, output_per_m=1.0)}
        )
        entry = table.entry_for("deepseek/deepseek-v4-pro")
        assert entry is not None
        assert entry.input_per_m == 0.5

    def test_prefix_stripped_match(self):
        # Key has no provider prefix; model id does -- must still match via
        # the "with and without provider prefix" candidate list.
        table = PriceTable(
            {"deepseek-chat": ModelPrice(input_per_m=0.14, output_per_m=0.28)}
        )
        entry = table.entry_for("deepseek/deepseek-chat")
        assert entry is not None
        assert entry.input_per_m == 0.14

    def test_more_specific_glob_listed_first_wins(self):
        # Insertion order matters: first fnmatch hit wins, so a more
        # specific pattern must be inserted before a broader catch-all.
        table = PriceTable(
            {
                "claude-*sonnet*": ModelPrice(input_per_m=3.0, output_per_m=15.0),
                "claude-*": ModelPrice(input_per_m=999.0, output_per_m=999.0),
            }
        )
        entry = table.entry_for("claude-3-5-sonnet-20241022")
        assert entry is not None
        assert entry.input_per_m == 3.0

    def test_unmatched_model_falls_back_to_default(self):
        table = PriceTable(
            {
                "gpt-4o": ModelPrice(input_per_m=2.5, output_per_m=10.0),
                "default": ModelPrice(input_per_m=1.0, output_per_m=3.0),
            }
        )
        entry = table.entry_for("some-unknown-model-id")
        assert entry is not None
        assert entry.input_per_m == 1.0

    def test_no_default_and_no_match_returns_none(self):
        table = PriceTable({"gpt-4o": ModelPrice(input_per_m=2.5, output_per_m=10.0)})
        assert table.entry_for("some-unknown-model-id") is None

    def test_none_model_falls_back_to_default(self):
        table = PriceTable({"default": ModelPrice(input_per_m=1.0, output_per_m=3.0)})
        entry = table.entry_for(None)
        assert entry is not None
        assert entry.input_per_m == 1.0

    def test_none_model_with_no_default_returns_none(self):
        table = PriceTable({"gpt-4o": ModelPrice(input_per_m=2.5, output_per_m=10.0)})
        assert table.entry_for(None) is None


# ──────────────────────────────────────────────────────────────────
# estimate_cost: cache-read pricing, unknown model, no entry at all
# ──────────────────────────────────────────────────────────────────


class TestEstimateCost:
    def test_cache_read_priced_at_its_own_rate(self):
        table = PriceTable(
            {
                "m": ModelPrice(
                    input_per_m=10.0, output_per_m=20.0, cache_read_per_m=1.0
                )
            }
        )
        usage = LLMUsage(
            prompt_tokens=1000, completion_tokens=500, cache_read_tokens=200
        )
        cost = table.estimate_cost("m", usage)
        # (800 non-cached * 10 + 200 cache-read * 1 + 500 completion * 20) / 1e6
        assert cost == pytest.approx((800 * 10 + 200 * 1 + 500 * 20) / 1_000_000)

    def test_cache_read_falls_back_to_input_rate_when_unset(self):
        table = PriceTable({"m": ModelPrice(input_per_m=10.0, output_per_m=20.0)})
        usage = LLMUsage(
            prompt_tokens=1000, completion_tokens=500, cache_read_tokens=200
        )
        cost = table.estimate_cost("m", usage)
        # No cache_read_per_m -> the whole prompt is priced at input_per_m.
        assert cost == pytest.approx((1000 * 10 + 500 * 20) / 1_000_000)

    def test_zero_usage_is_zero_cost(self):
        table = PriceTable({"m": ModelPrice(input_per_m=10.0, output_per_m=20.0)})
        assert table.estimate_cost("m", LLMUsage()) == 0.0

    def test_unknown_model_uses_default_entry(self):
        table = PriceTable(
            {"default": ModelPrice(input_per_m=1.0, output_per_m=3.0)}
        )
        usage = LLMUsage(prompt_tokens=1_000_000, completion_tokens=1_000_000)
        cost = table.estimate_cost("totally-unknown", usage)
        assert cost == pytest.approx(1.0 + 3.0)

    def test_no_entry_at_all_returns_none(self):
        table = PriceTable({})
        usage = LLMUsage(prompt_tokens=100, completion_tokens=50)
        assert table.estimate_cost("anything", usage) is None


# ──────────────────────────────────────────────────────────────────
# PriceTable.load: bundled defaults -> local.yaml override -> route.price
# ──────────────────────────────────────────────────────────────────


class TestPriceTableLoad:
    def test_bundled_defaults_load_without_a_project_path(self):
        table = PriceTable.load()
        # Documented models from data/llm_prices.yaml.
        for model in (
            "deepseek/deepseek-v4-pro",
            "deepseek/deepseek-chat",
            "deepseek/deepseek-reasoner",
            "gpt-4o",
            "gpt-4o-mini",
        ):
            entry = table.entry_for(model)
            assert entry is not None, model
            assert entry.input_per_m > 0
            assert entry.output_per_m > 0
        # Claude family + unknown model both resolve via glob/default.
        assert table.entry_for("claude-3-5-sonnet-20241022") is not None
        assert table.entry_for("some-brand-new-model") is not None  # "default"

    def test_project_override_wins_over_bundled(self, tmp_path: Path):
        _write_local_yaml(
            tmp_path,
            "llm_prices:\n"
            "  gpt-4o:\n"
            "    input_per_m: 111.0\n"
            "    output_per_m: 222.0\n",
        )
        table = PriceTable.load(tmp_path)
        entry = table.entry_for("gpt-4o")
        assert entry is not None
        assert entry.input_per_m == 111.0
        assert entry.output_per_m == 222.0

    def test_project_override_can_add_a_new_key(self, tmp_path: Path):
        _write_local_yaml(
            tmp_path,
            "llm_prices:\n"
            "  my-custom-model:\n"
            "    input_per_m: 5.0\n"
            "    output_per_m: 7.0\n",
        )
        table = PriceTable.load(tmp_path)
        entry = table.entry_for("my-custom-model")
        assert entry is not None
        assert entry.input_per_m == 5.0

    def test_route_price_wins_over_everything(self, tmp_path: Path):
        _write_local_yaml(
            tmp_path,
            "llm_prices:\n"
            "  \"custom/*\":\n"
            "    input_per_m: 1.0\n"
            "    output_per_m: 2.0\n",
        )
        route = LLMRoute(
            provider="custom",
            model="custom/model-1",
            price={"input_per_m": 9.0, "output_per_m": 18.0},
        )
        table = PriceTable.load(tmp_path, route=route)

        entry = table.entry_for("custom/model-1")
        assert entry is not None
        assert entry.input_per_m == 9.0
        assert entry.output_per_m == 18.0

        # A different model id from the same glob is unaffected by the
        # route override (only "custom/model-1" itself is overridden).
        other_entry = table.entry_for("custom/model-2")
        assert other_entry is not None
        assert other_entry.input_per_m == 1.0

    def test_route_without_price_does_not_affect_lookup(self, tmp_path: Path):
        route = LLMRoute(provider="deepseek", model="deepseek/deepseek-chat")
        table = PriceTable.load(tmp_path, route=route)
        entry = table.entry_for("deepseek/deepseek-chat")
        assert entry is not None
        # Falls through to the bundled table's own deepseek-chat pricing.
        assert entry.input_per_m == pytest.approx(0.14)

    def test_malformed_route_price_ignored_gracefully(self, tmp_path: Path):
        # Missing the required `output_per_m` field -> ModelPrice(**price)
        # raises inside PriceTable.load, which must swallow it rather than
        # propagate, falling back to the bundled "default" entry.
        route = LLMRoute(provider="x", model="x/y", price={"input_per_m": 9.0})
        table = PriceTable.load(tmp_path, route=route)
        entry = table.entry_for("x/y")
        assert entry is not None  # bundled "default"
        assert entry.input_per_m != 9.0

    def test_missing_local_yaml_is_fine(self, tmp_path: Path):
        table = PriceTable.load(tmp_path)  # no local.yaml written
        assert table.entry_for("gpt-4o") is not None
