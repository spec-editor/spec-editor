"""Command-level tests: ``reengineer`` waits for the MCP server (COM-2809)."""

from __future__ import annotations

import json
import shlex
import shutil
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import verifies

pytestmark = pytest.mark.usefixtures("agent_runtime", "usable_model_pool")

#: Seconds after ``worker_start`` returns at which the server starts listening.
_LISTEN_DELAY_SECONDS = 10.0
_METHODOLOGY = (
    Path(__file__).resolve().parents[2] / "data" / "methodologies" / "waterfall.yaml"
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]  # nothing listens once it is closed


def _project_with_engine_port(project: Path, port: int) -> None:
    """Make ``project`` reengineerable, its registry record holding ``port``."""
    from src.config.project_registry import registry_home

    shutil.copy(_METHODOLOGY, project / "methodology.yaml")
    (project / "code").mkdir(exist_ok=True)
    registry = registry_home() / "projects.json"
    records = json.loads(registry.read_text(encoding="utf-8"))
    records["t"]["port"] = port
    registry.write_text(json.dumps(records), encoding="utf-8")


def _first_tool_call(project: Path) -> dict:
    """The first tool call of an agent launched on ``project``, as it sends it."""
    from src.providers.mcp_access import build_mcp_access

    access = build_mcp_access(project, role="reengineer", run_id="R1", task_id="T1")
    server = access.config["mcpServers"]["spec-editor"]
    request = urllib.request.Request(
        server["url"],
        data=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_project_info", "arguments": {}},
            }
        ).encode(),
        headers={**server["headers"], "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def _reengineer(project: Path):
    return CliRunner().invoke(
        cli,
        ["reengineer", str(project / "code"), "-p", str(project), "--json"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )


def run_with_late_server(project: Path, monkeypatch) -> None:
    """``reengineer`` against a server listening only 10 s after ``worker_start``."""
    from src.mcp import server as mcp_server

    port = _free_port()
    _project_with_engine_port(project, port)
    calls: list[str] = []
    seen: dict = {}
    servers: list = []
    engine = mcp_server.MCPHandler(project_path=project, project_key="t")
    monkeypatch.setattr(mcp_server._MCPHTTPHandler, "mcp_handler", engine)

    def listen() -> None:
        seen["listening_at"] = time.monotonic()
        server = mcp_server.bind_http_server("127.0.0.1", port, project)
        servers.append(server)
        server.serve_forever()

    timer = threading.Timer(_LISTEN_DELAY_SECONDS, listen)
    timer.daemon = True

    def fake(arguments, storage=None):
        command = arguments["command"]
        calls.append(command)
        if command == "worker_start":
            timer.start()
            seen["started_at"] = time.monotonic()
            return {"status": "ok"}
        if command == "enqueue_task":
            seen["queued_at"] = time.monotonic()
            # The agent claims the task at once and calls its first tool.
            seen["reply"] = _first_tool_call(project)
            return {"status": "ok", "task_id": "T1"}
        return {"items": [{"id": "T1", "status": "done"}]}

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", fake)
    try:
        out = _reengineer(project)
    finally:
        timer.cancel()
        for server in servers:
            server.shutdown()
            server.server_close()

    assert out.exit_code == 0, out.output
    assert calls[:2] == ["worker_start", "enqueue_task"]
    assert seen["queued_at"] >= seen["listening_at"]
    # The timer starts a moment before ``worker_start`` returns.
    assert seen["queued_at"] - seen["started_at"] >= _LISTEN_DELAY_SECONDS - 0.5
    result = seen["reply"]["result"]
    assert not result.get("isError"), result


@verifies("COM-2809.wait_for_project_mcp")
def test_reengineer_queues_only_after_late_server_answers(bound_project, monkeypatch):
    run_with_late_server(bound_project, monkeypatch)


@verifies("COM-2809.wait_for_project_mcp")
def test_reengineer_silent_server_queues_nothing(bound_project, monkeypatch):
    port = _free_port()
    _project_with_engine_port(bound_project, port)
    monkeypatch.setattr("src.cli.commands_agents._START_BOUND_SECONDS", 1.0)
    calls: list[str] = []

    def fake(arguments, storage=None):
        calls.append(arguments["command"])
        return {"status": "ok"}

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", fake)

    out = _reengineer(bound_project)

    assert out.exit_code == 1, out.output
    assert calls == ["worker_start"]  # nothing queued
    outcome = json.loads(out.stdout.strip().splitlines()[-1])
    stop = f"spec-editor agents stop --services -p {shlex.quote(str(bound_project))}"
    assert outcome["status"] == "error"
    assert outcome["message"] == (
        f"the project's MCP server did not answer on http://127.0.0.1:{port}/mcp; "
        f"stop with: {stop}"
    )
