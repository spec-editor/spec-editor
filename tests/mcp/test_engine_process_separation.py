"""Tests for standalone project engine process separation (COM-3106)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from src.hooks import ServiceContext
from src.mcp import server, server_helpers
from src.mcp.engine_process import run_engine_process
from src.tracing import verifies


class _SampleEngineService:
    name = "sample-engine"

    def __init__(self) -> None:
        self.started = threading.Event()
        self.stopped = threading.Event()

    def start(self) -> None:
        self.started.set()

    def stop(self) -> None:
        self.stopped.set()

    def status(self) -> dict:
        return {
            "name": self.name,
            "running": self.started.is_set() and not self.stopped.is_set(),
        }


class _SampleEnginePlugin:
    def __init__(self, service: _SampleEngineService) -> None:
        self.service = service
        self.seen_contexts: list[ServiceContext] = []

    def register_services(self, ctx: ServiceContext) -> list[_SampleEngineService]:
        self.seen_contexts.append(ctx)
        if not ctx.engine_process:
            return []
        return [self.service]


@verifies("COM-3106")
def test_engine_process_runs_maintenance_and_services(monkeypatch, tmp_path: Path):
    """Engine process runs plugin engine services, duty pass, and journal maintenance."""
    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)
    server_helpers._ACTIVE_PLUGIN_SERVICES.clear()

    service = _SampleEngineService()
    plugin = _SampleEnginePlugin(service)
    fake_storage = object()

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [plugin])
    monkeypatch.setattr(server_helpers, "_load_local_yaml_dict", lambda _p: {})

    # 1. MCP request server mode does not set engine_process and does not start engine services.
    server_helpers._start_plugin_services(tmp_path, fake_storage, "http", True)
    assert len(plugin.seen_contexts) == 1
    assert plugin.seen_contexts[0].engine_process is False
    assert service.started.is_set() is False

    # 2. Standalone engine process starts plugin engine services, duty pass, and journal maintenance.
    duty_called = threading.Event()
    spill_called = threading.Event()
    archive_called = threading.Event()
    recorded: dict[str, object] = {}

    def _fake_start_duty_loop(project_path, **kwargs):
        recorded["duty_project"] = Path(project_path)
        duty_called.set()
        return threading.current_thread()

    def _fake_drain_journal_spill(project_path):
        recorded["spill_project"] = Path(project_path)
        spill_called.set()
        return 0

    def _fake_run_hourly_archive(project_path, *args, **kwargs):
        recorded["archive_project"] = Path(project_path)
        archive_called.set()

    monkeypatch.setattr(
        "src.storage.filesystem.shared_storage", lambda _p: fake_storage
    )
    monkeypatch.setattr(
        "src.agents.operator_on_duty.start_duty_loop", _fake_start_duty_loop
    )
    monkeypatch.setattr("src.journal.store.claim_journal_writer", lambda _p: True)
    monkeypatch.setattr(
        "src.journal.store.drain_journal_spill", _fake_drain_journal_spill
    )
    monkeypatch.setattr(
        "src.journal.store.run_hourly_archive", _fake_run_hourly_archive
    )

    stop_event = threading.Event()
    runner = threading.Thread(
        target=run_engine_process,
        args=(tmp_path,),
        kwargs={
            "key": "sample-project",
            "stop_event": stop_event,
            "spill_interval_s": 0.05,
            "register_signals": False,
        },
        daemon=True,
    )
    runner.start()
    try:
        assert service.started.wait(timeout=5.0), "engine service did not start"
        assert duty_called.wait(timeout=5.0), "duty loop did not start"
        assert spill_called.wait(timeout=5.0), "journal spill drain did not run"
        assert archive_called.wait(timeout=5.0), "journal hourly archive did not run"
    finally:
        stop_event.set()
        runner.join(timeout=5.0)
        server_helpers._ACTIVE_PLUGIN_SERVICES.clear()

    assert not runner.is_alive()
    assert service.stopped.is_set() is True
    assert len(plugin.seen_contexts) == 2
    assert plugin.seen_contexts[1].engine_process is True
    assert plugin.seen_contexts[1].transport == "engine"
    assert recorded["duty_project"] == tmp_path.resolve()
    assert recorded["spill_project"] == tmp_path.resolve()
    assert recorded["archive_project"] == tmp_path.resolve()


def _make_minimal_project(project_dir: Path) -> None:
    """Create a minimal spec-editor project with one readable element."""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "methodology.yaml").write_text(
        """name: sample
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    (project_dir / "source").mkdir(exist_ok=True)
    storage = FilesystemStorage(project_dir)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Sample Module",
            content="Sample content for read_element latency check.",
            status=ElementStatus.DRAFT,
        )
    )


