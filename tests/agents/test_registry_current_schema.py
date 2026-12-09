"""The installation reads the current agent schema without slot-name aliases."""

import pytest
import yaml

from src.agents.registry import AgentRegistry
from src.tracing import implements_module

implements_module("REQ-010")


@pytest.mark.parametrize("slot", ["agent_1", "agent_2", "orchestrator"])
@pytest.mark.parametrize("role", [None, ""])
def test_old_slot_configuration_is_rejected_on_load(tmp_path, slot, role):
    entry = {"provider": "fake", "model": "old-slot-model"}
    if role is not None:
        entry["role"] = role
    path = tmp_path / "agents.yaml"
    text = yaml.safe_dump({"agents": {slot: entry}})
    path.write_text(text)

    with pytest.raises(ValueError, match="Unsupported agents.yaml schema"):
        AgentRegistry.load(tmp_path)

    assert path.read_text() == text


def test_explicit_old_version_is_rejected_even_with_current_fields(tmp_path):
    (tmp_path / "agents.yaml").write_text(
        yaml.safe_dump({"version": 1, "teams": [], "agents": {}})
    )
    with pytest.raises(ValueError, match="Unsupported agents.yaml schema"):
        AgentRegistry.load(tmp_path)


def test_current_agent_key_and_model_are_loaded_without_translation(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("src.agents.registry.get_plugins", lambda: [])
    (tmp_path / "agents.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "agents": {
                    "analytic-1": {
                        "role": "analyst",
                        "llm": {"provider": "fake", "model": "current-model"},
                    },
                },
            }
        )
    )
    registry = AgentRegistry.load(tmp_path)

    assert registry.config.source == "v2"
    assert [a.key for a in registry.list_agents()] == ["analytic-1"]
    assert registry.resolve_llm("analytic-1").model == "current-model"
    assert registry.get_agent("agent_1") is None
