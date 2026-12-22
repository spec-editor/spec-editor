"""Tests for the out-of-process half of the restart protocol
(``src/mcp/supervisor.py``) — COM-128.

The loop itself is exercised against a fake ``spawn`` that returns a
scripted sequence of exit codes (fast, deterministic, and able to assert
the argv/environment every child got). One test at the end runs the real
thing against real child processes, so the exit-code protocol is verified
end to end and not just against a stub.
"""

from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path

import pytest

from src.journal.reader import JournalReader
from src.mcp.restart import (
    CONTROL_LOOP_RELEASE,
    ENV_PREVIOUS_EXIT_CODE,
    ENV_SUPERVISED,
    EXIT_OK,
    EXIT_RESTART,
    RESOURCE_GUARD,
    RESTART_REFUSED_KIND,
    RESTART_WITHOUT_SUPERVISOR,
    RestartConfig,
    RestartController,
)
from src.mcp.supervisor import (
    SUPERVISED_FLAG,
    child_command,
    child_env,
    is_supervised,
    run_supervisor,
)
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

#: The one restart basis COM-343 accepts, so a refusal below is the
#: unsupervised one and not the "wrong basis" one.
RELEASE = f"{CONTROL_LOOP_RELEASE}:rev-abc123def456"


class _Spawner:
    """Returns the scripted exit codes in order, recording what it was
    asked to run. The last code repeats if the loop asks for more."""

    def __init__(self, codes: list[int]) -> None:
        self._codes = list(codes)
        self.commands: list[list[str]] = []
        self.envs: list[dict[str, str]] = []

    def __call__(self, command: list[str], env: dict[str, str]) -> int:
        self.commands.append(list(command))
        self.envs.append(dict(env))
        return self._codes.pop(0) if len(self._codes) > 1 else self._codes[0]


def _run(codes: list[int], argv: list[str] | None = None, **cfg):
    spawner = _Spawner(codes)
    slept: list[float] = []
    clock = {"now": 0.0}

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["now"] += seconds

    result = run_supervisor(
        argv or ["spec-editor", "mcp", "-p", "/proj", SUPERVISED_FLAG],
        config=RestartConfig(**cfg) if cfg else RestartConfig(),
        base_env={"PATH": "/usr/bin"},
        spawn=spawner,
        sleep=_sleep,
        clock=lambda: clock["now"],
    )
    return result, spawner, slept


class TestChildCommand:
    def test_supervised_flag_is_stripped(self) -> None:
        assert child_command(
            ["spec-editor", "mcp", "-p", "/proj", SUPERVISED_FLAG]
        ) == ["spec-editor", "mcp", "-p", "/proj"]

    def test_script_entry_point_runs_under_this_interpreter(self) -> None:
        assert child_command(["/repo/src/main.py", "mcp", SUPERVISED_FLAG]) == [
            sys.executable,
            "/repo/src/main.py",
            "mcp",
        ]

    def test_empty_argv_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            child_command([SUPERVISED_FLAG])

    def test_module_entry_point_is_reproduced_from_orig_argv(self) -> None:
        # COM-170: ``python -m src.main ...`` rewrites argv[0] to the
        # resolved path of main.py, indistinguishable from a plain script
        # invocation; orig_argv still has the real ``-m src.main``.
        argv = ["/repo/src/main.py", "mcp", "-p", "/proj", SUPERVISED_FLAG]
        orig_argv = [
            sys.executable,
            "-m",
            "src.main",
            "mcp",
            "-p",
            "/proj",
            SUPERVISED_FLAG,
        ]
        assert child_command(argv, orig_argv) == [
            sys.executable,
            "-m",
            "src.main",
            "mcp",
            "-p",
            "/proj",
        ]

    def test_sys_path_module_invocation_does_not_put_src_first(
        self, tmp_path: Path
    ) -> None:
        # A module invocation never puts ``src/`` on sys.path at all, so it
        # cannot shadow same-named library packages (COM-170 point 2).
        argv = [str(tmp_path / "src" / "main.py"), "mcp", SUPERVISED_FLAG]
        orig_argv = [sys.executable, "-m", "src.main", "mcp", SUPERVISED_FLAG]
        command = child_command(argv, orig_argv)
        assert "-m" in command
        assert not any(str(tmp_path / "src") in part for part in command)


class TestChildEnv:
    def test_child_is_marked_supervised(self) -> None:
        env = child_env({"PATH": "/usr/bin"})
        assert env[ENV_SUPERVISED] == "1"
        assert env["PATH"] == "/usr/bin"
        assert ENV_PREVIOUS_EXIT_CODE not in env

    def test_previous_exit_code_is_passed_on(self) -> None:
        env = child_env({}, previous_exit_code=EXIT_RESTART)
        assert env[ENV_PREVIOUS_EXIT_CODE] == str(EXIT_RESTART)

    def test_is_supervised_reads_the_marker(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(ENV_SUPERVISED, raising=False)
        assert is_supervised() is False
        monkeypatch.setenv(ENV_SUPERVISED, "1")
        assert is_supervised() is True


class TestExitCodeHandling:
    def test_restart_code_starts_the_server_again_unconditionally(self) -> None:
        result, spawner, slept = _run([EXIT_RESTART, EXIT_RESTART, EXIT_OK])

        assert result.exit_code == EXIT_OK
        assert result.restarts == 2
        assert result.crashes == 0
        assert len(spawner.commands) == 3
        assert slept == []  # no backoff before a requested restart

    def test_restart_uses_the_same_arguments_and_environment(self) -> None:
        argv = [
            "spec-editor",
            "mcp",
            "-p",
            "/proj",
            "--transport",
            "http",
            SUPERVISED_FLAG,
        ]
        _result, spawner, _slept = _run([EXIT_RESTART, EXIT_OK], argv=argv)

        expected = ["spec-editor", "mcp", "-p", "/proj", "--transport", "http"]
        assert spawner.commands == [expected, expected]
        assert all(env["PATH"] == "/usr/bin" for env in spawner.envs)
        assert all(env[ENV_SUPERVISED] == "1" for env in spawner.envs)

    def test_previous_exit_code_reaches_the_next_child(self) -> None:
        _result, spawner, _slept = _run([EXIT_RESTART, EXIT_OK])

        assert ENV_PREVIOUS_EXIT_CODE not in spawner.envs[0]
        assert spawner.envs[1][ENV_PREVIOUS_EXIT_CODE] == str(EXIT_RESTART)

    def test_clean_exit_stops_the_supervisor(self) -> None:
        result, spawner, _slept = _run([EXIT_OK, EXIT_RESTART])

        assert result.exit_code == EXIT_OK
        assert result.restarts == 0
        assert len(spawner.commands) == 1  # nothing started after a clean stop


class TestCrashBackoff:
    def test_crash_restarts_with_exponential_delay(self) -> None:
        result, spawner, slept = _run(
            [1, 1, 1, EXIT_OK],
            backoff_initial_seconds=1.0,
            backoff_multiplier=2.0,
            backoff_max_seconds=60.0,
        )

        assert result.crashes == 3
        assert result.exit_code == EXIT_OK
        assert slept == [1.0, 2.0, 4.0]
        assert len(spawner.commands) == 4

    def test_backoff_is_capped(self) -> None:
        _result, _spawner, slept = _run(
            [1, 1, 1, EXIT_OK],
            backoff_initial_seconds=1.0,
            backoff_multiplier=10.0,
            backoff_max_seconds=5.0,
        )

        assert slept == [1.0, 5.0, 5.0]

    def test_crash_loop_gives_up_instead_of_restarting_forever(self) -> None:
        result, spawner, _slept = _run(
            [3],  # crashes every single time
            backoff_initial_seconds=0.1,
            backoff_max_seconds=0.1,
            max_crashes=3,
            crash_window_seconds=300.0,
        )

        assert result.gave_up is True
        assert result.exit_code == 3
        assert len(spawner.commands) == 4  # 3 allowed crashes, the 4th gives up

    def test_crashes_outside_the_window_do_not_accumulate(self) -> None:
        # A backoff longer than the window means every crash is alone in
        # it, so the rate limit never trips and the sequence just ends.
        result, _spawner, _slept = _run(
            [1, 1, 1, 1, 1, 1, EXIT_OK],
            backoff_initial_seconds=10.0,
            backoff_max_seconds=10.0,
            max_crashes=2,
            crash_window_seconds=5.0,
        )

        assert result.gave_up is False
        assert result.crashes == 6
        assert result.exit_code == EXIT_OK


class TestResourceGuardRestart:
    """COM-1155 / COM-343: the controller accepts the resource guard's
    reason in addition to the release and refuses every other one."""

    @staticmethod
    def _controller(project: Path, exited: list[int]) -> RestartController:
        return RestartController(
            project,
            config=RestartConfig(),
            exit_fn=exited.append,
            sleep=lambda _s: None,
            clock=lambda: 0.0,
        )

    def test_resource_guard_reason_exits_with_restart_code_under_supervisor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_SUPERVISED, "1")
        exited: list[int] = []

        result = self._controller(tmp_path, exited).request_restart(
            RESOURCE_GUARD, background=False
        )

        assert result["accepted"] is True
        assert result["exit_code"] == EXIT_RESTART
        assert result["reason"] == RESOURCE_GUARD

    def test_resource_guard_waits_for_analysis(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """COM-1405: the drain waits for an active analysis, cancels none."""
        monkeypatch.setenv(ENV_SUPERVISED, "1")
        exited: list[int] = []
        polls = {"n": 0}

        def analysis_busy() -> bool:
            polls["n"] += 1
            return polls["n"] <= 3

        controller = self._controller(tmp_path, exited)
        controller.register_drain("analysis:SRC-1", analysis_busy)

        controller.request_restart(RESOURCE_GUARD, background=False)

        assert polls["n"] > 3
        assert exited == [EXIT_RESTART]
        payload = controller.drain_for_resource_guard()
        assert payload["cancelled"] == []

    @pytest.mark.parametrize(
        "reason", ["coder_edit", "stand_deploy", "resource_guard_x"]
    )
    def test_resource_guard_does_not_open_other_reasons(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
    ) -> None:
        monkeypatch.setenv(ENV_SUPERVISED, "1")
        exited: list[int] = []

        result = self._controller(tmp_path, exited).request_restart(
            reason, background=False
        )

        assert result["refused"] is True
        assert exited == []


class TestUnsupervisedFallback:
    """COM-171: without a supervisor, ``request_restart`` must not leave
    with :data:`EXIT_RESTART` — nothing would bring the process back. It
    returns an explicit, journalled error and the server keeps serving."""

    @staticmethod
    def _controller(project: Path, exited: list[int]) -> RestartController:
        return RestartController(
            project,
            config=RestartConfig(),
            exit_fn=exited.append,
            sleep=lambda _s: None,
            clock=lambda: 0.0,
        )

    def test_unsupervised_request_does_not_exit_with_restart_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(ENV_SUPERVISED, raising=False)
        exited: list[int] = []
        controller = self._controller(tmp_path, exited)

        result = controller.request_restart(RELEASE, background=False)

        assert exited == []  # never left with EXIT_RESTART (or anything)
        assert result["accepted"] is False
        assert result["refused"] is True
        assert result["unsupervised"] is True
        assert result["refusal_reason"] == RESTART_WITHOUT_SUPERVISOR
        assert ENV_SUPERVISED in result["detail"]
        assert controller.requested is None  # nothing armed

    def test_unsupervised_server_keeps_answering_after_refusal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A refused request arms nothing: the next one is answered the
        # same way instead of being reported as "already requested".
        monkeypatch.delenv(ENV_SUPERVISED, raising=False)
        exited: list[int] = []
        controller = self._controller(tmp_path, exited)

        first = controller.request_restart(RELEASE, background=False)
        second = controller.request_restart(RELEASE, background=False)

        assert exited == []
        assert first["refused"] is True and second["refused"] is True
        assert "already_requested" not in second

    def test_unsupervised_refusal_is_journalled_with_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(ENV_SUPERVISED, raising=False)
        self._controller(tmp_path, []).request_restart(
            RELEASE, "bundle-1", background=False
        )

        refusals = list(
            JournalReader(tmp_path).iter_events(kinds=[RESTART_REFUSED_KIND])
        )
        assert len(refusals) == 1
        payload = refusals[0].payload
        assert payload["refusal_reason"] == RESTART_WITHOUT_SUPERVISOR
        assert payload["reason"] == RELEASE
        assert payload["bundle_hash"] == "bundle-1"

    def test_supervised_request_is_not_the_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_SUPERVISED, "1")
        exited: list[int] = []

        result = self._controller(tmp_path, exited).request_restart(
            RELEASE, background=False
        )

        assert result["accepted"] is True
        # COM-128: an accepted restart leaves with the "restart me" code.
        assert exited == [EXIT_RESTART]


