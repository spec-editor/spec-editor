"""Unit tests of the wait for a project's MCP server (COM-2809)."""

from __future__ import annotations

import shlex
import threading
import time

import pytest

from src.cli.mcp_wait import wait_for_project_mcp
from src.tracing import verifies

_REAL_MONOTONIC = time.monotonic
_REAL_SLEEP = time.sleep


@pytest.fixture
def server(monkeypatch):
    """A fake clock and health check: the server answers from ``answers_at``."""
    state = {"now": 0.0, "answers_at": 0.0, "urls": []}
    test_tid = threading.get_ident()

    def probe(url):
        state["urls"].append(url)
        return state["now"] >= state["answers_at"]

    def monotonic():
        if threading.get_ident() != test_tid:
            return _REAL_MONOTONIC()
        return state["now"]

    def sleep(seconds):
        if threading.get_ident() != test_tid:
            _REAL_SLEEP(seconds)
            return
        state["now"] += seconds

    monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", "4321")
    monkeypatch.setattr("src.providers.mcp_access.probe_http", probe)
    monkeypatch.setattr("src.cli.mcp_wait.time.monotonic", monotonic)
    monkeypatch.setattr("src.cli.mcp_wait.time.sleep", sleep)
    return state


@verifies("COM-2809.wait_for_project_mcp")
def test_answering_server_returns_at_once(server, tmp_path):
    assert wait_for_project_mcp(str(tmp_path), 120) == ""
    assert server["urls"] == ["http://127.0.0.1:4321/mcp"]
    assert server["now"] == 0


@verifies("COM-2809.wait_for_project_mcp")
def test_waits_until_server_answers(server, tmp_path):
    server["answers_at"] = 10.0
    assert wait_for_project_mcp(str(tmp_path), 120) == ""
    assert 10 <= server["now"] < 11


@verifies("COM-2809.wait_for_project_mcp")
def test_silent_server_refused_within_bound(server, tmp_path):
    server["answers_at"] = float("inf")
    path = str(tmp_path / "my project")
    reason = wait_for_project_mcp(path, 3.2)
    assert server["now"] == pytest.approx(3.2)
    assert reason == (
        "the project's MCP server did not answer on http://127.0.0.1:4321/mcp; "
        f"stop with: spec-editor agents stop --services -p {shlex.quote(path)}"
    )


@verifies("COM-2809.wait_for_project_mcp")
def test_address_comes_from_registry_record(server, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.providers.mcp_access.registry_engine",
        lambda path: ("t", {"port": 5555}),
    )
    assert wait_for_project_mcp(str(tmp_path), 0) == ""
    assert server["urls"] == ["http://127.0.0.1:5555/mcp"]


@verifies("COM-2809.wait_for_project_mcp")
def test_unresolved_address_is_refused_with_stop_command(server, tmp_path, monkeypatch):
    def broken(path):
        raise ValueError("registry unreadable")

    monkeypatch.setattr("src.providers.mcp_access.registry_engine", broken)
    reason = wait_for_project_mcp(str(tmp_path), 120)
    assert "registry unreadable" in reason
    assert "spec-editor agents stop --services" in reason
    assert server["urls"] == []
