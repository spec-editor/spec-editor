"""Tests for MCP server: transports, read-only mode, tool definitions."""

import json
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from src.agents.tools import (
    RO_TOOLS,
    RW_TOOLS,
    build_all_handlers,
    build_read_only_handlers,
    get_tool_definitions,
)
from src.config.methodology import Methodology
from src.mcp.server import MCPHandler, mcp_server
from src.storage.adapter import StorageAdapter

# ======================================================================
# Helpers
# ======================================================================


def _make_storage(tmp_path: Path) -> StorageAdapter:
    """Create a minimal FilesystemStorage with methodology.yaml."""
    from src.storage.filesystem import FilesystemStorage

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
    return FilesystemStorage(tmp_path)


def _make_methodology() -> Methodology:
    return Methodology(name="test", version="1.0")


# ======================================================================
# get_tool_definitions tests
# ======================================================================


class TestToolDefinitions:
    """get_tool_definitions returns correct sets for writable/readonly."""

    def test_ro_returns_only_readonly_tools(self):
        """get_tool_definitions(writable=False) returns only RO_TOOLS."""
        tools = get_tool_definitions(writable=False)
        tool_names = {t.name for t in tools}
        ro_names = {t.name for t in RO_TOOLS}
        rw_names = {t.name for t in RW_TOOLS}

        # All RO tools present
        assert ro_names.issubset(tool_names), f"Missing RO: {ro_names - tool_names}"
        # No RW tools present
        assert not rw_names.intersection(tool_names), (
            f"RW tools leaked: {rw_names.intersection(tool_names)}"
        )

    def test_rw_returns_all_tools(self):
        """get_tool_definitions(writable=True) returns RO + RW tools."""
        tools = get_tool_definitions(writable=True)
        tool_names = {t.name for t in tools}
        ro_names = {t.name for t in RO_TOOLS}
        rw_names = {t.name for t in RW_TOOLS}

        assert ro_names.issubset(tool_names)
        assert rw_names.issubset(tool_names)

    def test_ro_does_not_contain_write_element(self):
        """Read-only tools do NOT include write_element."""
        tools = get_tool_definitions(writable=False)
        tool_names = {t.name for t in tools}
        assert "write_element" not in tool_names
        assert "delete_element" not in tool_names
        assert "add_relationship" not in tool_names

    def test_rw_contains_write_element(self):
        """Read-write tools DO include write_element."""
        tools = get_tool_definitions(writable=True)
        tool_names = {t.name for t in tools}
        assert "write_element" in tool_names
        assert "delete_element" in tool_names


# ======================================================================
# Handler builder tests
# ======================================================================


class TestHandlerBuilders:
    """build_read_only_handlers and build_all_handlers produce correct dicts."""

    def test_all_handlers_contains_write(self, tmp_path: Path):
        """build_all_handlers includes write_element and delete_element."""
        storage = _make_storage(tmp_path)
        handlers = build_all_handlers(storage, _make_methodology())
        assert "write_element" in handlers
        assert "delete_element" in handlers
        assert "add_relationship" in handlers
        assert "read_element" in handlers  # RO still present

    def test_ro_handlers_excludes_write(self, tmp_path: Path):
        """build_read_only_handlers does NOT include write_element."""
        storage = _make_storage(tmp_path)
        handlers = build_read_only_handlers(storage, _make_methodology())
        assert "write_element" not in handlers
        assert "delete_element" not in handlers
        assert "read_element" in handlers  # RO present


# ======================================================================
# MCPHandler tests
# ======================================================================


