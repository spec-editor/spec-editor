"""Tests for the data-driven agent/team registry (src/agents/registry.py).

Covers: v2 parsing (from dict and from a temp agents.yaml), LLM profile
resolution, delegation glob matching, validation errors, legacy-format
fallback with legacy model settings applied to the mapped default agents,
absent-file default fallback, available_skills source merging, and the
teams.py facade snapshot (identical output to the pre-refactor hardcoded
implementation for the default/legacy case).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from src.agents.registry import (
    LEGACY_KEY_MAP,
    AgentRegistry,
    LLMRoute,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.dump(data, sort_keys=False), encoding="utf-8")


# ──────────────────────────────────────────────────────────────────
# v2 parsing
# ──────────────────────────────────────────────────────────────────

V2_MINIMAL: dict = {
    "version": 2,
    "llm_profiles": {
        "reasoning": {
            "chain": [
                {"provider": "deepseek", "model": "deepseek/deepseek-reasoner"},
                {"provider": "openai", "model": "gpt-5"},
            ],
            "suspension": {"enabled": True, "failures": 3, "window_s": 300,
                            "suspend_s": 300, "first_output_s": 30},
        },
        "cheap": {
            "chain": [{"provider": "deepseek", "model": "deepseek/deepseek-chat",
                       "temperature": 0.3}],
        },
    },
    "teams": [
        {
            "key": "project",
            "name": "Project Team",
            "description": "Implementation, testing, and delivery.",
            "agents": ["project-mgr", "coder-1", "coder-2", "qa-1", "devops"],
        },
    ],
    "agents": {
        "coder-1": {
            "name": "Coder 1",
            "role": "coding",
            "skills": ["coding", "refactor"],
            "aspects": ["implementation"],
            "llm_profile": "reasoning",
            "budget": {"calls": 200, "cost_usd": 5.0, "time_min": 30},
            "memory": {"personal": True, "customer": "read", "episodic": True},
            "delegation": {"may_delegate_to": ["qa-*"], "max_depth": 1, "max_children": 2},
            "gates": [],
            "paused": False,
        },
        "coder-2": {
            "name": "Coder 2",
            "role": "coding",
            "llm_profile": "cheap",
        },
        "qa-1": {
            "name": "QA 1",
            "role": "tester",
            "llm_profile": "cheap",
        },
        "devops": {
            "name": "DevOps",
            "role": "devops",
            "llm_profile": "cheap",
        },
        "project-mgr": {
            "name": "Project Manager",
            "role": "project-manager",
            "skills": ["manager", "project_manager"],
            "llm_profile": "reasoning",
            "delegation": {"may_delegate_to": ["coder-*", "qa-*", "devops"],
                           "max_depth": 2, "max_children": 6},
            "gates": ["formulate", "plan"],
        },
    },
    "max_rounds": 20,
    "max_time_minutes": 30,
}


class TestV2Parsing:
    def test_from_dict_basic_shape(self):
        registry = AgentRegistry.from_dict(V2_MINIMAL)
        assert registry.config.source == "v2"
        assert registry.config.version == 2
        assert registry.config.max_rounds == 20
        assert registry.config.max_time_minutes == 30

        teams = registry.list_teams()
        assert [t.key for t in teams] == ["project"]
        assert teams[0].name == "Project Team"
        assert teams[0].agents == ["project-mgr", "coder-1", "coder-2", "qa-1", "devops"]

        agents = {a.key for a in registry.list_agents()}
        assert agents == {"project-mgr", "coder-1", "coder-2", "qa-1", "devops"}

        coder1 = registry.get_agent("coder-1")
        assert coder1 is not None
        assert coder1.name == "Coder 1"
        assert coder1.role == "coding"
        assert coder1.skills == ["coding", "refactor"]
        assert coder1.aspects == ["implementation"]
        assert coder1.llm_profile == "reasoning"
        assert coder1.budget.calls == 200
        assert coder1.budget.cost_usd == 5.0
        assert coder1.budget.time_min == 30
        assert coder1.memory.personal is True
        assert coder1.memory.customer == "read"
        assert coder1.memory.episodic is True
        assert coder1.delegation.may_delegate_to == ["qa-*"]
        assert coder1.delegation.max_depth == 1
        assert coder1.delegation.max_children == 2
        assert coder1.gates == []
        assert coder1.paused is False

    def test_llm_profiles_resolved(self):
        registry = AgentRegistry.from_dict(V2_MINIMAL)
        reasoning = registry.llm_profile("reasoning")
        assert reasoning is not None
        assert len(reasoning.chain) == 2
        assert reasoning.chain[0].provider == "deepseek"
        assert reasoning.chain[0].model == "deepseek/deepseek-reasoner"
        assert reasoning.chain[1].provider == "openai"
        assert reasoning.suspension.enabled is True
        assert reasoning.suspension.failures == 3

        cheap = registry.llm_profile("cheap")
        assert cheap is not None
        assert cheap.chain[0].temperature == 0.3
        # Suspension defaults when not specified.
        assert cheap.suspension.enabled is False
        assert cheap.suspension.failures == 3

        assert registry.llm_profile("does-not-exist") is None

    def test_from_temp_agents_yaml_file(self, tmp_path: Path):
        _write_yaml(tmp_path / "agents.yaml", V2_MINIMAL)
        registry = AgentRegistry.load(tmp_path)
        assert registry.config.source == "v2"
        assert registry.get_agent("coder-1") is not None
        assert registry.get_team("project") is not None

    def test_example_yaml_loads(self):
        """data/agents.example.yaml documents the schema and must itself load."""
        root = Path(__file__).resolve().parents[2]
        example = root / "data" / "agents.example.yaml"
        assert example.exists()
        data = yaml.safe_load(example.read_text(encoding="utf-8"))
        registry = AgentRegistry.from_dict(data)
        assert registry.config.source == "v2"
        assert len(registry.list_agents()) >= 2
        assert len(registry.config.llm_profiles) >= 1


class TestResolveLlm:
    def test_profile_takes_precedence_over_direct_llm(self):
        data = {
            "version": 2,
            "llm_profiles": {
                "p": {"chain": [{"provider": "deepseek", "model": "deepseek/deepseek-chat"}]},
            },
            "agents": {
                "a1": {
                    "name": "A1", "role": "coding", "llm_profile": "p",
                    "llm": {"provider": "openai", "model": "gpt-4o"},
                },
            },
        }
        registry = AgentRegistry.from_dict(data)
        route = registry.resolve_llm("a1")
        assert route is not None
        assert route.provider == "deepseek"
        assert route.model == "deepseek/deepseek-chat"

    def test_direct_llm_used_when_no_profile(self):
        data = {
            "version": 2,
            "agents": {
                "a1": {"name": "A1", "role": "coding",
                       "llm": {"provider": "openai", "model": "gpt-4o", "temperature": 0.5}},
            },
        }
        registry = AgentRegistry.from_dict(data)
        route = registry.resolve_llm("a1")
        assert route is not None
        assert route.provider == "openai"
        assert route.model == "gpt-4o"
        assert route.temperature == 0.5

    def test_none_when_neither_set(self):
        data = {"version": 2, "agents": {"a1": {"name": "A1", "role": "coding"}}}
        registry = AgentRegistry.from_dict(data)
        assert registry.resolve_llm("a1") is None

    def test_none_for_unknown_agent(self):
        registry = AgentRegistry.from_dict(V2_MINIMAL)
        assert registry.resolve_llm("ghost") is None


class TestCanDelegate:
    def test_glob_match(self):
        registry = AgentRegistry.from_dict(V2_MINIMAL)
        assert registry.can_delegate("project-mgr", "coder-1") is True
        assert registry.can_delegate("project-mgr", "coder-2") is True
        assert registry.can_delegate("project-mgr", "qa-1") is True
        assert registry.can_delegate("project-mgr", "devops") is True
        assert registry.can_delegate("coder-1", "qa-1") is True

    def test_no_match(self):
        registry = AgentRegistry.from_dict(V2_MINIMAL)
        assert registry.can_delegate("coder-1", "devops") is False
        assert registry.can_delegate("qa-1", "coder-1") is False

    def test_self_exclusion(self):
        registry = AgentRegistry.from_dict(V2_MINIMAL)
        # Even though "coder-*" would match "coder-1" itself, self-delegation
        # is always excluded.
        assert registry.can_delegate("coder-1", "coder-1") is False

    def test_unknown_from_agent(self):
        registry = AgentRegistry.from_dict(V2_MINIMAL)
        assert registry.can_delegate("ghost", "coder-1") is False


# ──────────────────────────────────────────────────────────────────
# Validation errors
# ──────────────────────────────────────────────────────────────────

class TestValidationErrors:
    def test_unknown_llm_profile_reference(self):
        data = {
            "version": 2,
            "agents": {"a1": {"name": "A1", "role": "coding", "llm_profile": "ghost"}},
        }
        with pytest.raises(ValueError, match="a1.*ghost|ghost.*a1"):
            AgentRegistry.from_dict(data)

    def test_team_references_unknown_agent(self):
        data = {
            "version": 2,
            "agents": {"a1": {"name": "A1", "role": "coding"}},
            "teams": [{"key": "t1", "name": "T1", "agents": ["a1", "ghost"]}],
        }
        with pytest.raises(ValueError, match="ghost"):
            AgentRegistry.from_dict(data)

    def test_duplicate_agent_keys_in_file(self, tmp_path: Path):
        # A literal YAML duplicate key can't be represented in a Python
        # dict (the loader would just keep the last value), so this can
        # only be tested by writing raw YAML text with a real duplicate
        # mapping key and loading it from disk.
        yaml_text = (
            "version: 2\n"
            "agents:\n"
            "  coder-1:\n"
            "    name: Coder A\n"
            "    role: coding\n"
            "  coder-1:\n"
            "    name: Coder B\n"
            "    role: coding\n"
        )
        (tmp_path / "agents.yaml").write_text(yaml_text, encoding="utf-8")
        with pytest.raises(ValueError, match="[Dd]uplicate"):
            AgentRegistry.load(tmp_path)

    def test_legacy_and_default_never_raise(self, tmp_path: Path):
        # A legacy-shaped file with garbage-ish values must not raise.
        _write_yaml(tmp_path / "agents.yaml", {
            "agents": {"agent_1": {"provider": 123, "model": None}},
            "max_rounds": "not-an-int-but-castable? no",
        })
        # max_rounds isn't castable to int above — the legacy builder must
        # swallow that and fall back rather than raising.
        registry = AgentRegistry.load(tmp_path)
        assert registry.config.source == "legacy"

        # Absent file.
        registry2 = AgentRegistry.load(tmp_path / "does-not-exist-dir")
        assert registry2.config.source == "default"


# ──────────────────────────────────────────────────────────────────
# Legacy format
# ──────────────────────────────────────────────────────────────────

LEGACY_YAML: dict = {
    "agents": {
        "agent_1": {"provider": "deepseek", "model": "deepseek/deepseek-v4-pro",
                    "temperature": 0.7, "max_tokens": 4096},
        "agent_2": {"provider": "deepseek", "model": "deepseek/deepseek-v4-pro",
                    "temperature": 0.8, "max_tokens": 2048},
        "orchestrator": {"provider": "openai", "model": "gpt-4o",
                          "temperature": 0.2, "max_tokens": 8192},
    },
    "max_rounds": 15,
    "max_time_minutes": 45,
}


class TestLegacyFormat:
    def test_legacy_file_source_and_limits(self, tmp_path: Path):
        _write_yaml(tmp_path / "agents.yaml", LEGACY_YAML)
        registry = AgentRegistry.load(tmp_path)
        assert registry.config.source == "legacy"
        assert registry.config.max_rounds == 15
        assert registry.config.max_time_minutes == 45

    def test_legacy_model_settings_applied_to_mapped_agents(self, tmp_path: Path):
        _write_yaml(tmp_path / "agents.yaml", LEGACY_YAML)
        registry = AgentRegistry.load(tmp_path)

        # LEGACY_KEY_MAP: agent_1 -> analytic-1, agent_2 -> analytic-2,
        # orchestrator -> product-mgr.
        assert LEGACY_KEY_MAP == {
            "agent_1": "analytic-1",
            "agent_2": "analytic-2",
            "orchestrator": "product-mgr",
        }

        a1 = registry.get_agent("analytic-1")
        assert a1 is not None
        assert a1.llm is not None
        assert a1.llm.provider == "deepseek"
        assert a1.llm.model == "deepseek/deepseek-v4-pro"
        assert a1.llm.temperature == 0.7
        assert a1.llm.max_tokens == 4096

        a2 = registry.get_agent("analytic-2")
        assert a2.llm.temperature == 0.8
        assert a2.llm.max_tokens == 2048

        pm = registry.get_agent("product-mgr")
        assert pm.llm.provider == "openai"
        assert pm.llm.model == "gpt-4o"

        # Agents outside the legacy mapping have no slot of their own, so
        # they inherit agent_1's route rather than staying unset (see
        # test_agents_outside_legacy_mapping_inherit_agent_1_llm below).
        coder = registry.get_agent("coder")
        assert coder is not None
        assert coder.llm is not None
        assert coder.llm.provider == "deepseek"
        assert coder.llm.model == "deepseek/deepseek-v4-pro"

        # All the original default metadata is preserved.
        assert a1.role == "agent-1"
        assert a1.skills == ["system_analyst"]

    def test_agents_outside_legacy_mapping_inherit_agent_1_llm(
        self, tmp_path: Path
    ) -> None:
        _write_yaml(tmp_path / "agents.yaml", LEGACY_YAML)
        registry = AgentRegistry.load(tmp_path)

        # project-mgr, coder, qa, devops, vscode-copilot are all outside
        # LEGACY_KEY_MAP and must inherit agent_1's exact route.
        expected = LLMRoute(
            provider="deepseek",
            model="deepseek/deepseek-v4-pro",
            temperature=0.7,
            max_tokens=4096,
        )
        for key in ("project-mgr", "coder", "qa", "devops", "vscode-copilot"):
            agent = registry.get_agent(key)
            assert agent is not None
            assert agent.llm == expected, key
            assert registry.resolve_llm(key) == expected

        # The mapped agents keep their own distinct route, not agent_1's.
        pm = registry.get_agent("product-mgr")
        assert pm.llm.provider == "openai"
        assert pm.llm.model == "gpt-4o"

    def test_agents_outside_legacy_mapping_unset_when_no_agent_1(
        self, tmp_path: Path
    ) -> None:
        # No agent_1 block at all -> unmapped agents stay llm=None (no
        # route to inherit), same as before this behavior existed.
        _write_yaml(tmp_path / "agents.yaml", {
            "agents": {
                "orchestrator": {"provider": "openai", "model": "gpt-4o"},
            },
        })
        registry = AgentRegistry.load(tmp_path)
        assert registry.get_agent("coder").llm is None
        assert registry.get_agent("project-mgr").llm is None

    def test_create_provider_for_role_uses_inherited_agent_1_llm(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # End-to-end: create_provider_for_role("project-manager") must
        # resolve to agent_1's model, not a hardcoded default.
        from src.config.settings import AgentConfig
        from src.providers import create_provider_for_role

        _write_yaml(tmp_path / "agents.yaml", LEGACY_YAML)

        captured: dict = {}

        def _fake_create_provider(config: AgentConfig, settings=None):
            captured["provider"] = config.provider
            captured["model"] = config.model
            return object()

        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        create_provider_for_role(tmp_path, "project-manager")

        assert captured["provider"] == "deepseek"
        assert captured["model"] == "deepseek/deepseek-v4-pro"

    def test_absent_agents_yaml_is_default(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)
        assert registry.config.source == "default"
        assert registry.get_agent("coder") is not None
        assert registry.get_agent("analytic-1").llm is None


# ──────────────────────────────────────────────────────────────────
# available_skills
# ──────────────────────────────────────────────────────────────────

class TestAvailableSkills:
    def test_merges_three_sources(self, tmp_path: Path):
        # Project-level skills.yaml (one of the two "legacy" project
        # override layouts _load_skill_prompts/load_skill_prompts expects).
        _write_yaml(tmp_path / "skills.yaml", {
            "skills": [{"name": "proj_skill_1", "prompt": "Project skill 1 prompt."}],
        })
        # Project-level skills/ directory (the other layout).
        _write_yaml(tmp_path / "skills" / "extra.yaml", {
            "skills": [{"name": "proj_skill_2", "prompt": "Project skill 2 prompt."}],
        })
        # Methodology-only skill (declared but with no prompt anywhere).
        _write_yaml(tmp_path / "methodology.yaml", {
            "name": "custom",
            "version": "1.0",
            "aspects": [],
            "skills": ["proj_skill_1", "methodology_only_skill"],
        })

        registry = AgentRegistry.load(tmp_path)
        skills = registry.available_skills(tmp_path)

        # Project-level sources.
        assert skills["proj_skill_1"] == "Project skill 1 prompt."
        assert skills["proj_skill_2"] == "Project skill 2 prompt."
        # Methodology-declared-only skill: prompt is empty.
        assert skills["methodology_only_skill"] == ""

        # NOTE: load_skill_prompts() also always includes the *package's*
        # own data/skills/*.yaml and data/skills.yaml — those paths are
        # resolved relative to the installed spec-editor package (this
        # repo's data/ dir), not relative to `project_path`, so they show
        # up here regardless of what the temp project contains. Assert a
        # couple of known package-shipped skills are present too, to
        # document/pin that behavior.
        assert "system_analyst" in skills  # from data/skills.yaml
        assert "coding_agent" in skills  # from data/skills/coding.yaml

    def test_no_methodology_file(self, tmp_path: Path):
        _write_yaml(tmp_path / "skills.yaml", {
            "skills": [{"name": "only_proj_skill", "prompt": "p"}],
        })
        registry = AgentRegistry.load(tmp_path)
        skills = registry.available_skills(tmp_path)
        assert skills["only_proj_skill"] == "p"
        assert "methodology_only_skill" not in skills


# ──────────────────────────────────────────────────────────────────
# usage()
# ──────────────────────────────────────────────────────────────────

class TestUsage:
    def test_usage_reads_role_file(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)
        usage_dir = tmp_path / "tasks" / "coding"
        usage_dir.mkdir(parents=True)
        (usage_dir / "usage.json").write_text(json.dumps({
            "tokens_in": 10, "tokens_out": 20, "tasks_done": 3,
            "started_at": "t0", "updated_at": "t1",
        }))
        usage = registry.usage("coder", tmp_path)
        assert usage["tokens_in"] == 10
        assert usage["tokens_out"] == 20
        assert usage["tasks_done"] == 3

    def test_usage_missing_file_is_empty(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)
        assert registry.usage("coder", tmp_path) == {}

    def test_usage_unknown_agent_falls_back_to_key_as_role(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)
        usage_dir = tmp_path / "tasks" / "ghost-role"
        usage_dir.mkdir(parents=True)
        (usage_dir / "usage.json").write_text(json.dumps({"tasks_done": 1}))
        usage = registry.usage("ghost-role", tmp_path)
        assert usage["tasks_done"] == 1


# ──────────────────────────────────────────────────────────────────
# teams.py facade snapshot (default/legacy case must be byte-for-byte
# identical to the pre-refactor hardcoded implementation).
# ──────────────────────────────────────────────────────────────────

class TestFacadeSnapshot:
    def test_matches_pre_refactor_fixture(self):
        from src.agents.teams import (
            get_agent,
            get_agent_details,
            list_agents,
            list_teams,
        )

        with open(FIXTURES / "teams_default.json", encoding="utf-8") as f:
            expected = json.load(f)

        actual = {
            "list_teams": list_teams(),
            "list_agents": list_agents(),
            "get_agent_coder": get_agent("coder"),
            "get_agent_missing": get_agent("does-not-exist"),
            "get_agent_details_coder_noproj": get_agent_details("coder", ""),
        }
        # Round-trip through JSON so the comparison matches the fixture's
        # own representation exactly (e.g. tuples/None normalization).
        actual_json = json.loads(json.dumps(actual))
        assert actual_json == expected
