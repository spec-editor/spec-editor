""""""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from src.mcp import control_contour as cc
from src.tracing import implements_module, verifies

implements_module(
    "COM-773.agents_start_full_system",
    "COM-3110",
    "COM-3110.adopt_engine_process",
    "COM-3115",
    "COM-3115.launch_se_server_control_contour",
    note="the running check is per project.",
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


@verifies("COM-3110", "COM-3110.adopt_engine_process")
def test_adopt_engine_process_and_duplicate_refusal(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)
    proj = tmp_path / "proj"
    proj.mkdir()

    live: set[int] = set()
    monkeypatch.setattr(cc, "_alive", lambda pid: pid in live)

    assert cc.adopt_engine_process(proj)["engine_process"] == "not running"

    spawned: list[str] = []

    def fake_spawn(p: str) -> int:
        spawned.append(p)
        pid = 60_000 + len(spawned)
        live.add(pid)
        return pid

    started = cc.start_engine_process(proj, spawn=fake_spawn)
    assert started["status"] == "ok"
    assert started["engine_process"] == "started"
    engine_pid = started["pid"]

    adopted = cc.adopt_engine_process(proj)
    assert adopted == {
        "status": "ok",
        "engine_process": "adopted",
        "pid": engine_pid,
        "project": str(proj.resolve()),
    }

    refused = cc.start_engine_process(proj, spawn=fake_spawn)
    assert refused["status"] == "refused"
    assert refused["refusal"]["reason"] == "engine_process_already_running"
    assert refused["pid"] == engine_pid
    assert len(spawned) == 1

    # Once the old engine exits, a new one can be started cleanly.
    live.discard(engine_pid)
    assert cc.adopt_engine_process(proj)["engine_process"] == "not running"
    restarted = cc.start_engine_process(proj, spawn=fake_spawn)
    assert restarted["status"] == "ok"
    assert restarted["engine_process"] == "started"
    assert restarted["pid"] != engine_pid
    assert len(spawned) == 2


@verifies("COM-3110", "COM-3110.adopt_engine_process")
def test_ensure_control_contour_restart_adopts_engine_pid(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)
    proj = tmp_path / "proj"
    proj.mkdir()

    live = {71_001}
    monkeypatch.setattr(cc, "_alive", lambda pid: pid in live)
    started = cc.start_engine_process(proj, spawn=lambda _p: 71_001)
    assert started["status"] == "ok" and started["pid"] == 71_001

    launched_envs: list[dict[str, str]] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

    def fake_popen(argv, **kw):
        pid = 80_000 + len(launched_envs) + 1
        live.add(pid)
        launched_envs.append(dict(kw.get("env") or {}))
        return _FakeProc(pid)

    monkeypatch.setattr(cc.subprocess, "Popen", fake_popen)

    assert cc.ensure_control_contour(proj, port=41_010) == "started"
    assert launched_envs[0]["SPEC_EDITOR_ENGINE_PID"] == "71001"

    # Simulate MCP server stopping while the engine process stays alive.
    live.discard(80_001)
    assert cc.ensure_control_contour(proj, port=41_010) == "restarted"
    assert launched_envs[1]["SPEC_EDITOR_ENGINE_PID"] == "71001"
    assert cc.engine_process_pid(proj) == 71_001
    assert cc.adopt_engine_process(proj)["pid"] == 71_001


@verifies("COM-3115", "COM-3115.launch_se_server_control_contour")
def test_se_server_backend_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("SPEC_EDITOR_CONTROL_CONTOUR_BACKEND", raising=False)
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)

    fake_bin = tmp_path / "bin" / "se-server"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SPEC_EDITOR_SE_SERVER_BIN", str(fake_bin))

    proj = tmp_path / "proj"
    proj.mkdir()
    resolved = str(proj.resolve())

    # 1. Default backend is python when local.yaml has no setting.
    assert cc.control_contour_backend(proj) == "python"

    # 2. local.yaml switches the control contour to se-server.
    (proj / "local.yaml").write_text(
        "control_contour_backend: se-server\n", encoding="utf-8"
    )
    assert cc.control_contour_backend(proj) == "se-server"
    assert cc.control_contour_backend(proj, backend="python") == "python"
    assert cc.control_contour_backend(proj, backend="rust") == "se-server"

    with pytest.raises(ValueError, match="unknown control contour backend"):
        cc.control_contour_backend(proj, backend="invalid-backend")

    live: set[int] = set()
    monkeypatch.setattr(cc, "_alive", lambda pid: pid in live)
    launches: list[tuple[list[str], dict]] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

    def fake_popen(argv, **kw):
        pid = 91_000 + len(launches) + 1
        live.add(pid)
        launches.append((list(argv), dict(kw)))
        return _FakeProc(pid)

    monkeypatch.setattr(cc.subprocess, "Popen", fake_popen)

    # ensure_control_contour picks se-server from local.yaml and records supervisor state.
    assert cc.ensure_control_contour(proj, port=41_088) == "started"
    argv, kw = launches[-1]
    assert argv == [
        str(fake_bin),
        "--host",
        "127.0.0.1",
        "--port",
        "41088",
        "--project",
        resolved,
    ]
    assert kw["start_new_session"] is True
    assert kw["stdin"] == cc.subprocess.DEVNULL
    assert kw["stderr"] == cc.subprocess.STDOUT
    assert kw["env"]["SPEC_EDITOR_PROJECT"] == resolved
    assert kw["env"]["SPEC_EDITOR_PROJECT_PATH"] == resolved
    assert kw["env"]["SPEC_EDITOR_CONTROL_PORT"] == "41088"
    assert kw["env"]["SPEC_EDITOR_NO_LIVE_UI"] == "1"
    record = json.loads(cc.supervisor_file(proj).read_text(encoding="utf-8"))
    assert record == {
        "pid": 91_001,
        "project": resolved,
        "port": 41_088,
        "backend": "se-server",
    }

    # wait_for_control_contour verifies readiness once se-server answers /capabilities.
    answers = iter([False, True])
    monkeypatch.setattr(cc, "_port_answers", lambda port: next(answers, True))
    monkeypatch.setattr(cc, "served_project", lambda port: resolved)
    ok, detail = cc.wait_for_control_contour(
        proj, port=41_088, timeout=2.0, poll_interval=0.0
    )
    assert (ok, detail) == (True, "ready")

    # Explicit backend="python" overrides local.yaml on restart.
    live.discard(91_001)
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)
    assert cc.ensure_control_contour(proj, port=41_088, backend="python") == "restarted"
    py_argv, _ = launches[-1]
    assert py_argv[:4] == [sys.executable, "-m", "src.main", "mcp"]
    py_record = json.loads(cc.supervisor_file(proj).read_text(encoding="utf-8"))
    assert py_record["backend"] == "python"

    # launch_se_server_control_contour(..., wait_ready=True) checks readiness directly.
    monkeypatch.setattr(cc, "_port_answers", lambda port: True)
    monkeypatch.setattr(cc, "served_project", lambda port: resolved)
    proc = cc.launch_se_server_control_contour(
        proj, port=41_089, wait_ready=True, timeout=1.0, poll_interval=0.0
    )
    assert proc.pid == 91_003

    # Missing binary raises FileNotFoundError.
    with pytest.raises(FileNotFoundError, match="se-server binary not found"):
        cc.se_server_binary(tmp_path / "does-not-exist")

    # 3. CLI `spec-editor agents start --backend se-server` wires ensure_control_contour
    #    and wait_for_control_contour before launching workers.
    from src.cli import commands_agents as ca

    runner = CliRunner()
    worker_calls: list[tuple[str, str]] = []

    def fake_call(command: str, path: str, **args):
        worker_calls.append((command, path))
        return {"status": "ok"}

    with (
        patch.object(ca, "_open_core_mode", return_value=False),
        patch.object(ca, "_require_plugin", return_value=None),
        patch.object(ca, "require_usable_model_pool", return_value=None),
        patch("src.tracing.bind_from_args_or_env", return_value=None),
        patch("src.providers.role_readiness.read_readiness", return_value={}),
        patch("src.providers.role_readiness.roles_not_ready", return_value={}),
        patch.object(ca, "_call", side_effect=fake_call),
        patch(
            "src.mcp.control_contour.ensure_control_contour", return_value="started"
        ) as ensure_mock,
        patch(
            "src.mcp.control_contour.wait_for_control_contour",
            return_value=(True, "ready"),
        ) as wait_mock,
    ):
        res = runner.invoke(
            ca.agents_group,
            ["start", "-p", str(proj), "--backend", "se-server"],
        )
    assert res.exit_code == 0, res.output
    ensure_mock.assert_called_once_with(proj.resolve(), backend="se-server")
    wait_mock.assert_called_once_with(proj.resolve())
    assert worker_calls == [("worker_start", str(proj))]