class TestRealProcessCycle:
    """restart -> supervisor -> start, with real child processes: the
    server's own exit code is what drives the loop, and the next process
    really is a new one."""

    def test_restart_then_clean_stop(self, tmp_path: Path) -> None:
        marker = tmp_path / "starts.txt"
        script = tmp_path / "fake_server.py"
        script.write_text(
            textwrap.dedent(
                f"""
                import os, sys
                marker = {str(marker)!r}
                previous = os.environ.get("{ENV_PREVIOUS_EXIT_CODE}", "-")
                with open(marker, "a", encoding="utf-8") as fh:
                    fh.write("%s %s\\n" % (os.getpid(), previous))
                starts = sum(1 for _ in open(marker, encoding="utf-8"))
                # First process asks for a restart; the second stops cleanly.
                sys.exit({EXIT_RESTART} if starts == 1 else {EXIT_OK})
                """
            ),
            encoding="utf-8",
        )

        result = run_supervisor(
            [str(script), SUPERVISED_FLAG],
            base_env=dict(os.environ),
        )

        lines = marker.read_text(encoding="utf-8").strip().splitlines()
        assert result.exit_code == EXIT_OK
        assert result.restarts == 1
        assert len(lines) == 2
        first_pid, first_prev = lines[0].split()
        second_pid, second_prev = lines[1].split()
        assert first_pid != second_pid  # a genuinely new process
        assert first_prev == "-"  # nothing exited before the first one
        assert second_prev == str(EXIT_RESTART)


def test_probe_server_health_restarts_after_n_failures():
    from src.mcp.restart import RestartConfig
    from src.mcp.supervisor import HealthProbe

    cfg = RestartConfig(probe_url="http://x/capabilities", probe_max_failures=3)
    answers = iter([True, False, False, True, False, False, False])
    probe = HealthProbe(cfg, None, capabilities=lambda url: next(answers))
    assert [probe.probe_server_health() for _ in range(7)] == [
        False,
        False,
        False,
        False,
        False,
        False,
        True,
    ]
    assert probe.failures == 3 and probe.kind == "capabilities"


def test_probe_server_health_reports_starting_and_slow_start_incident(monkeypatch):
    from src.mcp import supervisor
    from src.mcp.restart import RestartConfig

    incidents: list[int] = []
    monkeypatch.setattr(
        supervisor, "record_slow_start", lambda p, s: incidents.append(s)
    )
    now = [0.0]
    cfg = RestartConfig(probe_url="http://x/capabilities", probe_max_failures=1)
    probe = supervisor.HealthProbe(
        cfg, None, capabilities=lambda url: False, clock=lambda: now[0]
    )
    now[0] = 30.0
    assert probe.probe_server_health() is False  # starting is not a wedge
    assert probe.starting_status == "starting since 30 s" and not incidents
    now[0] = 130.0
    probe.probe_server_health()
    probe.probe_server_health()
    assert incidents == [130]  # recorded once


@verifies("COM-921", note="deterministic probe_server_health scenarios.")
def test_probe_server_health_wedged_child_restarts_with_reason_data():
    from src.mcp.restart import RestartConfig
    from src.mcp.supervisor import HealthProbe

    cfg = RestartConfig(probe_url="http://x/capabilities", probe_max_failures=2)
    answers = iter([True, False, False])  # bound, then stops answering
    probe = HealthProbe(cfg, None, capabilities=lambda url: next(answers))
    assert probe.probe_server_health() is False
    assert probe.probe_server_health() is False
    assert probe.probe_server_health() is True
    assert (probe.kind, probe.failures) == ("capabilities", 2)


def test_probe_server_health_missing_heartbeat_counts_as_failure(tmp_path):
    from src.mcp.restart import RestartConfig
    from src.mcp.supervisor import HealthProbe

    cfg = RestartConfig(probe_url="", probe_max_failures=2)
    answers = iter([True, False, False])
    seen: list[float] = []

    def heartbeat(path, window):
        seen.append(window)
        return next(answers)

    probe = HealthProbe(cfg, tmp_path, heartbeat=heartbeat)
    assert [probe.probe_server_health() for _ in range(3)] == [False, False, True]
    assert probe.kind == "heartbeat" and probe.failures == 2
    assert all(w >= 60.0 for w in seen)


def test_probe_server_health_healthy_child_never_restarted():
    from src.mcp.restart import RestartConfig
    from src.mcp.supervisor import HealthProbe

    cfg = RestartConfig(probe_url="http://x/capabilities", probe_max_failures=1)
    probe = HealthProbe(cfg, None, capabilities=lambda url: True)
    assert not any(probe.probe_server_health() for _ in range(50))
    assert probe.failures == 0 and probe.starting_status is None


def test_probe_server_health_no_incident_at_exactly_120_s(monkeypatch):
    from src.mcp import supervisor
    from src.mcp.restart import RestartConfig

    incidents: list[int] = []
    monkeypatch.setattr(
        supervisor, "record_slow_start", lambda p, s: incidents.append(s)
    )
    now = [0.0]
    cfg = RestartConfig(probe_url="http://x/capabilities", probe_max_failures=1)
    probe = supervisor.HealthProbe(
        cfg, None, capabilities=lambda url: False, clock=lambda: now[0]
    )
    now[0] = 120.0
    probe.probe_server_health()
    assert probe.starting_status == "starting since 120 s" and not incidents
    now[0] = 121.0
    probe.probe_server_health()
    assert incidents == [121]


