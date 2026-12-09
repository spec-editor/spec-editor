""""""

import json
import threading
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from src.config.project_registry import register_project, registry_home
from src.dispatcher import resolve_engine_url
from src.mcp.server import MCPHandler, _MCPHTTPHandler
from src.providers.mcp_access import build_mcp_access
from src.tracing import implements_module, verifies

implements_module(
    "COM-1369", note="MCP config built from the project's registry record."
)


def _register(monkeypatch, tmp_path, key, url):
    home = tmp_path / "home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    proj = tmp_path / key
    proj.mkdir()
    rec = register_project(registry_home(), key, proj)
    rec["home"] = False
    if url:
        rec["port"] = int(url.rsplit(":", 1)[1].split("/")[0])
    (home / "projects.json").write_text(
        json.dumps({**json.loads((home / "projects.json").read_text()), key: rec})
    )
    return proj


@contextmanager
def _http_server(handler):
    with HTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_build_mcp_access_registry_headers_for_project_b(monkeypatch, tmp_path):
    _register(monkeypatch, tmp_path, "AAA", "http://127.0.0.1:4001/mcp")
    proj_b = _register(monkeypatch, tmp_path, "BBB", "http://127.0.0.1:4002/mcp")
    access = build_mcp_access(
        proj_b, role="coder", run_id="run-7", task_id="T-9", http_probe=lambda u: True
    )
    server = access.config["mcpServers"]["spec-editor"]
    assert access.transport == "http"
    assert access.url == server["url"]
    assert server["url"] == "http://127.0.0.1:4002/mcp"
    assert server["headers"] == {
        "X-Project-Key": "BBB",
        "X-Agent-Role": "coder",
        "X-Run-Id": "run-7",
        "X-Task-Id": "T-9",
    }


def test_build_mcp_access_registry_headers_engine_refuses_foreign_key(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(MCPHandler, "_get_state", lambda self, p: {})
    engine = MCPHandler(project_path=tmp_path, project_key="BBB")
    assert engine.check_project_key(None) is True  # no key = own project (SRC-BUG-512)
    assert engine.check_project_key("AAA") is False
    assert engine.check_project_key("BBB") is True


@pytest.mark.usefixtures("loopback_listener")
@pytest.mark.parametrize("key", ["AAA", "BBB", None])
@pytest.mark.parametrize("strict", [False, True])
def test_registry_headers_http_engine_refuses_foreign_key(
    tmp_path, monkeypatch, key, strict
):
    project = _register(monkeypatch, tmp_path, "BBB", "")
    monkeypatch.setattr(MCPHandler, "_get_state", lambda self, p: {})
    engine = MCPHandler(project_path=project, project_key="BBB")
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: strict))
    calls = []
    result = {"content": [{"type": "text", "text": "own project"}]}
    monkeypatch.setattr(
        engine, "_dispatch_tool", lambda params: calls.append(params) or result
    )
    monkeypatch.setattr(engine, "_record_tool_call", lambda *a, **kw: None)

    class EngineHTTPHandler(_MCPHTTPHandler):
        mcp_handler = engine

    params = {"name": "read_element", "arguments": {"element_id": "COM-1369"}}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    with _http_server(EngineHTTPHandler) as server:
        conn = HTTPConnection(*server.server_address, timeout=5)
        try:
            conn.request(
                "POST",
                "/mcp",
                body=json.dumps(request),
                headers={"X-Project-Key": key} if key is not None else {},
            )
            response = conn.getresponse()
            body = json.loads(response.read())
        finally:
            conn.close()

    if key == "AAA" or (strict and key is None):
        assert response.status == 403
        assert body == {"error": "project_mismatch"}
        assert calls == []
    else:
        assert response.status == 200
        assert body == {"jsonrpc": "2.0", "id": 1, "result": result}
        assert calls == [params]


@pytest.mark.parametrize("stdio_available", [False, True])
@pytest.mark.parametrize("other_registered", [False, True])
def test_build_mcp_access_no_registry_record_not_default_port(
    tmp_path, monkeypatch, stdio_available, other_registered
):
    from src.providers.mcp_access import McpAccessError

    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    if other_registered:
        _register(monkeypatch, tmp_path, "OTHER", "http://127.0.0.1:4001/mcp")
    monkeypatch.setattr(
        "src.dispatcher.resolve_engine_url",
        lambda *a: pytest.fail("an unregistered project must not resolve an address"),
    )
    probed = []
    with pytest.raises(McpAccessError, match="no registry record"):
        build_mcp_access(
            tmp_path,
            role="coder",
            http_probe=lambda u: probed.append(u) or True,
        )
    assert probed == []


