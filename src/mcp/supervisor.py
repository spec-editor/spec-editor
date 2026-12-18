"""External process supervisor for the MCP server.


(:mod:`src.mcp.restart` is the in-process half). This is the launchd/
systemd-shaped watchdog the requirement asks for, available without any
system integration as ``spec-editor mcp --supervised``: it lives *outside*
the server process, so the server can exit — releasing its port, its
memory and every module it imported — and still come back.

What it does with the child's exit code:

- :data:`~src.mcp.restart.EXIT_RESTART` (87) — start it again
  unconditionally, immediately, with the same argv and the same
  environment. No backoff, no attempt limit: this code means the server
  asked for it, and a new process is the whole point (it re-imports
  ``src/`` and any plugin source from disk).
- ``0`` — an ordinary stop. Do not start anything; return 0.
- anything else — a crash. Restart after an exponentially growing delay
  (``backoff_initial_seconds * backoff_multiplier ** (n-1)``, capped at
  ``backoff_max_seconds``) and give up once more than ``max_crashes``
  crashes land inside ``crash_window_seconds`` — the crash-loop guard the
  requirement asks for. A clean run that lasts longer than the window
  empties it, so an occasional crash never accumulates into a giveup.

Every child is told it is supervised (``SPEC_EDITOR_SUPERVISED=1``) and,
from the second one on, what its predecessor exited with
(``SPEC_EDITOR_PREVIOUS_EXIT_CODE``) — that is where the
``previous_exit_code`` field of the ``server/restarted`` event comes from.
"""

from __future__ import annotations

import functools
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.config.project_registry import project_ports
from src.mcp.restart import (
    ENV_PREVIOUS_EXIT_CODE,
    ENV_SUPERVISED,
    EXIT_OK,
    EXIT_RESTART,
    RestartConfig,
    load_restart_config,
)
from src.tracing import implements, implements_module

implements_module("COM-128", note="the out-of-process half of the restart protocol")


logger = get_logger(__name__)

#: The flag that turns ``spec-editor mcp`` into its own supervisor. Removed
#: from the child's argv (otherwise every child would supervise a child).
SUPERVISED_FLAG = "--supervised"


@dataclass
class SupervisorResult:
    """What a finished supervision loop did — returned for tests and
    logging; the process exit code is :attr:`exit_code`."""

    exit_code: int = EXIT_OK
    restarts: int = 0
    crashes: int = 0
    gave_up: bool = False
    codes: list[int] = field(default_factory=list)


@implements("COM-170", note=".")
def child_command(argv: list[str], orig_argv: list[str] | None = None) -> list[str]:
    """The command line for a supervised child, reproducing how the
    supervisor itself was started rather than reconstructing it from
    ``argv[0]`` —

    ``python -m src.main ...`` rewrites ``sys.argv[0]`` to the resolved
    path of ``src/main.py``, which is indistinguishable from a plain
    ``python src/main.py`` invocation. Rebuilding the child command from
    ``argv[0]`` alone would run it as a script, which puts ``src/`` first
    on ``sys.path`` and lets it shadow same-named library packages (``mcp``,
    ``agents``, ``journal``, ``storage``, ``pipeline``, ``config``,
    ``delivery``). ``orig_argv`` (``sys.orig_argv`` in the caller) still has
    the ``-m`` the interpreter was actually invoked with, so when it is
    available and shows a module invocation, the child is rebuilt the same
    way: ``[sys.executable, "-m", "<module>", *args]``.

    Without ``orig_argv`` (or when it does not show a module invocation), a
    ``argv[0]`` that is a ``.py`` file is run through the current
    interpreter as a script; an installed console script is executed
    directly.
    """
    args = [a for a in argv if a != SUPERVISED_FLAG]
    if not args:
        raise ValueError("cannot build a child command from an empty argv")

    if orig_argv:
        orig = [a for a in orig_argv if a != SUPERVISED_FLAG]
        if len(orig) >= 3 and orig[1] == "-m":
            module = orig[2]
            return [sys.executable, "-m", module, *args[1:]]

    if args[0].endswith(".py"):
        return [sys.executable, *args]
    return list(args)


