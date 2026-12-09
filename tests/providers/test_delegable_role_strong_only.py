"""Registry load refuses a delegable role allowed only on the strong record (COM-277)."""

import textwrap

import pytest

from src.providers import role_llm

REGISTRY = textwrap.dedent("""
    version: 1
    providers: {claude-code: {}}
    default_provider: {provider: claude-code}
    models:
      - id: fast
        provider: claude-code
        model: sonnet
        price: {input_per_m: 0.3, output_per_m: 1.5}
        efforts: {low: 1.0}
        allowed_roles: [%s]
        vision: true
        max_cost_usd: 0.5
      - id: strong
        provider: claude-code
        model: opus
        price: {input_per_m: 1.5, output_per_m: 7.5}
        efforts: {medium: 1.0}
        allowed_roles: [worker]
        vision: true
        max_cost_usd: 2.0
""")
AGENTS = {
    "agents": {
        "boss": {"role": "manager", "delegation": {"may_delegate_to": ["w-*"]}},
        "w-1": {"role": "worker"},
    }
}


def _load(tmp_path, fast_roles):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(REGISTRY % fast_roles)
    return role_llm.load_role_llm_config(tmp_path, agents_data=AGENTS, local_data={})


def test_registry_load_delegable_role_strong_only(tmp_path):
    with pytest.raises(role_llm.RoleLLMConfigError, match="worker"):
        _load(tmp_path, "coding")


def test_registry_load_delegable_role_on_cheap_record(tmp_path):
    assert (
        _load(tmp_path, "coding, worker").resolve("worker", journal=False).model
        == "fast"
    )
