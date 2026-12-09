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
from src.agents.registry import DEFAULT_AGENTS, DEFAULT_TEAMS, AgentSpec


class TestComposedProvenance:
    """WID-035's marker itself: the composed/source_role/task triple every
    agent list carries, including the fallbacks a composed record relies on
    when the composer stamped only part of it."""

    def test_regular_agent_is_not_marked(self):
        agent = AgentSpec(key="coder", name="Coder", role="coding", role_ref="coder")
        assert teams.composed_provenance(agent) == {
            "composed": False,
            "source_role": None,
            "task": None,
        }

    def test_composed_agent_reports_its_stamped_provenance(self):
        agent = AgentSpec(
            key="analyst-1",
            name="Analyst",
            role="analyst",
            source="composed",
            extra={
                "source_role": "analyst",
                "task_id": "T7",
                "task_title": "Import the CSV",
            },
        )
        assert teams.composed_provenance(agent) == {
            "composed": True,
            "source_role": "analyst",
            "task": {"id": "T7", "title": "Import the CSV"},
        }

    def test_source_role_falls_back_to_role_ref_then_role(self):
        by_ref = AgentSpec(
            key="a1",
            name="A1",
            role="analyst",
            role_ref="senior-analyst",
            source="composed",
        )
        assert teams.composed_provenance(by_ref)["source_role"] == "senior-analyst"

        by_role = AgentSpec(key="a2", name="A2", role="analyst", source="composed")
        assert teams.composed_provenance(by_role)["source_role"] == "analyst"

    def test_task_falls_back_to_the_first_for_tasks_entry(self):
        agent = AgentSpec(
            key="a1",
            name="A1",
            role="analyst",
            source="composed",
            extra={"for_tasks": ["T2", "T3"]},
        )
        assert teams.composed_provenance(agent)["task"] == {"id": "T2", "title": None}

    def test_record_marked_composed_counts_even_without_the_source_tag(self):
        # A record merged from elsewhere (source stays "yaml") but flagged
        # composed by the composer is still a composed agent.
        agent = AgentSpec(key="a1", name="A1", role="analyst", extra={"composed": True})
        assert teams.composed_provenance(agent)["composed"] is True

    def test_composed_agent_that_names_no_task_has_none(self):
        agent = AgentSpec(key="a1", name="A1", role="analyst", source="composed")
        assert teams.composed_provenance(agent)["task"] is None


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

    def test_composed_agents_are_listed_and_marked(self, tmp_path: Path):
        """WID-035: agents.composed.yaml shows up in the Agents tree next to
        the regular agents, marked composed, with its source role and the
        task it was assembled for."""
        v2 = {
            "version": 2,
            "teams": [{"key": "t", "name": "T", "agents": ["boss"]}],
            "agents": {
                "boss": {"name": "Boss", "role": "analyst-manager", "team": "t"}
            },
        }
        (tmp_path / "agents.yaml").write_text(yaml.dump(v2), encoding="utf-8")
        composed = {
            "agents": {
                "developer-1": {
                    "name": "Developer",
                    "role": "developer",
                    "role_ref": "developer",
                    "source_role": "developer",
                    "task_id": "T2",
                    "task_title": "Wire the queue",
                    "for_tasks": ["T2"],
                    "composed_for": "boss",
                }
            }
        }
        (tmp_path / "agents.composed.yaml").write_text(
            yaml.dump(composed), encoding="utf-8"
        )

        flat = {a["key"]: a for a in teams.list_agents(tmp_path)}
        assert flat["boss"]["composed"] is False
        assert flat["boss"]["source_role"] is None
        assert flat["boss"]["task"] is None

        agent = flat["developer-1"]
        assert agent["composed"] is True
        assert agent["source_role"] == "developer"
        assert agent["task"] == {"id": "T2", "title": "Wire the queue"}

        # In the tree it lands under the team of the agent that composed it,
        # alongside the regular agents — not in a separate bucket.
        tree = teams.list_teams(tmp_path)
        assert [t["key"] for t in tree] == ["t"]
        assert [a["key"] for a in tree[0]["agents"]] == ["boss", "developer-1"]
        assert tree[0]["agents"][1]["composed"] is True

        # get_agent/get_agent_details carry the same markers.
        assert teams.get_agent("developer-1", tmp_path)["composed"] is True
        assert teams.get_agent_details("developer-1", tmp_path)["task"]["id"] == "T2"

    def test_composed_agent_without_a_known_team_gets_its_own_group(
        self, tmp_path: Path
    ):
        """No team declared and no composer to inherit one from — the agent
        still reaches the tree, in the synthetic "Composed" team."""
        (tmp_path / "agents.yaml").write_text(
            yaml.dump({"version": 2, "teams": [], "agents": {}}), encoding="utf-8"
        )
        (tmp_path / "agents.composed.yaml").write_text(
            yaml.dump({"agents": {"qa-1": {"name": "QA", "role": "qa"}}}),
            encoding="utf-8",
        )
        tree = teams.list_teams(tmp_path)
        assert [t["key"] for t in tree] == [teams.COMPOSED_TEAM_KEY]
        only = tree[0]["agents"][0]
        assert only["key"] == "qa-1"
        assert only["composed"] is True
        # Nothing names a task for this one.
        assert only["task"] is None
        assert only["source_role"] == "qa"

    def test_get_agent_details_still_takes_project_path_positionally(
        self, tmp_path: Path
    ):
        # Original signature: get_agent_details(key, project_path="").
        details = teams.get_agent_details("coder", str(tmp_path))
        assert details is not None
        assert details["key"] == "coder"
        assert details["stats"] == {
            "tasks_done": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "llm_calls": 0,
            "started_at": None,
            "updated_at": None,
        }