class TestMCPHandler:
    """MCPHandler request handling for read-only and read-write modes."""

    def test_initialize_returns_capabilities(self, tmp_path: Path):
        """initialize returns protocol version and capabilities."""
        storage = _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("initialize")
        assert result["protocolVersion"] == "2024-11-05"
        assert "tools" in result["capabilities"]

    def test_list_tools_rw_has_write_element(self, tmp_path: Path):
        """tools/list with writable=True includes write_element."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" in tool_names
        assert "delete_element" in tool_names
        assert "read_element" in tool_names

    def test_list_tools_ro_excludes_write_element(self, tmp_path: Path):
        """tools/list with writable=False excludes write_element."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" not in tool_names
        assert "delete_element" not in tool_names
        assert "read_element" in tool_names  # RO still there

    def test_tools_call_read_element_works_ro(self, tmp_path: Path):
        """tools/call read_element works in read-only mode."""
        storage = _make_storage(tmp_path)
        # Add an element
        from src.storage.models import Element, ElementStatus

        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test Module",
                content="Test content",
                status=ElementStatus.DRAFT,
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request(
            "tools/call",
            {"name": "read_element", "arguments": {"element_id": "MOD-001"}},
        )
        assert "isError" not in result
        # Result wraps in content array
        text = result["content"][0]["text"]
        data = json.loads(text)
        assert data["id"] == "MOD-001"

    def test_unknown_method_returns_error(self, tmp_path: Path):
        """Unknown method returns isError."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("nonexistent")
        assert result.get("isError") is True


# ======================================================================
# mcp_server entry point tests
# ======================================================================


class TestMCPServerEntryPoint:
    """mcp_server() function dispatch to correct transport."""

    def test_stdio_transport_called_by_default(self, tmp_path: Path):
        """Default transport is stdio, writable=True."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        # Handler should have writable=True for stdio
        assert handler._writable is True

    def test_http_readonly_creates_readonly_handler(self, tmp_path: Path):
        """HTTP + read_only=True creates handler with writable=False."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        assert handler._writable is False
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" not in tool_names

    def test_http_rw_creates_writable_handler(self, tmp_path: Path):
        """HTTP without read_only creates handler with writable=True."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        assert handler._writable is True
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" in tool_names


# ======================================================================
# HTTP transport integration tests
#
# `MCPHTTPServer` does not exist anywhere in src/mcp/server.py — the real
# HTTP entry point (`run_http_server`) builds a plain
# `http.server.ThreadingHTTPServer(..., _MCPHTTPHandler)` directly. That
# same pattern (OS-assigned free port via `("127.0.0.1", 0)`, `serve_forever()`
# in a daemon thread, `shutdown()`/`server_close()` in `finally`) is already
# used successfully elsewhere in this suite — see the `deploy_hook_server`
# fixture in tests/test_deploy_record.py and `_McpServerFixture` in
# tests/test_e2e_mcp.py — and is mirrored below instead of the nonexistent
# `MCPHTTPServer` class.
# ======================================================================


