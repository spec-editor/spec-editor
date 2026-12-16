""""""

from __future__ import annotations

import json
import os

from src.mcp import control_contour as cc
from src.tracing import implements_module, verifies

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


def test_ensure_control_contour_logs_and_reports_starting(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)
    seen_kwargs: list[dict] = []

    def fake_popen(argv, **kw):
        seen_kwargs.append(kw)
        return _Proc()

    monkeypatch.setattr(cc.subprocess, "Popen", fake_popen)
    assert cc.ensure_control_contour(tmp_path, port=1) == "started"
    log_path = cc.control_contour_log_path(tmp_path)
    assert log_path.exists()
    assert seen_kwargs and seen_kwargs[0]["stdin"] == cc.subprocess.DEVNULL
    assert seen_kwargs[0]["stdout"] is not cc.subprocess.DEVNULL
    assert seen_kwargs[0]["stderr"] == cc.subprocess.STDOUT
    assert seen_kwargs[0]["stdout"].closed
    assert seen_kwargs[0]["env"]["SPEC_EDITOR_NO_LIVE_UI"] == "1"

    # Supervisor record alive while port does not answer yet -> "starting"
    monkeypatch.setattr(cc, "supervisor_pid", lambda p: os.getpid())
    assert cc.ensure_control_contour(tmp_path, port=1) == "starting"
    # Once port answers -> "running"
    monkeypatch.setattr(cc, "_port_answers", lambda port: True)
    assert cc.ensure_control_contour(tmp_path, port=1) == "running"


def test_wait_for_control_contour_ready_exited_and_timeout(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    log_path = cc.control_contour_log_path(tmp_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("line1\nboom: failed to bind\n", encoding="utf-8")

    # 1. Succeeds once port answers for this project
    answers = iter([False, True])
    monkeypatch.setattr(cc, "supervisor_pid", lambda p: os.getpid())
    monkeypatch.setattr(cc, "_port_answers", lambda port: next(answers, True))
    monkeypatch.setattr(cc, "served_project", lambda port: str(tmp_path.resolve()))
    ok, detail = cc.wait_for_control_contour(
        tmp_path, port=1, timeout=2.0, poll_interval=0.0
    )
    assert ok is True and detail == "ready"

    # 2. Fails fast with log tail if supervisor exited before listening
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)
    monkeypatch.setattr(cc, "supervisor_pid", lambda p: None)
    ok, detail = cc.wait_for_control_contour(
        tmp_path, port=1, timeout=2.0, poll_interval=0.0
    )
    assert ok is False
    assert "exited before listening" in detail
    assert "boom: failed to bind" in detail

    # 3. Times out if supervisor stays alive without answering /capabilities
    monkeypatch.setattr(cc, "supervisor_pid", lambda p: os.getpid())
    ok, detail = cc.wait_for_control_contour(
        tmp_path, port=1, timeout=0.0, poll_interval=0.0
    )
    assert ok is False
    assert "did not answer /capabilities" in detail


@verifies("COM-773", "COM-773.agents_start_full_system")
def test_ui_log_path_and_wait_for_ui(monkeypatch, tmp_path):
    log_path = cc.ui_log_path(tmp_path)
    assert log_path == tmp_path.resolve() / "logs" / "ui.log"
    assert log_path.parent == cc.control_contour_log_path(tmp_path).parent
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("ui boot\nbind failed: address in use\n", encoding="utf-8")

    # 1. Succeeds once UI port answers
    answers = iter([False, True])
    monkeypatch.setattr(cc, "_port_answers", lambda port: next(answers, True))
    monkeypatch.setattr(cc, "_alive", lambda pid: True)
    ok, detail = cc.wait_for_ui(
        tmp_path, port=3080, pid=1234, timeout=2.0, poll_interval=0.0
    )
    assert ok is True and detail == "ready"

    # 2. Fails fast with UI log path and tail when process exits before listening
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)
    monkeypatch.setattr(cc, "_alive", lambda pid: False)
    ok, detail = cc.wait_for_ui(
        tmp_path, port=3080, pid=1234, timeout=2.0, poll_interval=0.0
    )
    assert ok is False
    assert "exited before listening" in detail
    assert str(log_path) in detail
    assert "bind failed: address in use" in detail

    # 3. Times out with UI log path when process stays alive without listening
    monkeypatch.setattr(cc, "_alive", lambda pid: True)
    ok, detail = cc.wait_for_ui(
        tmp_path, port=3080, pid=1234, timeout=0.0, poll_interval=0.0
    )
    assert ok is False
    assert "did not listen on port 3080" in detail
    assert str(log_path) in detail
