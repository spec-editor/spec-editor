""""""

import json
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.mcp.server import MCPHandler
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies
from tests.test_mcp_server import _make_storage, _start_http_server, _wait_until_ready

implements_module("COM-1047", note="one mcp/tool_called event per tools/call.")


def test_tool_called_one_event_with_role(
    tmp_path: Path, monkeypatch, loopback_listener
):
    storage = _make_storage(tmp_path)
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
    events: list[dict] = []

    def _capture(event, level, message, payload=None, **fields):
        if event == "mcp/tool_called":
            events.append({"payload": payload, **fields})

    monkeypatch.setattr("src.tracing.emit_op_event", _capture)

    handler = MCPHandler(project_path=tmp_path, writable=False)
    server, thread, port = _start_http_server(handler)
    try:
        _wait_until_ready(port)
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/mcp",
            body=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "read_element",
                        "arguments": {"element_id": "MOD-001"},
                    },
                }
            ),
            headers={
                "Content-Type": "application/json",
                "X-Agent-Role": "analyst",
                "X-Run-Id": "RUN-1",
                "X-Task-Id": "TASK-1",
            },
        )
        resp = conn.getresponse()
        body = json.loads(resp.read().decode())
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert resp.status == 200 and "isError" not in body["result"]
    assert len(events) == 1
    payload = events[0]["payload"]
    assert payload["tool"] == "read_element"
    assert payload["role"] == "analyst"
    assert payload["run_id"] == "RUN-1"
    assert payload["task_id"] == "TASK-1"
    assert payload["duration_ms"] >= 0
    assert payload["result_size"] == len(json.dumps(body["result"], default=str))
    assert payload["ok"] is True
    assert payload["kind"] == "read"
    assert events[0]["operation"] == "record_tool_call"

    # A failing call is still exactly one event, with the error outcome.
    events.clear()
    result = handler.handle_request(
        "tools/call", {"name": "write_element", "arguments": {}}
    )
    assert result.get("isError")
    assert len(events) == 1
    assert events[0]["payload"]["ok"] is False
    assert events[0]["payload"]["kind"] == "write"


@pytest.mark.parametrize(
    "outcome", ["exception", "error", "status", "isError", "dispatch-exception"]
)
@verifies("COM-1047")
def test_tool_called_errors_logged_once(tmp_path, monkeypatch, caplog, outcome):
    """Error returns and exceptions agree with the call's event."""
    import logging

    from src.mcp.server import _session_header

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    events = []

    def capture(event, level, message, payload=None, **fields):
        if event == "mcp/tool_called":
            events.append((payload, fields))

    def fail(**kwargs):
        raise ValueError("broken tool")

    monkeypatch.setattr("src.tracing.emit_op_event", capture)
    results = {
        "error": {"error": "broken tool"},
        "status": {"status": "error", "message": "broken tool"},
        "isError": {
            "isError": True,
            "content": [{"type": "text", "text": "broken tool"}],
        },
    }
    handler._get_state(str(tmp_path))["handlers"]["read_element"] = (
        fail if outcome == "exception" else lambda **kw: results[outcome]
    )
    if outcome == "dispatch-exception":
        monkeypatch.setattr(handler, "_dispatch_tool", lambda params: fail())
    token = _session_header.set(
        {"role": "analyst", "run_id": "RUN-1", "task_id": "TASK-1"}
    )
    try:
        with caplog.at_level(logging.ERROR):
            if outcome == "dispatch-exception":
                with pytest.raises(ValueError, match="broken tool"):
                    handler.handle_request("tools/call", {"name": "read_element"})
            else:
                result = handler.handle_request("tools/call", {"name": "read_element"})
                assert result["isError"] is True
    finally:
        _session_header.reset(token)
    assert len(events) == 1
    payload, fields = events[0]
    assert payload["ok"] is False and fields["outcome"] == "error"
    errors = [
        r
        for r in caplog.records
        if r.levelno == logging.ERROR and "mcp_tool_failed" in r.getMessage()
    ]
    assert len(errors) == 1
    assert all(
        value in errors[0].getMessage()
        for value in ("read_element", "analyst", "RUN-1", "broken tool")
    )


@pytest.mark.parametrize("refusal", ["project", "write"])
@verifies("COM-1047")
def test_tool_called_http_refusal_once(
    tmp_path, monkeypatch, loopback_listener, refusal
):
    """HTTP project guards still emit a failed call event."""
    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path, project_key="t")
    events = []

    def capture(event, level, message, payload=None, **fields):
        if event == "mcp/tool_called":
            events.append((payload, fields))

    monkeypatch.setattr("src.tracing.emit_op_event", capture)
    server, thread, port = _start_http_server(handler)
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            "/mcp",
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "write_element",
                        "arguments": {"project_path": str(tmp_path / "foreign")},
                    },
                }
            ),
            headers={
                "Content-Type": "application/json",
                "X-Project-Key": "foreign" if refusal == "project" else "t",
                "X-Client-Kind": "cli",
                "X-Connection-Id": "cli-1",
            },
        )
        response = conn.getresponse()
        body = json.loads(response.read())
        assert response.status == (403 if refusal == "project" else 200)
        if refusal == "write":
            assert body["result"]["isError"] is True
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert len(events) == 1
    payload, fields = events[0]
    assert payload["caller"] == {"kind": "cli", "connection": "cli-1"}
    assert payload["ok"] is False and fields["outcome"] == "error"


@verifies("COM-1047")
def test_tool_called_batched_journal_and_stdio_identity(tmp_path, monkeypatch):
    """Every call is queued off-thread and journaled once."""
    import threading

    from src import tracing
    from src.journal import get_journal
    from src.journal.reader import JournalReader

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    handler._get_state(str(tmp_path))["handlers"]["read_element"] = lambda **kw: {
        "id": "MOD-001"
    }
    monkeypatch.setenv("SPEC_EDITOR_MCP_ROLE", "analyst")
    monkeypatch.setenv("SPEC_EDITOR_MCP_RUN_ID", "RUN-stdio")
    monkeypatch.setenv("SPEC_EDITOR_MCP_TASK_ID", "TASK-stdio")
    tracing.drain_op_events(timeout=5)
    writer = get_journal(tmp_path)
    original = writer.append
    caller_thread = threading.get_ident()
    written = []

    def append(kind, payload=None, **fields):
        if kind == "mcp/tool_called":
            written.append(threading.get_ident())
        return original(kind, payload, **fields)

    monkeypatch.setattr(writer, "append", append)
    for _ in range(3):
        assert not handler.handle_request("tools/call", {"name": "read_element"}).get(
            "isError"
        )
    for name in ("ROLE", "RUN_ID", "TASK_ID"):
        monkeypatch.delenv(f"SPEC_EDITOR_MCP_{name}")
    assert not handler.handle_request("tools/call", {"name": "read_element"}).get(
        "isError"
    )
    tracing.drain_op_events(timeout=5)
    assert len(written) == 4 and all(t != caller_thread for t in written)
    events = list(JournalReader(tmp_path).iter_events(kinds=["mcp/tool_called"]))
    assert len(events) == 4
    for event in events[:3]:
        assert event.payload["caller"]["kind"] == "agent"
        assert event.payload["role"] == "analyst"
        assert event.payload["run_id"] == "RUN-stdio"
        assert event.payload["task_id"] == "TASK-stdio"
        assert event.payload["ok"] is True
    assert events[-1].payload["caller"]["kind"] == "unknown"