def test_apply_external_changes_batches(tmp_path):
    from src.storage.external_changes import ExternalChangeApplier

    class S:
        def __init__(self):
            self.batches = []

        def apply_changed_files(self, paths):
            self.batches.append(list(paths))

    s = S()
    applier = ExternalChangeApplier(
        s, quiet_seconds=0.05, batch_size=10, yield_seconds=0
    )
    for i in range(25):
        applier.notify(tmp_path / f"{i}.md")
        applier.notify(tmp_path / f"{i}.md")
    assert applier.wait_idle()
    applier.stop()
    assert [len(b) for b in s.batches] == [10, 10, 5]


@pytest.mark.usefixtures("loopback_listener")
@verifies("COM-922", note="1 000 element files written behind the running")
def test_apply_external_changes_capabilities_p95(tmp_path):
    """
    server while /capabilities is polled: p95 < 1 s, index holds them all."""
    import http.client
    import shutil
    import threading
    import time
    from http.server import ThreadingHTTPServer

    from src.config._data_path import data_path
    from src.mcp.server import MCPHandler, _MCPHTTPHandler
    from src.storage.external_changes import ExternalChangeApplier

    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "source").mkdir()
    folder = tmp_path / "aspects" / "non_functional"
    folder.mkdir(parents=True)

    handler = MCPHandler(project_path=tmp_path, writable=True)
    _MCPHTTPHandler.mcp_handler = handler
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MCPHTTPHandler)
    port = httpd.server_address[1]
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    storage = handler._state.get("storage")
    applier = ExternalChangeApplier(storage, quiet_seconds=0.1)

    latencies: list[float] = []
    statuses: list[int] = []
    done = threading.Event()

    def poll() -> None:
        while not done.is_set():
            start = time.monotonic()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/capabilities")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            latencies.append(time.monotonic() - start)
            statuses.append(resp.status)
            time.sleep(0.01)

    poller = threading.Thread(target=poll, daemon=True)
    poller.start()
    try:
        ids = [f"NFR-{i:04d}" for i in range(1000)]
        for eid in ids:
            path = folder / f"{eid}.md"
            path.write_text(
                f"---\naspect: non_functional\nelement_type: requirement\n"
                f"id: {eid}\ntitle: External {eid}\n---\n\nWritten outside.\n",
                encoding="utf-8",
            )
            applier.notify(path)
        assert applier.wait_idle(timeout=60)
    finally:
        done.set()
        poller.join(timeout=10)
        applier.stop()
        httpd.shutdown()
        httpd.server_close()
        server_thread.join(timeout=5)

    assert latencies and set(statuses) == {200}
    p95 = sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)]
    assert p95 < 1.0, p95
    assert set(ids) <= set(storage._index)


def test_supervise_execution_loop_restarts_crashed_loop(tmp_path):
    """COM-942 AC-1: a loop killed or crashed is started again with backoff."""
    from src.mcp.supervisor import supervise_execution_loop

    spawner = _Spawner([137, 1, EXIT_RESTART, EXIT_OK])
    slept: list[float] = []
    result = supervise_execution_loop(
        tmp_path,
        [sys.executable, "-m", "src.main", "loop"],
        config=RestartConfig(),
        base_env={"PATH": "/usr/bin"},
        spawn=spawner,
        sleep=slept.append,
        clock=lambda: 0.0,
    )
    assert len(spawner.commands) == 4
    assert result.crashes == 2 and result.restarts == 1
    assert len(slept) == 2 and slept[1] > slept[0]
    assert result.exit_code == EXIT_OK


@verifies("REQ-420")
def _write_crash_report(report: Path, pid: int, signame: str) -> None:
    """Simulate a report created after launch, including on coarse-mtime filesystems."""
    import time

    report.write_text(f'{{"pid" : {pid}, "exception" : "{signame}"}}')
    stamp = time.time() + 1
    os.utime(report, (stamp, stamp))


@verifies("COM-967")
def _capture_fault_records(monkeypatch) -> list[tuple]:
    """Collect the ``supervisor/loop-fault-signal`` records (COM-967) and not the
    span events that tracing emits through the same function.

    """
    import src.tracing

    records: list[tuple] = []

    def capture(*args, **kwargs):
        if args[0] == "supervisor/loop-fault-signal":
            records.append((args, kwargs))

    monkeypatch.setattr(src.tracing, "emit_op_event", capture)
    return records


@pytest.mark.parametrize("signame", ["SIGBUS", "SIGSEGV", "SIGABRT"])
@verifies("REQ-265", note="simulate the exit status, never raise a real fault signal.")
def test_record_loop_crash_journals_one_incident_with_report_path(
    tmp_path, monkeypatch, signame
):
    """COM-967 / REQ-265: a simulated fault exit gives one crash incident."""
    import signal
    import time
    import types

    from src.mcp import supervisor

    started = time.time() - 1

    proc = types.SimpleNamespace(pid=424242, wait=lambda: -getattr(signal, signame))
    spawns = []

    def spawn(command, **kwargs):
        spawns.append((command, kwargs))
        _write_crash_report(report, proc.pid, signame)
        return proc

    monkeypatch.setattr(supervisor.subprocess, "Popen", spawn)
    reports = tmp_path / "DiagnosticReports"
    reports.mkdir()
    report = reports / "python-2026-10-07.ips"
    monkeypatch.setattr(supervisor, "CRASH_REPORT_DIRS", (reports,))
    events = _capture_fault_records(monkeypatch)

    result = supervisor.supervise_execution_loop(
        tmp_path,
        [sys.executable, "-m", "src.main", "loop"],
        project_path=tmp_path,
        config=RestartConfig(max_crashes=0),
    )
    assert len(spawns) == 1
    assert spawns[0][1]["cwd"] == tmp_path / "current"
    assert result.gave_up and result.crashes == 1
    assert result.exit_code == 128 + getattr(signal, signame)
    assert len(events) == 1
    args, kwargs = events[0]
    assert args[3]["signal"] == signame
    assert args[3]["process_role"] == "loop"
    assert args[3]["crash_report_path"] == str(report)
    assert kwargs["element_id"] == "COM-967"
    # A plain non-fault exit is not a crash incident.
    assert not supervisor.record_loop_crash(
        tmp_path, proc.pid, signal.SIGTERM, since=started
    )
    assert len(events) == 1


@verifies("COM-967", note="SIGTRAP is recorded with the faulting module and function.")
def test_record_loop_crash_sigtrap_faulting_function(tmp_path, monkeypatch):
    """"""
    import signal
    import time

    from src.mcp import supervisor

    reports = tmp_path / "DiagnosticReports"
    reports.mkdir()
    report = reports / "python.ips"
    monkeypatch.setattr(supervisor, "CRASH_REPORT_DIRS", (reports,))
    since = time.time() - 1
    report.write_text(
        '{"pid" : 9, "faultingModule" : "_native.abi3.so", '
        '"faultingFunction" : "py_to_typed"}'
    )
    events = _capture_fault_records(monkeypatch)
    assert supervisor.record_loop_crash(tmp_path, 9, signal.SIGTRAP, since=since)
    payload = events[0][0][3]
    assert payload["signal"] == "SIGTRAP"
    assert payload["faulting_module"] == "_native.abi3.so"
    assert payload["faulting_function"] == "py_to_typed"
    report.write_text('{"pid" : 9}')
    assert supervisor.record_loop_crash(tmp_path, 9, signal.SIGTRAP, since=since)
    payload = events[1][0][3]
    assert payload["faulting_module"] is None
    assert payload["fault_location"] == "not named in the crash report"


@pytest.mark.parametrize("signame", ["SIGBUS", "SIGSEGV", "SIGABRT"])
@pytest.mark.parametrize("process_role", ["control-server", "e2e-stand"])
@pytest.mark.parametrize("has_report", [True, False])
@verifies("COM-967", note="a crash of any pipeline process names its role.")
def test_record_loop_crash_journals_process_role(
    tmp_path, monkeypatch, signame, process_role, has_report
):
    """"""
    import signal
    import types

    from src.mcp import supervisor

    reports = tmp_path / "DiagnosticReports"
    reports.mkdir()
    report = reports / "python.ips"
    monkeypatch.setattr(supervisor, "CRASH_REPORT_DIRS", (reports,))
    proc = types.SimpleNamespace(pid=7, wait=lambda **kw: -getattr(signal, signame))

    def spawn(*args, **kwargs):
        if has_report:
            _write_crash_report(report, proc.pid, signame)
        return proc

    monkeypatch.setattr(supervisor.subprocess, "Popen", spawn)
    # The COM-2753 port-holder lookup runs lsof through the same faked Popen.
    monkeypatch.setattr(supervisor, "release_leftover_port", lambda *a: None)
    # Exercise the parent wait/normalization/reporting path without a real child death.
    result = supervisor.run_supervisor(
        [sys.executable, "-m", "src.main", "mcp", SUPERVISED_FLAG],
        project_path=tmp_path,
        config=RestartConfig(max_crashes=0),
        process_role=process_role,
    )
    assert result.exit_code == 128 + getattr(signal, signame)
    events = list(
        JournalReader(tmp_path).iter_events(kinds=["supervisor/loop-fault-signal"])
    )
    assert len(events) == 1
    assert (
        events[0].payload.items()
        >= {
            "pid": 7,
            "signal": signame,
            "process_role": process_role,
            "crash_report_path": str(report) if has_report else None,
        }.items()
    )


