"""A role without roles.<role>.llm resolves to the cheapest default-provider record (COM-277)."""

import textwrap

import pytest

from src.providers import role_llm

REGISTRY = textwrap.dedent("""
    version: 1
    providers: {claude-code: {}, other: {}}
    default_provider: {provider: claude-code}
    models:
      - id: strong
        provider: claude-code
        model: opus
        price: {input_per_m: 1.5, output_per_m: 7.5}
        efforts: {medium: 1.0}
        allowed_roles: [qa]
        max_cost_usd: 2.0
      - id: fast
        provider: claude-code
        model: sonnet
        price: {input_per_m: 0.3, output_per_m: 1.5}
        efforts: {low: 1.0}
        allowed_roles: [qa]
        vision: true
        max_cost_usd: 0.5
      - id: foreign
        provider: other
        model: tiny
        price: {input_per_m: 0.01, output_per_m: 0.05}
        efforts: {low: 1.0}
        allowed_roles: [qa]
        max_cost_usd: 0.1
""")


def _load(tmp_path, local=None):
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "llm.models.yaml").write_text(REGISTRY)
    return role_llm.load_role_llm_config(
        tmp_path, agents_data={}, local_data=local or {}
    )


def test_role_without_profile_resolves_cheapest_in_default_provider(tmp_path):
    resolved = _load(tmp_path).resolve("qa", journal=False)
    assert resolved.fallback
    assert resolved.provider == "claude-code"  # never the cheaper foreign record
    assert resolved.model == "fast"  # never the strongest


def test_role_without_profile_cheapest_needs_default_provider(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(
        REGISTRY.replace("default_provider: {provider: claude-code}\n", "")
    )
    with pytest.raises(role_llm.RoleLLMConfigError):
        role_llm.load_role_llm_config(tmp_path, agents_data={}, local_data={}).resolve(
            "qa", journal=False
        )