def child_env(
    base_env: dict[str, str] | None = None, *, previous_exit_code: int | None = None
) -> dict[str, str]:
    """The child's environment: this process's own, plus the two markers
    the server reads at startup."""
    env = dict(os.environ if base_env is None else base_env)
    env[ENV_SUPERVISED] = "1"
    if previous_exit_code is None:
        env.pop(ENV_PREVIOUS_EXIT_CODE, None)
    else:
        env[ENV_PREVIOUS_EXIT_CODE] = str(previous_exit_code)
    return env


def _spawn(command: list[str], env: dict[str, str]) -> int:
    """Run ``command`` to completion and return its exit code.

    A child killed by a signal is reported by ``subprocess`` as a negative
    code; normalise it to a positive non-zero one so it counts as a crash
    rather than accidentally colliding with 0/87.
    """
    completed = subprocess.run(command, env=env)  # noqa: S603 — our own argv
    code = completed.returncode
    return code if code >= 0 else 128 - code


#: A /capabilities probe passes only when an HTTP status arrives within this.
PROBE_TIMEOUT_SECONDS = 2.0
HEARTBEAT_KIND = "agent/heartbeat"
#: ``agent/heartbeat`` is written at most once a minute per process (COM-715).
MIN_HEARTBEAT_WINDOW_SECONDS = 60.0


def probe_capabilities(url: str, timeout: float = PROBE_TIMEOUT_SECONDS) -> bool:
    """Passes only when an HTTP status arrives within ``timeout``."""
    try:
        with urllib.request.urlopen(url, timeout=timeout):  # noqa: S310
            return True
    except urllib.error.HTTPError:
        return True  # a status arrived: the server answered
    except Exception:
        return False


def probe_heartbeat(project_path: str | Path, window_seconds: float) -> bool:
    """True when ``agent/heartbeat`` was journaled within the window."""
    from src.journal.reader import JournalReader

    since = (datetime.now(UTC) - timedelta(seconds=window_seconds)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    try:
        reader = JournalReader(project_path)
        return any(reader.iter_events(kinds=[HEARTBEAT_KIND], since_ts=since))
    except Exception:
        return False


#: A start that takes longer than this is recorded as an incident (COM-921).
START_INCIDENT_SECONDS = 120


@implements("COM-921")
def record_slow_start(project_path: str | Path | None, elapsed_seconds: int) -> None:
    """Journal one incident for a server start longer than 120 s."""
    logger.error("server_slow_start", since_seconds=elapsed_seconds)
    if project_path is None:
        return
    try:
        from src.tracing import emit_op_event

        emit_op_event(
            "supervisor/slow-start",
            "error",
            "supervisor/slow-start",
            {"since_seconds": elapsed_seconds},
            element_id="COM-921",
            delivery=True,
            project_path=project_path,
            operation="supervisor/slow-start",
            outcome="error",
        )
    except Exception:
        logger.debug("slow_start_record_failed", exc_info=True)


@implements("COM-921", note="runs in the supervisor, outside the server.")
class HealthProbe:
    """Consecutive-failure counter for ``probe_server_health``."""

    def __init__(
        self,
        cfg: RestartConfig,
        project_path: str | Path | None,
        *,
        capabilities: Callable[[str], bool] = probe_capabilities,
        heartbeat: Callable[[str | Path, float], bool] = probe_heartbeat,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = cfg
        self.project_path = project_path
        self.failures = 0
        self.bound = False
        self.starting_status: str | None = None
        self.start_incident_recorded = False
        self._capabilities = capabilities
        self._heartbeat = heartbeat
        self._clock = clock
        self._started_at = clock()

    @property
    def kind(self) -> str:
        return "capabilities" if self.cfg.probe_url else "heartbeat"

    def _report_starting(self) -> None:
        """Before the first passing probe: say «starting since N s» and
        record an incident once the start exceeds 120 s."""
        elapsed = int(self._clock() - self._started_at)
        self.starting_status = f"starting since {elapsed} s"
        logger.info("server_starting", since_seconds=elapsed, probe=self.kind)
        self._write_starting(elapsed)
        if elapsed > START_INCIDENT_SECONDS and not self.start_incident_recorded:
            self.start_incident_recorded = True
            record_slow_start(self.project_path, elapsed)

    def _write_starting(self, elapsed: int | None) -> None:
        """Publish (or, with None, clear) the starting state for the UI pipeline indicator."""
        if self.project_path is None:
            return
        import json

        from src.mcp.restart import STARTING_PATH

        path = Path(self.project_path) / STARTING_PATH
        try:
            if elapsed is None:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"since_seconds": elapsed}), encoding="utf-8")
        except Exception:
            logger.debug("starting_status_write_failed", exc_info=True)

    def probe_server_health(self) -> bool:
        """Run one probe; True when the restart threshold is reached."""
        if self.cfg.probe_url:
            ok = self._capabilities(self.cfg.probe_url)
        elif self.project_path is not None:
            window = max(self.cfg.probe_interval_seconds, MIN_HEARTBEAT_WINDOW_SECONDS)
            ok = self._heartbeat(self.project_path, window)
        else:
            return False  # nothing to probe with
        if ok:
            self.bound = True
            if self.starting_status is not None:
                self._write_starting(None)
            self.starting_status = None
            self.failures = 0
            return False
        if not self.bound:
            self._report_starting()
            return False  # still starting: not a wedge
        self.failures += 1
        return self.failures >= self.cfg.probe_max_failures


