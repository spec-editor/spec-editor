"""Start-up of the MCP server: a loader error ends the process, and the HTTP
listener binds before the control agents and the projection warm-up.



"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from src.mcp import server
from src.tracing import implements_module

implements_module("COM-1042", "COM-1043")


# The engine serves one registered project, started by its key (COM-1361).
REPO_ROOT = Path(__file__).resolve().parents[1]


def test_startup_loader_error_exits_nonzero(tmp_path: Path):
    """COM-1042#AC-1: non-zero exit within 5 s of the error, message on stderr."""
    code = (
        "import sys, time\n"
        "from src.mcp import server\n"
        "def broken_loader(*args, **kwargs):\n"
        "    print(f'LOADER_ERROR_AT={time.monotonic()}', flush=True)\n"
        "    raise ValueError('local.yaml: delivery.blue_green is not accepted')\n"
        "server.MCPHandler = broken_loader\n"
        "try:\n"
        "    server.mcp_server(sys.argv[1], transport='http', port=0, key='t')\n"
        "finally:\n"
        "    print(f'EXIT_AT={time.monotonic()}', flush=True)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode != 0
    assert "local.yaml: delivery.blue_green is not accepted" in done.stderr
    marks = dict(
        line.split("=", 1) for line in done.stdout.splitlines() if "_AT=" in line
    )
    assert float(marks["EXIT_AT"]) - float(marks["LOADER_ERROR_AT"]) < 5.0


def test_startup_loader_error_exits_nonzero_when_the_port_cannot_bind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """COM-1042: a failed bind is not a silent loop either."""
    monkeypatch.setattr(server, "MCPHandler", lambda **_: object())

    def refuse(*_args, **_kwargs):
        raise OSError("address already in use")

    monkeypatch.setattr(server, "bind_http_server", refuse)
    with pytest.raises(SystemExit) as exit_info:
        server.mcp_server(None, transport="http", port=0, key="t")
    assert exit_info.value.code not in (0, None)
    assert "address already in use" in capsys.readouterr().err


def test_bind_listener_first(monkeypatch: pytest.MonkeyPatch, loopback_listener):
    """COM-1043#AC-1: bind, then the control agents, then the warm-up in a
    background thread."""
    order: list[str] = []
    warmup_thread: list[threading.Thread] = []
    warmed = threading.Event()
    real_bind = server.bind_http_server
    bound: list = []

    def bind(host, port, project_path=None):
        order.append("bind")
        bound.append(real_bind(host, port, project_path))
        return bound[-1]

    def warm_up(_project_path, _handler):
        order.append("warmup")
        warmup_thread.append(threading.current_thread())
        warmed.set()

    def serve(run):
        # The serving loop starts last; the listener is already accepting.
        assert warmed.wait(timeout=10)
        order.append("serve")

    monkeypatch.setattr(server, "MCPHandler", lambda **_: object())
    monkeypatch.setattr(server, "bind_http_server", bind)
    monkeypatch.setattr(
        server, "_start_plugin_services", lambda *_: order.append("control_agents")
    )
    monkeypatch.setattr(server, "_run_startup_phases", warm_up)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda: None)
    monkeypatch.setattr(server, "run_with_auto_restart", serve)

    try:
        server.mcp_server(None, transport="http", port=0, key="t")
        assert order == ["bind", "control_agents", "warmup", "serve"]
        assert bound[0].socket.getsockname()[1] != 0
        assert warmup_thread[0] is not threading.main_thread()
        assert warmup_thread[0].name == "projection-warmup"
    finally:
        for http_server in bound:
            http_server.server_close()


def test_observation_marks_thread_stops_on_server_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Exiting mcp_server stops the observation-marks daemon thread promptly."""
    from src.journal import store as journal_store
    from src.mcp import gc_maintain, loop_down
    from src.services import observation_marks

    monkeypatch.setenv("SPEC_EDITOR_COPY", "green")
    monkeypatch.setattr(server, "MCPHandler", lambda **_: object())
    real_bind = server.bind_http_server
    bound: list = []

    def bind(host, port, project_path=None):
        srv = real_bind(host, port, project_path)
        bound.append(srv)
        return srv

    obs_threads: list[threading.Thread] = []
    loop_entered = threading.Event()

    def fake_refresh(_project_path):
        obs_threads.append(threading.current_thread())
        loop_entered.set()
        return {}

    monkeypatch.setattr(server, "bind_http_server", bind)
    monkeypatch.setattr(server, "_start_plugin_services", lambda *_: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda: None)
    monkeypatch.setattr(server, "_run_warmup_reporting_crash", lambda *_: None)
    monkeypatch.setattr(server, "hold_until_running", lambda _p, fn: fn)
    monkeypatch.setattr(server, "_record_engine_url", lambda *_: None)
    monkeypatch.setattr(loop_down, "start_loop_down_watch", lambda *_: None)
    monkeypatch.setattr(journal_store, "run_hourly_archive", lambda *_: None)
    monkeypatch.setattr(gc_maintain, "collect_if_idle", lambda: False)
    monkeypatch.setattr(
        "src.config.project_registry.record_project_port", lambda *_, **__: None
    )
    monkeypatch.setattr("src.tracing.bind_process_project", lambda *_: None)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *_, **__: None)
    monkeypatch.setattr(
        "src.config.release_config_check.refuse_unloadable_config",
        lambda *_, **__: None,
    )
    monkeypatch.setattr(
        observation_marks, "refresh_armed_from_live_marks", fake_refresh
    )
    monkeypatch.setattr(
        observation_marks, "flush_observation_marks", lambda *_, **__: {}
    )
    monkeypatch.setattr(
        server,
        "run_with_auto_restart",
        lambda _run: loop_entered.wait(timeout=5),
    )

    try:
        server.mcp_server(str(tmp_path), transport="http", port=0, key="obs-marks-test")
        assert loop_entered.is_set()
        assert len(obs_threads) == 1
        assert obs_threads[0].name == "observation-marks"
        obs_threads[0].join(timeout=2.0)
        assert not obs_threads[0].is_alive()
    finally:
        for http_server in bound:
            http_server.server_close()
