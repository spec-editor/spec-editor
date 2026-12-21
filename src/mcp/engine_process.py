"""Standalone project engine process hosting plugin services, duty pass, and journal maintenance."""

from __future__ import annotations

import argparse
import atexit
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.mcp.server_helpers import (
    _is_green_copy,
    _start_plugin_services,
    _stop_plugin_services,
)
from src.tracing import implements, implements_module

implements_module(
    "COM-1677",
    "COM-3106",
    "COM-3110",
    "COM-3110.adopt_engine_process",
    note="Standalone project engine process hosting plugin services, duty pass, and journal maintenance.",
)

logger = get_logger("src.mcp.engine_process")


_MP_CHILD_MARKERS = (
    "multiprocessing.resource_tracker",
    "multiprocessing.spawn",
    "multiprocessing.forkserver",
)


def _reap_child_multiprocessing_workers(
    *,
    my_pid: int | None = None,
    grace: float = 1.0,
    ps_output: str | None = None,
    kill: Callable[[int, int], None] = os.kill,
) -> list[int]:
    """Terminate direct multiprocessing child processes before in-place ``os.execv``.

    ``os.execv`` preserves PID, so pre-execv ``resource_tracker`` / ``spawn``
    children otherwise stay reparented under this live PID and leak forever.
    """
    owner_pid = os.getpid() if my_pid is None else my_pid
    if ps_output is None:
        try:
            ps_output = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,command="],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return []
    targets: list[int] = []
    for line in ps_output.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        if ppid != owner_pid or pid == owner_pid:
            continue
        if any(marker in parts[2] for marker in _MP_CHILD_MARKERS):
            targets.append(pid)
    if not targets:
        return []
    for pid in targets:
        try:
            kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    deadline = time.monotonic() + grace
    survivors = list(targets)
    while survivors and time.monotonic() < deadline:
        next_survivors: list[int] = []
        for pid in survivors:
            try:
                kill(pid, 0)
                next_survivors.append(pid)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        survivors = next_survivors
        if survivors:
            time.sleep(0.1)
    for pid in survivors:
        try:
            kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    return targets