@implements("COM-921", note=".")
def _write_probe_handoff(project_path: str | Path | None, probe: HealthProbe) -> None:
    """Leave the restart reason for the next server's ``server/restarted``
    event (and from there the UI pipeline indicator) —"""
    if project_path is None:
        return
    import json

    from src.mcp.restart import HANDOFF_PATH

    path = Path(project_path) / HANDOFF_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "reason": "health_probe_failed",
                    "probe": probe.kind,
                    "failures": probe.failures,
                    "requested_at": datetime.now(UTC).isoformat(),
                }
            ),
            encoding="utf-8",
        )
    except Exception:
        logger.debug("probe_handoff_write_failed", exc_info=True)


@implements("COM-1735")
def live_ui_command(project_path: str | Path) -> list[str]:
    """argv of the live UI: the export of the running build on the project's UI port."""
    return [
        sys.executable, "-m", "src.main", "ui",
        "-p", str(project_path), "--port", str(project_ports(project_path)["ui"]), "--no-open",
    ]  # fmt: skip


@implements("COM-1735", "COM-773.agents_start_full_system")
def spawn_live_ui(project_path: str | Path, mcp_port: int) -> subprocess.Popen:
    """Start the live UI against blue MCP ``mcp_port`` from the pinned build.

    The pinned port is passed as SPEC_EDITOR_CONTROL_PORT, so the UI never follows a
    stand's runtime/mcp-http.json. Output goes to :func:`src.mcp.control_contour.ui_log_path`.
    """
    from src.mcp.control_contour import ui_log_path

    project_path = Path(project_path).resolve()
    env = dict(os.environ)
    try:
        from src.extensions.registry import get_extension

        env.update(get_extension("delivery").blue_launch_env(str(project_path)) or {})
    except Exception:
        logger.debug("live_ui_blue_env_failed", exc_info=True)
    env["SPEC_EDITOR_CONTROL_PORT"] = str(mcp_port)
    env.pop("SPEC_EDITOR_COPY", None)
    # REQ-218: Python's -m puts cwd ahead of PYTHONPATH. Launch inside the
    # resolved build so an editable checkout cannot shadow its src package.
    blue_root = env.get("SPEC_EDITOR_BLUE_ROOT")
    if blue_root:
        env["SPEC_EDITOR_FRONTEND_DIR"] = str(Path(blue_root) / "packages/frontend/out")
    log_path = ui_log_path(project_path)
    log_fh = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8")
    except OSError:
        log_fh = None
    try:
        return subprocess.Popen(  # noqa: S603 — our own argv
            live_ui_command(project_path),
            env=env,
            cwd=blue_root,
            stdin=subprocess.DEVNULL,
            stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
        )
    finally:
        if log_fh is not None:
            log_fh.close()


