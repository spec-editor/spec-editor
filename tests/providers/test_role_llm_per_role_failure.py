"""An invalid role entry fails only its own role; the table is cached by file stamps."""

import os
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
        allowed_roles: [qa, coding, other]
        vision: true
        max_cost_usd: 0.5
""")


def _project(tmp_path):
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "llm.models.yaml").write_text(REGISTRY)
    return tmp_path


def test_load_role_llm_config_per_role_failure(tmp_path):
    root = _project(tmp_path)
    local = {
        "roles": {
            "qa": {"llm": {"model": "missing-model"}},
            "coding": {"llm": {"model": "fast", "effort": "low"}},
            "bad": {"llm": "not-a-mapping"},
        }
    }
    config = role_llm.load_role_llm_config(root, agents_data={}, local_data=local)
    assert config.resolve("coding", journal=False).model == "fast"
    for role in ("qa", "bad"):
        with pytest.raises(role_llm.RoleLLMConfigError):
            config.resolve(role, journal=False)
    assert config.resolve("other", journal=False).fallback


def test_load_role_llm_config_cached_by_file_stamps(tmp_path):
    root = _project(tmp_path)
    first = role_llm.load_role_llm_config(root)
    assert role_llm.load_role_llm_config(root) is first
    local = root / "local.yaml"
    local.write_text("llm: {default_provider: {provider: claude-code}}\n")
    second = role_llm.load_role_llm_config(root)
    assert second is not first
    os.utime(local, ns=(1, 1))
    assert role_llm.load_role_llm_config(root) is not second


def test_role_fallback_journalled_lazily_once_per_version(tmp_path, monkeypatch):
    root = _project(tmp_path)
    events = []
    monkeypatch.setattr(
        role_llm, "_emit_event", lambda kind, payload=None, **kw: events.append(kind)
    )
    config = role_llm.load_role_llm_config(root)
    assert events == []  # loading resolves nothing and journals nothing
    config.resolve("qa")
    config.resolve("qa")
    assert role_llm.load_role_llm_config(root) is config
    role_llm.load_role_llm_config(root).resolve("qa")
    assert events.count(role_llm.ROLE_FALLBACK_EVENT) <= 1