@pytest.mark.parametrize(
    ("server_exits_first", "restart_fails"),
    [(True, False), (False, False), (False, True)],
)
def test_record_loop_crash_journals_live_ui_process_role(
    tmp_path, monkeypatch, server_exits_first, restart_fails
):
    """COM-967 / REQ-265: journal a simulated UI fault during polling or cleanup."""
    import signal
    import subprocess
    import types

    from src.mcp import supervisor

    monkeypatch.setattr(supervisor, "CRASH_REPORT_DIRS", ())
    waits = iter([EXIT_OK] if server_exits_first else [None, EXIT_OK])

    def wait(**kwargs):
        code = next(waits)
        if code is None:
            raise subprocess.TimeoutExpired("server", 1)
        return code

    server = types.SimpleNamespace(pid=100, wait=wait)
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **kw: server)
    # The COM-2753 port-holder lookup runs lsof through the same faked Popen.
    monkeypatch.setattr(supervisor, "release_leftover_port", lambda *a: None)
    monkeypatch.setattr(
        supervisor.HealthProbe, "probe_server_health", lambda self: False
    )
    crashed_ui = types.SimpleNamespace(pid=101, poll=lambda: -signal.SIGSEGV)
    replacement_code = [None]
    replacement = types.SimpleNamespace(
        pid=102,
        poll=lambda: replacement_code[0],
        terminate=lambda: replacement_code.__setitem__(0, EXIT_OK),
        wait=lambda **kw: replacement_code[0],
    )
    starts = []

    def live_ui():
        starts.append(True)
        if len(starts) > 1 and restart_fails:
            raise OSError("UI restart failed")
        return crashed_ui if len(starts) == 1 else replacement

    def run():
        return supervisor.run_supervisor(
            ["spec-editor", "mcp", SUPERVISED_FLAG],
            project_path=tmp_path,
            config=RestartConfig(),
            live_ui=live_ui,
        )

    if restart_fails:
        with pytest.raises(OSError, match="UI restart failed"):
            run()
    else:
        assert run().exit_code == EXIT_OK
    assert len(starts) == (1 if server_exits_first else 2)
    events = list(
        JournalReader(tmp_path).iter_events(kinds=["supervisor/loop-fault-signal"])
    )
    assert len(events) == 1
    assert events[0].payload["process_role"] == "live-ui"
    assert events[0].payload["pid"] == 101
    assert events[0].payload["signal"] == "SIGSEGV"
    assert events[0].payload["crash_report_path"] is None


def test_request_restart_same_revision_is_skipped(tmp_path, monkeypatch):
    from src.mcp import restart as restart_mod

    monkeypatch.setenv(restart_mod.ENV_SUPERVISED, "1")
    monkeypatch.setattr(restart_mod, "_running_revision", lambda: "r1")
    exits = []
    controller = restart_mod.RestartController(str(tmp_path), exit_fn=exits.append)
    result = controller.request_restart(
        restart_mod.control_loop_release_reason("r1"), background=False
    )
    assert result["skipped"] is True
    assert result["reason"] == "same_revision"
    assert result["revision"] == "r1"
    assert exits == []


def test_check_supervisor_environment_warns_per_missing(monkeypatch):
    from src.mcp.restart import BLUE_ENVIRONMENT, check_supervisor_environment

    env = dict.fromkeys(BLUE_ENVIRONMENT, "x")
    assert check_supervisor_environment(env) == []
    del env["SPEC_EDITOR_BLUE_ROOT"]
    assert check_supervisor_environment(env) == ["SPEC_EDITOR_BLUE_ROOT"]


def _recording_lifecycle(clock=None, project_path="/proj"):
    from src.mcp.restart import PipelineLifecycle

    events: list[tuple[str, dict]] = []
    lifecycle = PipelineLifecycle(
        project_path,
        clock=clock or (lambda: 0.0),
        emit=lambda kind, payload, element_id: events.append((kind, dict(payload))),
    )
    return lifecycle, events


def _no_op_steps():
    from src.mcp.restart import WARMUP_STEPS

    return {name: (lambda: None) for name in WARMUP_STEPS}


@verifies("COM-2617", note="every transition journals previous state, new state, time.")
def test_transition_pipeline_state(tmp_path):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "transition_pipeline_state" -- stub: fill it, do not rename it."""
    from datetime import datetime

    from src import tracing
    from src.mcp.restart import (
        PIPELINE_DRAINING,
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        PIPELINE_STATE_CHANGED_KIND,
        PIPELINE_STOPPED,
        PipelineLifecycle,
    )

    lifecycle = PipelineLifecycle(tmp_path)
    assert lifecycle.state == PIPELINE_STOPPED
    with pytest.raises(ValueError):
        lifecycle.transition_pipeline_state("paused")
    with pytest.raises(ValueError):
        lifecycle.transition_pipeline_state(PIPELINE_RUNNING)

    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    # running only on warm-up completion, never by a direct transition
    with pytest.raises(ValueError):
        lifecycle.transition_pipeline_state(PIPELINE_RUNNING)
    lifecycle.run_warmup_steps(_no_op_steps())
    assert lifecycle.state == PIPELINE_RUNNING
    lifecycle.transition_pipeline_state(PIPELINE_DRAINING)
    lifecycle.transition_pipeline_state(PIPELINE_STOPPED)
    assert lifecycle.state == PIPELINE_STOPPED

    tracing.drain_op_events(timeout=5)
    events = list(
        JournalReader(tmp_path).iter_events(kinds=[PIPELINE_STATE_CHANGED_KIND])
    )
    pairs = [(e.payload["previous_state"], e.payload["state"]) for e in events]
    assert pairs == [
        (PIPELINE_STOPPED, PIPELINE_STARTING),
        (PIPELINE_STARTING, PIPELINE_RUNNING),
        (PIPELINE_RUNNING, PIPELINE_DRAINING),
        (PIPELINE_DRAINING, PIPELINE_STOPPED),
    ]
    for event in events:
        datetime.fromisoformat(event.payload["at"].replace("Z", "+00:00"))


@verifies("COM-2618", note="steps run in order, one at a time, each with a duration.")
def test_run_warmup_steps():
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "run_warmup_steps" -- stub: fill it, do not rename it."""
    import threading

    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        PIPELINE_STATE_CHANGED_KIND,
        WARMUP_RESTORE_PROJECTIONS,
        WARMUP_STEP_DONE_KIND,
        WARMUP_STEPS,
    )

    clock = {"now": 0.0}
    lifecycle, events = _recording_lifecycle(lambda: clock["now"])
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)

    held, release = threading.Event(), threading.Event()
    started: list[str] = []

    def step(name, seconds):
        def run():
            started.append(name)
            if name == WARMUP_RESTORE_PROJECTIONS:
                held.set()
                assert release.wait(5)
            clock["now"] += seconds

        return run

    durations = dict(zip(WARMUP_STEPS, (2.0, 1.0, 4.0, 3.0), strict=True))
    # handed over in reverse: the order run is still WARMUP_STEPS
    steps = {name: step(name, durations[name]) for name in reversed(WARMUP_STEPS)}
    worker = threading.Thread(target=lifecycle.run_warmup_steps, args=(steps,))
    worker.start()
    assert held.wait(5)
    assert started == [WARMUP_RESTORE_PROJECTIONS]
    assert lifecycle.state == PIPELINE_STARTING
    assert lifecycle.current_step == WARMUP_RESTORE_PROJECTIONS
    assert not [k for k, _ in events if k == WARMUP_STEP_DONE_KIND]
    release.set()
    worker.join(5)

    assert started == list(WARMUP_STEPS)
    done = [p for k, p in events if k == WARMUP_STEP_DONE_KIND]
    assert done == [{"step": n, "duration_s": durations[n]} for n in WARMUP_STEPS]
    assert lifecycle.state == PIPELINE_RUNNING
    assert events[-1][0] == PIPELINE_STATE_CHANGED_KIND
    assert events[-1][1]["state"] == PIPELINE_RUNNING

    # a step that fails leaves the pipeline starting
    failing, _ = _recording_lifecycle()
    failing.transition_pipeline_state(PIPELINE_STARTING)
    broken = _no_op_steps()
    broken[WARMUP_STEPS[2]] = lambda: (_ for _ in ()).throw(RuntimeError("index"))
    with pytest.raises(RuntimeError):
        failing.run_warmup_steps(broken)
    assert failing.state == PIPELINE_STARTING