def _stop_child(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _spawn_probed(
    command: list[str],
    env: dict[str, str],
    cfg: RestartConfig,
    project_path: str | Path | None,
    live_ui: Callable[[], subprocess.Popen] | None = None,
    *,
    process_role: str = "control-server",
) -> int:
    """Like :func:`_spawn`, but probes the child every probe interval and
    restarts it (exit code ``EXIT_RESTART``) after N consecutive failures.

    ``live_ui`` starts the live UI beside the server child: it lives and dies with
    each server child and is started again when it exits on its own (COM-1735)."""
    probe = HealthProbe(cfg, project_path)
    started = time.time()
    proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL)  # noqa: S603 — our own argv
    ui_started = time.time()
    ui = live_ui() if live_ui else None
    try:
        while True:
            try:
                code = proc.wait(timeout=cfg.probe_interval_seconds)
                if code < 0:
                    record_loop_crash(
                        project_path,
                        proc.pid,
                        -code,
                        since=started,
                        process_role=process_role,
                    )
                return code if code >= 0 else 128 - code
            except subprocess.TimeoutExpired:
                pass
            if live_ui and ui is not None:
                ui_code = ui.poll()
                if ui_code is not None:
                    if ui_code < 0:
                        record_loop_crash(
                            project_path,
                            ui.pid,
                            -ui_code,
                            since=ui_started,
                            process_role="live-ui",
                        )
                    ui = None  # the exited child has been handled, even if its restart fails
                    ui_started = time.time()
                    ui = live_ui()
            if probe.probe_server_health():
                return _restart_unhealthy(proc, probe, project_path, cfg)
    finally:
        if ui is not None:
            ui_code = ui.poll()
            if ui_code is not None and ui_code < 0:
                record_loop_crash(
                    project_path,
                    ui.pid,
                    -ui_code,
                    since=ui_started,
                    process_role="live-ui",
                )
            _stop_child(ui)


