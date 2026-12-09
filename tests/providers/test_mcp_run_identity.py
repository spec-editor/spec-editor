"""Run and task attribution survives persistent provider reuse."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config.project_registry import register_project, registry_home
from src.journal.context import run_context
from src.llm.gateway import LlmGateway
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.providers.mcp_access import McpAccessError, build_mcp_access, reengineer_scope
from src.tracing import implements_module

implements_module("COM-1369", "COM-1703")


def register(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: tst\n")
    monkeypatch.setattr("src.tracing._process_project", project.resolve())
    record = register_project(registry_home(), "tst", project)
    record["port"] = 4107
    (registry_home() / "projects.json").write_text(json.dumps({"tst": record}))
    monkeypatch.setattr("src.providers.mcp_access.probe_http", lambda url: True)
    return project


def test_registry_headers_use_gateway_run_and_queue_task(tmp_path, monkeypatch):
    project = register(tmp_path, monkeypatch)
    gateway = LlmGateway(project_path=project)
    with gateway.run("analyst", task_id="queue-17", run_id="model-23"):
        access = build_mcp_access(project, role="analyst")
    headers = access.config["mcpServers"]["spec-editor"]["headers"]
    assert headers == {
        "X-Project-Key": "tst",
        "X-Agent-Role": "analyst",
        "X-Run-Id": "model-23",
        "X-Task-Id": "queue-17",
    }


def test_reengineer_access_url_project_port_refreshes_each_run(tmp_path, monkeypatch):
    project = register(tmp_path, monkeypatch)
    provider = ClaudeCodeProvider(role="reengineer", project_path=project)
    gateway = LlmGateway(project_path=project)
    for number in (1, 2):
        code = project / f"code-{number}"
        with (
            reengineer_scope(code, f"task-{number}"),
            gateway.run(
                "reengineer",
                task_id=f"task-{number}",
                run_id=f"run-{number}",
            ),
        ):
            access = provider.resolve_mcp_access()
            assert provider.resolve_mcp_access() is access
        server = access.config["mcpServers"]["spec-editor"]
        assert server["url"] == "http://127.0.0.1:4107/mcp"
        assert server["headers"]["X-Run-Id"] == f"run-{number}"
        assert server["headers"]["X-Task-Id"] == f"task-{number}"
        assert server["headers"]["X-Code-Dir"] == str(code)


def test_registry_headers_explicit_identity_takes_precedence(tmp_path, monkeypatch):
    project = register(tmp_path, monkeypatch)
    with LlmGateway(project_path=project).run(
        "coder", task_id="ambient", run_id="ambient"
    ):
        access = build_mcp_access(
            project, role="coder", task_id="task-explicit", run_id="run-explicit"
        )
    headers = access.config["mcpServers"]["spec-editor"]["headers"]
    assert headers["X-Run-Id"] == "run-explicit"
    assert headers["X-Task-Id"] == "task-explicit"


def test_gateway_mcp_task_scope_is_restored(tmp_path, monkeypatch):
    project = register(tmp_path, monkeypatch)
    gateway = LlmGateway(project_path=project)
    with gateway.run("analyst", task_id="outer-task", run_id="outer-run"):
        with gateway.run("analyst", task_id="inner-task", run_id="inner-run"):
            inner = build_mcp_access(project, role="analyst")
        outer = build_mcp_access(project, role="analyst")
    assert (
        inner.config["mcpServers"]["spec-editor"]["headers"]["X-Task-Id"]
        == "inner-task"
    )
    assert (
        outer.config["mcpServers"]["spec-editor"]["headers"]["X-Task-Id"]
        == "outer-task"
    )


def test_mcp_access_uses_gateway_project_when_not_passed(tmp_path, monkeypatch):
    project = register(tmp_path, monkeypatch)
    with LlmGateway(project_path=project).run("analyst", task_id="task", run_id="run"):
        access = build_mcp_access(role="analyst")
    assert (
        access.config["mcpServers"]["spec-editor"]["headers"]["X-Project-Key"] == "tst"
    )


def test_mcp_access_without_project_refuses_without_probing(monkeypatch):
    def unexpected(*args):
        raise AssertionError("A run without a project must not choose a server")

    with run_context(project_path=None):
        with pytest.raises(McpAccessError, match="project is not specified"):
            build_mcp_access(http_probe=unexpected)


@pytest.mark.asyncio
async def test_role_session_preserves_registry_headers(tmp_path, monkeypatch):
    from src.providers.role_tools import McpRoleSession

    project = register(tmp_path, monkeypatch)
    with LlmGateway(project_path=project).run("analyst", task_id="task", run_id="run"):
        access = build_mcp_access(role="analyst")
    expected = access.config["mcpServers"]["spec-editor"]["headers"]
    captured = {}

    def client(**kwargs):
        captured.update(kwargs["headers"])
        return SimpleNamespace(aclose=AsyncMock())

    monkeypatch.setattr("src.providers.role_tools.httpx.AsyncClient", client)
    monkeypatch.setattr(
        "src.providers.role_tools.load_project_identity",
        lambda p: SimpleNamespace(key="other"),
    )
    monkeypatch.setattr(McpRoleSession, "rpc", AsyncMock(return_value={}))
    async with McpRoleSession(project, "analyst", access):
        assert captured == expected
