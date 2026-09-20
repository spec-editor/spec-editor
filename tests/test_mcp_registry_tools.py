"""Tests for the registry-backed MCP tools: registry_get, agent_health
(src/mcp/registry_tools.py, wired into src/mcp/server.py).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from src.mcp.server import MCPHandler

# ======================================================================
# Helpers
# ======================================================================

_EXAMPLE_AGENTS_YAML = (
    Path(__file__).resolve().parent.parent / "data" / "agents.example.yaml"
)


def _make_project(tmp_path: Path) -> None:
    """Minimal project: just enough methodology.yaml for MCPHandler to load."""
    (tmp_path / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir(exist_ok=True)


def _install_example_agents_yaml(tmp_path: Path) -> None:
    """Copy data/agents.example.yaml verbatim as <tmp_path>/agents.yaml.

    That fixture defines 5 agents (project-mgr, coder-1, coder-2, qa-1,
    devops), 3 llm_profiles (reasoning, cheap, claude_code_reasoning — the
    last one unused by any agent here, just a documented example), and a
    delegation policy where project-mgr may delegate to coder-*/qa-*/devops
    and coder-1 may delegate to qa-*.
    """
    shutil.copyfile(_EXAMPLE_AGENTS_YAML, tmp_path / "agents.yaml")


def _call(handler: MCPHandler, name: str, arguments: dict) -> dict:
    result = handler.handle_request(
        "tools/call", {"name": name, "arguments": arguments}
    )
    assert "isError" not in result, result
    return json.loads(result["content"][0]["text"])


# ======================================================================
# Tool registration: RO + RW mode
# ======================================================================


class TestToolRegistration:
    def test_tools_listed_in_ro_mode(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"registry_get", "agent_health"} <= names
        assert "write_element" not in names

    def test_tools_listed_in_rw_mode(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"registry_get", "agent_health"} <= names


# ======================================================================
# registry_get
# ======================================================================


class TestRegistryGet:
    def test_default_source_when_no_agents_yaml(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})
        assert data["source"] == "default"
        # Hardcoded defaults still come back in the expected shape.
        assert len(data["agents"]) > 0
        assert data["llm_profiles"] == {}

    def test_v2_shapes_and_delegation_edges(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        _install_example_agents_yaml(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})

        assert data["source"] == "v2"
        assert len(data["agents"]) == 5
        # 3rd profile ("claude_code_reasoning") is a documented example not
        # referenced by any agent above — see _install_example_agents_yaml.
        assert len(data["llm_profiles"]) == 3
        assert data["llm_profiles"]["claude_code_reasoning"]["chain"][0] == {
            "provider": "claude-code",
            "model": "opus",
        }

        agents_by_key = {a["key"]: a for a in data["agents"]}
        assert set(agents_by_key) == {
            "project-mgr", "coder-1", "coder-2", "qa-1", "devops",
        }

        # Team shape.
        assert len(data["teams"]) == 1
        team = data["teams"][0]
        assert team["key"] == "project"
        assert team["agents"] == ["project-mgr", "coder-1", "coder-2", "qa-1", "devops"]

        # Agent shape: llm_profile-resolved agent has llm == None (no direct
        # per-agent llm route — only a profile reference).
        coder1 = agents_by_key["coder-1"]
        assert coder1["role"] == "coding"
        assert coder1["llm_profile"] == "reasoning"
        assert coder1["llm"] is None
        assert coder1["budget"] == {"calls": 200, "cost_usd": 5.0, "time_min": 30}
        assert coder1["memory"] == {
            "personal": True, "customer": "read", "episodic": True,
        }
        assert coder1["delegation"] == {
            "may_delegate_to": ["qa-*"], "max_depth": 1, "max_children": 2,
        }
        assert coder1["gates"] == []
        assert coder1["paused"] is False

        # llm_profiles shape.
        reasoning = data["llm_profiles"]["reasoning"]
        assert reasoning["chain"] == [
            {"provider": "deepseek", "model": "deepseek/deepseek-reasoner"},
            {"provider": "openai", "model": "gpt-5"},
        ]
        assert reasoning["suspension"] == {
            "enabled": True, "failures": 3, "window_s": 300,
            "suspend_s": 300, "first_output_s": 30,
        }
        cheap = data["llm_profiles"]["cheap"]
        assert cheap["chain"] == [
            {"provider": "deepseek", "model": "deepseek/deepseek-chat"},
        ]

        # Delegation edges: project-mgr -> {coder-1, coder-2, qa-1, devops},
        # coder-1 -> qa-1. No self-edges anywhere.
        edges = {(e["from"], e["to"]) for e in data["delegation_edges"]}
        assert ("project-mgr", "coder-1") in edges
        assert ("project-mgr", "coder-2") in edges
        assert ("project-mgr", "qa-1") in edges
        assert ("project-mgr", "devops") in edges
        assert ("coder-1", "qa-1") in edges
        assert all(frm != to for frm, to in edges)
        assert len(edges) == 5

    def test_default_agents_have_no_roles_and_source_default(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})
        assert data["roles"] == []
        for agent in data["agents"]:
            assert agent["source"] == "default"
            assert agent["role_ref"] is None

    def test_roles_shape_and_agent_source_role_ref(self, tmp_path: Path) -> None:
        (tmp_path / "methodology.yaml").write_text(
            """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
roles:
  - name: coding
    title: Developer
    skills: [coding_agent]
    aspects: [modules]
""",
            encoding="utf-8",
        )
        (tmp_path / "source").mkdir(exist_ok=True)
        _install_example_agents_yaml(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})

        roles_by_name = {r["name"]: r for r in data["roles"]}
        assert roles_by_name["coding"]["source"] == "methodology"
        assert roles_by_name["coding"]["skills"] == ["coding_agent"]
        assert roles_by_name["coding"]["aspects"] == ["modules"]

        agents_by_key = {a["key"]: a for a in data["agents"]}
        for agent in agents_by_key.values():
            assert "source" in agent
            assert "role_ref" in agent
        # coder-1/coder-2 declare role: coding, which matches the
        # methodology role name -> role_ref auto-inferred.
        assert agents_by_key["coder-1"]["role_ref"] == "coding"
        assert agents_by_key["coder-1"]["source"] == "yaml"
        # project-mgr's role ("project-manager") matches no role -> None.
        assert agents_by_key["project-mgr"]["role_ref"] is None


# ======================================================================
# agent_health
# ======================================================================


class TestAgentHealth:
    """The ratios/health-level-from-real-events case is covered by the
    plugin's own test suite (agent_stats is plugin-owned) — this one
    needs no agent_stats content (zero events -> zero counters -> "ok"
    trivially), so it stays."""

    def test_default_registry_has_no_suspended_routes_and_is_ok(
        self, tmp_path: Path
    ) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "agent_health", {"project_path": str(tmp_path)})
        assert data["agents"]
        for info in data["agents"].values():
            assert info["suspended_routes"] == []
            assert info["last_profile_decision"] is None
            assert info["health"] == "ok"
        assert "generated_at" in data