def _restart_unhealthy(
    proc: subprocess.Popen,
    probe: HealthProbe,
    project_path: str | Path | None,
    cfg: RestartConfig,
) -> int:
    logger.warning(
        "supervisor_restarting",
        reason="health_probe_failed",
        probe=probe.kind,
        failures=probe.failures,
    )
    _write_probe_handoff(project_path, probe)
    proc.terminate()
    try:
        proc.wait(timeout=cfg.drain_timeout_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    return EXIT_RESTART


@implements("COM-933", note=".")
def _post_promotion_restart_pending(project_path: str | Path | None) -> bool:
    """True when an rc=0 exit was a post-promotion restart request: the
    handoff file names a control-loop release —"""
    if project_path is None:
        return False
    from src.mcp.restart import is_control_loop_release, read_handoff

    request = read_handoff(project_path, consume=False)
    return request is not None and is_control_loop_release(request.reason)


from src.mcp.restart import is_supervised  # noqa: E402, F401 — canonical helper


@implements("COM-2753.name_port_holder", note="a clean Linux install has no lsof")
def _listener_pid(port: int) -> int | None:
    """The pid listening on TCP ``port``: from ``/proc`` on Linux, else ``lsof``."""
    if not sys.platform.startswith("linux"):
        out = subprocess.run(  # noqa: S603 — fixed argv
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout.split()
        return int(out[0]) if out else None
    sockets = set()
    for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        if not table.exists():  # no IPv6
            continue
        for line in table.read_text().splitlines()[1:]:
            # fields[1] is HEXIP:HEXPORT of the local end, state 0A is LISTEN
            fields = line.split()
            if fields[3] == "0A" and int(fields[1].rsplit(":", 1)[1], 16) == port:
                sockets.add(f"socket:[{fields[9]}]")
    if not sockets:
        return None
    for pid in sorted(int(p) for p in os.listdir("/proc") if p.isdigit()):
        try:
            with os.scandir(f"/proc/{pid}/fd") as descriptors:
                for descriptor in descriptors:
                    try:
                        target = os.readlink(descriptor.path)
                    except OSError:  # a descriptor can close during the scan
                        continue
                    if target in sockets:
                        return pid
        except OSError:  # gone meanwhile, or another user's process
            continue
    return None


@implements(
    "COM-2753.name_port_holder",
    "COM-2817",
    note="a clean Linux install reads /proc/<pid>/cmdline instead of ps flags",
)
def _process_command(pid: int) -> str:
    """Command line of ``pid``: from ``/proc`` on Linux, else ``ps``."""
    if sys.platform.startswith("linux"):
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        return " ".join(
            part.decode("utf-8", errors="replace")
            for part in raw.split(b"\x00")
            if part
        )
    return subprocess.run(  # noqa: S603 — fixed argv
        ["ps", "-ww", "-o", "command=", "-p", str(pid)],  # noqa: S607 — -ww: never cut
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    ).stdout.strip()


@implements(
    "COM-2753",
    "COM-2753.name_port_holder",
    "COM-2817",
    note="E3: a leftover port holder is named by pid and command, then stopped",
)
def find_port_holder(port: int) -> tuple[int, str] | None:
    """``(pid, command)`` of the process listening on TCP ``port``, else None."""
    try:
        pid = _listener_pid(port)
        if pid is None:
            return None
        command = _process_command(pid)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return pid, command


@implements(
    "COM-2753",
    "COM-2753.name_port_holder",
    note="E3: the supervisor stops a leftover holder of this installation",
)
def release_leftover_port(
    project_path: str | Path | None,
    port: int,
    *,
    holder: Callable[[int], tuple[int, str] | None] = find_port_holder,
    stop: Callable[[int], None] | None = None,
) -> str | None:
    """Stop a process of this installation that still holds ``port``; return the
    failure text naming it (``pid`` and ``command``), or None when the port is free
    or held by a foreign process (which is named in the text but left alone)."""
    found = holder(port)
    if found is None:
        return None
    pid, command = found
    text = f"port {port} is held by pid {pid}: {command}"
    ours = bool(project_path) and str(project_path) in command
    if not ours:
        return f"{text} (not a process of this installation; left running)"
    if stop is not None:
        stop(pid)
    else:
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            if not _pid_exists(pid):
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGKILL)
    logger.warning(
        "supervisor_stopped_port_holder", pid=pid, port=port, command=command
    )
    return f"{text} (stopped)"


def _explicit_port(command: list[str]) -> int | None:
    """Return an explicit ``--port`` integer from ``command`` if present."""
    for idx, tok in enumerate(command):
        if tok == "--port" and idx + 1 < len(command):
            try:
                return int(command[idx + 1])
            except ValueError:
                return None
        if tok.startswith("--port="):
            try:
                return int(tok.split("=", 1)[1])
            except ValueError:
                return None
    return None


@implements("COM-170", note=".")
def run_supervisor(
    argv: list[str],
    *,
    orig_argv: list[str] | None = None,
    project_path: str | Path | None = None,
    config: RestartConfig | None = None,
    base_env: dict[str, str] | None = None,
    spawn: Callable[[list[str], dict[str, str]], int] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    live_ui: Callable[[], subprocess.Popen] | None = None,
    process_role: str = "control-server",
) -> SupervisorResult:
    """Supervise ``spec-editor mcp`` until it stops for good.

    Blocks until the child exits 0, or until a crash loop exhausts the
    rate limit. See the module docstring for the exit-code rules.

    ``orig_argv`` (``sys.orig_argv`` at the call site) is forwarded to
    :func:`child_command` so a ``python -m src.main ...`` invocation is
    reproduced exactly —
    """
    cfg = config or load_restart_config(project_path)
    release_port = spawn is None and project_path is not None
    if spawn is None:
        spawn = functools.partial(
            _spawn_probed,
            cfg=cfg,
            project_path=project_path,
            live_ui=live_ui,
            process_role=process_role,
        )
    command = child_command(argv, orig_argv)
    result = SupervisorResult()
    crash_times: list[float] = []
    previous_exit_code: int | None = None

    logger.info("supervisor_started", command=command, project=str(project_path or ""))

    while True:
        env = child_env(base_env, previous_exit_code=previous_exit_code)
        if release_port and project_path is not None:
            mcp_port = _explicit_port(command) or (
                None
                if env.get("SPEC_EDITOR_UPSTREAM_INTERNAL") == "1"
                else project_ports(project_path).get("mcp")
            )
            leftover = (
                release_leftover_port(project_path, mcp_port) if mcp_port else None
            )
            if leftover:
                logger.warning("supervisor_port_held", detail=leftover)
        code = spawn(command, env)
        previous_exit_code = code
        result.codes.append(code)

        if code == EXIT_RESTART:
            result.restarts += 1
            logger.info("supervisor_restarting", restarts=result.restarts)
            continue

        if code == EXIT_OK and _post_promotion_restart_pending(project_path):
            result.restarts += 1
            logger.info(
                "supervisor_restarting",
                restarts=result.restarts,
                reason="post_promotion",
            )
            continue

        if code == EXIT_OK:
            result.exit_code = EXIT_OK
            logger.info("supervisor_stopped", restarts=result.restarts)
            return result

        # Crash: rate-limit first, back off second.
        result.crashes += 1
        now = clock()
        crash_times = [t for t in crash_times if now - t < cfg.crash_window_seconds]
        crash_times.append(now)
        if len(crash_times) > cfg.max_crashes:
            result.exit_code = code
            result.gave_up = True
            logger.error(
                "supervisor_crash_loop",
                exit_code=code,
                crashes=len(crash_times),
                window_seconds=cfg.crash_window_seconds,
            )
            return result

        growth = cfg.backoff_multiplier ** (len(crash_times) - 1)
        delay = min(cfg.backoff_initial_seconds * growth, cfg.backoff_max_seconds)
        logger.warning(
            "supervisor_child_crashed",
            exit_code=code,
            crashes=len(crash_times),
            delay_seconds=delay,
        )
        sleep(delay)


#: Fatal exits of supervised pipeline Python processes (COM-967).
FAULT_SIGNALS = (signal.SIGBUS, signal.SIGSEGV, signal.SIGABRT, signal.SIGTRAP)
CRASH_REPORT_DIRS = (
    Path.home() / "Library" / "Logs" / "DiagnosticReports",
    Path("/var/crash"),
)


def find_crash_report(pid: int, since: float) -> Path | None:
    """The newest OS crash report written since ``since`` that names ``pid``."""
    found: list[tuple[float, Path]] = []
    for directory in CRASH_REPORT_DIRS:
        try:
            candidates = list(directory.iterdir())
        except OSError:
            continue
        for path in candidates:
            try:
                mtime = path.stat().st_mtime
                if mtime >= since and path.suffix in (".ips", ".crash"):
                    text = path.read_text(errors="ignore").replace(" ", "")
                    if f'"pid":{pid},' in text or f"[{pid}]" in text:
                        found.append((mtime, path))
            except OSError:
                continue
    return max(found)[1] if found else None


@implements("COM-967")
def crash_report_fault(report: Path | None) -> tuple[str | None, str | None]:
    """The faulting module and function named by a crash report, else ``(None, None)``."""
    if report is None:
        return None, None
    try:
        text = report.read_text(errors="ignore")
    except OSError:
        return None, None
    module = re.search(
        r'"?(?:faultingModule|faulting_module)"?\s*[:=]\s*"([^"]+)"', text
    )
    function = re.search(
        r'"?(?:faultingFunction|faulting_function)"?\s*[:=]\s*"([^"]+)"', text
    )
    return (
        module.group(1) if module else None,
        function.group(1) if function else None,
    )


@implements("MOD-001.record_loop_crash", "COM-967")
def record_loop_crash(
    project_path: str | Path | None,
    pid: int,
    signum: int,
    *,
    since: float,
    process_role: str = "loop",
) -> bool:
    """Journal one incident for a SIGBUS/SIGSEGV/SIGABRT death of a pipeline Python
    process (the execution loop by default), carrying its ``process_role`` and
    the crash-report path (``None`` when the OS wrote none).



    """
    if signum not in FAULT_SIGNALS:
        return False
    report = find_crash_report(pid, since)
    payload = {
        "pid": pid,
        "process_role": process_role,
        "signal": signal.Signals(signum).name,
        "crash_report_path": str(report) if report else None,
    }
    module, function = crash_report_fault(report)
    payload["faulting_module"] = module
    payload["faulting_function"] = function
    if module is None and function is None:
        payload["fault_location"] = "not named in the crash report"
    logger.error("supervisor_loop_fault_signal", **payload)
    if project_path is None:
        return True
    try:
        from src.tracing import emit_op_event

        emit_op_event(
            "supervisor/loop-fault-signal",
            "error",
            "supervisor/loop-fault-signal",
            payload,
            element_id="COM-967",
            delivery=True,
            project_path=project_path,
            operation="supervisor/loop-fault-signal",
            outcome="error",
        )
    except Exception:
        logger.debug("loop_fault_signal_record_failed", exc_info=True)
    return True


#: loop/stopped not followed by loop/started within this is restarted (COM-1554).
LOOP_RESTART_WITHIN_SECONDS = 60


@implements("COM-1554")
def report_loop_start_failed(project_path: str | Path | None, reason: str) -> None:
    """Journal ``loop/start-failed`` with the reason and raise one question
    to the owner (a repeat of the same open question is suppressed).


    """
    logger.error("loop_start_failed", reason=reason)
    if project_path is None:
        return
    try:
        from src.tracing import emit_op_event

        emit_op_event(
            "loop/start-failed",
            "error",
            "loop/start-failed",
            {"reason": reason},
            element_id="COM-1554",
            delivery=True,
            project_path=project_path,
            operation="loop/start-failed",
            outcome="error",
        )
    except Exception:
        logger.debug("loop_start_failed_journal_failed", exc_info=True)
    try:
        from src.agents.questions import QuestionList

        QuestionList(Path(project_path)).ask(
            agent="supervisor",
            question=f"The execution loop did not restart after loop/stopped: {reason}. What should be done?",
            options=["Fix the cause and restart the loop", "Leave the loop stopped"],
            source="loop/start-failed",
            audience="owner",
        )
    except Exception:
        logger.debug("loop_start_failed_question_failed", exc_info=True)


@implements("MOD-011.restart_execution_loop", "COM-1554")
def restart_execution_loop(
    project_path: str | Path | None,
    start: Callable[[], Any],
    *,
    last_event_age_seconds: float = LOOP_RESTART_WITHIN_SECONDS,
) -> bool:
    """Start the execution loop again once loop/stopped has gone
    ``LOOP_RESTART_WITHIN_SECONDS`` without a loop/started. A start that
    raises is reported through :func:`report_loop_start_failed`, never
    silent. Returns True when the loop was started.



    """
    if last_event_age_seconds < LOOP_RESTART_WITHIN_SECONDS:
        return False
    try:
        start()
    except Exception as exc:
        report_loop_start_failed(project_path, f"{type(exc).__name__}: {exc}")
        return False
    return True


#: The respawn after a revision mismatch retries the start for this long (COM-1687).
LOOP_RESPAWN_WITHIN_SECONDS = 120


@implements("MOD-011.respawn_execution_loop", "COM-1687", "COM-343")
def respawn_execution_loop(
    start: Callable[[], Any],
    registered_pids: Callable[[], list[int]],
    *,
    pid_alive: Callable[[int], bool] = lambda pid: _pid_exists(pid),
    within_seconds: float = LOOP_RESPAWN_WITHIN_SECONDS,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    restart_pending: Callable[[], bool] = lambda: False,
    replacement_pid: Callable[[], int | None] = lambda: None,
    lock_held: Callable[[], bool] = lambda: False,
) -> bool:
    """Start the execution loop after a revision mismatch, waiting for the
    old loop. While the registry lists a live pid the start is not tried;
    an entry whose pid is dead is ignored, never a running loop. A refused
    start is retried with backoff for up to ``within_seconds``. Returns
    True when the loop was started.

    The respawn has one owner: a starter that finds the loop being replaced
    (a restart request pending, a live replacement pid recorded, or the loop
    lock held) starts no second loop and returns False.




    """
    rep = replacement_pid()
    if restart_pending() or lock_held() or (rep is not None and pid_alive(rep)):
        return False
    deadline = clock() + within_seconds
    delay = 1.0
    while True:
        if not any(pid_alive(p) for p in registered_pids()):
            try:
                start()
                return True
            except Exception:
                logger.debug("loop_respawn_start_refused", exc_info=True)
        if clock() >= deadline:
            return False
        sleep(min(delay, max(deadline - clock(), 0.0)))
        delay = min(delay * 2, 15.0)


from src.utils.fs import pid_alive as _pid_exists  # noqa: E402


@implements("MOD-011.recover_loop_after_failed_respawn", "COM-1688")
def recover_loop_after_failed_respawn(
    project_path: str | Path | None,
    autostart: Callable[[], Any] | None,
    start_command: str,
) -> bool:
    """Run in the control server once the respawn retries are exhausted and
    the loop is still down: start it through the autostart path, or raise
    exactly one incident question carrying ``start_command`` (a repeat of
    the same open question is suppressed). Returns True when started.



    """
    reason = "no autostart path"
    if autostart is not None:
        try:
            autostart()
            return True
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
    logger.error("loop_respawn_failed", reason=reason)
    if project_path is None:
        return False
    try:
        from src.agents.questions import QuestionList

        QuestionList(Path(project_path)).ask(
            agent="supervisor",
            question=(
                f"The execution loop is down after the respawn retries ({reason}). "
                f"Start it with: {start_command}"
            ),
            options=["Start the loop", "Leave the loop stopped"],
            source="loop/respawn-failed",
            audience="owner",
        )
    except Exception:
        logger.debug("loop_respawn_question_failed", exc_info=True)
    return False


@implements("COM-942", note="reuses :func:`run_supervisor`'s contract (exit")
def supervise_execution_loop(
    build_root: str | Path,
    loop_argv: list[str],
    *,
    project_path: str | Path | None = None,
    config: RestartConfig | None = None,
    base_env: dict[str, str] | None = None,
    spawn: Callable[[list[str], dict[str, str]], int] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> SupervisorResult:
    """Run the execution loop from the pinned build's ``current`` and start
    it again whenever it exits.


    codes, backoff, crash-loop limit). ``EXIT_RESTART`` (the loop's re-exec
    after a blue promotion, COM-933) is a plain restart, not a crash, and
    the loop is serial, so a second loop is never started. ``current`` is
    resolved on every start, so a re-pointed link is picked up.
    """
    current = Path(build_root) / "current"

    def _spawn_in_current(command: list[str], env: dict[str, str]) -> int:
        started = time.time()
        proc = subprocess.Popen(command, env=env, cwd=current)  # noqa: S603 — our own argv
        raw = proc.wait()
        if raw < 0:
            record_loop_crash(project_path, proc.pid, -raw, since=started)
        return raw if raw >= 0 else 128 - raw

    inner = spawn or _spawn_in_current

    def _spawn_reporting(command: list[str], env: dict[str, str]) -> int:
        # COM-1554: a start that cannot even launch is reported, then retried
        # under the crash backoff as an ordinary crash.
        try:
            return inner(command, env)
        except (OSError, ImportError) as exc:
            report_loop_start_failed(project_path, f"{type(exc).__name__}: {exc}")
            return 1

    return run_supervisor(
        loop_argv,
        project_path=project_path,
        config=config,
        base_env=base_env,
        spawn=_spawn_reporting,
        sleep=sleep,
        clock=clock,
    )
