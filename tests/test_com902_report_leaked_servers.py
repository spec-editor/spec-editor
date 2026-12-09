"""
path are journalled once each and raised as one open environment incident."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.agents.questions import QuestionList
from src.journal.reader import JournalReader
from src.mcp import server_processes
from src.tracing import implements_module

implements_module("COM-902", note="extra spec-editor server processes for one project")


KIND = "environment/extra-server-process"


@pytest.mark.parametrize("during_iteration", [False, True])
def test_server_status_survives_denied_process_scan(monkeypatch, during_iteration):
    import psutil

    def denied(*args):
        raise PermissionError("process enumeration denied")

    def denied_iterator(*args):
        yield from denied()

    monkeypatch.setattr(
        psutil, "process_iter", denied_iterator if during_iteration else denied
    )
    assert server_processes.list_server_processes() == []


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
    return tmp_path


def _fake_servers(project: Path) -> list[dict[str, Any]]:
    path = str(project.resolve())
    return [
        {
            "pid": pid,
            "project_path": path,
            "age_seconds": age,
            "parent_alive": pid == 100,
            "command": f"python -m src.mcp.server --path {path}",
            "ppid": 1,
        }
        for pid, age in ((100, 300.0), (201, 120.0), (202, 60.0))
    ]


def _incidents(project: Path) -> list:
    return [
        q
        for q in QuestionList(project).list_open()
        if q.source == server_processes._INCIDENT_SOURCE
    ]


def test_report_leaked_servers_journals_each_extra_once_with_one_incident(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        server_processes, "list_server_processes", lambda: _fake_servers(project)
    )

    first = server_processes.report_leaked_servers(str(project))
    assert sorted(s["pid"] for s in first["new"]) == [201, 202]

    events = list(JournalReader(project).iter_events(kinds=[KIND]))
    assert sorted(e.payload["pid"] for e in events) == [201, 202]
    for e in events:
        assert set(e.payload) >= {"pid", "command", "age_seconds", "ppid"}

    incidents = _incidents(project)
    assert len(incidents) == 1
    assert sorted(s["pid"] for s in incidents[0].context["extras"]) == [201, 202]

    second = server_processes.report_leaked_servers(str(project))
    assert second["new"] == []
    assert len(list(JournalReader(project).iter_events(kinds=[KIND]))) == 2
    assert len(_incidents(project)) == 1