@verifies("COM-3154")
def test_mcp_and_control_contour_use_resolved_dirs(monkeypatch, tmp_path):
    from src.config.project_runtime_paths import project_logs_dir, project_runtime_dir
    from src.mcp import server_lifecycle

    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("SPEC_EDITOR_UPSTREAM_INTERNAL", raising=False)
    monkeypatch.delenv("SPEC_EDITOR_HEAP_PROFILE", raising=False)
    monkeypatch.setattr(server_lifecycle, "_is_green_copy", lambda: False)
    monkeypatch.setattr(server_lifecycle, "remove_stale_stack_files", lambda: None)
    monkeypatch.setattr(server_lifecycle, "create_stack_dump_on_signal", lambda: None)
    monkeypatch.setattr(server_lifecycle, "_resolve_ui_port", lambda _p: None)
    monkeypatch.setattr(
        "src.runtime_stores.start_stand_stores", lambda *_a, **_kw: None
    )

    class _Speech:
        def close(self) -> None:
            pass

    class _Handler:
        _writable = False

    def _run_and_capture_record(project_dir: Path, port: int) -> tuple[Path, dict]:
        expected = project_runtime_dir(project_dir) / "mcp-http.json"
        observed: dict[str, object] = {}

        class _Server:
            server_address = ("127.0.0.1", port)
            atlas_speech = _Speech()

            def serve_forever(self) -> None:
                observed["exists_during_serve"] = expected.is_file()
                observed["payload"] = (
                    json.loads(expected.read_text(encoding="utf-8"))
                    if expected.is_file()
                    else None
                )

            def server_close(self) -> None:
                pass

        server_lifecycle.run_http_server(
            _Handler(), "127.0.0.1", port, project_path=project_dir, server=_Server()
        )
        return expected, observed

    # 1. Fresh project resolves engine log under .spec-editor/logs and
    #    mcp-http.json under .spec-editor/runtime with no duplicate engine log.
    fresh = tmp_path / "fresh"
    fresh.mkdir()

    fresh_log = cc.engine_process_log_path(fresh)
    assert fresh_log == fresh.resolve() / ".spec-editor" / "logs" / "engine-process.log"
    assert fresh_log == project_logs_dir(fresh.resolve()) / "engine-process.log"

    monkeypatch.setattr(cc.subprocess, "Popen", lambda argv, **kw: _Proc())
    monkeypatch.setattr(cc, "_alive", lambda pid: False)
    result = cc.start_engine_process(fresh)
    assert result["engine_process"] == "started"
    assert fresh_log.is_file()
    assert not (fresh / "logs" / "engine-process.log").exists()
    assert not (fresh / "runtime" / "engine_process.log").exists()
    assert not (fresh / ".spec-editor" / "runtime" / "engine_process.log").exists()
    assert not (fresh / ".spec-editor" / "runtime" / "engine-process.log").exists()

    fresh_record, fresh_obs = _run_and_capture_record(fresh, 41_201)
    assert fresh_record == fresh / ".spec-editor" / "runtime" / "mcp-http.json"
    assert fresh_obs["exists_during_serve"] is True
    assert fresh_obs["payload"] == {"pid": os.getpid(), "port": 41_201}
    assert not (fresh / "runtime" / "mcp-http.json").exists()
    assert not fresh_record.exists()

    # 2. Legacy project with top-level logs/ and runtime/ falls back cleanly
    #    when .spec-editor/runtime and .spec-editor/logs do not exist.
    legacy = tmp_path / "legacy"
    (legacy / "logs").mkdir(parents=True)
    (legacy / "runtime").mkdir(parents=True)

    legacy_log = cc.engine_process_log_path(legacy)
    assert legacy_log == legacy.resolve() / "logs" / "engine-process.log"

    legacy_record, legacy_obs = _run_and_capture_record(legacy, 41_202)
    assert legacy_record == legacy / "runtime" / "mcp-http.json"
    assert legacy_obs["exists_during_serve"] is True
    assert legacy_obs["payload"] == {"pid": os.getpid(), "port": 41_202}
    assert not (legacy / ".spec-editor" / "runtime" / "mcp-http.json").exists()
    assert not legacy_record.exists()

    # 3. Once .spec-editor/runtime exists, engine_process_log_path uses .spec-editor/logs
    #    even if legacy top-level logs/ still exists.
    (legacy / ".spec-editor" / "runtime").mkdir(parents=True)
    assert (
        cc.engine_process_log_path(legacy)
        == legacy.resolve() / ".spec-editor" / "logs" / "engine-process.log"
    )


