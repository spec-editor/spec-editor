"""The MCP server enforces the root carried by reengineer launch config."""

import json

import pytest

from src.mcp.server import MCPHandler, _session_header
from src.providers.mcp_access import build_mcp_access
from src.tracing import implements_module, verifies
from tests.providers.test_mcp_access_registry_headers import _register

implements_module("COM-1703")


@pytest.mark.parametrize("transport", ["http", "stdio"])
@pytest.mark.parametrize("role", ["reengineer", "Reengineer-2"])
@pytest.mark.parametrize(
    "tool",
    [
        "get_file_tree",
        "search_code",
        "search_symbol",
        "search_semantic",
        "read_file",
    ],
)
def test_reengineer_access_allowlist_code_directory_boundary(
    tmp_path,
    monkeypatch,
    transport,
    role,
    tool,
):
    project = _register(monkeypatch, tmp_path, "tst", "http://127.0.0.1:4107/mcp")
    code = project / "code"
    code.mkdir()
    (code / "inside").mkdir()
    (code / "link").symlink_to(tmp_path, target_is_directory=True)
    access = build_mcp_access(
        project,
        role=role,
        code_dir="code",
        run_id="run",
        task_id="task",
        http_probe=lambda url: True,
    )
    headers = access.config["mcpServers"]["spec-editor"]["headers"]
    session = {}
    if transport == "http":
        session = {
            "role": headers["X-Agent-Role"],
            "code_dir": headers["X-Code-Dir"],
        }
    else:
        # A role launch starts no stdio server (COM-152); an engine serving
        # stdio takes the same launch scope from its environment.
        monkeypatch.setenv("SPEC_EDITOR_MCP_ROLE", headers["X-Agent-Role"])
        monkeypatch.setenv("SPEC_EDITOR_MCP_CODE_DIR", headers["X-Code-Dir"])
    seen = []
    monkeypatch.setattr(
        MCPHandler,
        "_get_state",
        lambda self, p: {
            "handlers": {tool: lambda **args: seen.append(args) or args},
        },
    )
    engine = MCPHandler(project_path=project, project_key="tst")
    token = _session_header.set(session or None)
    try:
        for outside in ("..", str(tmp_path), "link"):
            result = engine._dispatch_tool(
                {"name": tool, "arguments": {"code_dir": outside}}
            )
            assert result.get("isError"), result
        assert not seen
        for directory in (None, "inside"):
            args = {} if directory is None else {"code_dir": directory}
            result = engine._dispatch_tool({"name": tool, "arguments": args})
            assert not result.get("isError"), result
            body = json.loads(result["content"][0]["text"])
            assert body["code_dir"] == str(code / directory if directory else code)
    finally:
        _session_header.reset(token)


@pytest.mark.parametrize("tool", ["write_element", "write_elements"])
@verifies("COM-2743", note="no write record bypasses the relationship type check.")
def test_reengineer_write_refuses_inline_relationships(tmp_path, monkeypatch, tool):
    """"""
    project = _register(monkeypatch, tmp_path, "tst", "http://127.0.0.1:4107/mcp")
    seen = []
    monkeypatch.setattr(
        MCPHandler,
        "_get_state",
        lambda self, p: {"handlers": {tool: lambda **args: seen.append(args) or args}},
    )
    engine = MCPHandler(project_path=project, project_key="tst")
    record = {
        "id": "MOD-001",
        "provenance_source": "main.py:1",
        "relationships": {"invented_by_reengineer": [{"target": "MOD-002"}]},
    }
    token = _session_header.set({"role": "reengineer", "code_dir": str(project)})
    try:
        arguments = record if tool == "write_element" else {"elements": [record]}
        result = engine._dispatch_tool({"name": tool, "arguments": arguments})
    finally:
        _session_header.reset(token)
    assert result.get("isError"), result
    assert "use add_relationship" in result["content"][0]["text"]
    assert not seen


@verifies("COM-2787", note="a read, test-backed source still stores reviewed.")
def test_reengineer_write_status_is_always_reviewed(tmp_path, monkeypatch):
    """"""
    project = _register(monkeypatch, tmp_path, "tst", "http://127.0.0.1:4107/mcp")
    (project / "main.py").write_text("x = 1\n")
    (project / "test_main.py").write_text("def test_x(): pass\n")
    seen = []
    monkeypatch.setattr(
        MCPHandler,
        "_get_state",
        lambda self, p: {
            "handlers": {"write_element": lambda **args: seen.append(args) or args}
        },
    )
    engine = MCPHandler(project_path=project, project_key="tst")
    record = {"id": "MOD-001", "provenance_source": "main.py:1", "status": "confirmed"}
    token = _session_header.set({"role": "reengineer", "code_dir": str(project)})
    try:
        result = engine._dispatch_tool({"name": "write_element", "arguments": record})
    finally:
        _session_header.reset(token)
    assert not result.get("isError"), result
    assert seen[0]["status"] == "reviewed"


def test_reengineer_access_allowlist_real_file_tree_uses_code_root(
    tmp_path, monkeypatch
):
    project = _register(monkeypatch, tmp_path, "tst", "http://127.0.0.1:4107/mcp")
    code = project / "code"
    (code / "inside").mkdir(parents=True)
    (code / "inside/main.py").write_text("print('inside')\n")
    (project / "outside.py").write_text("print('outside')\n")
    (code / "escape").symlink_to(project, target_is_directory=True)
    monkeypatch.setattr(MCPHandler, "_get_state", lambda *a: {"handlers": handlers})
    handlers = {}
    engine = MCPHandler(project_path=project, project_key="tst")
    # Use the server's real handler wiring: it injects a core tree handler
    # after loading plugin tools, which must still honor the launch scope.
    engine._inject_project_tools(handlers, project, None)
    access = build_mcp_access(
        project,
        role="reengineer",
        code_dir=code,
        http_probe=lambda u: True,
    )
    config = access.config["mcpServers"]["spec-editor"]
    session = {"role": "reengineer", "code_dir": config["headers"]["X-Code-Dir"]}
    token = _session_header.set(session)
    try:
        for path, expected in ((None, code), ("inside", code / "inside")):
            result = engine._dispatch_tool(
                {
                    "name": "get_file_tree",
                    "arguments": {} if path is None else {"path": path},
                }
            )
            assert not result.get("isError"), result
            body = json.loads(result["content"][0]["text"])
            assert body["root"] == str(expected)
            assert "outside.py" not in body["files"]
        for path in ("..", str(project), "escape"):
            result = engine._dispatch_tool(
                {"name": "get_file_tree", "arguments": {"path": path}}
            )
            assert result.get("isError"), result
    finally:
        _session_header.reset(token)
