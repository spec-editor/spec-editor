"""Regression tests for REQ-002 (localhost-only MCP HTTP binding)."""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import src.mcp.server as server
from src.tracing import implements_module

implements_module("REQ-002")


class _Stop(Exception):
    pass


def test_module_imports_and_declares_localhost_and_port():
    src = Path(server.__file__).read_text()
    assert "127.0.0.1" in src
    assert server._LOCALHOST_ONLY == "127.0.0.1"


@pytest.mark.parametrize("host", ["127.0.0.1", "192.168.1.5", "", "localhost"])
def test_non_docker_hosts_bind_to_loopback(monkeypatch, host):
    seen = {}

    def fake_server(addr, _handler):
        seen["addr"] = addr
        raise _Stop

    # The listener is bound by bind_http_server (COM-1043) as a BoundedHTTPServer.
    monkeypatch.setattr(server, "BoundedHTTPServer", fake_server)
    with pytest.raises(_Stop):
        server.bind_http_server(host, 8088)
    assert seen["addr"] == ("127.0.0.1", 8088)


def test_ping_over_post_mcp(loopback_listener):
    handler = server.MCPHandler(writable=False)
    server._MCPHTTPHandler.mcp_handler = handler
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._MCPHTTPHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        body = json.loads(urllib.request.urlopen(req, timeout=5).read())
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert "result" in body


@pytest.mark.parametrize(
    "tool",
    ["write_element", "delete_element", "add_relationship", "remove_relationship"],
)
def test_write_tools_blocked_in_read_only_mode(tool):
    res = server.MCPHandler(writable=False).handle_request(
        "tools/call", {"name": tool, "arguments": {}}
    )
    assert res["isError"] is True
    assert "read-only" in res["content"][0]["text"]