@verifies("COM-3115", "COM-3115.launch_se_server_control_contour")
def test_ensure_control_contour_ensures_native_receiver_for_migrated_project(
    monkeypatch, tmp_path
):
    native_receiver = pytest.importorskip("spec_editor_core_bridge.receiver")

    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("SPEC_EDITOR_CONTROL_CONTOUR_BACKEND", raising=False)
    monkeypatch.setattr(cc, "_port_answers", lambda port: False)

    proj = tmp_path / "migrated"
    proj.mkdir()
    resolved = str(proj.resolve())

    def _write_desc(mode: str, state: str, *, pid: int = 77_001) -> None:
        desc = native_receiver.descriptor_path(proj)
        desc.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, object] = {
            "version": 1,
            "project": resolved,
            "pid": pid,
            "state": state,
            "mode": mode,
        }
        if mode == "receiver":
            payload["address"] = "127.0.0.1:42001"
            payload["token"] = "c" * 64
        desc.write_text(json.dumps(payload), encoding="utf-8")
        desc.chmod(0o600)

    # Migrated project with stopped receiver descriptor.
    _write_desc("stopped", "stopped")

    fake_bin = tmp_path / "bin" / "se-server"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SPEC_EDITOR_SE_SERVER_BIN", str(fake_bin))

    live: set[int] = set()
    monkeypatch.setattr(cc, "_alive", lambda pid: pid in live)
    spawned: list[tuple[list[str], dict]] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def poll(self):
            return None

    def fake_popen(argv, **kw):
        pid = 96_000 + len(spawned) + 1
        live.add(pid)
        spawned.append((list(argv), dict(kw)))
        if argv and argv[0] == str(fake_bin):
            _write_desc("receiver", "ready", pid=pid)
        return _FakeProc(pid)

    monkeypatch.setattr(cc.subprocess, "Popen", fake_popen)

    # 1. Starts Python control contour + se-server --upstream for migrated project.
    assert cc.ensure_control_contour(proj, port=41_090) == "started"
    assert len(spawned) == 2
    assert spawned[0][0][:4] == [sys.executable, "-m", "src.main", "mcp"]
    se_argv, se_kw = spawned[1]
    assert se_argv == [
        str(fake_bin),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--project",
        resolved,
        "--upstream",
        "http://127.0.0.1:41090",
    ]
    assert se_kw["env"]["SE_SERVER_UPSTREAM_URL"] == "http://127.0.0.1:41090"
    assert native_receiver.receiver_status(proj)["mode"] == "receiver"

    # 2. Already-running contour with stopped receiver still recovers via ensure_receiver
    #    when se-server binary is absent.
    _write_desc("stopped", "stopped")
    monkeypatch.setattr(
        cc,
        "se_server_binary",
        lambda *_a, **_kw: (_ for _ in ()).throw(FileNotFoundError("absent")),
    )
    ensure_calls: list[str] = []

    def fake_ensure_receiver(p):
        ensure_calls.append(str(Path(p).resolve()))
        _write_desc("receiver", "ready", pid=96_999)

    monkeypatch.setattr(native_receiver, "ensure_receiver", fake_ensure_receiver)
    assert (
        cc.ensure_control_contour(proj, port=41_090, is_running=lambda: True)
        == "running"
    )
    assert ensure_calls == [resolved]
    assert native_receiver.receiver_status(proj)["mode"] == "receiver"

    # 3. port_busy never spawns or calls ensure_receiver.
    _write_desc("stopped", "stopped")
    monkeypatch.setattr(cc, "supervisor_pid", lambda _p: None)
    monkeypatch.setattr(cc, "_port_answers", lambda _port: True)
    monkeypatch.setattr(cc, "served_project", lambda _port: None)
    assert cc.ensure_control_contour(proj, port=41_090) == "port_busy"
    assert ensure_calls == [resolved]
    assert len(spawned) == 2
