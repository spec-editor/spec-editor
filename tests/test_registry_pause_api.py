"""The registry requires the system pause API (COM-516, REQ-010)."""

import builtins
import json
import runpy
from pathlib import Path

import pytest

from src.mcp import registry_tools, system_tools
from src.mcp.server import MCPHandler
from src.tracing import verifies


@pytest.mark.parametrize("missing", ["get_pause_since", "get_pause_state"])
def test_registry_requires_pause_api(monkeypatch, missing):
    """A missing required API must prevent loading, not hide persisted pauses."""
    monkeypatch.delattr(system_tools, missing)

    with pytest.raises(ImportError, match=missing):
        runpy.run_path(registry_tools.__file__)


def test_registry_surfaces_pause_module_import_failure(monkeypatch):
    """Dependency import failures must retain their original diagnostic."""
    original_import = builtins.__import__

    def import_module(name, *args, **kwargs):
        if name == "src.mcp.system_tools":
            raise ImportError("pause dependency failed")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_module)
    with pytest.raises(ImportError, match="pause dependency failed"):
        runpy.run_path(registry_tools.__file__)


@pytest.mark.parametrize("tool", ["agent_health", "pipeline_status"])
def test_registry_mcp_reports_persisted_pause_metadata(
    tmp_path: Path, monkeypatch, tool
):
    """The MCP answer includes the system API's actual pause flag and timestamp."""
    (tmp_path / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects: []\n", encoding="utf-8"
    )
    handler = MCPHandler(project_path=tmp_path, writable=False)
    registry = registry_tools.AgentRegistry.load(tmp_path)
    agent = next(iter(registry.config.agents))
    role = registry.config.agents[agent].role
    since = "2026-10-20T10:00:00+00:00"
    tasks = tmp_path / "tasks"
    tasks.mkdir(exist_ok=True)
    (tasks / "_pause_state.json").write_text(
        json.dumps({f"agent:{role}": True, "_since": {role: since}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(system_tools, "_pause_state", {})
    monkeypatch.setattr(system_tools, "_pause_since", {})
    monkeypatch.setattr(system_tools, "_pause_actor", {})
    monkeypatch.setattr(system_tools, "_pause_reason", {})

    response = handler.handle_request("tools/call", {"name": tool, "arguments": {}})

    assert not response.get("isError"), response
    data = json.loads(response["content"][0]["text"])
    if tool == "agent_health":
        health = data["agents"][agent]
        assert health["paused"] is True
        assert health["paused_since"] == since
    else:
        assert data["roles"][agent] == "stopped"
        assert since in data["paused_roles"][role]


@pytest.mark.parametrize(
    "pause_argument",
    [{}, *({"paused": value} for value in (None, 0, 1, "", "false", "true", [], {}))],
)
def test_agent_pause_requires_an_explicit_boolean(
    tmp_path, monkeypatch, pause_argument
):
    """COM-1854: an incomplete or malformed toggle cannot resume a role."""
    monkeypatch.setattr(system_tools, "_receiver_pause_lift_check", lambda p: ("", ""))
    monkeypatch.setattr("src.tracing.emit_op_event", lambda *a, **kw: None)
    arguments = {
        "command": "set_agent_paused",
        "project_path": str(tmp_path),
        "agent": "delivery-coordinator",
    }
    assert (
        system_tools.handle_system_command({**arguments, "paused": True})["paused"]
        is True
    )
    pause_file = system_tools._pause_file(str(tmp_path))
    saved = pause_file.read_bytes()

    result = system_tools.handle_system_command({**arguments, **pause_argument})

    assert result["status"] == "error"
    assert "paused" in result["message"]
    assert pause_file.read_bytes() == saved
    system_tools._pause_state.clear()
    system_tools._pause_since.clear()
    assert system_tools.effective_paused_roles(str(tmp_path)) == [
        "delivery-coordinator"
    ]
    assert (
        system_tools.handle_system_command({**arguments, "paused": False})["paused"]
        is False
    )


def _set_paused(tmp_path, agent, paused=True, reason=None):
    arguments = {
        "command": "set_agent_paused",
        "project_path": str(tmp_path),
        "agent": agent,
        "paused": paused,
    }
    if reason is not None:
        arguments["reason"] = reason
    return system_tools.handle_system_command(arguments)


def _restart_loop():
    """A fresh process holds no pause flags until the saved file is read."""
    system_tools._pause_state.clear()
    system_tools._pause_since.clear()
    system_tools._pause_actor.clear()
    system_tools._pause_reason.clear()


@pytest.fixture
def pause_project(tmp_path, monkeypatch):
    (tmp_path / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects: []\n", encoding="utf-8"
    )
    monkeypatch.setattr(system_tools, "_receiver_pause_lift_check", lambda p: ("", ""))
    monkeypatch.setattr("src.tracing.emit_op_event", lambda *a, **kw: None)
    monkeypatch.setattr(system_tools, "_pause_state", {})
    monkeypatch.setattr(system_tools, "_pause_since", {})
    monkeypatch.setattr(system_tools, "_pause_actor", {})
    monkeypatch.setattr(system_tools, "_pause_reason", {})
    return tmp_path


def test_role_pause_survives_loop_restart_until_explicit_resume(pause_project):
    """COM-1854: pipeline_status lists the same paused_roles after a restart."""
    for role in ("delivery-coordinator", "analysis-coordinator"):
        assert _set_paused(pause_project, role)["paused"] is True
    assert (pause_project / "tasks" / system_tools._PAUSE_STATE_FILE).is_file()

    _restart_loop()
    handler = MCPHandler(project_path=pause_project, writable=False)
    response = handler.handle_request(
        "tools/call", {"name": "pipeline_status", "arguments": {}}
    )

    assert not response.get("isError"), response
    data = json.loads(response["content"][0]["text"])
    assert sorted(data["paused_roles"]) == [
        "analysis-coordinator",
        "delivery-coordinator",
    ]

    _restart_loop()
    assert _set_paused(pause_project, "delivery-coordinator", False)["paused"] is False
    _restart_loop()
    assert system_tools.effective_paused_roles(str(pause_project)) == [
        "analysis-coordinator"
    ]


def test_old_role_name_pause_is_stored_under_current_role(pause_project):
    """COM-1855: pausing project-mgr pauses delivery-coordinator."""
    result = _set_paused(pause_project, "project-mgr")

    assert result["status"] == "ok"
    assert result["agent"] == "delivery-coordinator"
    assert result["paused"] is True
    assert result["paused_roles"] == ["delivery-coordinator"]
    _restart_loop()
    assert system_tools.get_pause_state(str(pause_project)) == {
        "agent:delivery-coordinator": True
    }
    assert system_tools.effective_paused_roles(str(pause_project)) == [
        "delivery-coordinator"
    ]


@verifies("COM-1854")
def test_role_pause_and_reason_survive_server_and_loop_restart(pause_project):
    """A role paused with a reason stays paused with its reason across server and loop restarts."""
    reason = "holding coding during release audit"
    server_before = MCPHandler(project_path=pause_project, writable=True)
    pause_response = server_before.handle_request(
        "tools/call",
        {
            "name": "spec_editor_system",
            "arguments": {
                "command": "set_agent_paused",
                "agent": "coding",
                "paused": True,
                "reason": reason,
            },
        },
    )
    assert not pause_response.get("isError"), pause_response
    pause_payload = json.loads(pause_response["content"][0]["text"])
    assert pause_payload["status"] == "ok"
    assert pause_payload["paused"] is True
    assert pause_payload["reason"] == reason
    assert "coding" in pause_payload["paused_roles"]
    since = system_tools.get_pause_since(str(pause_project))["coding"]

    # Server restart: drop all in-memory pause state and create a new MCPHandler.
    _restart_loop()
    server_after = MCPHandler(project_path=pause_project, writable=False)
    status_response = server_after.handle_request(
        "tools/call", {"name": "pipeline_status", "arguments": {}}
    )
    assert not status_response.get("isError"), status_response
    status_data = json.loads(status_response["content"][0]["text"])
    assert "coding" in status_data["paused_roles"]
    assert reason in status_data["paused_roles"]["coding"]
    assert since in status_data["paused_roles"]["coding"]

    health_response = server_after.handle_request(
        "tools/call", {"name": "agent_health", "arguments": {}}
    )
    assert not health_response.get("isError"), health_response
    health_data = json.loads(health_response["content"][0]["text"])
    coding_agents = [
        info
        for info in health_data["agents"].values()
        if info.get("paused") is True and info.get("paused_reason") == reason
    ]
    assert coding_agents

    # Execution-loop restart: drop in-memory state, reload as loop startup does.
    _restart_loop()
    restored_state = system_tools.get_pause_state(str(pause_project))
    assert restored_state.get("agent:coding") is True
    assert system_tools.get_pause_reasons(str(pause_project)).get("coding") == reason
    loop_status = registry_tools.pipeline_status(pause_project)
    assert "coding" in loop_status["paused_roles"]
    assert reason in loop_status["paused_roles"]["coding"]
    assert since in loop_status["paused_roles"]["coding"]

    # Explicit resume clears both the pause and its stored reason.
    resume_result = _set_paused(pause_project, "coding", False)
    assert resume_result["status"] == "ok"
    assert resume_result["paused"] is False
    _restart_loop()
    after_resume = registry_tools.pipeline_status(pause_project)
    assert "coding" not in after_resume["paused_roles"]
    assert "coding" not in system_tools.get_pause_reasons(str(pause_project))
