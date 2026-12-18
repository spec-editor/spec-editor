"""Standalone project engine process hosting plugin services, duty pass, and journal maintenance."""

from __future__ import annotations

import argparse
import atexit
import os
import signal
import threading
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

        logger.info(
            "engine_process_started",
            project=str(project_path),
            key=key,
            writable=writable,
        )
        try:
            stop.wait()
        except KeyboardInterrupt:
            stop.set()
    finally:
        _stop_plugin_services()
        unregister_engine_process(project_path, pid=os.getpid())
        _restore_signals(previous_signals)
    return None


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``python -m src.mcp.engine_process``."""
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
    result = run_engine_process(args.path, key=args.key, writable=not args.read_only)
    if isinstance(result, dict) and result.get("status") == "refused":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