@verifies(
    "COM-2618",
    note="the first sweep runs alone, last; a raising step is journaled as an incident.",
)
def test_run_warmup_steps_first_sweep_and_failing_step_incident():
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "run_warmup_steps and first_sweep" -- stub: fill it, do not rename it."""
    from src.mcp.restart import (
        INCIDENT_KIND,
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        WARMUP_BUILD_INDEXES,
        WARMUP_FIRST_SWEEP,
        WARMUP_STEPS,
    )

    lifecycle, events = _recording_lifecycle()
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    active: set[str] = set()
    overlap: list[set[str]] = []

    def tracked(name):
        def run():
            active.add(name)
            if name == WARMUP_FIRST_SWEEP:
                overlap.append(set(active))
            active.discard(name)

        return run

    lifecycle.run_warmup_steps({n: tracked(n) for n in WARMUP_STEPS})
    assert overlap == [{WARMUP_FIRST_SWEEP}]  # no other step runs beside it
    assert lifecycle.state == PIPELINE_RUNNING

    failing, fevents = _recording_lifecycle()
    failing.transition_pipeline_state(PIPELINE_STARTING)
    ran: list[str] = []
    steps = {n: (lambda n=n: ran.append(n)) for n in WARMUP_STEPS}

    def broken():
        raise RuntimeError("index boom")

    steps[WARMUP_BUILD_INDEXES] = broken
    with pytest.raises(RuntimeError):
        failing.run_warmup_steps(steps)
    assert WARMUP_FIRST_SWEEP not in ran
    (incident,) = [p for k, p in fevents if k == INCIDENT_KIND]
    assert incident["step"] == WARMUP_BUILD_INDEXES
    assert (
        "RuntimeError" in incident["exception"] and "index boom" in incident["summary"]
    )
    assert failing.state == PIPELINE_STARTING


@verifies(
    "COM-2620", note="one incident past the measured start-up bound, none within."
)
def test_raise_starting_overrun_incident():
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "raise_starting_overrun_incident" -- stub: fill it, do not rename it."""
    from src.mcp.restart import (
        INCIDENT_KIND,
        PIPELINE_STARTING,
        WARMUP_BUILD_INDEXES,
        starting_overrun_bound,
    )

    measured = 40.0
    bound = starting_overrun_bound(measured)
    assert bound == 120.0
    clock = {"now": 1000.0}
    lifecycle, events = _recording_lifecycle(lambda: clock["now"])
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    raised: list = []

    def slow_indexes():
        clock["now"] += bound - 1
        assert lifecycle.raise_starting_overrun_incident(measured) is None
        clock["now"] += bound
        raised.append(lifecycle.raise_starting_overrun_incident(measured))
        clock["now"] += bound
        assert lifecycle.raise_starting_overrun_incident(measured) is None

    steps = _no_op_steps()
    steps[WARMUP_BUILD_INDEXES] = slow_indexes
    lifecycle.run_warmup_steps(steps)

    (incident,) = raised
    assert incident is not None and incident["step"] == WARMUP_BUILD_INDEXES
    assert WARMUP_BUILD_INDEXES in incident["summary"]
    incidents = [p for k, p in events if k == INCIDENT_KIND]
    assert incidents == [incident]
    # once running, no overrun is reported
    clock["now"] += 10 * bound
    assert lifecycle.raise_starting_overrun_incident(measured) is None

    # a starting phase within the bound raises none
    quick, quick_events = _recording_lifecycle(lambda: clock["now"])
    quick.transition_pipeline_state(PIPELINE_STARTING)
    clock["now"] += bound
    assert quick.raise_starting_overrun_incident(measured) is None
    assert not [k for k, _ in quick_events if k == INCIDENT_KIND]


@verifies("COM-2619", note="no claim and no maintenance before running; both after.")
def test_hold_until_running(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "hold_until_running" -- stub: fill it, do not rename it."""
    import threading

    from src.mcp import restart as restart_mod
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        WARMUP_RESTORE_PROJECTIONS,
        PipelineLifecycle,
        hold_until_running,
        report_pipeline_lifecycle,
    )

    lifecycle = PipelineLifecycle(tmp_path, emit=lambda *_: None)
    monkeypatch.setitem(
        restart_mod._LIFECYCLES, str(Path(tmp_path).resolve()), lifecycle
    )
    # claimed before the start: the hold never drops it
    claimed: list[str] = ["task-before"]
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)

    held, release = threading.Event(), threading.Event()
    steps = _no_op_steps()

    def restore():
        held.set()
        assert release.wait(5)

    steps[WARMUP_RESTORE_PROJECTIONS] = restore
    warmup = threading.Thread(target=lifecycle.run_warmup_steps, args=(steps,))
    warmup.start()
    assert held.wait(5)

    def worker():
        lifecycle.hold_until_running()
        claimed.append("task-1")

    maintenance_ran = threading.Event()
    maintenance = threading.Thread(
        target=hold_until_running(tmp_path, maintenance_ran.set), daemon=True
    )
    claimer = threading.Thread(target=worker, daemon=True)
    claimer.start()
    maintenance.start()

    assert lifecycle.hold_until_running(timeout=0.2) is False
    assert claimed == ["task-before"]
    assert not maintenance_ran.is_set()
    assert lifecycle.state == PIPELINE_STARTING
    report = report_pipeline_lifecycle(tmp_path)
    assert report["state"] == PIPELINE_STARTING
    assert report["step"] == WARMUP_RESTORE_PROJECTIONS

    release.set()
    warmup.join(5)
    claimer.join(5)
    maintenance.join(5)
    assert lifecycle.state == PIPELINE_RUNNING
    assert report_pipeline_lifecycle(tmp_path)["state"] == PIPELINE_RUNNING
    assert claimed == ["task-before", "task-1"]
    assert maintenance_ran.is_set()
    assert lifecycle.hold_until_running(timeout=0) is True


@verifies("COM-2621", note="status run against a server held in projection restore.")
def test_report_pipeline_lifecycle(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "report_pipeline_lifecycle" -- stub: fill it, do not rename it."""
    import re
    import threading

    from click.testing import CliRunner

    from src.cli import commands_core
    from src.cli.commands import cli
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        PIPELINE_STOPPED,
        WARMUP_RESTORE_PROJECTIONS,
        PipelineLifecycle,
        report_pipeline_lifecycle,
    )

    # no server has written a state yet: stopped, no step
    assert report_pipeline_lifecycle(tmp_path) == {
        "state": PIPELINE_STOPPED,
        "step": None,
        "step_started_at": None,
        "step_elapsed_s": None,
    }

    lifecycle = PipelineLifecycle(tmp_path, emit=lambda *a: None)
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    held, release = threading.Event(), threading.Event()
    steps = _no_op_steps()

    def restore():
        held.set()
        # the CLI import below can take several seconds
        assert release.wait(120)

    steps[WARMUP_RESTORE_PROJECTIONS] = restore
    worker = threading.Thread(target=lifecycle.run_warmup_steps, args=(steps,))
    worker.start()
    try:
        assert held.wait(5)
        report = report_pipeline_lifecycle(tmp_path)
        assert report["state"] == PIPELINE_STARTING
        assert report["step"] == WARMUP_RESTORE_PROJECTIONS
        assert isinstance(report["step_elapsed_s"], int)
        # the elapsed time grows with the clock the reader passes
        import time

        later = report_pipeline_lifecycle(tmp_path, now=time.time() + 12)
        assert later["step_elapsed_s"] >= 12

        # «spec-editor status» prints the state, the step and its elapsed time
        monkeypatch.setattr(commands_core, "check_environment", lambda *a, **k: True)
        res = CliRunner().invoke(cli, ["status", "-p", str(tmp_path)])
        assert res.exit_code == 0, res.output
        assert re.search(
            rf"Pipeline: {PIPELINE_STARTING} — {WARMUP_RESTORE_PROJECTIONS} \(\d+ s\)",
            res.output,
        ), res.output
    finally:
        release.set()
        worker.join(30)

    # once warm-up completes the status shows running and no step
    assert report_pipeline_lifecycle(tmp_path) == {
        "state": PIPELINE_RUNNING,
        "step": None,
        "step_started_at": None,
        "step_elapsed_s": None,
    }


