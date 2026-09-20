"""Tests for the registry's role support (contract 6.3c):

- RoleSpec union of sources (methodology < plugins < agents.yaml
  overrides) and precedence on a name collision
- AgentSpec.source / role_ref (explicit + auto-inferred)
- instantiate_role() determinism and key uniqueness
- agents.composed.yaml merge at load / save_composed / remove_composed
- register_agent_roles() consumption, including tolerance of malformed
  plugin dicts
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import src.agents.registry as registry_mod
from src.agents.registry import AgentRegistry
from src.hooks import SpecEditorPlugin


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


METHODOLOGY_WITH_ROLE: dict = {
    "name": "test",
    "version": "1.0",
    "aspects": [
        {"name": "sources", "title": "Sources", "element_types": [{"name": "source", "title": "Source"}]},
    ],
    "roles": [
        {
            "name": "analyst",
            "title": "Analyst",
            "skills": ["system_analyst"],
            "aspects": ["sources"],
            "analysis": True,
        }
    ],
}


@pytest.fixture(autouse=True)
def _no_real_plugins(monkeypatch):
    """Isolate these tests from whatever plugins happen to be installed/
    discoverable in this dev checkout (e.g. the built-in ChannelPlugin) —
    tests that care about plugin roles install their own fake plugin
    explicitly via `_install_fake_plugin`.
    """
    monkeypatch.setattr(registry_mod, "get_plugins", lambda: [])


def _install_fake_plugin(monkeypatch, roles: list[dict]) -> None:
    class FakePlugin(SpecEditorPlugin):
        def register_agent_roles(self) -> list[dict]:
            return roles

    monkeypatch.setattr(registry_mod, "get_plugins", lambda: [FakePlugin()])


# ======================================================================
# Union of sources + precedence
# ======================================================================


class TestRoleSources:
    def test_methodology_role_is_loaded(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        role = registry.get_role("analyst")
        assert role is not None
        assert role.source == "methodology"
        assert role.skills == ["system_analyst"]
        assert role.analysis is True

    def test_plugin_role_is_consumed(self, tmp_path: Path, monkeypatch):
        _install_fake_plugin(
            monkeypatch,
            [{"name": "sec", "title": "Security", "skills": ["security_review"]}],
        )
        registry = AgentRegistry.load(tmp_path)
        role = registry.get_role("sec")
        assert role is not None
        assert role.source == "plugin"

    def test_malformed_plugin_role_is_skipped_not_fatal(self, tmp_path: Path, monkeypatch, caplog):
        _install_fake_plugin(
            monkeypatch,
            [
                {"name": "good", "title": "Good"},
                {"no_name": True},
                "not-even-a-dict",
            ],
        )
        with caplog.at_level("WARNING"):
            registry = AgentRegistry.load(tmp_path)
        assert registry.get_role("good") is not None
        assert len(registry.list_roles()) == 1
        assert any("malformed" in rec.message.lower() for rec in caplog.records)

    def test_plugin_raising_register_agent_roles_does_not_break_load(
        self, tmp_path: Path, monkeypatch, caplog
    ):
        class BrokenPlugin(SpecEditorPlugin):
            def register_agent_roles(self) -> list[dict]:
                raise RuntimeError("boom")

        monkeypatch.setattr(registry_mod, "get_plugins", lambda: [BrokenPlugin()])
        with caplog.at_level("WARNING"):
            registry = AgentRegistry.load(tmp_path)
        assert registry.list_roles() == []

    def test_yaml_role_overrides_plugin_role_of_same_name(self, tmp_path: Path, monkeypatch):
        _install_fake_plugin(
            monkeypatch, [{"name": "analyst", "title": "Plugin Analyst"}]
        )
        _write_yaml(
            tmp_path / "agents.yaml",
            {"version": 2, "roles": {"analyst": {"title": "YAML Analyst"}}},
        )
        registry = AgentRegistry.load(tmp_path)
        role = registry.get_role("analyst")
        assert role is not None
        assert role.source == "yaml"
        assert role.title == "YAML Analyst"

    def test_plugin_role_overrides_methodology_role_of_same_name(
        self, tmp_path: Path, monkeypatch
    ):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        _install_fake_plugin(
            monkeypatch, [{"name": "analyst", "title": "Plugin Analyst"}]
        )
        registry = AgentRegistry.load(tmp_path)
        role = registry.get_role("analyst")
        assert role is not None
        assert role.source == "plugin"
        assert role.title == "Plugin Analyst"

    def test_from_dict_has_no_methodology_roles_but_keeps_yaml_roles(self):
        registry = AgentRegistry.from_dict(
            {"version": 2, "roles": {"tester": {"title": "Tester"}}}
        )
        assert registry.get_role("tester") is not None
        assert registry.get_role("tester").source == "yaml"


# ======================================================================
# AgentSpec.source / role_ref
# ======================================================================


class TestAgentSourceAndRoleRef:
    def test_default_agents_are_tagged_source_default(self):
        registry = AgentRegistry.from_dict({})
        agent = registry.get_agent("coder")
        assert agent is not None
        assert agent.source == "default"

    def test_v2_agents_are_tagged_source_yaml(self, tmp_path: Path):
        _write_yaml(
            tmp_path / "agents.yaml",
            {"version": 2, "agents": {"a1": {"name": "A1", "role": "coding"}}},
        )
        registry = AgentRegistry.load(tmp_path)
        assert registry.get_agent("a1").source == "yaml"

    def test_role_ref_auto_inferred_when_role_matches_role_name(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        _write_yaml(
            tmp_path / "agents.yaml",
            {"version": 2, "agents": {"a1": {"name": "A1", "role": "analyst"}}},
        )
        registry = AgentRegistry.load(tmp_path)
        assert registry.get_agent("a1").role_ref == "analyst"

    def test_role_ref_explicit_takes_precedence(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        _write_yaml(
            tmp_path / "agents.yaml",
            {
                "version": 2,
                "agents": {
                    "a1": {"name": "A1", "role": "coding", "role_ref": "analyst"}
                },
            },
        )
        registry = AgentRegistry.load(tmp_path)
        assert registry.get_agent("a1").role_ref == "analyst"

    def test_role_ref_none_when_role_matches_nothing(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)
        assert registry.get_agent("coder").role_ref is None


# ======================================================================
# instantiate_role()
# ======================================================================


class TestInstantiateRole:
    def test_composes_agent_spec_deterministically(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        spec = registry.instantiate_role("analyst")
        assert spec.key == "analyst-1"
        assert spec.role == "analyst"
        assert spec.role_ref == "analyst"
        assert spec.skills == ["system_analyst"]
        assert spec.aspects == ["sources"]
        assert spec.source == "composed"

    def test_unknown_role_raises(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)
        with pytest.raises(KeyError):
            registry.instantiate_role("does-not-exist")

    def test_default_key_is_unique_against_existing_agents(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        spec1 = registry.instantiate_role("analyst")
        registry.save_composed([spec1], origin="test")
        spec2 = registry.instantiate_role("analyst")
        assert spec2.key == "analyst-2"
        assert spec1.key != spec2.key

    def test_explicit_key_collision_raises(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        with pytest.raises(ValueError):
            registry.instantiate_role("analyst", key="coder")  # 'coder' already exists

    def test_overrides_applied(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        spec = registry.instantiate_role("analyst", name="Custom Name", paused=True)
        assert spec.name == "Custom Name"
        assert spec.paused is True

    def test_not_persisted_until_save_composed(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        registry.instantiate_role("analyst")
        assert not (tmp_path / "agents.composed.yaml").exists()
        assert registry.get_agent("analyst-1") is None


# ======================================================================
# agents.composed.yaml: merge at load / save_composed / remove_composed
# ======================================================================


class TestComposedFile:
    def test_save_composed_persists_and_updates_in_memory(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        spec = registry.instantiate_role("analyst")
        registry.save_composed([spec], origin="imp-1")

        assert (tmp_path / "agents.composed.yaml").exists()
        assert registry.get_agent("analyst-1") is not None
        assert registry.get_agent("analyst-1").source == "composed"

    def test_composed_file_merged_on_fresh_load(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        spec = registry.instantiate_role("analyst")
        registry.save_composed([spec], origin="imp-1")

        reloaded = AgentRegistry.load(tmp_path)
        agent = reloaded.get_agent("analyst-1")
        assert agent is not None
        assert agent.source == "composed"
        assert agent.role_ref == "analyst"

    def test_agents_yaml_is_never_rewritten(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        _write_yaml(
            tmp_path / "agents.yaml",
            {"version": 2, "agents": {"a1": {"name": "A1", "role": "coding"}}},
        )
        before = (tmp_path / "agents.yaml").read_text(encoding="utf-8")
        registry = AgentRegistry.load(tmp_path)
        spec = registry.instantiate_role("analyst")
        registry.save_composed([spec], origin="imp-1")
        after = (tmp_path / "agents.yaml").read_text(encoding="utf-8")
        assert before == after

    def test_remove_composed_removes_from_file_and_memory(self, tmp_path: Path):
        _write_yaml(tmp_path / "methodology.yaml", METHODOLOGY_WITH_ROLE)
        registry = AgentRegistry.load(tmp_path)
        spec = registry.instantiate_role("analyst")
        registry.save_composed([spec], origin="imp-1")

        removed = registry.remove_composed("analyst-1")
        assert removed is True
        assert registry.get_agent("analyst-1") is None

        data = yaml.safe_load((tmp_path / "agents.composed.yaml").read_text())
        assert "analyst-1" not in (data.get("agents") or {})

    def test_remove_composed_missing_key_returns_false(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)
        assert registry.remove_composed("does-not-exist") is False

    def test_save_composed_without_project_path_raises(self):
        registry = AgentRegistry.from_dict({})
        with pytest.raises(ValueError):
            registry.save_composed([], origin="x")

    def test_remove_composed_without_project_path_raises(self):
        registry = AgentRegistry.from_dict({})
        with pytest.raises(ValueError):
            registry.remove_composed("x")


# ======================================================================
# available_skills() includes role skills
# ======================================================================


class TestAvailableSkillsIncludesRoleSkills:
    def test_role_only_skill_appears_with_empty_prompt(self, tmp_path: Path):
        data = dict(METHODOLOGY_WITH_ROLE)
        data["roles"] = [
            {"name": "custom", "title": "Custom", "skills": ["role_only_skill"], "aspects": []}
        ]
        _write_yaml(tmp_path / "methodology.yaml", data)
        registry = AgentRegistry.load(tmp_path)
        skills = registry.available_skills(tmp_path)
        assert skills.get("role_only_skill") == ""