def _install_stop_signals(
    stop: threading.Event,
) -> list[tuple[signal.Signals, Any]]:
    """Install SIGTERM/SIGINT handlers that set ``stop`` when on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return []
    previous: list[tuple[signal.Signals, Any]] = []

    def _handle(_signum: int, _frame: Any) -> None:
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            prev = signal.getsignal(sig)
            signal.signal(sig, _handle)
            previous.append((sig, prev))
        except (OSError, ValueError):
            continue
    return previous


def _current_build_revision(project_path: Path) -> str:
    """Return the active build revision marker for ``project_path``, or ``""``."""
    try:
        marker = (
            Path.home()
            / ".spec-editor"
            / "builds"
            / project_path.name
            / "current"
            / ".blue-revision.json"
        )
        if marker.is_file():
            data = json.loads(marker.read_text(encoding="utf-8"))
            rev = str((data or {}).get("revision") or "").strip()
            if rev:
                return rev
    except Exception:
        pass
    return ""


def _restore_signals(previous: list[tuple[signal.Signals, Any]]) -> None:
    for sig, handler in previous:
        try:
            signal.signal(sig, handler)
        except (OSError, ValueError):
            continue


@implements("COM-1677", "COM-3106", "COM-3110", "COM-3110.adopt_engine_process")
def run_engine_process(
    path: str | Path,
    *,
    key: str | None = None,
    writable: bool = True,
    stop_event: threading.Event | None = None,
    spill_interval_s: float = 1.0,
    archive_interval_s: float | None = None,
    duty_interval_s: float | None = None,
    register_signals: bool = True,
    reexec_on_promotion: bool = False,
    promotion_poll_s: float = 30.0,
) -> dict[str, Any] | None:
    """Run a project's background engine services, duty pass, and journal maintenance.

    Runs in its own process separate from the MCP request server:
    - plugin engine services via :func:`_start_plugin_services` in engine-process mode
    - resident duty pass via :func:`src.agents.operator_on_duty.start_duty_loop`
    - journal maintenance via :func:`src.journal.store.drain_journal_spill` and
      :func:`src.journal.store.run_hourly_archive`
    """
    from src.mcp.control_contour import (
        register_engine_process,
        unregister_engine_process,
    )

    project_path = Path(path).resolve()
    registration = register_engine_process(project_path)
    if registration.get("status") == "refused":
        logger.warning(
            "engine_process_duplicate_refused",
            project=str(project_path),
            key=key,
            existing_pid=registration.get("pid"),
        )
        return registration

    stop = stop_event if stop_event is not None else threading.Event()

    from src.tracing import bind_process_project

    bind_process_project(project_path)

    is_green = _is_green_copy()
    storage = None
    try:
        from src.storage.filesystem import shared_storage

        storage = shared_storage(project_path)
    except Exception:
        logger.warning(
            "engine_process_storage_resolve_failed",
            project=str(project_path),
            key=key,
            exc_info=True,
        )

    previous_signals = _install_stop_signals(stop) if register_signals else []
    try:
        try:
            _start_plugin_services(
                project_path,
                storage,
                "engine",
                writable,
                engine_process=True,
            )
            atexit.register(_stop_plugin_services)
        except Exception:
            logger.warning(
                "engine_process_plugin_services_failed",
                project=str(project_path),
                key=key,
                exc_info=True,
            )

        if not is_green:
            from src.agents.operator_on_duty import start_duty_loop

            if duty_interval_s is not None:
                start_duty_loop(project_path, interval_s=duty_interval_s)
            else:
                start_duty_loop(project_path)

        from src.journal.store import (
            claim_journal_writer,
            drain_journal_spill,
            run_hourly_archive,
        )

        if claim_journal_writer(project_path):

            def _drain_spill_loop() -> None:
                while not stop.is_set():
                    try:
                        drain_journal_spill(project_path)
                    except Exception:
                        logger.warning("journal_spill_drain_failed", exc_info=True)
                    if stop.wait(spill_interval_s):
                        break

            threading.Thread(
                target=_drain_spill_loop,
                name="journal-spill-drain",
                daemon=True,
            ).start()

        archive_args: tuple[Any, ...] = (
            (str(project_path), archive_interval_s)
            if archive_interval_s is not None
            else (str(project_path),)
        )
        threading.Thread(
            target=run_hourly_archive,
            args=archive_args,
            name="archive-hot-events",
            daemon=True,
        ).start()

        startup_revision = (
            _current_build_revision(project_path)
            if reexec_on_promotion and not is_green
            else ""
        )
        promoted_to = ""
        logger.info(
            "engine_process_started",
            project=str(project_path),
            key=key,
            writable=writable,
            blue_revision=startup_revision or None,
        )
        try:
            if reexec_on_promotion and not is_green and promotion_poll_s > 0:
                while not stop.wait(promotion_poll_s):
                    latest = _current_build_revision(project_path)
                    if not startup_revision and latest:
                        startup_revision = latest
                    elif startup_revision and latest and latest != startup_revision:
                        promoted_to = latest
                        logger.info(
                            "engine_process_promotion_detected",
                            project=str(project_path),
                            from_revision=startup_revision,
                            to_revision=latest,
                        )
                        break
            else:
                stop.wait()
        except KeyboardInterrupt:
            stop.set()
    finally:
        _stop_plugin_services()
        unregister_engine_process(project_path, pid=os.getpid())
        _restore_signals(previous_signals)
    if promoted_to:
        argv = [sys.executable, "-m", "src.mcp.engine_process", "-p", str(project_path)]
        if key:
            argv.extend(["--key", key])
        if not writable:
            argv.append("--read-only")
        logger.info(
            "engine_process_reexec_on_promotion",
            project=str(project_path),
            from_revision=startup_revision,
            to_revision=promoted_to,
        )
        for k in (
            "ANTIGRAVITY_LS_ADDRESS",
            "ANTIGRAVITY_CSRF_TOKEN",
            "ANTIGRAVITY_AGENT",
        ):
            os.environ.pop(k, None)
        _reap_child_multiprocessing_workers()
        os.execv(sys.executable, argv)
    return None


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``python -m src.mcp.engine_process``."""
    os.environ.setdefault("TRACESTORAGE_THREADS", "2")
    parser = argparse.ArgumentParser(
        description="Run the standalone spec-editor project engine process."
    )
    parser.add_argument("-p", "--path", required=True, help="Project directory path")
    parser.add_argument("--key", default=None, help="Registered project key")
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Run in read-only mode (no writable engine services)",
    )
    args = parser.parse_args(argv)
    result = run_engine_process(
        args.path,
        key=args.key,
        writable=not args.read_only,
        reexec_on_promotion=True,
    )
    if isinstance(result, dict) and result.get("status") == "refused":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
