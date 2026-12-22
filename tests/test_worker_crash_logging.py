"""Acceptance criteria of COM-173 under the root test suite.

With the root logger at ERROR, as ``src/mcp/server.py`` configures it, a
worker crash and a failed worker start still reach the server log as ERROR
records carrying the traceback, ``role`` and ``reason``; a refused duplicate
worker reaches it at WARNING or above.

The workers live in the cycle plugin and are reached through
:func:`plugin_symbol`, so a checkout without the plugin skips these tests
instead of failing collection.


"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

import pytest
import structlog

from src.config._data_path import data_path
from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.journal import reset_journal_cache
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-173")


def _symbol(module: str, name: str):
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.NOTSET)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def server_log():
    """The server's logging set-up: structlog through stdlib with the JSON
    renderer of ``src.config.setup_logging``, the root logger at ERROR."""
    saved_config = structlog.get_config()
    root = logging.getLogger()
    saved_level = root.level
    capture = _Capture()
    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.dev.set_exc_info,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )
    root.setLevel(logging.ERROR)
    root.addHandler(capture)
    try:
        yield capture
    finally:
        root.removeHandler(capture)
        root.setLevel(saved_level)
        structlog.configure(**saved_config)


@pytest.fixture
def project(tmp_path: Path):
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "local.yaml").write_text(
        "llm:\n  provider: fake\n  model: echo\n"
        "queue_url: file://tasks\n"
        "delivery:\n  workers:\n    auto_start: false\n",
        encoding="utf-8",
    )
    # An earlier in-process server start (its plugin services) leaves this
    # process declared the control loop, which refuses an in-server coder
    # (COM-341). These workers start in a process that declared no loop.
    process_loop = _symbol("delivery.loop_topology", "current_process_loop")()
    set_process_loop = _symbol("delivery.loop_topology", "set_process_loop")
    set_process_loop(None)
    reset_journal_cache()
    managers: list = []
    yield tmp_path, managers
    for manager in managers:
        manager.stop_all()
    reset_journal_cache()
    set_process_loop(process_loop)


def _wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _records(capture: _Capture, event: str) -> list[logging.LogRecord]:
    return [r for r in capture.records if event in r.getMessage()]


def _start(project) -> None:
    path, managers = project
    manager = _symbol("pipeline.workers", "WorkerManager")(path)
    managers.append(manager)
    manager.start("coding")


def test_worker_crash_logging_is_error_with_traceback(
    project, server_log: _Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_worker = _symbol("persistent_agent", "AgentWorker")

    async def _boom(self) -> None:
        raise RuntimeError("worker exploded")

    monkeypatch.setattr(agent_worker, "run", _boom)
    _start(project)

    assert _wait_until(lambda: _records(server_log, "worker_crashed")), (
        "worker_crashed was swallowed by the root logger level"
    )
    record = _records(server_log, "worker_crashed")[0]
    message = record.getMessage()
    assert record.levelno == logging.ERROR
    assert '"role": "coding"' in message
    assert '"reason": "crashed"' in message
    assert "worker exploded" in message
    assert "Traceback" in message


def test_worker_crash_logging_start_failed_is_error_with_traceback(
    project, server_log: _Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_worker = _symbol("persistent_agent", "AgentWorker")

    def _refuse(*args, **kwargs):
        raise ValueError("no worker for you")

    monkeypatch.setattr(agent_worker, "__init__", _refuse)
    _start(project)

    assert _wait_until(lambda: _records(server_log, "worker_start_failed")), (
        "worker_start_failed was swallowed by the root logger level"
    )
    record = _records(server_log, "worker_start_failed")[0]
    message = record.getMessage()
    assert record.levelno == logging.ERROR
    assert '"role": "coding"' in message
    assert '"reason": "start_failed"' in message
    assert "no worker for you" in message
    assert "Traceback" in message


def test_worker_log_level_duplicate_refused_is_at_least_warning(
    project, server_log: _Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _symbol("agent_base", "_RUNNING_WORKERS")
    registry_key = _symbol("agent_base", "_worker_registry_key")
    key = registry_key(project[0], "coding", 0)
    monkeypatch.setitem(running, key, object())

    _start(project)

    assert _wait_until(lambda: _records(server_log, "worker_duplicate_refused")), (
        "worker_duplicate_refused never reached the server log"
    )
    record = _records(server_log, "worker_duplicate_refused")[0]
    assert record.levelno >= logging.WARNING
    assert '"role": "coding"' in record.getMessage()
    assert '"reason": "duplicate"' in record.getMessage()


def test_worker_log_level_survives_a_root_logger_at_error(server_log: _Capture) -> None:
    """The lifecycle loggers keep their own level, so the root's ERROR
    can never decide on their behalf."""
    level = _symbol("pipeline.workers", "LIFECYCLE_LOG_LEVEL")
    for name in (
        _symbol("pipeline.workers", "ensure_lifecycle_logging_visible").__module__,
        _symbol("pipeline.autostart_watchdog", "WorkerAutostartWatchdog").__module__,
    ):
        effective = logging.getLogger(name).getEffectiveLevel()
        assert effective <= level <= logging.WARNING, name