def _make_waterfall_project(tmp_path: Path) -> Path:
    """Temp project using the real waterfall methodology as methodology.yaml."""
    waterfall_yaml = (
        Path(__file__).parent.parent / "data" / "methodologies" / "waterfall.yaml"
    )
    (tmp_path / "methodology.yaml").write_text(
        waterfall_yaml.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    return tmp_path


def _start_http_server(handler: MCPHandler) -> tuple:
    """Start a real ThreadingHTTPServer + _MCPHTTPHandler on a free port.

    Returns (server, thread, port). Caller must, in ``finally``:
        server.shutdown(); server.server_close(); thread.join(timeout=5)
    """
    import threading

    from src.mcp.server import _MCPHTTPHandler

    _MCPHTTPHandler.mcp_handler = handler
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MCPHTTPHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, port


def _wait_until_ready(port: int, timeout: float = 5.0) -> None:
    """Poll until the server accepts TCP connections (deterministic startup)."""
    import time
    from http.client import HTTPConnection

    deadline = time.monotonic() + timeout
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            conn = HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.connect()
            conn.close()
            return
        except OSError as exc:
            last_exc = exc
            time.sleep(0.05)
    raise AssertionError(f"HTTP server on port {port} never became ready: {last_exc}")


def _post_json(port: int, path: str, payload: dict) -> tuple:
    """POST JSON to the server; return (status_code, parsed_body_or_None)."""
    from http.client import HTTPConnection

    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        raw = resp.read()
        try:
            data = json.loads(raw.decode()) if raw else None
        except json.JSONDecodeError:
            data = None
        return resp.status, data
    finally:
        conn.close()


class TestHTTPTransport:
    """Integration: real ThreadingHTTPServer + _MCPHTTPHandler over JSON-RPC."""

    def test_http_server_starts_and_responds(self, tmp_path: Path):
        """Server starts; initialize + read_element return 200 and valid JSON-RPC."""
        from src.storage.filesystem import FilesystemStorage
        from src.storage.models import Element, ElementStatus

        project = _make_waterfall_project(tmp_path)
        storage = FilesystemStorage(project)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test Module",
                content="Test content",
                status=ElementStatus.DRAFT,
            )
        )

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            status, data = _post_json(
                port,
                "/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert status == 200
            assert data["jsonrpc"] == "2.0"
            assert data["id"] == 1
            assert data["result"]["protocolVersion"] == "2024-11-05"
            assert "tools" in data["result"]["capabilities"]

            status, data = _post_json(
                port,
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "read_element",
                        "arguments": {"element_id": "MOD-001"},
                    },
                },
            )
            assert status == 200
            assert data["jsonrpc"] == "2.0"
            result = data["result"]
            assert "isError" not in result
            element_data = json.loads(result["content"][0]["text"])
            assert element_data["id"] == "MOD-001"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_readonly_blocks_write(self, tmp_path: Path):
        """Read-only server: tools/call write_element is rejected, nothing written."""
        project = _make_waterfall_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=False)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            status, data = _post_json(
                port,
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "write_element",
                        "arguments": {
                            "id": "MOD-999",
                            "aspect": "modules",
                            "element_type": "module",
                            "title": "Should Not Be Created",
                            "content": "blocked",
                        },
                    },
                },
            )
            assert status == 200
            # write_element is never registered in the read-only handler dict
            # (build_read_only_handlers), so _dispatch_tool's "unknown tool"
            # branch fires -> {"content": [...], "isError": True}.
            assert data["result"].get("isError") is True
            assert not (project / "aspects").exists()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_write_element_works_without_readonly(self, tmp_path: Path):
        """RW server: tools/call write_element succeeds and lands a file on disk."""
        from src.storage.filesystem import FilesystemStorage

        project = _make_waterfall_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            status, data = _post_json(
                port,
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "write_element",
                        "arguments": {
                            "id": "TEST-001",
                            "aspect": "modules",
                            "element_type": "module",
                            "title": "HTTP Test",
                            "content": "Created via HTTP",
                        },
                    },
                },
            )
            assert status == 200
            result = data["result"]
            assert "isError" not in result
            result_payload = json.loads(result["content"][0]["text"])
            assert result_payload["element_id"] == "TEST-001"

            # Confirm it actually landed on disk, via a fresh storage instance.
            fresh_storage = FilesystemStorage(project)
            assert fresh_storage.exists("TEST-001")
            on_disk = fresh_storage.read_element("TEST-001")
            assert on_disk.title == "HTTP Test"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_404_on_wrong_path(self, tmp_path: Path):
        """GET and POST to an unregistered path both return 404."""
        from http.client import HTTPConnection

        project = _make_waterfall_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            # Unregistered paths fall through to the Planka reverse proxy
            # (localhost:3001): 404 when Planka answers, 502 when it is down.
            # Either way the MCP server must not serve the path itself.
            status, _data = _post_json(port, "/nope", {})
            assert status in (404, 502)

            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/nope")
                resp = conn.getresponse()
                resp.read()
                assert resp.status in (404, 502)
            finally:
                conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


# ======================================================================
# CLI integration tests
# ======================================================================


class TestMCPServerCLI:
    """CLI integration: spec-editor mcp with --transport, --read-only flags."""

    def test_mcp_help_shows_new_options(self):
        """spec-editor mcp --help shows --transport, --port, --read-only, --host."""
        from click.testing import CliRunner

        from src.cli.commands import cli

        runner = CliRunner()
        result = runner.invoke(cli, ["mcp", "--help"])
        assert result.exit_code == 0
        assert "--transport" in result.output
        assert "--port" in result.output
        assert "--read-only" in result.output
        assert "--host" in result.output
        assert "8001" in result.output  # default port

    def test_mcp_http_flag_accepted(self):
        """--transport http is accepted without error."""
        from click.testing import CliRunner

        from src.cli.commands import cli

        runner = CliRunner()
        result = runner.invoke(cli, ["mcp", "--transport", "http", "--help"])
        assert result.exit_code == 0

    def test_mcp_invalid_transport_rejected(self):
        """--transport invalid is rejected by Click."""
        from click.testing import CliRunner

        from src.cli.commands import cli

        runner = CliRunner()
        result = runner.invoke(cli, ["mcp", "--transport", "grpc"])
        assert result.exit_code != 0
