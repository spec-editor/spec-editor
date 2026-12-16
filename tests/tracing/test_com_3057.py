"""Deterministic verification tests for COM-3057."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from src import tracing
from src.journal.store import op_db_path
from src.mcp.runtime_tools import query_runtime
from src.mcp.server import MCPHandler, _session_header
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies
from tests.test_mcp_server import _make_storage

implements_module("COM-3057")


def _seed_project(tmp_path: Path) -> None:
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


@verifies("COM-3057", "COM-3057.record_mcp_tool_runtime_event")
def test_dispatch_records_read_element_without_live_children_wrapper(tmp_path: Path):
    """Direct MCP dispatch records read_element under its own name and caller,
    with zero COM-1306.check_live_children events."""
    _seed_project(tmp_path)
    tracing.drain_op_events(timeout=5)

    handler = MCPHandler(project_path=tmp_path, writable=False)
    token = _session_header.set(
        {
            "role": "coder",
            "run_id": "RUN-direct-1",
            "task_id": "TASK-direct-1",
            "connection": "stdio-1",
            "process": 42424,
        }
    )
    try:
        res = handler.handle_request(
            "tools/call",
            {"name": "read_element", "arguments": {"element_id": "MOD-001"}},
        )
    finally:
        _session_header.reset(token)

    assert not res.get("isError")
    tracing.drain_op_events(timeout=5)

    rows = query_runtime(tmp_path, operation="read_element", level="debug")["events"]
    assert len(rows) == 1
    ev = rows[0]
    assert ev["operation"] == "read_element"
    assert ev["outcome"] == "ok"
    assert ev["duration_ms"] >= 0
    assert ev["payload"]["tool"] == "read_element"
    assert ev["payload"]["caller"]["role"] == "coder"
    assert ev["payload"]["caller"]["run"] == "RUN-direct-1"
    assert ev["payload"]["caller"]["process"] == 42424
    assert ev["payload"]["caller"]["connection"] == "stdio-1"

    conn = sqlite3.connect(f"file:{op_db_path(tmp_path)}?mode=ro", uri=True)
    try:
        wrapper_rows = conn.execute(
            "SELECT element_id, operation FROM op_events "
            "WHERE element_id = 'COM-1306' OR operation = 'check_live_children'"
        ).fetchall()
    finally:
        conn.close()
    assert wrapper_rows == []


@verifies("COM-3057.record_mcp_tool_runtime_event")
def test_dispatch_records_error_outcome_under_tool_name(tmp_path: Path):
    """Failing MCP tool calls are recorded with outcome='error' under their tool name."""
    _seed_project(tmp_path)
    tracing.drain_op_events(timeout=5)

    handler = MCPHandler(project_path=tmp_path)

    def _boom(**_kwargs):
        raise RuntimeError("boom")

    handler._get_state(str(tmp_path))["handlers"]["read_element"] = _boom
    token = _session_header.set(
        {
            "role": "verifier",
            "run_id": "RUN-err-1",
            "connection": "conn-err",
        }
    )
    try:
        res = handler.handle_request(
            "tools/call",
            {"name": "read_element", "arguments": {"element_id": "MOD-001"}},
        )
    finally:
        _session_header.reset(token)

    assert res.get("isError") is True
    tracing.drain_op_events(timeout=5)

    rows = query_runtime(tmp_path, operation="read_element", level="debug")["events"]
    assert len(rows) == 1
    ev = rows[0]
    assert ev["operation"] == "read_element"
    assert ev["outcome"] == "error"
    assert ev["level"] == "error"
    assert ev["payload"]["caller"]["role"] == "verifier"
    assert ev["payload"]["caller"]["run"] == "RUN-err-1"
    assert ev["payload"]["caller"]["process"] == os.getpid()
    assert ev["payload"]["caller"]["connection"] == "conn-err"


@verifies("COM-3057.record_mcp_tool_runtime_event")
def test_record_mcp_tool_runtime_event_direct_call(tmp_path: Path):
    """record_mcp_tool_runtime_event writes a single op_events row under tool_name."""
    _seed_project(tmp_path)
    tracing.drain_op_events(timeout=5)

    handler = MCPHandler(project_path=tmp_path)
    handler.record_mcp_tool_runtime_event(
        "list_all_elements",
        {"role": "analyst", "run": "RUN-99", "process": 9876, "connection": "http-9"},
        12.345,
        "ok",
        str(tmp_path),
    )
    tracing.drain_op_events(timeout=5)

    rows = query_runtime(tmp_path, operation="list_all_elements", level="debug")[
        "events"
    ]
    assert len(rows) == 1
    ev = rows[0]
    assert ev["element_id"] == "COM-3057"
    assert ev["operation"] == "list_all_elements"
    assert ev["duration_ms"] == 12.345
    assert ev["outcome"] == "ok"
    assert ev["run_id"] == "RUN-99"
    assert ev["payload"]["caller"] == {
        "role": "analyst",
        "run": "RUN-99",
        "process": 9876,
        "connection": "http-9",
    }
