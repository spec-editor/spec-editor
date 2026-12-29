"""The control contour of a project: its MCP server with plugins, run under
``spec-editor mcp -p P --supervised``.

``agents start -p P`` (without ``--role``) raises it through
:func:`ensure_control_contour`; ``agents stop`` takes it down through
:func:`stop_control_contour`. Each project's supervisor record lives in
``$SPEC_EDITOR_LOOP_STATE_DIR`` (default ``~/.spec-editor``) under
``control-supervisor/``, one file per project.

- A control contour of THIS project that is already running (its own
  supervisor is alive, the caller's own check says so, or the control port
  answers ``/capabilities`` for this project) is neither started a second
  time nor restarted. Another project's supervisor or a listener that does
  not serve this project never counts as running: the port is reported
  busy and nothing is started.
- A server that exits with the restart-requested marker
  (:data:`~src.mcp.restart.EXIT_RESTART`) is started again by the
  supervisor it runs under (:func:`src.mcp.supervisor.run_supervisor`);
  a contour whose supervisor is gone is started again by the next
  ``agents start``.
- Nothing outside the repository is needed: the command is this package's
  own ``python -m src.main mcp``.



"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.config.project_runtime_paths import project_logs_dir
from src.tracing import implements, implements_module

implements_module(
    "COM-773",
    "COM-773.agents_start_full_system",
    "COM-3110",
    "COM-3110.adopt_engine_process",
    "COM-3115",
    "COM-3115.launch_se_server_control_contour",
    "COM-3154",
)


_STATE_DIR_ENV = "SPEC_EDITOR_LOOP_STATE_DIR"
DEFAULT_CONTROL_CONTOUR_BACKEND = "python"
CONTROL_CONTOUR_BACKENDS = ("python", "se-server", "rust")
_BACKEND_ENV = "SPEC_EDITOR_CONTROL_CONTOUR_BACKEND"
_SE_SERVER_BIN_ENV = "SPEC_EDITOR_SE_SERVER_BIN"


@implements("COM-2056")
def control_port(project: str | Path) -> int:
    """``project``'s MCP port: the pinned ``SPEC_EDITOR_CONTROL_PORT`` or its record's."""
    if os.environ.get("SPEC_EDITOR_CONTROL_PORT"):
        return int(os.environ["SPEC_EDITOR_CONTROL_PORT"])
    from src.config.project_registry import project_ports

    return project_ports(project)["mcp"]


def supervisor_file(project: str | Path) -> Path:
    """``project``'s own supervisor record."""
    base = os.environ.get(_STATE_DIR_ENV) or "~/.spec-editor"
    key = hashlib.sha256(str(Path(project).resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(base).expanduser() / "control-supervisor" / f"{key}.json"


def engine_process_file(project: str | Path) -> Path:
    """``project``'s own separate engine-process record."""
    base = os.environ.get(_STATE_DIR_ENV) or "~/.spec-editor"
    key = hashlib.sha256(str(Path(project).resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(base).expanduser() / "engine-process" / f"{key}.json"


@implements("COM-3154")
def engine_process_log_path(project: str | Path) -> Path:
    """Log file where the separate engine process writes stdout/stderr."""
    return project_logs_dir(Path(project).resolve()) / "engine-process.log"


@contextmanager
def _engine_process_lock(project: str | Path) -> Iterator[None]:
    """Serialize per-project engine-process registration and startup."""
    lock_path = engine_process_file(project).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _port_answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def served_project(port: int) -> str | None:
    """Resolved project path the MCP server on ``port`` serves, ``None``
    when nothing answers ``/capabilities`` there with a project."""
    try:
        with urllib.request.urlopen(  # noqa: S310 — loopback only
            f"http://127.0.0.1:{port}/capabilities", timeout=2.0
        ) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    path = (
        ((data or {}).get("project") or {}).get("path")
        if isinstance(data, dict)
        else None
    )
    return str(Path(path).resolve()) if isinstance(path, str) and path else None


def supervisor_pid(project: str | Path) -> int | None:
    """``project``'s live supervisor pid, or ``None`` (no record, or it exited)."""
    project = str(Path(project).resolve())
    try:
        data = json.loads(supervisor_file(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("project") != project:
        return None
    pid = data.get("pid")
    return pid if isinstance(pid, int) and _alive(pid) else None


def engine_process_pid(project: str | Path) -> int | None:
    """``project``'s live engine-process pid, or ``None`` (no record, or it exited)."""
    project = str(Path(project).resolve())
    try:
        data = json.loads(engine_process_file(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("project") != project:
        return None
    pid = data.get("pid")
    return pid if isinstance(pid, int) and _alive(pid) else None


def _engine_refusal(project: str, pid: int) -> dict[str, Any]:
    return {
        "status": "refused",
        "engine_process": "running",
        "pid": pid,
        "project": project,
        "refusal": {
            "reason": "engine_process_already_running",
            "pid": pid,
            "project": project,
        },
    }


def _write_engine_record(record: Path, pid: int, resolved: str) -> None:
    record.parent.mkdir(parents=True, exist_ok=True)
    tmp = record.with_suffix(f"{record.suffix}.tmp.{os.getpid()}")
    tmp.write_text(
        json.dumps({"pid": pid, "project": resolved}),
        encoding="utf-8",
    )
    tmp.replace(record)


@implements("COM-3110", "COM-3110.adopt_engine_process")
def register_engine_process(
    project: str | Path, pid: int | None = None
) -> dict[str, Any]:
    """Claim ``project``'s single engine-process slot, refusing a duplicate live engine."""
    resolved = str(Path(project).resolve())
    target_pid = os.getpid() if pid is None else pid
    with _engine_process_lock(resolved):
        existing = engine_process_pid(resolved)
        if existing is not None and existing != target_pid:
            return _engine_refusal(resolved, existing)
        _write_engine_record(engine_process_file(resolved), target_pid, resolved)
    return {
        "status": "ok",
        "engine_process": "registered",
        "pid": target_pid,
        "project": resolved,
    }


def unregister_engine_process(project: str | Path, pid: int | None = None) -> bool:
    """Release ``project``'s engine-process slot when owned by ``pid`` (or unconditionally)."""
    resolved = str(Path(project).resolve())
    with _engine_process_lock(resolved):
        record = engine_process_file(resolved)
        if not record.exists():
            return False
        if pid is not None:
            try:
                data = json.loads(record.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and data.get("pid") != pid:
                return False
        record.unlink(missing_ok=True)
        return True


@implements("COM-3110", "COM-3110.adopt_engine_process")
def adopt_engine_process(project: str | Path) -> dict[str, Any]:
    """Adopt ``project``'s already-running engine process without restarting or respawning it."""
    resolved = str(Path(project).resolve())
    pid = engine_process_pid(resolved)
    if pid is None:
        return {
            "status": "ok",
            "engine_process": "not running",
            "pid": None,
            "project": resolved,
        }
    return {
        "status": "ok",
        "engine_process": "adopted",
        "pid": pid,
        "project": resolved,
    }


@implements("COM-3110", "COM-3110.adopt_engine_process")
def start_engine_process(
    project: str | Path,
    *,
    spawn: Callable[[str], int] | None = None,
) -> dict[str, Any]:
    """Start ``project``'s separate engine process, refusing a second one while live."""
    resolved = str(Path(project).resolve())
    with _engine_process_lock(resolved):
        existing = engine_process_pid(resolved)
        if existing is not None:
            return _engine_refusal(resolved, existing)
        if spawn is not None:
            pid = int(spawn(resolved))
        else:
            log_path = engine_process_log_path(resolved)
            log_fh = None
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_fh = log_path.open("a", encoding="utf-8")
            except OSError:
                log_fh = None
            try:
                proc = subprocess.Popen(  # noqa: S603 — our own argv
                    [
                        sys.executable,
                        "-m",
                        "src.mcp.engine_process",
                        "-p",
                        resolved,
                    ],
                    start_new_session=True,
                    env={
                        **os.environ,
                        "SPEC_EDITOR_PROJECT": resolved,
                    },
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
                    stderr=subprocess.STDOUT
                    if log_fh is not None
                    else subprocess.DEVNULL,
                )
            finally:
                if log_fh is not None:
                    log_fh.close()
            wait = getattr(proc, "wait", None)
            if callable(wait):
                threading.Thread(target=wait, daemon=True).start()
            pid = proc.pid
        _write_engine_record(engine_process_file(resolved), pid, resolved)
    return {
        "status": "ok",
        "engine_process": "started",
        "pid": pid,
        "project": resolved,
    }


def stop_engine_process(project: str | Path) -> bool:
    """Stop ``project``'s separate engine process; ``True`` if one was running."""
    pid = engine_process_pid(project)
    if pid is not None:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    engine_process_file(project).unlink(missing_ok=True)
    return pid is not None


def control_contour_log_path(project: str | Path) -> Path:
    """Log file where the supervised control contour writes stdout/stderr."""
    return Path(project).resolve() / "logs" / "control-contour.log"


@implements("COM-773", "COM-773.agents_start_full_system")
def ui_log_path(project: str | Path) -> Path:
    """Log file where the project's UI server writes stdout/stderr."""
    return Path(project).resolve() / "logs" / "ui.log"


def _log_tail_snippet(log_path: Path, max_lines: int = 10) -> str:
    try:
        lines = [
            line
            for line in log_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
            if line.strip()
        ]
    except OSError:
        return ""
    if not lines:
        return ""
    return "\n" + "\n".join(lines[-max_lines:])


@implements("COM-3115", "COM-3115.launch_se_server_control_contour")
def control_contour_backend(
    project: str | Path,
    *,
    backend: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the control contour backend for ``project``.

    Precedence: explicit ``backend`` argument > ``SPEC_EDITOR_CONTROL_CONTOUR_BACKEND``
    > ``control_contour_backend`` in ``local.yaml`` > ``"python"``.
    Returns ``"python"`` or ``"se-server"`` (``"rust"`` selects ``"se-server"``).
    """
    if backend is not None:
        raw: Any = backend
    else:
        environ = os.environ if env is None else env
        env_val = environ.get(_BACKEND_ENV)
        if env_val is not None and str(env_val).strip():
            raw = env_val
        else:
            from src.config.layered_settings import read_project_settings

            local = read_project_settings(Path(project).resolve())
            local_val = local.get("control_contour_backend")
            raw = (
                local_val
                if local_val is not None and str(local_val).strip()
                else DEFAULT_CONTROL_CONTOUR_BACKEND
            )
    normalized = str(raw).strip().lower()
    if normalized == "python":
        return "python"
    if normalized in ("se-server", "rust"):
        return "se-server"
    raise ValueError(
        f"unknown control contour backend {raw!r}; expected one of {CONTROL_CONTOUR_BACKENDS}"
    )


@implements("COM-3115", "COM-3115.launch_se_server_control_contour")
def se_server_binary(
    binary: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Locate the native ``se-server`` executable."""
    if binary is not None:
        path = Path(binary)
        if not path.is_file():
            raise FileNotFoundError(f"se-server binary not found at {path}")
        return path
    environ = os.environ if env is None else env
    override = environ.get(_SE_SERVER_BIN_ENV)
    if override:
        path = Path(override)
        if not path.is_file():
            raise FileNotFoundError(f"se-server binary not found at {path}")
        return path
    repo_root = Path(__file__).resolve().parents[2]
    for profile in ("release", "debug"):
        candidate = repo_root / "target" / profile / "se-server"
        if candidate.is_file():
            return candidate
    found = shutil.which("se-server")
    if found:
        return Path(found)
    raise FileNotFoundError(
        "se-server binary not found; build with `cargo build -p se-server` "
        f"or set {_SE_SERVER_BIN_ENV}"
    )


@implements("COM-3115", "COM-3115.launch_se_server_control_contour")
def launch_se_server_control_contour(
    project: str | Path,
    *,
    port: int | None = None,
    host: str = "127.0.0.1",
    upstream_url: str | None = None,
    binary: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    wait_ready: bool = False,
    timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> subprocess.Popen[Any]:
    """Launch the native ``se-server`` binary as ``project``'s control contour."""
    resolved = str(Path(project).resolve())
    resolved_port = control_port(resolved) if port is None else port
    bin_path = se_server_binary(binary, env=env)
    log_path = control_contour_log_path(resolved)
    log_fh = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8")
    except OSError:
        log_fh = None
    launch_env = dict(os.environ if env is None else env)
    launch_env["SPEC_EDITOR_PROJECT"] = resolved
    launch_env["SPEC_EDITOR_PROJECT_PATH"] = resolved
    launch_env["SPEC_EDITOR_CONTROL_PORT"] = str(resolved_port)
    launch_env.setdefault("SPEC_EDITOR_NO_LIVE_UI", "1")
    effective_upstream = (
        upstream_url
        if upstream_url is not None
        else launch_env.get("SE_SERVER_UPSTREAM_URL", "")
    )
    argv = [
        str(bin_path),
        "--host",
        host,
        "--port",
        str(resolved_port),
        "--project",
        resolved,
    ]
    if effective_upstream and str(effective_upstream).strip():
        argv.extend(["--upstream", str(effective_upstream).strip()])
    try:
        proc = subprocess.Popen(  # noqa: S603 — our own argv
            argv,
            start_new_session=True,
            env=launch_env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
        )
    finally:
        if log_fh is not None:
            log_fh.close()
    wait = getattr(proc, "wait", None)
    if callable(wait):
        threading.Thread(target=wait, daemon=True).start()
    record = supervisor_file(resolved)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "pid": proc.pid,
                "project": resolved,
                "port": resolved_port,
                "backend": "se-server",
            }
        ),
        encoding="utf-8",
    )
    if wait_ready:
        ok, detail = wait_for_control_contour(
            resolved,
            port=resolved_port,
            timeout=timeout,
            poll_interval=poll_interval,
        )
        if not ok:
            raise RuntimeError(
                f"se-server control contour failed to become ready: {detail}"
            )
    return proc


def _native_receiver_ready(native_receiver: Any, project: str) -> bool:
    """True when ``project``'s native receiver reports ready/receiver status."""
    try:
        status = native_receiver.receiver_status(project)
    except Exception:
        return False
    if not isinstance(status, dict) or status.get("mode") not in ("receiver", "ready"):
        return False
    pid = status.get("pid")
    try:
        desc_path = native_receiver.descriptor_path(project)
        if desc_path.is_file():
            raw = json.loads(desc_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "state" in raw and raw.get("state") != "ready":
                    return False
                if pid is None:
                    pid = raw.get("pid")
    except Exception:
        pass
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        if not _alive(pid):
            return False
    return True


def _wait_for_native_receiver_ready(
    native_receiver: Any,
    project: str,
    *,
    timeout: float = 5.0,
    poll_interval: float = 0.05,
    proc: Any = None,
) -> bool:
    """Wait briefly until ``project``'s native receiver reaches ready status."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if _native_receiver_ready(native_receiver, project):
            return True
        if proc is not None:
            poll = getattr(proc, "poll", None)
            if callable(poll) and poll() is not None:
                return _native_receiver_ready(native_receiver, project)
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval)


@implements("COM-3115", "COM-3115.launch_se_server_control_contour")
def ensure_native_receiver(
    project: str | Path,
    *,
    upstream_port: int | None = None,
    host: str = "127.0.0.1",
    binary: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    wait_timeout: float = 5.0,
    poll_interval: float = 0.05,
) -> dict[str, Any]:
    """Ensure the native receiver is running for a migrated project.

    When ``spec_editor_core_bridge.receiver.enabled(project)`` is true and
    ``receiver_status(project)["mode"]`` is neither ``"ready"`` nor
    ``"receiver"``, prefers launching ``se-server`` with ``--upstream``
    pointing at the project's Python MCP control contour, or calls
    ``spec_editor_core_bridge.receiver.ensure_receiver(project)`` when the
    ``se-server`` binary is absent, then waits briefly for ready status.
    """
    resolved = str(Path(project).resolve())
    try:
        from spec_editor_core_bridge import receiver as native_receiver
    except ImportError:
        return {"status": "unavailable"}

    if not native_receiver.enabled(resolved):
        return {"status": "inactive"}

    if _native_receiver_ready(native_receiver, resolved):
        return {"status": "already_ready", "mode": "receiver"}

    resolved_upstream_port = (
        control_port(resolved) if upstream_port is None else upstream_port
    )
    upstream_url = f"http://{host}:{resolved_upstream_port}"

    try:
        bin_path = se_server_binary(binary, env=env)
    except FileNotFoundError:
        native_receiver.ensure_receiver(resolved)
        ready = _wait_for_native_receiver_ready(
            native_receiver,
            resolved,
            timeout=wait_timeout,
            poll_interval=poll_interval,
        )
        return {
            "status": "started",
            "backend": "ensure_receiver",
            "pid": os.getpid(),
            "ready": ready,
        }

    log_path = project_logs_dir(Path(resolved)) / "native-receiver.log"
    log_fh = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8")
    except OSError:
        log_fh = None

    launch_env = dict(os.environ if env is None else env)
    launch_env["SPEC_EDITOR_PROJECT"] = resolved
    launch_env["SPEC_EDITOR_PROJECT_PATH"] = resolved
    launch_env["SE_SERVER_UPSTREAM_URL"] = upstream_url
    launch_env.setdefault("SPEC_EDITOR_NO_LIVE_UI", "1")
    argv = [
        str(bin_path),
        "--host",
        host,
        "--port",
        "0",
        "--project",
        resolved,
        "--upstream",
        upstream_url,
    ]
    try:
        proc = subprocess.Popen(  # noqa: S603 — our own argv
            argv,
            start_new_session=True,
            env=launch_env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
        )
    finally:
        if log_fh is not None:
            log_fh.close()
    wait = getattr(proc, "wait", None)
    if callable(wait):
        threading.Thread(target=wait, daemon=True).start()
    ready = _wait_for_native_receiver_ready(
        native_receiver,
        resolved,
        timeout=wait_timeout,
        poll_interval=poll_interval,
        proc=proc,
    )
    return {
        "status": "started",
        "backend": "se-server",
        "pid": proc.pid,
        "upstream": upstream_url,
        "ready": ready,
    }


@implements(
    "COM-773.agents_start_full_system",
    "COM-3110",
    "COM-3110.adopt_engine_process",
    "COM-3115",
    "COM-3115.launch_se_server_control_contour",
)
def ensure_control_contour(
    project: str | Path,
    *,
    port: int | None = None,
    is_running: Callable[[], bool] | None = None,
    backend: str | None = None,
) -> str:
    """Start ``project``'s control contour unless one is already up.

    Returns ``"running"`` when this project's contour is up and answering
    (nothing is started or restarted), ``"starting"`` when this project's
    supervisor is already alive and still warming up its HTTP listener,
    ``"port_busy"`` when the control port is held by another project's
    server or a foreign listener (nothing is started: it could not bind),
    ``"restarted"`` when this project's recorded contour had exited and
    was started again, ``"started"`` otherwise.


    """
    project = str(Path(project).resolve())
    selected_backend = control_contour_backend(project, backend=backend)
    port = control_port(project) if port is None else port
    engine_adoption = adopt_engine_process(project)
    if is_running is not None and is_running():
        ensure_native_receiver(project, upstream_port=port)
        return "running"
    if supervisor_pid(project) is not None:
        ensure_native_receiver(project, upstream_port=port)
        return "running" if _port_answers(port) else "starting"
    if _port_answers(port):
        if served_project(port) == project:
            ensure_native_receiver(project, upstream_port=port)
            return "running"
        return "port_busy"
    record = supervisor_file(project)
    had_record = record.exists()
    env = {
        **os.environ,
        "SPEC_EDITOR_PROJECT": project,
        "SPEC_EDITOR_NO_LIVE_UI": "1",
    }
    if engine_adoption.get("pid") is not None:
        env["SPEC_EDITOR_ENGINE_PID"] = str(engine_adoption["pid"])
    else:
        env.pop("SPEC_EDITOR_ENGINE_PID", None)
    if selected_backend == "se-server":
        launch_se_server_control_contour(project, port=port, env=env)
        return "restarted" if had_record else "started"
    log_path = control_contour_log_path(project)
    log_fh = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8")
    except OSError:
        log_fh = None
    try:
        proc = subprocess.Popen(  # noqa: S603 — our own argv
            [
                sys.executable,
                "-m",
                "src.main",
                "mcp",
                "-p",
                project,
                "--transport",
                "http",
                "--port",
                str(port),
                # Restarts the server whenever it exits with EXIT_RESTART.
                "--supervised",
            ],
            start_new_session=True,
            # COM-772: plugin discovery serves -p even from another cwd.
            # COM-773: full-system start launches the UI once via start_web_interface,
            # so supervised MCP startup must not launch a competing UI process.
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
        )
    finally:
        if log_fh is not None:
            log_fh.close()
    wait = getattr(proc, "wait", None)
    if callable(wait):
        threading.Thread(target=wait, daemon=True).start()
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {"pid": proc.pid, "project": project, "port": port, "backend": "python"}
        ),
        encoding="utf-8",
    )
    ensure_native_receiver(project, upstream_port=port, env=env)
    return "restarted" if had_record else "started"


@implements("COM-3115", "COM-3115.launch_se_server_control_contour")
def wait_for_control_contour(
    project: str | Path,
    *,
    port: int | None = None,
    timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> tuple[bool, str]:
    """Wait until ``project``'s MCP control contour answers ``/capabilities``.

    Returns ``(True, "ready")`` once the project's MCP server answers on
    ``port``, or ``(False, reason)`` if another project holds ``port``, the
    supervised process exits before listening, or ``timeout`` expires.
    """
    resolved = str(Path(project).resolve())
    resolved_port = control_port(resolved) if port is None else port
    log_path = control_contour_log_path(resolved)
    deadline = time.monotonic() + timeout
    while True:
        if _port_answers(resolved_port):
            served = served_project(resolved_port)
            if served == resolved:
                return True, "ready"
            if served is not None:
                return (
                    False,
                    f"MCP port {resolved_port} is serving another project ({served}), not {resolved}",
                )
        if supervisor_pid(resolved) is None:
            return (
                False,
                f"MCP control contour exited before listening on port {resolved_port} "
                f"(see {log_path}){_log_tail_snippet(log_path)}",
            )
        if time.monotonic() >= deadline:
            return (
                False,
                f"MCP control contour did not answer /capabilities on port {resolved_port} "
                f"within {timeout:.0f}s (see {log_path})",
            )
        time.sleep(poll_interval)


@implements("COM-773", "COM-773.agents_start_full_system")
def wait_for_ui(
    project: str | Path,
    *,
    port: int | None = None,
    pid: int | None = None,
    timeout: float = 30.0,
    poll_interval: float = 0.5,
) -> tuple[bool, str]:
    """Wait until ``project``'s web interface listens on its UI port.

    Returns ``(True, "ready")`` once the UI port accepts a connection, or
    ``(False, reason)`` naming :func:`ui_log_path` (and its tail when present)
    if ``pid`` exits before listening or ``timeout`` expires.
    """
    resolved = str(Path(project).resolve())
    if port is None:
        from src.config.project_registry import project_ports

        resolved_port = project_ports(resolved)["ui"]
    else:
        resolved_port = port
    log_path = ui_log_path(resolved)
    deadline = time.monotonic() + timeout
    while True:
        if _port_answers(resolved_port):
            return True, "ready"
        if pid is not None and not _alive(pid):
            return (
                False,
                f"web interface exited before listening on port {resolved_port} "
                f"(see {log_path}){_log_tail_snippet(log_path)}",
            )
        if time.monotonic() >= deadline:
            return (
                False,
                f"web interface did not listen on port {resolved_port} "
                f"within {timeout:.0f}s (see {log_path}){_log_tail_snippet(log_path)}",
            )
        time.sleep(poll_interval)


def stop_control_contour(project: str | Path) -> bool:
    """Stop ``project``'s supervised control contour; ``True`` if one was running."""
    pid = supervisor_pid(project)
    if pid is not None:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            pass
    supervisor_file(project).unlink(missing_ok=True)
    return pid is not None