@verifies("COM-3108")
def test_synthetic_sweep_read_element_p90(monkeypatch, tmp_path: Path):
    """MCP request server runs without engine/duty/archive loops and keeps read_element p90 < 0.5 s under a 60 s busy-core engine sweep."""
    from src.agents import operator_on_duty
    from src.journal import store as journal_store
    from src.mcp import gc_maintain, loop_down
    from src.services import observation_marks

    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)
    server_helpers._ACTIVE_PLUGIN_SERVICES.clear()

    project_dir = tmp_path / "sample_project"
    _make_minimal_project(project_dir)
    sweep_ready_file = tmp_path / "sweep_ready.txt"

    # 1. Start a separate engine process running a 60 s synthetic busy-core sweep.
    repo_root = Path(__file__).resolve().parents[2]
    engine_script = f"""
import threading, time
from pathlib import Path
from src.hooks import ServiceContext
import src.hooks as hooks
from src.mcp import server_helpers
from src.mcp.engine_process import run_engine_process

ready_file = Path({str(sweep_ready_file)!r})

class _BusyCoreSweepService:
    name = "sample-busy-sweep"
    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
    def start(self):
        def _burn():
            ready_file.write_text("burning", encoding="utf-8")
            deadline = time.monotonic() + 60.0
            acc = 0
            while not self._stop.is_set() and time.monotonic() < deadline:
                for i in range(10000):
                    acc = (acc + i * i) & 0xFFFFFFFF
        self._thread = threading.Thread(target=_burn, name="synthetic-busy-sweep", daemon=True)
        self._thread.start()
    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

class _BusyCoreSweepPlugin:
    def register_services(self, ctx: ServiceContext):
        if not ctx.engine_process:
            return []
        return [_BusyCoreSweepService()]

hooks.get_plugins = lambda: [_BusyCoreSweepPlugin()]
server_helpers._load_local_yaml_dict = lambda _p: {{}}
import src.agents.operator_on_duty as ood
ood.start_duty_loop = lambda *a, **kw: threading.current_thread()
import src.journal.store as jstore
jstore.claim_journal_writer = lambda _p: False
jstore.run_hourly_archive = lambda *a, **kw: None

run_engine_process({str(project_dir)!r}, key="sample-project", register_signals=True)
"""
    engine_proc = subprocess.Popen(
        [sys.executable, "-c", engine_script],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    # 2. Prepare request-only MCP HTTP server and assert no engine/duty/archive loops start in-process.
    service = _SampleEngineService()
    plugin = _SampleEnginePlugin(service)
    forbidden_calls: list[str] = []

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [plugin])
    monkeypatch.setattr(server_helpers, "_load_local_yaml_dict", lambda _p: {})
    monkeypatch.setattr(
        operator_on_duty,
        "start_duty_loop",
        lambda *a, **kw: forbidden_calls.append("start_duty_loop"),
    )
    monkeypatch.setattr(
        operator_on_duty,
        "run_duty_proposals",
        lambda *a, **kw: forbidden_calls.append("run_duty_proposals"),
    )
    monkeypatch.setattr(
        journal_store,
        "run_hourly_archive",
        lambda *a, **kw: forbidden_calls.append("run_hourly_archive"),
    )
    monkeypatch.setattr(journal_store, "claim_journal_writer", lambda _p: False)
    monkeypatch.setattr(journal_store, "take_store_ownership", lambda _p: None)
    monkeypatch.setattr("src.storage.filesystem.mark_storage_owner", lambda _p: None)
    monkeypatch.setattr("src.tracing.bind_process_project", lambda _p: _p)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **kw: None)
    monkeypatch.setattr(
        "src.config.project_registry.record_project_port", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "src.config.release_config_check.refuse_unloadable_config",
        lambda *a, **kw: None,
    )
    monkeypatch.setattr(server, "publish_server_started", lambda *a, **kw: None)
    monkeypatch.setattr(server, "check_supervisor_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "report_foreign_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "start_pipeline_lifecycle", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda: None)
    monkeypatch.setattr(server, "_run_warmup_reporting_crash", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_record_engine_url", lambda *a, **kw: None)
    monkeypatch.setattr(server, "hold_until_running", lambda _p, fn: fn)
    monkeypatch.setattr(loop_down, "start_loop_down_watch", lambda *a, **kw: None)
    monkeypatch.setattr(gc_maintain, "collect_if_idle", lambda: False)
    monkeypatch.setattr(
        observation_marks, "refresh_armed_from_live_marks", lambda *a, **kw: {}
    )
    monkeypatch.setattr(
        observation_marks, "flush_observation_marks", lambda *a, **kw: {}
    )

    real_bind = server.bind_http_server
    bound_servers: list = []
    server_bound = threading.Event()

    def _bind(host: str, port: int, project_path: Path | None = None):
        srv = real_bind(host, port, project_path)
        bound_servers.append(srv)
        return srv

    def _run_http(handler, host, port, project_path=None, http_server=None):
        assert http_server is not None
        server._MCPHTTPHandler.mcp_handler = handler
        server_bound.set()
        http_server.serve_forever(poll_interval=0.05)

    monkeypatch.setattr(server, "bind_http_server", _bind)
    monkeypatch.setattr(server, "run_http_server", _run_http)
    monkeypatch.setattr(server, "run_with_auto_restart", lambda fn: fn())

    mcp_thread = threading.Thread(
        target=server.mcp_server,
        args=(str(project_dir),),
        kwargs={"transport": "http", "port": 0, "key": "sample-project"},
        daemon=True,
    )

    latencies_s: list[float] = []
    try:
        # Wait for the separate engine process to start its 60 s busy-core sweep.
        deadline = time.monotonic() + 15.0
        while not sweep_ready_file.exists() and time.monotonic() < deadline:
            assert engine_proc.poll() is None, (
                f"engine process exited early: {engine_proc.stderr.read()}"
            )
            time.sleep(0.05)
        assert sweep_ready_file.exists(), "synthetic 60 s busy-core sweep did not start"

        mcp_thread.start()
        assert server_bound.wait(timeout=10.0), "MCP HTTP server did not bind"
        port = bound_servers[0].server_address[1]

        # Measure read_element latencies over HTTP while the separate engine process burns a core.
        for req_id in range(1, 26):
            payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {
                        "name": "read_element",
                        "arguments": {"element_id": "MOD-001"},
                    },
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            t0 = time.perf_counter()
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                assert resp.status == 200
                body = json.loads(resp.read().decode("utf-8"))
            latencies_s.append(time.perf_counter() - t0)

            result = body["result"]
            assert "isError" not in result
            element = json.loads(result["content"][0]["text"])
            assert element["id"] == "MOD-001"

        # Engine process must still be busy in its 60 s sweep throughout the measurement.
        assert engine_proc.poll() is None

        # Verify no in-process engine service, duty loop, or journal archive started in mcp_server.
        live_thread_names = {t.name for t in threading.enumerate()}
        assert "operator-on-duty" not in live_thread_names
        assert "archive-hot-events" not in live_thread_names
        assert forbidden_calls == []
        assert len(plugin.seen_contexts) == 1
        assert plugin.seen_contexts[0].engine_process is False
        assert service.started.is_set() is False
    finally:
        for srv in bound_servers:
            srv.shutdown()
            srv.server_close()
        mcp_thread.join(timeout=5.0)
        if engine_proc.poll() is None:
            engine_proc.terminate()
            try:
                engine_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                engine_proc.kill()
                engine_proc.wait(timeout=5.0)
        server_helpers._ACTIVE_PLUGIN_SERVICES.clear()

    latencies_s.sort()
    p90_idx = int(0.9 * (len(latencies_s) - 1))
    p90_s = latencies_s[p90_idx]
    assert p90_s < 0.5, f"read_element p90 latency {p90_s:.4f}s exceeded 0.5s"


@verifies("COM-3110", "COM-3110.adopt_engine_process")
def test_engine_process_adopted_no_duplicate_and_mcp_restart(
    monkeypatch, tmp_path: Path
):
    """MCP server restart adopts the running engine process with PID unchanged, and duplicate engine starts are refused."""
    import os

    from src.mcp import control_contour as cc

    state_dir = tmp_path / "state"
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(state_dir))
    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)

    project_dir = tmp_path / "sample_project"
    other_dir = tmp_path / "other_project"
    _make_minimal_project(project_dir)
    other_dir.mkdir(parents=True, exist_ok=True)

    repo_root = Path(__file__).resolve().parents[2]
    ready_file = tmp_path / "engine_ready.txt"
    engine_script = f"""
import threading
from pathlib import Path
import src.hooks as hooks
from src.mcp import server_helpers
from src.mcp.engine_process import run_engine_process

ready_file = Path({str(ready_file)!r})

class _ReadyService:
    name = "sample-ready-engine"
    def start(self):
        ready_file.write_text("ready", encoding="utf-8")
    def stop(self):
        pass

class _ReadyPlugin:
    def register_services(self, ctx):
        return [_ReadyService()] if ctx.engine_process else []

hooks.get_plugins = lambda: [_ReadyPlugin()]
server_helpers._load_local_yaml_dict = lambda _p: {{}}
import src.agents.operator_on_duty as ood
ood.start_duty_loop = lambda *a, **kw: threading.current_thread()
import src.journal.store as jstore
jstore.claim_journal_writer = lambda _p: False
jstore.run_hourly_archive = lambda *a, **kw: None

run_engine_process({str(project_dir)!r}, key="sample-project", register_signals=True)
"""
    child_env = {**os.environ, "SPEC_EDITOR_LOOP_STATE_DIR": str(state_dir)}
    engine_proc = subprocess.Popen(
        [sys.executable, "-c", engine_script],
        cwd=str(repo_root),
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        deadline = time.monotonic() + 15.0
        while (
            not ready_file.exists()
            or cc.engine_process_pid(project_dir) != engine_proc.pid
        ) and time.monotonic() < deadline:
            assert engine_proc.poll() is None, (
                f"engine process exited early: {engine_proc.stderr.read()}"
            )
            time.sleep(0.05)

        assert ready_file.exists(), "engine process did not become ready"
        original_pid = engine_proc.pid
        assert cc.engine_process_pid(project_dir) == original_pid

        # 1. Adopting the already-running engine process returns its PID without respawning it.
        adopted = cc.adopt_engine_process(project_dir)
        assert adopted == {
            "status": "ok",
            "engine_process": "adopted",
            "pid": original_pid,
            "project": str(project_dir.resolve()),
        }

        # 2. Starting a second engine process via start_engine_process is refused with no spawn.
        duplicate_spawns: list[str] = []
        refused = cc.start_engine_process(
            project_dir,
            spawn=lambda p: duplicate_spawns.append(p) or 999_998,
        )
        assert refused["status"] == "refused"
        assert refused["engine_process"] == "running"
        assert refused["pid"] == original_pid
        assert refused["refusal"]["reason"] == "engine_process_already_running"
        assert duplicate_spawns == []

        # 3. Launching a second standalone engine process directly for the same project is refused.
        dup_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "src.mcp.engine_process",
                "-p",
                str(project_dir),
                "--key",
                "sample-project",
            ],
            cwd=str(repo_root),
            env=child_env,
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        assert dup_proc.returncode != 0
        assert engine_proc.poll() is None
        assert cc.engine_process_pid(project_dir) == original_pid

        # 4. Restarting the MCP control contour adopts the running engine process with PID unchanged.
        real_alive = cc._alive
        fake_mcp_pids: set[int] = set()
        live_mcp_pids: set[int] = set()
        spawned_mcp: list[tuple[list[str], dict[str, str]]] = []

        class _FakeMCPProc:
            def __init__(self, pid: int) -> None:
                self.pid = pid

        def _fake_popen(argv, **kw):
            pid = 900_000_000 + len(spawned_mcp) + 1
            fake_mcp_pids.add(pid)
            live_mcp_pids.add(pid)
            spawned_mcp.append((list(argv), dict(kw.get("env") or {})))
            return _FakeMCPProc(pid)

        monkeypatch.setattr(
            cc,
            "_alive",
            lambda pid: (
                (pid in live_mcp_pids) if pid in fake_mcp_pids else real_alive(pid)
            ),
        )
        monkeypatch.setattr(cc, "_port_answers", lambda _port: False)
        monkeypatch.setattr(cc.subprocess, "Popen", _fake_popen)

        first_start = cc.ensure_control_contour(project_dir, port=41_001)
        assert first_start == "started"
        assert len(spawned_mcp) == 1
        assert spawned_mcp[0][1]["SPEC_EDITOR_ENGINE_PID"] == str(original_pid)
        assert engine_proc.poll() is None
        assert cc.engine_process_pid(project_dir) == original_pid

        # Simulate MCP server stopping while the separate engine process stays up.
        live_mcp_pids.clear()
        restarted = cc.ensure_control_contour(project_dir, port=41_001)
        assert restarted == "restarted"
        assert len(spawned_mcp) == 2
        assert spawned_mcp[1][1]["SPEC_EDITOR_ENGINE_PID"] == str(original_pid)
        assert engine_proc.poll() is None
        assert cc.engine_process_pid(project_dir) == original_pid
        assert cc.adopt_engine_process(project_dir)["pid"] == original_pid

        # 5. Another project is isolated and does not see this project's engine process.
        assert cc.adopt_engine_process(other_dir)["engine_process"] == "not running"
    finally:
        if engine_proc.poll() is None:
            engine_proc.terminate()
            try:
                engine_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                engine_proc.kill()
                engine_proc.wait(timeout=5.0)

    # 6. Once the engine process exits cleanly, its slot is released.
    assert cc.engine_process_pid(project_dir) is None
    assert cc.adopt_engine_process(project_dir)["engine_process"] == "not running"


