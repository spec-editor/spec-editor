""""""

from __future__ import annotations

import json
import os

from src.mcp import control_contour as cc
from src.tracing import implements_module

implements_module(
    "COM-773.agents_start_full_system", note="the running check is per project."
)


class _Proc:
    pid = 999_999


def _no_spawn(monkeypatch) -> list[list[str]]:
    spawned: list[list[str]] = []
    monkeypatch.setattr(
        cc.subprocess, "Popen", lambda argv, **kw: spawned.append(argv) or _Proc()
    )
    return spawned


def test_other_projects_supervisor_is_not_running(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)
    other, mine = tmp_path / "other", tmp_path / "mine"
    other.mkdir(), mine.mkdir()
    record = cc.supervisor_file(other)
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"pid": os.getpid(), "project": str(other.resolve()), "port": 1})
    )
    spawned = _no_spawn(monkeypatch)
    assert cc.supervisor_pid(other) == os.getpid()
    assert cc.supervisor_pid(mine) is None
    assert cc.ensure_control_contour(mine, port=1) == "started"
    assert spawned and str(mine.resolve()) in spawned[0]


def test_port_held_by_another_project_or_foreign_listener(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(cc, "_port_answers", lambda port: True)
    spawned = _no_spawn(monkeypatch)
    monkeypatch.setattr(
        cc, "served_project", lambda port: str((tmp_path / "other").resolve())
    )
    assert cc.ensure_control_contour(tmp_path, port=1) == "port_busy"
    monkeypatch.setattr(cc, "served_project", lambda port: None)
    assert cc.ensure_control_contour(tmp_path, port=1) == "port_busy"
    monkeypatch.setattr(cc, "served_project", lambda port: str(tmp_path.resolve()))
    assert cc.ensure_control_contour(tmp_path, port=1) == "running"
    assert spawned == []