@verifies(
    "COM-2617",
    note="one journal entry per transition: previous state, new state, time.",
)
def test_transition_pipeline_state_journals_transition():
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "transition_pipeline_state and journals_transition" -- stub: fill it, do not rename it.

    COM-2617.transition_pipeline_state: each transition between stopped,
    starting, running and draining writes one journal entry with the
    previous state, the new state and the time."""
    from datetime import datetime

    from src.mcp.restart import (
        PIPELINE_DRAINING,
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        PIPELINE_STATE_CHANGED_KIND,
        PIPELINE_STOPPED,
    )

    lifecycle, events = _recording_lifecycle()
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    lifecycle.run_warmup_steps(_no_op_steps())
    lifecycle.transition_pipeline_state(PIPELINE_DRAINING)
    lifecycle.transition_pipeline_state(PIPELINE_STOPPED)
    # a refused transition journals nothing
    with pytest.raises(ValueError):
        lifecycle.transition_pipeline_state(PIPELINE_DRAINING)

    changes = [p for k, p in events if k == PIPELINE_STATE_CHANGED_KIND]
    assert [(p["previous_state"], p["state"]) for p in changes] == [
        (PIPELINE_STOPPED, PIPELINE_STARTING),
        (PIPELINE_STARTING, PIPELINE_RUNNING),
        (PIPELINE_RUNNING, PIPELINE_DRAINING),
        (PIPELINE_DRAINING, PIPELINE_STOPPED),
    ]
    for payload in changes:
        datetime.fromisoformat(payload["at"].replace("Z", "+00:00"))


@verifies(
    "COM-2617", note="starting until every warm-up step reported done; then running."
)
def test_transition_pipeline_state_running_only_after_warmup(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "transition_pipeline_state and running_only_after_warmup" -- stub: fill it, do not rename it.

    COM-2617.transition_pipeline_state: a server start enters starting and
    stays there while a warm-up step has not reported done; running is
    entered only after every step reported done."""
    from src.mcp import restart as restart_mod
    from src.mcp import server
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        PIPELINE_STATE_CHANGED_KIND,
        PIPELINE_STOPPED,
        WARMUP_STEP_DONE_KIND,
        WARMUP_STEPS,
        get_pipeline_lifecycle,
    )

    events: list[tuple[str, dict]] = []
    real_init = restart_mod.PipelineLifecycle.__init__

    def recording_init(self, project_path, **kwargs):
        kwargs.setdefault(
            "emit", lambda kind, payload, _id: events.append((kind, dict(payload)))
        )
        real_init(self, project_path, **kwargs)

    monkeypatch.setattr(restart_mod.PipelineLifecycle, "__init__", recording_init)
    monkeypatch.setattr(restart_mod, "_LIFECYCLES", {})

    # the server start's own warm-up steps; each step sees the state it runs in
    seen: list[tuple[str, str]] = []
    steps = {
        name: (
            lambda name=name: seen.append(
                (name, get_pipeline_lifecycle(tmp_path).state)
            )
        )
        for name in WARMUP_STEPS
    }
    monkeypatch.setattr(server, "_warmup_steps", lambda *_a: steps)
    monkeypatch.setattr(
        "src.config.project_identity.ensure_project_identity", lambda *a, **k: None
    )
    monkeypatch.setattr(server, "_startup_stream_store", lambda p: None)
    monkeypatch.setattr("src.tracing.bind_process_project", lambda p: p)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **k: None)
    monkeypatch.setattr("src.runtime_stores.start_stand_stores", lambda *a, **k: None)

    server._run_startup_phases(tmp_path)

    assert seen == [(name, PIPELINE_STARTING) for name in WARMUP_STEPS]
    kinds = [k for k, _ in events]
    first, last = kinds.index(PIPELINE_STATE_CHANGED_KIND), len(kinds) - 1
    assert events[first][1]["previous_state"] == PIPELINE_STOPPED
    assert events[first][1]["state"] == PIPELINE_STARTING
    assert [p["step"] for k, p in events if k == WARMUP_STEP_DONE_KIND] == list(
        WARMUP_STEPS
    )
    # running is the last entry, after every step reported done
    assert events[last][0] == PIPELINE_STATE_CHANGED_KIND
    assert events[last][1]["state"] == PIPELINE_RUNNING
    assert get_pipeline_lifecycle(tmp_path).state == PIPELINE_RUNNING

    # a step that never reports done keeps the pipeline starting
    def stuck():
        raise RuntimeError("step never completed")

    steps[WARMUP_STEPS[1]] = stuck
    with pytest.raises(RuntimeError):
        server._run_startup_phases(tmp_path)
    assert get_pipeline_lifecycle(tmp_path).state == PIPELINE_STARTING
    with pytest.raises(ValueError):
        get_pipeline_lifecycle(tmp_path).transition_pipeline_state(PIPELINE_RUNNING)


@verifies(
    "COM-2617",
    note="a restart request enters draining, a finished stop enters stopped.",
)
def test_transition_pipeline_state_restart_then_stop(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "transition_pipeline_state and restart_then_stop" -- stub: fill it, do not rename it.

    COM-2617.transition_pipeline_state: a restart request enters draining
    and a finished stop enters stopped; the pipeline is in exactly one
    state at every moment."""
    from src.mcp import restart as restart_mod
    from src.mcp.restart import (
        PIPELINE_DRAINING,
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        PIPELINE_STATE_CHANGED_KIND,
        PIPELINE_STATES,
        PIPELINE_STOPPED,
        PipelineLifecycle,
    )

    monkeypatch.setenv(ENV_SUPERVISED, "1")
    events: list[tuple[str, dict]] = []
    lifecycle = PipelineLifecycle(
        tmp_path, emit=lambda kind, payload, _id: events.append((kind, dict(payload)))
    )
    monkeypatch.setitem(restart_mod._LIFECYCLES, str(tmp_path.resolve()), lifecycle)
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    lifecycle.run_warmup_steps(_no_op_steps())
    assert lifecycle.state == PIPELINE_RUNNING

    states_while_draining: list[str] = []
    exited: list[int] = []
    controller = RestartController(
        tmp_path,
        config=RestartConfig(),
        exit_fn=exited.append,
        sleep=lambda _s: None,
        clock=lambda: 0.0,
    )
    controller.register_stop(
        "record", lambda: states_while_draining.append(lifecycle.state)
    )
    result = controller.request_restart(RESOURCE_GUARD, background=False)

    assert result["accepted"] is True and exited == [EXIT_RESTART]
    # stop hooks ran while draining; once the stop finished the state is stopped
    assert states_while_draining == [PIPELINE_DRAINING]
    assert lifecycle.state == PIPELINE_STOPPED
    changes = [p for k, p in events if k == PIPELINE_STATE_CHANGED_KIND]
    assert [(p["previous_state"], p["state"]) for p in changes][-2:] == [
        (PIPELINE_RUNNING, PIPELINE_DRAINING),
        (PIPELINE_DRAINING, PIPELINE_STOPPED),
    ]
    # exactly one state at every moment: each transition leaves the previous one
    for before, after in zip(changes, changes[1:]):
        assert after["previous_state"] == before["state"]
    assert lifecycle.state in PIPELINE_STATES


def _held_in_restore(tmp_path):
    """A lifecycle held in its projection restore step; returns the release
    event and the warm-up thread."""
    import threading

    from src.mcp.restart import (
        PIPELINE_STARTING,
        WARMUP_RESTORE_PROJECTIONS,
        PipelineLifecycle,
    )

    lifecycle = PipelineLifecycle(tmp_path, emit=lambda *a: None)
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    held, release = threading.Event(), threading.Event()
    steps = _no_op_steps()

    def restore():
        held.set()
        assert release.wait(120)

    steps[WARMUP_RESTORE_PROJECTIONS] = restore
    worker = threading.Thread(target=lifecycle.run_warmup_steps, args=(steps,))
    worker.start()
    assert held.wait(5)
    return release, worker


@verifies(
    "COM-2621",
    note="«spec-editor status»: starting with the restore step and its time, then running.",
)
def test_report_pipeline_lifecycle_cli_status(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "report_pipeline_lifecycle and cli_status" -- stub: fill it, do not rename it.

    COM-2621.report_pipeline_lifecycle: «spec-editor status» run against a
    server held in its projection restore step prints the state starting,
    the step restore the projections and its elapsed time; after the step
    finishes it prints running."""
    import re

    from click.testing import CliRunner

    from src.cli import commands_core
    from src.cli.commands import cli
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        WARMUP_RESTORE_PROJECTIONS,
    )

    monkeypatch.setattr(commands_core, "check_environment", lambda *a, **k: True)
    release, worker = _held_in_restore(tmp_path)
    try:
        res = CliRunner().invoke(cli, ["status", "-p", str(tmp_path)])
        assert res.exit_code == 0, res.output
        assert re.search(
            rf"Pipeline: {PIPELINE_STARTING} — {WARMUP_RESTORE_PROJECTIONS} \(\d+ s\)",
            res.output,
        ), res.output
    finally:
        release.set()
        worker.join(30)

    res = CliRunner().invoke(cli, ["status", "-p", str(tmp_path)])
    assert res.exit_code == 0, res.output
    line = next(ln for ln in res.output.splitlines() if ln.startswith("Pipeline:"))
    assert line.strip() == f"Pipeline: {PIPELINE_RUNNING}"
    assert WARMUP_RESTORE_PROJECTIONS not in res.output