@verifies("COM-1677", "COM-1677.run_duty_cycle")
def test_duty_cycle_runs_in_engine_process(monkeypatch, tmp_path: Path):
    """Resident duty cycle runs in the engine process and is not started inside the MCP server process."""
    import os

    from src.agents import duty_runtime, duty_service, operator_on_duty
    from src.journal import store as journal_store
    from src.mcp import gc_maintain, loop_down
    from src.services import observation_marks

    state_dir = tmp_path / "state"
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(state_dir))
    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)
    server_helpers._ACTIVE_PLUGIN_SERVICES.clear()

    project_dir = tmp_path / "sample_project"
    _make_minimal_project(project_dir)

    duty_marker_file = tmp_path / "duty_cycle_marker.json"
    repo_root = Path(__file__).resolve().parents[2]
    engine_script = f"""
import json, os, threading
from pathlib import Path
import src.hooks as hooks
from src.agents import duty_runtime, duty_service, operator_on_duty
from src.journal import store as jstore
from src.mcp import server_helpers
from src.mcp.engine_process import run_engine_process

marker_file = Path({str(duty_marker_file)!r})

class _SampleDeliveryExt:
    def duty_snapshot(self, _project):
        return {{
            "findings": [],
            "remedies": [],
            "queues": {{}},
            "rows": [],
            "execution_loops": [],
            "registered_loop_pid": None,
        }}

real_run_duty_cycle = duty_runtime.run_duty_cycle

def _recording_run_duty_cycle(now, last_cycle_at, emit, **kwargs):
    emitted = []
    def _wrapped_emit(kind, payload):
        emitted.append(kind)
        emit(kind, payload)
    result = real_run_duty_cycle(now, last_cycle_at, _wrapped_emit, **kwargs)
    if not marker_file.exists():
        marker_file.write_text(
            json.dumps({{
                "pid": os.getpid(),
                "thread": threading.current_thread().name,
                "emitted": emitted,
                "silent": result["silent"],
            }}),
            encoding="utf-8",
        )
    return result

hooks.get_plugins = lambda: []
server_helpers._load_local_yaml_dict = lambda _p: {{}}
duty_service.get_extension = lambda _name: _SampleDeliveryExt()
duty_service.has_extension = lambda _name: True
duty_service.run_duty_cycle = _recording_run_duty_cycle
operator_on_duty.run_duty_proposals = lambda *a, **kw: None
jstore.claim_journal_writer = lambda _p: False
jstore.run_hourly_archive = lambda *a, **kw: None

run_engine_process(
    {str(project_dir)!r},
    key="sample-project",
    duty_interval_s=0.1,
    register_signals=True,
)
"""
    child_env = {**os.environ, "SPEC_EDITOR_LOOP_STATE_DIR": str(state_dir)}
    engine_proc = subprocess.Popen(
        [sys.executable, "-c", engine_script],
        cwd=str(repo_root),
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    mcp_duty_calls: list[str] = []
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr(server_helpers, "_load_local_yaml_dict", lambda _p: {})
    monkeypatch.setattr(
        operator_on_duty,
        "start_duty_loop",
        lambda *a, **kw: mcp_duty_calls.append("start_duty_loop"),
    )
    monkeypatch.setattr(
        operator_on_duty,
        "run_duty_proposals",
        lambda *a, **kw: mcp_duty_calls.append("run_duty_proposals"),
    )
    monkeypatch.setattr(
        duty_service,
        "run_resident_duty_pass",
        lambda *a, **kw: mcp_duty_calls.append("run_resident_duty_pass"),
    )
    monkeypatch.setattr(
        duty_runtime,
        "run_duty_cycle",
        lambda *a, **kw: mcp_duty_calls.append("run_duty_cycle"),
    )
    monkeypatch.setattr(journal_store, "claim_journal_writer", lambda _p: False)
    monkeypatch.setattr(journal_store, "take_store_ownership", lambda _p: None)
    monkeypatch.setattr("src.storage.filesystem.mark_storage_owner", lambda _p: None)
    monkeypatch.setattr("src.tracing.bind_process_project", lambda _p: _p)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **kw: None)
    monkeypatch.setattr(
        "src.config.project_registry.record_project_port", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "src.config.release_config_check.refuse_unloadable_config",
        lambda *a, **kw: None,
    )
    monkeypatch.setattr(server, "publish_server_started", lambda *a, **kw: None)
    monkeypatch.setattr(server, "check_supervisor_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "report_foreign_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "start_pipeline_lifecycle", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda: None)
    monkeypatch.setattr(server, "_run_warmup_reporting_crash", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_record_engine_url", lambda *a, **kw: None)
    monkeypatch.setattr(server, "hold_until_running", lambda _p, fn: fn)
    monkeypatch.setattr(loop_down, "start_loop_down_watch", lambda *a, **kw: None)
    monkeypatch.setattr(gc_maintain, "collect_if_idle", lambda: False)
    monkeypatch.setattr(
        observation_marks, "refresh_armed_from_live_marks", lambda *a, **kw: {}
    )
    monkeypatch.setattr(
        observation_marks, "flush_observation_marks", lambda *a, **kw: {}
    )

    real_bind = server.bind_http_server
    bound_servers: list = []
    server_bound = threading.Event()

    def _bind(host: str, port: int, project_path: Path | None = None):
        srv = real_bind(host, port, project_path)
        bound_servers.append(srv)
        return srv

    def _run_http(handler, host, port, project_path=None, http_server=None):
        assert http_server is not None
        server._MCPHTTPHandler.mcp_handler = handler
        server_bound.set()
        http_server.serve_forever(poll_interval=0.05)

    monkeypatch.setattr(server, "bind_http_server", _bind)
    monkeypatch.setattr(server, "run_http_server", _run_http)
    monkeypatch.setattr(server, "run_with_auto_restart", lambda fn: fn())

    mcp_thread = threading.Thread(
        target=server.mcp_server,
        args=(str(project_dir),),
        kwargs={"transport": "http", "port": 0, "key": "sample-project"},
        daemon=True,
    )

    try:
        # 1. Engine process runs the resident duty pass and emits a duty/heartbeat via run_duty_cycle.
        deadline = time.monotonic() + 15.0
        while not duty_marker_file.exists() and time.monotonic() < deadline:
            assert engine_proc.poll() is None, (
                f"engine process exited early: {engine_proc.stderr.read()}"
            )
            time.sleep(0.05)
        assert duty_marker_file.exists(), (
            "resident duty cycle did not run in engine process"
        )
        marker = json.loads(duty_marker_file.read_text(encoding="utf-8"))
        assert marker["pid"] == engine_proc.pid
        assert marker["pid"] != os.getpid()
        assert marker["thread"] == "operator-on-duty"
        assert "duty/heartbeat" in marker["emitted"]
        assert marker["silent"] is False

        # 2. MCP request server starts cleanly without starting any in-process duty loop.
        mcp_thread.start()
        assert server_bound.wait(timeout=10.0), "MCP HTTP server did not bind"
        live_thread_names = {t.name for t in threading.enumerate()}
        assert "operator-on-duty" not in live_thread_names
        assert mcp_duty_calls == []
    finally:
        for srv in bound_servers:
            srv.shutdown()
            srv.server_close()
        mcp_thread.join(timeout=5.0)
        if engine_proc.poll() is None:
            engine_proc.terminate()
            try:
                engine_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                engine_proc.kill()
                engine_proc.wait(timeout=5.0)
        server_helpers._ACTIVE_PLUGIN_SERVICES.clear()


@verifies("COM-3109", "COM-3109.supervise_engine_process")
def test_engine_process_supervised_and_independent_engine_restart(
    monkeypatch, tmp_path: Path
):
    """Dispatcher supervises the separate engine process independently and restarts it without dropping in-flight MCP requests."""
    import os
    import signal

    from src.agents import operator_on_duty
    from src.cli.commands_dispatcher import _process_ops, _registered_ops
    from src.config.project_registry import _save
    from src.dispatcher import (
        ENGINE_DIED,
        RESTARTED,
        Dispatcher,
        restart_engine_at_quiet_point,
        supervise_engine_process,
    )
    from src.journal import store as journal_store
    from src.mcp import control_contour as cc
    from src.mcp import gc_maintain, loop_down
    from src.services import observation_marks

    home_dir = tmp_path / "home"
    state_dir = tmp_path / "state"
    project_dir = tmp_path / "sample_project"
    _make_minimal_project(project_dir)

    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home_dir))
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(state_dir))
    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)
    server_helpers._ACTIVE_PLUGIN_SERVICES.clear()

    # 1. Start a real request-only MCP HTTP server on an ephemeral port.
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr(server_helpers, "_load_local_yaml_dict", lambda _p: {})
    monkeypatch.setattr(operator_on_duty, "start_duty_loop", lambda *a, **kw: None)
    monkeypatch.setattr(operator_on_duty, "run_duty_proposals", lambda *a, **kw: None)
    monkeypatch.setattr(journal_store, "run_hourly_archive", lambda *a, **kw: None)
    monkeypatch.setattr(journal_store, "claim_journal_writer", lambda _p: False)
    monkeypatch.setattr(journal_store, "take_store_ownership", lambda _p: None)
    monkeypatch.setattr("src.storage.filesystem.mark_storage_owner", lambda _p: None)
    monkeypatch.setattr("src.tracing.bind_process_project", lambda _p: _p)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **kw: None)
    monkeypatch.setattr(
        "src.config.project_registry.record_project_port", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "src.config.release_config_check.refuse_unloadable_config",
        lambda *a, **kw: None,
    )
    monkeypatch.setattr(server, "publish_server_started", lambda *a, **kw: None)
    monkeypatch.setattr(server, "check_supervisor_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "report_foreign_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "start_pipeline_lifecycle", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda: None)
    monkeypatch.setattr(server, "_run_warmup_reporting_crash", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_record_engine_url", lambda *a, **kw: None)
    monkeypatch.setattr(server, "hold_until_running", lambda _p, fn: fn)
    monkeypatch.setattr(loop_down, "start_loop_down_watch", lambda *a, **kw: None)
    monkeypatch.setattr(gc_maintain, "collect_if_idle", lambda: False)
    monkeypatch.setattr(
        observation_marks, "refresh_armed_from_live_marks", lambda *a, **kw: {}
    )
    monkeypatch.setattr(
        observation_marks, "flush_observation_marks", lambda *a, **kw: {}
    )

    real_bind = server.bind_http_server
    bound_servers: list = []
    server_bound = threading.Event()

    def _bind(host: str, port: int, project_path: Path | None = None):
        srv = real_bind(host, port, project_path)
        bound_servers.append(srv)
        return srv

    def _run_http(handler, host, port, project_path=None, http_server=None):
        assert http_server is not None
        server._MCPHTTPHandler.mcp_handler = handler
        server_bound.set()
        http_server.serve_forever(poll_interval=0.05)

    monkeypatch.setattr(server, "bind_http_server", _bind)
    monkeypatch.setattr(server, "run_http_server", _run_http)
    monkeypatch.setattr(server, "run_with_auto_restart", lambda fn: fn())

    mcp_thread = threading.Thread(
        target=server.mcp_server,
        args=(str(project_dir),),
        kwargs={"transport": "http", "port": 0, "key": "sample-project"},
        daemon=True,
    )
    mcp_thread.start()
    assert server_bound.wait(timeout=10.0), "MCP HTTP server did not bind"
    mcp_port = bound_servers[0].server_address[1]

    # Register the project so _registered_ops manages its separate engine process.
    key = "sample-project"
    record = {"path": str(project_dir), "port": mcp_port}
    _save(home_dir, {key: dict(record)}, key=key)

    ops = _registered_ops(key, record)
    events: list[tuple[str, dict]] = []
    now = [1000.0]
    dispatcher = Dispatcher(
        ops,
        lambda kind, payload: events.append((kind, payload)),
        clock=lambda: now[0],
        sleep=lambda _s: None,
        project=key,
    )

    def _wait_dead(pid: int, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(0.05)
        raise AssertionError(f"engine process {pid} did not exit within {timeout}s")

    def _send_read_element(req_id: int) -> dict:
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {
                    "name": "read_element",
                    "arguments": {"element_id": "MOD-001"},
                },
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{mcp_port}/mcp",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            assert resp.status == 200
            return json.loads(resp.read().decode("utf-8"))

    # Background client continuously sending MCP read_element requests across engine restarts.
    stop_traffic = threading.Event()
    traffic_started = threading.Event()
    traffic_ok = 0
    traffic_errors: list[str] = []

    def _traffic_loop() -> None:
        nonlocal traffic_ok
        req_id = 1
        while not stop_traffic.is_set():
            try:
                body = _send_read_element(req_id)
                result = body["result"]
                assert "isError" not in result
                elem = json.loads(result["content"][0]["text"])
                assert elem["id"] == "MOD-001"
                traffic_ok += 1
                traffic_started.set()
            except Exception as exc:
                traffic_errors.append(f"req {req_id}: {exc!r}")
            req_id += 1
            time.sleep(0.02)

    traffic_thread = threading.Thread(target=_traffic_loop, daemon=True)
    traffic_thread.start()

    try:
        assert traffic_started.wait(timeout=5.0), "MCP traffic did not start"

        # 2. Dispatcher starts and adopts the separate engine process independently of MCP.
        assert supervise_engine_process(dispatcher) is True
        pid1 = ops.alive("engine")
        assert isinstance(pid1, int) and pid1 > 0 and pid1 != os.getpid()
        assert cc.engine_process_pid(project_dir) == pid1
        assert events[-1] == (
            RESTARTED,
            {"key": key, "kind": "engine", "reason": "missing", "pid": pid1},
        )

        # Calling supervise_engine_process again while alive adopts without respawning.
        assert supervise_engine_process(dispatcher) is False
        assert ops.alive("engine") == pid1

        # 3. If the engine process exits, the dispatcher detects death and restarts it.
        os.kill(pid1, signal.SIGTERM)
        _wait_dead(pid1)
        assert ops.alive("engine") is None

        now[0] += 60.0
        assert supervise_engine_process(dispatcher) is True
        pid2 = ops.alive("engine")
        assert isinstance(pid2, int) and pid2 > 0 and pid2 != pid1
        assert (ENGINE_DIED, {"key": key, "pid": pid1}) in events
        assert (
            RESTARTED,
            {"key": key, "kind": "engine", "reason": "died", "pid": pid2},
        ) in events

        # 4. Restarting the engine process targets only the engine process and never drops MCP requests.
        assert restart_engine_at_quiet_point(
            dispatcher, reason="independent-restart", is_quiet=lambda: True
        )
        _wait_dead(pid2)
        pid3 = ops.alive("engine")
        assert isinstance(pid3, int) and pid3 > 0 and pid3 != pid2
        assert cc.engine_process_pid(project_dir) == pid3

        # 5. CLI _process_ops also targets only the separate engine process on stop/start.
        proc_ops = _process_ops(project_dir)
        assert proc_ops.alive("engine") == pid3
        proc_ops.stop("engine")
        _wait_dead(pid3)
        assert proc_ops.alive("engine") is None

        pid4 = proc_ops.start("engine")
        assert isinstance(pid4, int) and pid4 > 0 and pid4 != pid3
        assert proc_ops.alive("engine") == pid4

        # Let a few more MCP requests complete after all restarts.
        before_tail = traffic_ok
        deadline = time.monotonic() + 5.0
        while traffic_ok < before_tail + 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert traffic_ok >= before_tail + 3
        assert traffic_errors == [], (
            f"MCP requests dropped during engine restart: {traffic_errors}"
        )
    finally:
        stop_traffic.set()
        traffic_thread.join(timeout=5.0)
        for killer in (
            lambda: _process_ops(project_dir).stop("engine"),
            lambda: ops.stop("engine"),
        ):
            try:
                killer()
            except Exception:
                pass
        for srv in bound_servers:
            srv.shutdown()
            srv.server_close()
        mcp_thread.join(timeout=5.0)
        server_helpers._ACTIVE_PLUGIN_SERVICES.clear()


def _prefer_checkout_plugins(monkeypatch, repo_root: Path) -> None:
    """Ensure plugins in this checkout take precedence over inherited PYTHONPATH builds."""
    from src import hooks
    from src.extensions import registry as ext_registry

    checkout_roots: dict[str, Path] = {}
    for plugin_src in sorted((repo_root / "plugins").glob("*/src")):
        monkeypatch.syspath_prepend(str(plugin_src))
        for pkg_init in plugin_src.glob("*/__init__.py"):
            checkout_roots[pkg_init.parent.name] = plugin_src.resolve()

    stale = [
        mod_name
        for mod_name, mod in list(sys.modules.items())
        if mod_name.split(".")[0] in checkout_roots
        and getattr(mod, "__file__", None)
        and not Path(mod.__file__)
        .resolve()
        .is_relative_to(checkout_roots[mod_name.split(".")[0]])
    ]
    if stale:
        for mod_name in stale:
            sys.modules.pop(mod_name, None)
        monkeypatch.setattr(hooks, "_plugins_cache", None)
        monkeypatch.setattr(hooks, "_plugins_cache_key", None)
        monkeypatch.setattr(ext_registry, "_registered", {})
        monkeypatch.setattr(ext_registry, "_discovery_attempted", False)


@verifies("COM-3186", "COM-3186.guard_mcp_manager_worker_start")
def test_worker_start_mcp_does_not_spawn_duplicate_coordinator_when_engine_live(
    monkeypatch, tmp_path: Path
):
    """MCP worker_start delegates to a live engine process without spawning local coordinator threads."""
    import inspect
    import os

    from src.agents import operator_on_duty
    from src.journal import store as journal_store
    from src.mcp import control_contour as cc
    from src.mcp import gc_maintain, loop_down
    from src.services import observation_marks
    from tests.needs_plugin import plugin_or_skip

    repo_root = Path(__file__).resolve().parents[2]
    _prefer_checkout_plugins(monkeypatch, repo_root)

    worker_mgr_cls = plugin_or_skip("pipeline.workers", "WorkerManager")
    get_worker_manager = plugin_or_skip("pipeline.workers", "get_worker_manager")
    managers = plugin_or_skip("pipeline.workers", "_MANAGERS")
    manager_roles = plugin_or_skip("pipeline.workers", "MANAGER_ROLES")
    take_role_wakes = plugin_or_skip("pipeline.workers", "take_role_wakes")
    set_project_writable = plugin_or_skip("pipeline.engine", "set_project_writable")
    worker_svc_cls = plugin_or_skip("plugin_services", "WorkerManagerService")
    index_svc_cls = plugin_or_skip("plugin_services", "CodeIndexService")
    guard_fn = plugin_or_skip("system_commands", "guard_mcp_manager_worker_start")

    assert (
        Path(inspect.unwrap(guard_fn).__code__.co_filename)
        .resolve()
        .is_relative_to(repo_root)
    )

    state_dir = tmp_path / "state"
    home_dir = tmp_path / "home"
    project_dir = tmp_path / "sample_project"
    _make_minimal_project(project_dir)

    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home_dir))
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(state_dir))
    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)
    server_helpers._ACTIVE_PLUGIN_SERVICES.clear()
    managers.clear()
    set_project_writable(project_dir, True)

    # 1. Launch a live standalone engine process registered for project_dir.
    ready_file = tmp_path / "engine_ready.txt"
    engine_script = f"""
import threading
from pathlib import Path
import src.hooks as hooks
from src.mcp import server_helpers
from src.mcp.engine_process import run_engine_process

ready_file = Path({str(ready_file)!r})

class _ReadyService:
    name = "sample-ready-engine"
    def start(self):
        ready_file.write_text("ready", encoding="utf-8")
    def stop(self):
        pass

class _ReadyPlugin:
    def register_services(self, ctx):
        return [_ReadyService()] if ctx.engine_process else []

hooks.get_plugins = lambda: [_ReadyPlugin()]
server_helpers._load_local_yaml_dict = lambda _p: {{}}
import src.agents.operator_on_duty as ood
ood.start_duty_loop = lambda *a, **kw: threading.current_thread()
import src.journal.store as jstore
jstore.claim_journal_writer = lambda _p: False
jstore.run_hourly_archive = lambda *a, **kw: None

run_engine_process({str(project_dir)!r}, key="sample-project", register_signals=True)
"""
    child_env = {
        **os.environ,
        "SPEC_EDITOR_HOME": str(home_dir),
        "SPEC_EDITOR_LOOP_STATE_DIR": str(state_dir),
    }
    engine_proc = subprocess.Popen(
        [sys.executable, "-c", engine_script],
        cwd=str(repo_root),
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    # 2. Start a real HTTP MCP server with plugin system commands enabled.
    start_calls: list[str] = []
    monkeypatch.setattr(
        worker_mgr_cls,
        "start",
        lambda self, role, **kw: start_calls.append(role),
    )
    monkeypatch.setattr(worker_svc_cls, "start", lambda self: None)
    monkeypatch.setattr(worker_svc_cls, "stop", lambda self: None)
    monkeypatch.setattr(index_svc_cls, "start", lambda self: None)
    monkeypatch.setattr(index_svc_cls, "stop", lambda self: None)
    monkeypatch.setattr(server_helpers, "_load_local_yaml_dict", lambda _p: {})
    monkeypatch.setattr(operator_on_duty, "start_duty_loop", lambda *a, **kw: None)
    monkeypatch.setattr(operator_on_duty, "run_duty_proposals", lambda *a, **kw: None)
    monkeypatch.setattr(journal_store, "run_hourly_archive", lambda *a, **kw: None)
    monkeypatch.setattr(journal_store, "claim_journal_writer", lambda _p: False)
    monkeypatch.setattr(journal_store, "take_store_ownership", lambda _p: None)
    monkeypatch.setattr("src.storage.filesystem.mark_storage_owner", lambda _p: None)
    monkeypatch.setattr("src.tracing.bind_process_project", lambda _p: _p)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **kw: None)
    monkeypatch.setattr(
        "src.config.project_registry.record_project_port", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "src.config.release_config_check.refuse_unloadable_config",
        lambda *a, **kw: None,
    )
    monkeypatch.setattr(server, "publish_server_started", lambda *a, **kw: None)
    monkeypatch.setattr(server, "check_supervisor_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "report_foreign_environment", lambda *a, **kw: None)
    monkeypatch.setattr(server, "start_pipeline_lifecycle", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda: None)
    monkeypatch.setattr(server, "_run_warmup_reporting_crash", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_record_engine_url", lambda *a, **kw: None)
    monkeypatch.setattr(server, "hold_until_running", lambda _p, fn: fn)
    monkeypatch.setattr(loop_down, "start_loop_down_watch", lambda *a, **kw: None)
    monkeypatch.setattr(gc_maintain, "collect_if_idle", lambda: False)
    monkeypatch.setattr(
        observation_marks, "refresh_armed_from_live_marks", lambda *a, **kw: {}
    )
    monkeypatch.setattr(
        observation_marks, "flush_observation_marks", lambda *a, **kw: {}
    )

    real_bind = server.bind_http_server
    bound_servers: list = []
    server_bound = threading.Event()

    def _bind(host: str, port: int, project_path: Path | None = None):
        srv = real_bind(host, port, project_path)
        bound_servers.append(srv)
        return srv

    def _run_http(handler, host, port, project_path=None, http_server=None):
        assert http_server is not None
        server._MCPHTTPHandler.mcp_handler = handler
        server_bound.set()
        http_server.serve_forever(poll_interval=0.05)

    monkeypatch.setattr(server, "bind_http_server", _bind)
    monkeypatch.setattr(server, "run_http_server", _run_http)
    monkeypatch.setattr(server, "run_with_auto_restart", lambda fn: fn())

    mcp_thread = threading.Thread(
        target=server.mcp_server,
        args=(str(project_dir),),
        kwargs={"transport": "http", "port": 0, "key": "sample-project"},
        daemon=True,
    )
    mcp_thread.start()

    try:
        assert server_bound.wait(timeout=10.0), "MCP HTTP server did not bind"
        mcp_port = bound_servers[0].server_address[1]

        deadline = time.monotonic() + 15.0
        while (
            not ready_file.exists()
            or cc.engine_process_pid(project_dir) != engine_proc.pid
        ) and time.monotonic() < deadline:
            assert engine_proc.poll() is None, (
                f"engine process exited early: {engine_proc.stderr.read()}"
            )
            time.sleep(0.05)

        assert ready_file.exists(), "engine process did not become ready"
        original_pid = engine_proc.pid
        assert cc.engine_process_pid(project_dir) == original_pid
        assert cc.adopt_engine_process(project_dir) == {
            "status": "ok",
            "engine_process": "adopted",
            "pid": original_pid,
            "project": str(project_dir.resolve()),
        }

        # 3. Call worker_start on the HTTP MCP server for each manager role;
        #    it must delegate to the live engine process and spawn zero local threads.
        for req_id, role in enumerate(sorted(manager_roles), start=1):
            payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {
                        "name": "spec_editor_system",
                        "arguments": {"command": "worker_start", "role": role},
                    },
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{mcp_port}/mcp",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                assert resp.status == 200
                rpc_body = json.loads(resp.read().decode("utf-8"))
            rpc_result = rpc_body["result"]
            assert "isError" not in rpc_result
            answer = json.loads(rpc_result["content"][0]["text"])
            assert answer["status"] == "ok"
            assert answer["role"] == role
            assert answer["running"] is True
            assert answer["running_in_server"] is False
            assert answer["engine_process"] == "adopted"
            assert answer["engine_pid"] == original_pid

        manager = get_worker_manager(project_dir)
        assert start_calls == []
        for role in manager_roles:
            assert manager.running_count(role) == 0
            assert manager.is_running(role) is False
        assert take_role_wakes(project_dir) == set(manager_roles)
        assert engine_proc.poll() is None
        assert cc.engine_process_pid(project_dir) == original_pid
    finally:
        if engine_proc.poll() is None:
            engine_proc.terminate()
            try:
                engine_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                engine_proc.kill()
                engine_proc.wait(timeout=5.0)
        for srv in bound_servers:
            srv.shutdown()
            srv.server_close()
        mcp_thread.join(timeout=5.0)
        server_helpers._ACTIVE_PLUGIN_SERVICES.clear()
        managers.clear()

    # Once the engine process has exited, the guard no longer intercepts.
    assert cc.engine_process_pid(project_dir) is None
    assert cc.adopt_engine_process(project_dir)["engine_process"] == "not running"
    assert guard_fn(project_dir, next(iter(manager_roles))) is None
