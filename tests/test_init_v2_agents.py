"""Tests for contract 6.4d — ``spec-editor init`` writes a v2 ``agents.yaml``
from a methodology's declared ``roles:`` (one agent per role, ``llm_profile``
resolved to "reasoning"/"chat" per role.analysis), and 6.4e — the analytical
supervisor then picks exactly the ``analysis: true`` role agents.

Also verifies the legacy path is unchanged for a methodology that declares
no ``roles:`` at all (``method.roles == []``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from src.agents.registry import AgentRegistry
from src.agents.supervisor_graph import SupervisorGraph
from src.config.settings import AgentsConfig
from src.main import cli
from src.providers.base import ToolDef


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _make_tool_def(name: str) -> ToolDef:
    return ToolDef(
        name=name, description=name, parameters={"type": "object", "properties": {}}
    )


def _base_graph_kwargs(project_path: Path, **overrides) -> dict:
    class _FakeStorage:
        def list_all(self, offset=0, limit=0):
            return []

    kwargs: dict = {
        "storage": _FakeStorage(),
        "config": AgentsConfig(),
        "provider_factory": lambda name: object(),
        "agent1_prompt": "agent1",
        "agent2_prompt": "agent2",
        "agent1_tools": [_make_tool_def("read_element")],
        "agent2_tools": [_make_tool_def("read_element")],
        "agent1_handlers": {"read_element": lambda **_: {"status": "ok"}},
        "agent2_handlers": {"read_element": lambda **_: {"status": "ok"}},
        "project_path": project_path,
    }
    kwargs.update(overrides)
    return kwargs


# ──────────────────────────────────────────────────────────────────
# init writes v2 agents.yaml from the (waterfall) methodology's roles
# ──────────────────────────────────────────────────────────────────


class TestInitWritesV2AgentsYaml:
    def test_v2_shape_and_content(self, runner: CliRunner, tmp_path: Path):
        proj = tmp_path / "proj"
        result = runner.invoke(
            cli,
            [
                "init", str(proj), "--non-interactive",
                "--methodology", "waterfall",
            ],
        )
        assert result.exit_code == 0, result.output

        data = yaml.safe_load((proj / "agents.yaml").read_text())
        assert data["version"] == 2
        assert "llm_profiles" in data and "reasoning" in data["llm_profiles"]
        assert "chat" in data["llm_profiles"]

        # One agent per methodology role, key == role name.
        assert "analyst" in data["agents"]
        analyst = data["agents"]["analyst"]
        assert analyst["role"] == "analyst"
        assert analyst["role_ref"] == "analyst"
        assert analyst["llm_profile"] == "reasoning"  # analysis: true role
        assert analyst["skills"] == ["system_analyst"]

        developer = data["agents"]["developer"]
        assert developer["llm_profile"] == "chat"  # analysis: false role

        teams = data["teams"]
        assert len(teams) == 1
        assert teams[0]["key"] == "project"
        assert set(teams[0]["agents"]) == set(data["agents"].keys())

        assert data["max_rounds"] == 20
        assert data["max_time_minutes"] == 30

    def test_registry_loads_it_as_v2_with_working_resolve_llm(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        runner.invoke(cli, ["init", str(proj), "--non-interactive"])

        registry = AgentRegistry.load(proj)
        assert registry.config.source == "v2"

        analyst = registry.get_agent("analyst")
        assert analyst is not None
        assert analyst.role_ref == "analyst"
        role = registry.get_role("analyst")
        assert role is not None and role.analysis is True

        route = registry.resolve_llm("analyst")
        assert route is not None
        assert route.model  # resolves to the reasoning chain's model

        dev_route = registry.resolve_llm("developer")
        assert dev_route is not None
        assert dev_route.model  # resolves to the chat chain's model


# ──────────────────────────────────────────────────────────────────
# Supervisor rule 3 (6.4e): analysis:true role agents get picked
# ──────────────────────────────────────────────────────────────────


class TestSupervisorPicksAnalysisRoleAgentsFromInit:
    def test_resolves_to_analysis_true_roles(self, runner: CliRunner, tmp_path: Path):
        proj = tmp_path / "proj"
        runner.invoke(cli, ["init", str(proj), "--non-interactive"])

        graph = SupervisorGraph(**_base_graph_kwargs(proj))
        # waterfall.yaml declares exactly "analyst" and "scenario_designer"
        # as analysis: true, in that declaration order.
        assert graph._agent_keys == ["analyst", "scenario_designer"]


# ──────────────────────────────────────────────────────────────────
# No roles -> legacy shape preserved (contract 6.4d's "else as before")
# ──────────────────────────────────────────────────────────────────


class TestNoRolesKeepsLegacyShape:
    def test_legacy_agents_yaml_when_methodology_has_no_roles(
        self, runner: CliRunner, tmp_path: Path, monkeypatch
    ):
        import src.cli.commands_init as commands_init

        real_load_methodology = commands_init.load_methodology

        def _fake_load_methodology(path):
            method = real_load_methodology(path)
            return method.model_copy(update={"roles": []})

        monkeypatch.setattr(
            commands_init, "load_methodology", _fake_load_methodology
        )

        proj = tmp_path / "legacy-proj"
        result = runner.invoke(cli, ["init", str(proj), "--non-interactive"])
        assert result.exit_code == 0, result.output

        data = yaml.safe_load((proj / "agents.yaml").read_text())
        assert data.get("version") != 2
        assert "agent_1" in data["agents"]
        assert "agent_2" in data["agents"]
        assert "orchestrator" in data["agents"]

        registry = AgentRegistry.load(proj)
        assert registry.config.source == "legacy"
