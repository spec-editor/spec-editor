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

import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-773", "COM-773.agents_start_full_system")


_STATE_DIR_ENV = "SPEC_EDITOR_LOOP_STATE_DIR"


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


def _alive(pid: int) -> bool:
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


@implements("COM-773.agents_start_full_system")
def ensure_control_contour(
    project: str | Path,
    *,
    port: int | None = None,
    is_running: Callable[[], bool] | None = None,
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
    port = control_port(project) if port is None else port
    if is_running is not None and is_running():
        return "running"
    if supervisor_pid(project) is not None:
        return "running" if _port_answers(port) else "starting"
    if _port_answers(port):
        return "running" if served_project(port) == project else "port_busy"
    record = supervisor_file(project)
    had_record = record.exists()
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
            env={
                **os.environ,
                "SPEC_EDITOR_PROJECT": project,
                "SPEC_EDITOR_NO_LIVE_UI": "1",
            },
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
        json.dumps({"pid": proc.pid, "project": project, "port": port}),
        encoding="utf-8",
    )
    return "restarted" if had_record else "started"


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