@verifies(
    "COM-2621",
    note="MCP pipeline status: starting with the step and its time, then running without a step.",
)
def test_report_pipeline_lifecycle_mcp_status(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "report_pipeline_lifecycle and mcp_status" -- stub: fill it, do not rename it.

    COM-2621.report_pipeline_lifecycle: the MCP pipeline status of a server
    held in a warm-up step returns state starting with that step and its
    elapsed time; once the step is done it returns running without a step."""
    from types import SimpleNamespace

    from src.mcp import registry_tools
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        WARMUP_RESTORE_PROJECTIONS,
    )

    registry = SimpleNamespace(
        config=SimpleNamespace(agents={}),
        resolve_role_llm=lambda role: SimpleNamespace(provider="none"),
    )
    monkeypatch.setattr(registry_tools.AgentRegistry, "load", lambda p: registry)
    monkeypatch.setattr(registry_tools, "get_pause_state", lambda p: {})
    monkeypatch.setattr(registry_tools, "get_pause_since", lambda p: {})
    monkeypatch.setattr(registry_tools, "_optional_projection", lambda p, key: {})
    monkeypatch.setattr(registry_tools, "_native_policy_read", lambda *a, **k: [])
    monkeypatch.setattr(registry_tools, "_native_journal_events", lambda *a, **k: [])

    release, worker = _held_in_restore(tmp_path)
    try:
        lifecycle = registry_tools.pipeline_status(tmp_path)["lifecycle"]
        assert lifecycle["state"] == PIPELINE_STARTING
        assert lifecycle["step"] == WARMUP_RESTORE_PROJECTIONS
        assert isinstance(lifecycle["step_elapsed_s"], int)
        assert lifecycle["step_elapsed_s"] >= 0
    finally:
        release.set()
        worker.join(30)

    assert registry_tools.pipeline_status(tmp_path)["lifecycle"] == {
        "state": PIPELINE_RUNNING,
        "step": None,
        "step_started_at": None,
        "step_elapsed_s": None,
    }


@verifies("COM-2617", note="each transition is a pipeline/state-changed journal event.")
def test_transition_pipeline_state_event_kind(tmp_path):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "transition_pipeline_state and event_kind" -- stub: fill it, do not rename it.

    COM-2617.transition_pipeline_state journals each transition as a
    pipeline/state-changed event carrying previous state, new state and time."""
    from datetime import datetime

    from src import tracing
    from src.mcp.restart import (
        PIPELINE_DRAINING,
        PIPELINE_STARTING,
        PIPELINE_STOPPED,
        PipelineLifecycle,
    )

    lifecycle = PipelineLifecycle(tmp_path)
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    lifecycle.run_warmup_steps(_no_op_steps())
    lifecycle.transition_pipeline_state(PIPELINE_DRAINING)
    lifecycle.transition_pipeline_state(PIPELINE_STOPPED)

    tracing.drain_op_events(timeout=5)
    events = list(JournalReader(tmp_path).iter_events(kinds=["pipeline/state-changed"]))
    assert [e.kind for e in events] == ["pipeline/state-changed"] * 4
    assert [(e.payload["previous_state"], e.payload["state"]) for e in events] == [
        ("stopped", "starting"),
        ("starting", "running"),
        ("running", "draining"),
        ("draining", "stopped"),
    ]
    for event in events:
        datetime.fromisoformat(event.payload["at"].replace("Z", "+00:00"))


@verifies(
    "COM-2618",
    note="a real server start journals one pipeline/warmup-step-done per step, in order.",
)
def test_run_warmup_steps_event_kind_end_to_end(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "run_warmup_steps and event_kind and end_to_end" -- stub: fill it, do not rename it.

    End-to-end in an isolated project: a server start through the real entry
    point with an engine sweep journals one pipeline/warmup-step-done event
    per finished step, in order, each with step name and duration
    (COM-2618.run_warmup_steps)."""
    import gc

    from src.mcp import restart as restart_mod
    from src.mcp import server
    from src.mcp.restart import PIPELINE_RUNNING, WARMUP_STEPS, get_pipeline_lifecycle

    events: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **k: events.append((a, k))
    )
    monkeypatch.setattr(restart_mod, "_LIFECYCLES", {})

    swept: list[str] = []

    class _Delivery:
        def first_engine_sweep(self, project_path):
            swept.append(project_path)

    monkeypatch.setattr(
        "src.extensions.registry.get_extension", lambda name: _Delivery()
    )
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".spec-editor").mkdir()
    try:
        server._run_startup_phases(tmp_path)
    finally:
        gc.unfreeze()

    assert swept == [str(tmp_path)]
    done = [(a, k) for a, k in events if a and a[0] == "pipeline/warmup-step-done"]
    assert [a[3]["step"] for a, _ in done] == list(WARMUP_STEPS)
    for args, kwargs in done:
        assert isinstance(args[3]["duration_s"], float)
        assert args[3]["duration_s"] >= 0
        assert kwargs["element_id"] == "COM-2618"
    assert get_pipeline_lifecycle(tmp_path).state == PIPELINE_RUNNING


@verifies(
    "COM-2621", note="status before the port binds prints the persisted starting state."
)
def test_report_pipeline_lifecycle_persisted_state_before_bind(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "report_pipeline_lifecycle and persisted_state_before_bind" -- stub: fill it, do not rename it.

    COM-2621.report_pipeline_lifecycle: «spec-editor status» run before the
    port is bound prints the persisted state starting, and prints no state
    inferred from an unanswered server."""
    from click.testing import CliRunner

    from src.cli import commands_core
    from src.cli.commands import cli
    from src.mcp import restart as restart_mod
    from src.mcp.restart import PIPELINE_STATES, start_pipeline_lifecycle

    monkeypatch.setattr(commands_core, "check_environment", lambda *a, **k: True)
    monkeypatch.setattr(restart_mod, "_LIFECYCLES", {})
    # a server start before its port is bound: nothing answers on any port
    start_pipeline_lifecycle(tmp_path)

    res = CliRunner().invoke(cli, ["status", "-p", str(tmp_path)])
    assert res.exit_code == 0, res.output
    lines = [ln.strip() for ln in res.output.splitlines() if ln.startswith("Pipeline:")]
    assert lines == ["Pipeline: starting"]
    # no other lifecycle state, such as stopped for the unanswered server
    others = [s for s in PIPELINE_STATES if s != "starting"]
    assert not [s for s in others if f"Pipeline: {s}" in res.output]


@verifies(
    "COM-2620",
    note="a real server start held past the bound journals one incident naming the step; within the bound, none.",
)
def test_raise_starting_overrun_incident_real_entry_point(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k "raise_starting_overrun_incident and real_entry_point" -- stub: fill it, do not rename it.

    SRC-BUG-1752 A1: a server start through the real entry point with a
    warm-up step held past the bound journals exactly one delivery/incident
    naming that step; a start within the bound journals none."""
    import gc
    import time

    from src.mcp import restart as restart_mod
    from src.mcp import server
    from src.mcp.restart import INCIDENT_KIND, PIPELINE_RUNNING, WARMUP_FIRST_SWEEP

    events: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **k: events.append((a, k))
    )
    monkeypatch.setattr(restart_mod, "STARTING_OVERRUN_CHECK_SECONDS", 0.02)
    hold = {"seconds": 0.0}

    class _Delivery:
        def first_engine_sweep(self, project_path):
            time.sleep(hold["seconds"])

    monkeypatch.setattr(
        "src.extensions.registry.get_extension", lambda name: _Delivery()
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".spec-editor").mkdir()

    def start(project: Path) -> list[dict]:
        events.clear()
        monkeypatch.setattr(restart_mod, "_LIFECYCLES", {})
        try:
            server._run_startup_phases(project)
        finally:
            gc.unfreeze()
        assert restart_mod.get_pipeline_lifecycle(project).state == PIPELINE_RUNNING
        time.sleep(0.1)  # a late check would journal after running
        return [a[3] for a, _ in events if a and a[0] == INCIDENT_KIND]

    # a start within the bound journals none
    assert start(tmp_path) == []
    (starting_s,) = [
        a[3]["starting_s"]
        for a, _ in events
        if a and a[0] == "pipeline/state-changed" and "starting_s" in a[3]
    ]

    # the first engine sweep held well past a bound the other steps fit in
    bound = max(0.5, 3 * starting_s)
    monkeypatch.setattr(restart_mod, "STARTING_BOUND_FLOOR_SECONDS", bound)
    hold["seconds"] = bound + 1.0
    (incident,) = start(tmp_path)
    assert incident["source"] == "COM-2620"
    assert incident["step"] == WARMUP_FIRST_SWEEP
    assert WARMUP_FIRST_SWEEP in incident["summary"]
    assert incident["elapsed_s"] > incident["bound_s"] == round(bound, 3)
    incident_calls = [k for a, k in events if a and a[0] == INCIDENT_KIND]
    assert [k["element_id"] for k in incident_calls] == ["COM-2620"]
    assert all(k["delivery"] for k in incident_calls)


@verifies(
    "COM-2618",
    "COM-2618.run_warmup_steps",
    note="a warm-up finishing after a drain left starting ends quietly.; the pipeline left starting while the steps",
)
def test_run_warmup_steps_finishes_during_drain(tmp_path):
    """
    ran: no ValueError, the newer state is kept, the finished steps are journaled as superseded."""
    from src.mcp.restart import (
        PIPELINE_DRAINING,
        PIPELINE_STARTING,
        WARMUP_STEPS,
        WARMUP_SUPERSEDED_KIND,
    )

    lifecycle, events = _recording_lifecycle(project_path=tmp_path)
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    steps = _no_op_steps()
    steps[WARMUP_STEPS[-1]] = lambda: lifecycle.transition_pipeline_state(
        PIPELINE_DRAINING
    )
    done = lifecycle.run_warmup_steps(steps)
    assert [d["step"] for d in done] == list(WARMUP_STEPS)
    assert lifecycle.state == PIPELINE_DRAINING
    [(_, payload)] = [e for e in events if e[0] == WARMUP_SUPERSEDED_KIND]
    assert payload["state"] == PIPELINE_DRAINING
    assert payload["steps"] == list(WARMUP_STEPS)


@verifies("COM-2691", note="no new run while starting; dispatch resumes when running.")
def test_pause_dispatch_while_starting(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k pause_dispatch_while_starting

    COM-2691.pause_dispatch_while_starting: with the pipeline starting the
    loop dispatches no new run and resumes when the state is running (A2)."""
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        WARMUP_STEPS,
        dispatch_paused_while_starting,
        get_pipeline_lifecycle,
    )

    monkeypatch.setattr("src.mcp.restart._LIFECYCLES", {})
    assert dispatch_paused_while_starting(tmp_path) is False  # stopped: nothing held

    lifecycle = get_pipeline_lifecycle(tmp_path)
    lifecycle._emit_fn = lambda *_a: None
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    assert dispatch_paused_while_starting(tmp_path) is True  # starting: no new run

    lifecycle.run_warmup_steps({name: (lambda: None) for name in WARMUP_STEPS})
    assert lifecycle.state == PIPELINE_RUNNING
    assert (
        dispatch_paused_while_starting(tmp_path) is False
    )  # running: dispatch resumes
    # The check that the loop's dispatch tick asks it before any run lives with the
    # dispatcher's own tests, outside the public tree (public-tree audit).


def test_pause_dispatch_real_entry_point(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_server_supervisor.py -k pause_dispatch_real_entry_point

    COM-2691.pause_dispatch_while_starting through the real server start
    entry point (``_run_startup_phases``): dispatch is paused during every
    warm-up step and resumes once the state is running."""
    from src.mcp import gc_maintain, server
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        WARMUP_STEPS,
        dispatch_paused_while_starting,
        get_pipeline_lifecycle,
    )

    monkeypatch.setattr("src.mcp.restart._LIFECYCLES", {})
    monkeypatch.setattr("src.mcp.restart.watch_starting_overrun", lambda *a, **k: None)
    monkeypatch.setattr("src.runtime_stores.start_stand_stores", lambda *a, **k: None)
    monkeypatch.setattr("src.tracing.stamp_build_revision", lambda: "rev")
    monkeypatch.setattr("src.tracing.bind_process_project", lambda p: None)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **k: None)
    monkeypatch.setattr(
        "src.config.project_identity.ensure_project_identity", lambda *a, **k: None
    )
    monkeypatch.setattr(server, "_startup_stream_store", lambda p: None)
    monkeypatch.setattr(gc_maintain, "gc_maintain", lambda *a, **k: None)
    monkeypatch.setattr(
        "src.mcp.validation_requests.recreate_validation_store", lambda *a, **k: None
    )

    paused_during: list[bool] = []

    def step() -> None:
        paused_during.append(dispatch_paused_while_starting(tmp_path))

    monkeypatch.setattr(
        server, "_warmup_steps", lambda p, h=None: dict.fromkeys(WARMUP_STEPS, step)
    )
    get_pipeline_lifecycle(tmp_path)._emit_fn = lambda *_a: None
    assert dispatch_paused_while_starting(tmp_path) is False

    server._run_startup_phases(tmp_path)

    assert paused_during == [True] * len(WARMUP_STEPS)
    assert get_pipeline_lifecycle(tmp_path).state == PIPELINE_RUNNING
    assert dispatch_paused_while_starting(tmp_path) is False


@verifies("COM-2618.run_warmup_steps", note="the four steps run strictly one after")
def test_run_warmup_steps_sequence():
    """
    another in WARMUP_STEPS order, each journaled done with its name and duration."""
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        PIPELINE_STARTING,
        WARMUP_STEP_DONE_KIND,
        WARMUP_STEPS,
    )

    clock = {"now": 0.0}
    lifecycle, events = _recording_lifecycle(lambda: clock["now"])
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    order: list[str] = []
    seconds = dict(zip(WARMUP_STEPS, (1.0, 2.0, 3.0, 4.0), strict=True))

    def step(name):
        def run():
            # the previous step has already been journaled as done
            assert [p["step"] for k, p in events if k == WARMUP_STEP_DONE_KIND] == order
            order.append(name)
            clock["now"] += seconds[name]

        return run

    done = lifecycle.run_warmup_steps({n: step(n) for n in reversed(WARMUP_STEPS)})
    assert order == list(WARMUP_STEPS)
    expected = [{"step": n, "duration_s": seconds[n]} for n in WARMUP_STEPS]
    assert done == expected
    assert [p for k, p in events if k == WARMUP_STEP_DONE_KIND] == expected
    assert lifecycle.state == PIPELINE_RUNNING


@verifies("COM-2618.run_warmup_steps", note="through the real start entry point")
def test_run_warmup_steps_real_entry_point_concurrent_sweep(tmp_path, monkeypatch):
    """
    (``_run_startup_phases``) no step overlaps another; the first sweep runs alone, last."""
    import threading

    from src.mcp import gc_maintain, server
    from src.mcp.restart import (
        PIPELINE_RUNNING,
        WARMUP_FIRST_SWEEP,
        WARMUP_STEP_DONE_KIND,
        WARMUP_STEPS,
        get_pipeline_lifecycle,
    )

    monkeypatch.setattr("src.mcp.restart._LIFECYCLES", {})
    monkeypatch.setattr("src.mcp.restart.watch_starting_overrun", lambda *a, **k: None)
    monkeypatch.setattr("src.runtime_stores.start_stand_stores", lambda *a, **k: None)
    monkeypatch.setattr("src.tracing.stamp_build_revision", lambda: "rev")
    monkeypatch.setattr("src.tracing.bind_process_project", lambda p: None)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **k: None)
    monkeypatch.setattr(
        "src.config.project_identity.ensure_project_identity", lambda *a, **k: None
    )
    monkeypatch.setattr(server, "_startup_stream_store", lambda p: None)
    monkeypatch.setattr(gc_maintain, "gc_maintain", lambda *a, **k: None)
    monkeypatch.setattr(
        "src.mcp.validation_requests.recreate_validation_store", lambda *a, **k: None
    )

    guard = threading.Lock()
    running: set[str] = set()
    seen_together: list[set[str]] = []
    order: list[str] = []

    def tracked(name):
        def run():
            with guard:
                running.add(name)
                seen_together.append(set(running))
            order.append(name)
            with guard:
                running.discard(name)

        return run

    monkeypatch.setattr(
        server, "_warmup_steps", lambda p, h=None: {n: tracked(n) for n in WARMUP_STEPS}
    )
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda kind, level, msg, payload=None, **kw: events.append(
            (kind, dict(payload or {}))
        ),
    )

    server._run_startup_phases(tmp_path)

    assert order == list(WARMUP_STEPS)
    assert all(len(s) == 1 for s in seen_together)
    assert seen_together[-1] == {WARMUP_FIRST_SWEEP}
    assert [p["step"] for k, p in events if k == WARMUP_STEP_DONE_KIND] == list(
        WARMUP_STEPS
    )
    assert get_pipeline_lifecycle(tmp_path).state == PIPELINE_RUNNING


@verifies("COM-2618.run_warmup_steps", note="a raising step is journaled as an")
def test_run_warmup_steps_raising_step_incident():
    """
    incident naming the step and the exception; later steps do not run."""
    from src.mcp.restart import (
        INCIDENT_KIND,
        PIPELINE_STARTING,
        WARMUP_CATCH_UP_JOURNAL,
        WARMUP_STEP_DONE_KIND,
        WARMUP_STEPS,
    )

    lifecycle, events = _recording_lifecycle()
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    ran: list[str] = []
    steps = {n: (lambda n=n: ran.append(n)) for n in WARMUP_STEPS}

    def broken():
        raise KeyError("tail")

    steps[WARMUP_CATCH_UP_JOURNAL] = broken
    with pytest.raises(KeyError):
        lifecycle.run_warmup_steps(steps)

    assert ran == [WARMUP_STEPS[0]]
    (incident,) = [p for k, p in events if k == INCIDENT_KIND]
    assert incident["step"] == WARMUP_CATCH_UP_JOURNAL
    assert incident["exception"].startswith("KeyError")
    assert WARMUP_CATCH_UP_JOURNAL in incident["summary"]
    assert [p["step"] for k, p in events if k == WARMUP_STEP_DONE_KIND] == [
        WARMUP_STEPS[0]
    ]
    assert lifecycle.state == PIPELINE_STARTING


@verifies("COM-773", "COM-773.agents_start_full_system")
def test_spawn_live_ui_writes_to_ui_log_path(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from src.mcp import control_contour, supervisor

    seen_kwargs: list[dict] = []

    def fake_popen(cmd, **kw):
        seen_kwargs.append(kw)
        return SimpleNamespace(pid=4242)

    monkeypatch.setattr(supervisor.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        supervisor, "project_ports", lambda _p: {"ui": 3081, "mcp": 8089}
    )

    child = supervisor.spawn_live_ui(tmp_path, 8089)
    assert child.pid == 4242
    log_path = control_contour.ui_log_path(tmp_path)
    assert log_path.exists()
    assert seen_kwargs and seen_kwargs[0]["stdin"] is subprocess.DEVNULL
    assert seen_kwargs[0]["stdout"] is not subprocess.DEVNULL
    assert seen_kwargs[0]["stderr"] == subprocess.STDOUT
    assert seen_kwargs[0]["stdout"].closed


@verifies("COM-773", "COM-773.agents_start_full_system")
def test_supervised_mcp_skips_live_ui_when_disabled(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.mcp import supervisor

    captured: list[dict] = []

    def fake_run_supervisor(*args, **kwargs):
        captured.append(kwargs)
        return supervisor.SupervisorResult(exit_code=0)

    monkeypatch.setattr(supervisor, "run_supervisor", fake_run_supervisor)
    monkeypatch.setenv("SPEC_EDITOR_NO_LIVE_UI", "1")
    res = CliRunner().invoke(
        cli, ["mcp", "-p", str(tmp_path), "--transport", "http", "--supervised"]
    )
    assert res.exit_code == 0, res.output
    assert captured and captured[0]["live_ui"] is None

    captured.clear()
    monkeypatch.delenv("SPEC_EDITOR_NO_LIVE_UI", raising=False)
    res2 = CliRunner().invoke(
        cli, ["mcp", "-p", str(tmp_path), "--transport", "http", "--supervised"]
    )
    assert res2.exit_code == 0, res2.output
    assert captured and captured[0]["live_ui"] is not None