def test_reengineer_access_allowlist(tmp_path, monkeypatch):
    from src.providers.mcp_access import READ_ONLY_TOOLS, REENGINEER_TOOLS

    project = _register(monkeypatch, tmp_path, "CCC", "http://127.0.0.1:4003/mcp")
    access = build_mcp_access(project, role="reengineer", http_probe=lambda u: True)
    assert set(access.allowed_tools) == set(READ_ONLY_TOOLS + REENGINEER_TOOLS)
    for tool in (
        "get_file_tree",
        "search_code",
        "read_file",
        "write_element",
        "add_relationship",
    ):
        assert tool in access.allowed_tools


def test_reengineer_access_url_project_port(tmp_path, monkeypatch):
    proj = _register(monkeypatch, tmp_path, "CCC", "http://127.0.0.1:4003/mcp")
    probed = []
    access = build_mcp_access(
        proj,
        role="reengineer",
        run_id="r1",
        task_id="T-1",
        http_probe=lambda u: probed.append(u) or True,
    )
    assert probed == ["http://127.0.0.1:4003/mcp"]
    server = access.config["mcpServers"]["spec-editor"]
    assert server["url"] == "http://127.0.0.1:4003/mcp"
    assert server["headers"]["X-Agent-Role"] == "reengineer"


def test_reengineer_access_allowlist_relative_project_uses_project_root(
    tmp_path, monkeypatch
):
    project = _register(monkeypatch, tmp_path, "CCC", "http://127.0.0.1:4003/mcp")
    monkeypatch.chdir(tmp_path)
    access = build_mcp_access("CCC", role="reengineer", http_probe=lambda u: True)
    server = access.config["mcpServers"]["spec-editor"]
    assert server["headers"]["X-Code-Dir"] == str(project)


def test_reengineer_cli_command(tmp_path, monkeypatch):
    project = _register(monkeypatch, tmp_path, "CCC", "http://127.0.0.1:4003/mcp")
    args = build_mcp_access(
        project, role="reengineer", http_probe=lambda u: True
    ).cli_args()
    allowed = args[args.index("--allowed-tools") + 1].split(",")
    assert "mcp__spec-editor__write_element" in allowed
    assert "mcp__spec-editor__search_code" in allowed


def test_reengineer_access_url_project_port_and_code_scope_per_task(
    tmp_path, monkeypatch
):
    from src.providers.claude_code_provider import ClaudeCodeProvider
    from src.providers.mcp_access import reengineer_scope

    project = _register(monkeypatch, tmp_path, "DDD", "http://127.0.0.1:4004/mcp")
    monkeypatch.setattr("src.providers.mcp_access.probe_http", lambda url: True)
    monkeypatch.setattr(
        "src.providers.claude_code_provider.emit_mcp_access_resolved",
        lambda *a, **kw: None,
    )
    provider = ClaudeCodeProvider(role="reengineer", project_path=project)
    first = project / "first"
    with reengineer_scope(first, "task-1"):
        access = provider.resolve_mcp_access()
        assert provider.resolve_mcp_access() is access
        server = access.config["mcpServers"]["spec-editor"]
        assert server["url"] == "http://127.0.0.1:4004/mcp"
        assert server["headers"]["X-Code-Dir"] == str(first)
        assert server["headers"]["X-Task-Id"] == "task-1"
    with reengineer_scope(project / "second", "task-2"):
        server = provider.resolve_mcp_access().config["mcpServers"]["spec-editor"]
        assert server["headers"]["X-Code-Dir"] == str(project / "second")
        assert server["headers"]["X-Run-Id"] == "task-2"


