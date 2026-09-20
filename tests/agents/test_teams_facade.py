"""Tests for src/agents/teams.py as a facade over src/agents/registry.py.

Focused on the parts test_registry.py's snapshot test doesn't already
cover: module-level TEAMS/AGENTS constants, isolation from the registry's
own DEFAULT_TEAMS/DEFAULT_AGENTS, the re-exported helper names, and the
new optional project_path parameter picking up a real project agents.yaml
without breaking the no-argument (default) call shape.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from src.agents import teams
from src.agents.registry import DEFAULT_AGENTS, DEFAULT_TEAMS


class TestBackwardCompatConstants:
    def test_teams_and_agents_constants_exist_and_match_defaults(self):
        assert teams.TEAMS == DEFAULT_TEAMS
        assert teams.AGENTS == DEFAULT_AGENTS

    def test_constants_are_isolated_copies(self):
        # Mutating teams.TEAMS/AGENTS must not affect the registry module's
        # own DEFAULT_TEAMS/DEFAULT_AGENTS (and vice versa) — they were
        # deep-copied, not aliased.
        teams.AGENTS["coder"]["skills"].append("mutated")
        assert "mutated" not in DEFAULT_AGENTS["coder"]["skills"]
        teams.AGENTS["coder"]["skills"].pop()

    def test_all_aspects_reexported(self):
        assert teams.ALL_ASPECTS[0] == "sources"
        assert "implementation" in teams.ALL_ASPECTS


class TestReexportedHelpers:
    """system_tools.py and others import these three names from teams."""

    def test_helpers_importable_from_teams(self):
        assert callable(teams._load_skill_prompts)
        assert callable(teams._load_prompt_templates)
        assert callable(teams._read_usage)

    def test_read_usage_shape(self, tmp_path: Path):
        assert teams._read_usage(tmp_path, "coding") == {}


class TestOptionalProjectPath:
    """list_teams/list_agents/get_agent gained an optional project_path;
    calling with no arguments must be unchanged (existing callers such as
    src/mcp/system_tools.py call these with zero arguments)."""

    def test_no_args_uses_defaults(self):
        assert teams.list_teams() == teams.list_teams("")
        assert teams.list_agents() == teams.list_agents("")
        assert teams.get_agent("coder") == teams.get_agent("coder", "")

    def test_project_path_v2_overrides(self, tmp_path: Path):
        v2 = {
            "version": 2,
            "teams": [{"key": "t", "name": "T", "agents": ["only-agent"]}],
            "agents": {"only-agent": {"name": "Only Agent", "role": "coding"}},
        }
        (tmp_path / "agents.yaml").write_text(yaml.dump(v2), encoding="utf-8")

        project_teams = teams.list_teams(tmp_path)
        assert [t["key"] for t in project_teams] == ["t"]

        project_agents = teams.list_agents(tmp_path)
        assert [a["key"] for a in project_agents] == ["only-agent"]

        # Defaults (no project_path) are unaffected by the temp project.
        default_agent_keys = {a["key"] for a in teams.list_agents()}
        assert "coder" in default_agent_keys
        assert "only-agent" not in default_agent_keys

        assert teams.get_agent("only-agent") is None
        assert teams.get_agent("only-agent", tmp_path) is not None

    def test_invalid_project_agents_yaml_falls_back_to_defaults(self, tmp_path: Path):
        # A v2 file with a validation error (unknown llm_profile) must not
        # blow up the facade — it falls back to defaults.
        bad_v2 = {
            "version": 2,
            "agents": {"a1": {"name": "A1", "role": "coding", "llm_profile": "ghost"}},
        }
        (tmp_path / "agents.yaml").write_text(yaml.dump(bad_v2), encoding="utf-8")
        assert teams.list_agents(tmp_path) == teams.list_agents()

    def test_get_agent_details_still_takes_project_path_positionally(self, tmp_path: Path):
        # Original signature: get_agent_details(key, project_path="").
        details = teams.get_agent_details("coder", str(tmp_path))
        assert details is not None
        assert details["key"] == "coder"
        assert details["stats"] == {
            "tasks_done": 0, "tokens_in": 0, "tokens_out": 0,
            "llm_calls": 0, "started_at": None, "updated_at": None,
        }
