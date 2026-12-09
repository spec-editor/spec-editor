"""Cache rates in a registry record: derived when absent, kept when explicit."""

from __future__ import annotations

import pytest

from src.providers.pricing import PriceTable
from src.tracing import implements_module

implements_module("ENT-008")


_REGISTRY = """\
version: 1
providers:
  claude-code: {}
default_provider:
  provider: claude-code
models:
  - id: no-cache-rates
    provider: claude-code
    model: plain-model
    price: {input_per_m: 2.0, output_per_m: 10.0}
    efforts:
      low: 1.0
    vision: true
    max_cost_usd: 1.0
  - id: explicit-cache-rates
    provider: claude-code
    model: cached-model
    price: {input_per_m: 2.0, output_per_m: 10.0, cache_read_per_m: 0.5, cache_write_per_m: 3.0}
    efforts:
      low: 1.0
    vision: true
    max_cost_usd: 1.0
"""


@pytest.fixture
def registry_project(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(_REGISTRY, encoding="utf-8")
    return tmp_path


def test_missing_cache_rates_are_derived_from_input_price(registry_project):
    entry = PriceTable.load(registry_project).entry_for("no-cache-rates")
    assert entry is not None
    assert entry.cache_read_per_m == pytest.approx(0.2)
    assert entry.cache_write_per_m == pytest.approx(2.5)


def test_explicit_cache_rates_are_kept(registry_project):
    entry = PriceTable.load(registry_project).entry_for("explicit-cache-rates")
    assert entry is not None
    assert entry.cache_read_per_m == 0.5
    assert entry.cache_write_per_m == 3.0