def test_registry_headers_record_without_engine_url_gives_http_from_resolver(
    tmp_path, monkeypatch
):
    project = _register(monkeypatch, tmp_path, "CCC", "")
    record = json.loads((registry_home() / "projects.json").read_text())["CCC"]
    assert record == {"path": str(project), "home": False}
    resolved = []

    def resolve(project_path, project_record):
        resolved.append((project_path, project_record))
        return "http://127.0.0.1:4555"

    monkeypatch.setattr("src.dispatcher.resolve_engine_url", resolve)
    probed = []
    access = build_mcp_access(
        project,
        role="tester",
        run_id="run-1",
        task_id="task-2",
        http_probe=lambda u: probed.append(u) or True,
    )
    assert probed == ["http://127.0.0.1:4555/mcp"]
    assert resolved == [(project, record)]
    assert access.transport == "http"
    assert access.url == probed[0]
    server = access.config["mcpServers"]["spec-editor"]
    assert server["url"] == "http://127.0.0.1:4555/mcp"
    assert server["headers"] == {
        "X-Project-Key": "CCC",
        "X-Agent-Role": "tester",
        "X-Run-Id": "run-1",
        "X-Task-Id": "task-2",
    }


@pytest.mark.asyncio
async def test_no_registry_record_refuses_provider_run_before_launch(
    tmp_path, monkeypatch
):
    from unittest.mock import AsyncMock

    from src.providers.base import Message, MessageRole
    from src.providers.claude_code_provider import ClaudeCodeProvider
    from src.providers.mcp_access import McpAccessError

    _register(monkeypatch, tmp_path, "OTHER", "http://127.0.0.1:4003/mcp")
    provider = ClaudeCodeProvider(role="reengineer", project_path=tmp_path)
    launch = AsyncMock()
    monkeypatch.setattr(provider, "_run_cli", launch)
    with pytest.raises(McpAccessError, match="no registry record"):
        await provider.complete([Message(role=MessageRole.USER, content="Scan code")])
    launch.assert_not_called()


def test_no_registry_record_account_probe_reports_refusal(tmp_path, monkeypatch):
    from src.providers.provider_setup import probe_account_mcp

    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    result = probe_account_mcp(tmp_path)
    assert result["status"] == "failed"
    assert "no registry record" in result["reason"]


@pytest.mark.parametrize("key", ["AAA", "BBB", ""])
def test_registry_headers_stdio_checks_project_key(tmp_path, monkeypatch, key):
    monkeypatch.setattr(MCPHandler, "_get_state", lambda self, p: {})
    monkeypatch.setenv("SPEC_EDITOR_MCP_PROJECT_KEY", key)
    engine = MCPHandler(project_path=tmp_path, project_key="BBB")
    calls = []
    monkeypatch.setattr(
        engine, "_dispatch_tool", lambda params: calls.append(params) or {}
    )
    monkeypatch.setattr(engine, "_record_tool_call", lambda *a, **kw: None)
    result = engine.handle_request("tools/call", {"name": "read_element"})
    assert bool(calls) == (key != "AAA")
    assert bool(result.get("isError")) == (key == "AAA")


@pytest.mark.usefixtures("loopback_listener")
@verifies("COM-1369", note="record holds only path and home; a stub engine")
def test_registry_headers_record_without_engine_url_stub_engine_answers_get_mcp(
    tmp_path, monkeypatch
):
    """
    answering GET /mcp gives HTTP through the default probe, stdio never tried."""
    requests = []

    class _Engine(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200 if self.path == "/mcp" else 404)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    with _http_server(_Engine) as server:
        port = server.server_address[1]
        project = _register(monkeypatch, tmp_path, "SE", "")
        record = json.loads((tmp_path / "home" / "projects.json").read_text())["SE"]
        assert record == {"path": str(project), "home": False}
        monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", str(port))
        expected_url = f"{resolve_engine_url(project, record)}/mcp"
        assert expected_url == f"http://127.0.0.1:{port}/mcp"
        access = build_mcp_access(
            project,
            role="analyst",
            run_id="r1",
            task_id="t1",
        )
    assert requests == ["/mcp"]
    assert access.transport == "http"
    assert access.available is True
    assert access.warning is None
    assert access.url == expected_url
    cfg = access.config["mcpServers"]["spec-editor"]
    assert cfg == {
        "type": "http",
        "url": expected_url,
        "headers": {
            "X-Project-Key": "SE",
            "X-Agent-Role": "analyst",
            "X-Run-Id": "r1",
            "X-Task-Id": "t1",
        },
    }
    args = access.cli_args()
    assert json.loads(args[args.index("--mcp-config") + 1]) == access.config
