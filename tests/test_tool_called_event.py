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


@verifies("COM-1047")
def test_failing_tool_call_records_reason(tmp_path: Path, monkeypatch, caplog):
    """Failing tool calls record the failure reason and error outcome across
    mcp/tool_called, reengineer step, and tool/call events."""
    import logging

    from src.llm.llm_run_recorder import LlmRunRecorder
    from src.mcp.server import _session_header

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    events: list[tuple[str, str, dict, dict]] = []

    def capture(event, level, message, payload=None, **fields):
        events.append((event, level, payload or {}, fields))

    monkeypatch.setattr("src.tracing.emit_op_event", capture)
    monkeypatch.setattr("src.llm.llm_run_recorder.emit_op_event", capture)

    # 1. Failing search_code call under a reengineer session (error dict result).
    reason = "unterminated character set at position 0"
    handler._get_state(str(tmp_path))["handlers"]["search_code"] = lambda **kw: {
        "pattern": "[",
        "error": reason,
        "lines": [],
    }
    token = _session_header.set(
        {
            "role": "reengineer",
            "run_id": "RUN-reeng-1",
            "task_id": "TASK-reeng-1",
            "code_dir": str(tmp_path),
        }
    )
    try:
        with caplog.at_level(logging.ERROR):
            result = handler.handle_request(
                "tools/call",
                {"name": "search_code", "arguments": {"pattern": "["}},
            )
    finally:
        _session_header.reset(token)

    assert result["isError"] is True
    mcp_events = [e for e in events if e[0] == "mcp/tool_called"]
    reeng_events = [e for e in events if e[0] == "reengineer/search_code"]
    assert len(mcp_events) == 1
    assert len(reeng_events) == 1

    _, _, mcp_payload, mcp_fields = mcp_events[0]
    assert mcp_payload["ok"] is False
    assert mcp_fields["outcome"] == "error"
    assert reason in mcp_payload["error"]

    _, reeng_level, reeng_payload, reeng_fields = reeng_events[0]
    assert reeng_level == "warning"
    assert reeng_payload["ok"] is False
    assert reeng_fields["outcome"] == "error"
    assert reason in reeng_payload["error"]

    error_logs = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.ERROR and "mcp_tool_failed" in r.getMessage()
    ]
    assert len(error_logs) == 1
    assert all(
        part in error_logs[0]
        for part in ("search_code", "reengineer", "RUN-reeng-1", reason)
    )

    # 2. Failing LlmRunRecorder.record_tool_call emits tool/call with error + outcome="error".
    events.clear()
    recorder = LlmRunRecorder(tmp_path / "runs")
    recorder.record_tool_call(
        role="reengineer",
        agent="reengineer",
        run_id="RUN-reeng-1",
        task_id="TASK-reeng-1",
        tool="search_code",
        args={"pattern": "["},
        ok=False,
        error=reason,
        duration_ms=4.2,
    )
    tool_events = [e for e in events if e[0] == "tool/call"]
    assert len(tool_events) == 1
    _, tool_level, tool_payload, tool_fields = tool_events[0]
    assert tool_level == "warning"
    assert tool_payload["ok"] is False
    assert tool_payload["error"] == reason
    assert tool_fields["outcome"] == "error"

    # 3. Succeeding LlmRunRecorder.record_tool_call keeps outcome="ok" and no error.
    events.clear()
    recorder.record_tool_call(
        role="reengineer",
        agent="reengineer",
        run_id="RUN-reeng-1",
        task_id="TASK-reeng-1",
        tool="search_code",
        args={"pattern": "def "},
        ok=True,
        duration_ms=1.5,
    )
    ok_events = [e for e in events if e[0] == "tool/call"]
    assert len(ok_events) == 1
    _, ok_level, ok_payload, ok_fields = ok_events[0]
    assert ok_level == "info"
    assert ok_payload["ok"] is True
    assert "error" not in ok_payload
    assert ok_fields["outcome"] == "ok"


@verifies("COM-3057", "COM-3057.record_mcp_tool_runtime_event")
def test_mcp_tool_runtime_recorded_under_tool_name(tmp_path: Path, loopback_listener):
    """An MCP read_element call is recorded in op_events.db under read_element
    with its caller metadata, and never under COM-1306.check_live_children."""
    import os
    import sqlite3

    from src import tracing
    from src.journal.store import op_db_path
    from src.mcp.runtime_tools import query_runtime, query_slowest_operations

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
    tracing.drain_op_events(timeout=5)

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
                "X-Run-Id": "RUN-3057",
                "X-Task-Id": "TASK-3057",
                "X-Connection-Id": "conn-3057",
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
    tracing.drain_op_events(timeout=5)

    op_db = op_db_path(tmp_path)
    assert op_db.is_file()

    result = query_runtime(tmp_path, operation="read_element", level="debug")
    assert result["count"] >= 1
    ev = result["events"][-1]
    assert ev["operation"] == "read_element"
    assert ev["outcome"] == "ok"
    assert isinstance(ev["duration_ms"], (int, float)) and ev["duration_ms"] >= 0
    assert ev["run_id"] == "RUN-3057"
    payload = ev["payload"]
    assert payload["tool"] == "read_element"
    caller = payload["caller"]
    assert caller["role"] == "analyst"
    assert caller["run"] == "RUN-3057"
    assert caller["process"] == os.getpid()
    assert caller["connection"] == "conn-3057"

    # No op_events row may name COM-1306 or check_live_children for read_element.
    db_conn = sqlite3.connect(f"file:{op_db}?mode=ro", uri=True)
    try:
        bad_rows = db_conn.execute(
            "SELECT element_id, operation, event FROM op_events "
            "WHERE element_id = 'COM-1306' OR operation = 'check_live_children'"
        ).fetchall()
    finally:
        db_conn.close()
    assert bad_rows == []

    # query_slowest_operations exposes read_element as a tool call with caller metadata.
    slowest = query_slowest_operations(tmp_path)
    by_op = {row["operation"]: row for row in slowest["operations"]}
    assert "read_element" in by_op
    assert "check_live_children" not in by_op
    read_row = by_op["read_element"]
    assert read_row["tool"] == "read_element"
    assert read_row["caller"] == {
        "role": "analyst",
        "run": "RUN-3057",
        "process": os.getpid(),
        "connection": "conn-3057",
    }
