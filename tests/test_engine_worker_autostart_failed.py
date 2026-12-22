"""Acceptance criteria of COM-175 under the root test suite.

A worker the delivery engine auto-started and that dies inside the grace
window yields an ERROR log record and a
``delivery_engine_worker_autostart_failed`` journal event with ``role``,
``reason``, ``error``, ``attempt`` and ``elapsed_ms``; three failed
auto-starts in a row yield three events.

The engine lives in the cycle plugin and is reached through
:func:`plugin_symbol`, so a checkout without the plugin skips these tests
instead of failing collection.


"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.journal import reset_journal_cache
from src.journal.reader import JournalReader
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-175")


GRACE_SECONDS = 0.4


def _symbol(module: str, name: str):
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


@pytest.fixture
def project(tmp_path: Path):
    engines = _symbol("pipeline.engine", "_ENGINES")
    managers = _symbol("pipeline.workers", "_MANAGERS")
    reset_journal_cache()
    engines.clear()
    managers.clear()
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "local.yaml").write_text(
        "llm:\n  provider: fake\n  model: echo\n"
        "queue_url: file://tasks\n"
        "delivery:\n"
        "  engine:\n    auto: false\n"
        "  workers:\n"
        "    auto_start: true\n"
        f"    autostart_grace_seconds: {GRACE_SECONDS}\n"
        "    autostart_retry_delay_seconds: 0\n",
        encoding="utf-8",
    )
    yield tmp_path
    for manager in list(managers.values()):
        manager.stop_all()
    managers.clear()
    engines.clear()
    reset_journal_cache()


@pytest.fixture
def engine(project: Path):
    return _symbol("pipeline.engine", "DeliveryEngine")(
        project, FilesystemStorage(project)
    )


@pytest.fixture
def errors(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """Every ERROR record the engine's auto-start watchdog emits."""
    watchdog_logger = _symbol("pipeline.autostart_watchdog", "logger")
    captured: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        watchdog_logger, "error", lambda event, **kw: captured.append((event, kw))
    )
    return captured


@pytest.fixture(autouse=True)
def _dies_after_50ms(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(self) -> None:
        await asyncio.sleep(0.05)
        raise RuntimeError("worker exploded")

    monkeypatch.setattr(_symbol("persistent_agent", "AgentWorker"), "run", _boom)


def _events(project: Path) -> list[dict]:
    kind = _symbol("pipeline.autostart_watchdog", "AUTOSTART_FAILED_KIND")
    return [e.payload for e in JournalReader(project).iter_events(kinds=[kind])]


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _autostart(engine) -> None:
    asyncio.run(engine._ensure_worker_running("coding"))


def test_engine_autostart_failed_is_logged_and_journaled(
    project: Path, engine, errors: list[tuple[str, dict]]
) -> None:
    _autostart(engine)

    assert _wait_until(lambda: len(_events(project)) == 1), (
        "a worker the engine started and that died must not vanish silently"
    )
    payload = _events(project)[0]
    assert payload["event"] == _symbol(
        "pipeline.autostart_watchdog", "AUTOSTART_FAILED_EVENT"
    )
    assert payload["role"] == "coding"
    assert payload["reason"] == "crashed"
    assert "worker exploded" in payload["error"]["message"]
    assert payload["attempt"] == 1
    assert isinstance(payload["elapsed_ms"], int)
    assert payload["elapsed_ms"] < GRACE_SECONDS * 1000

    assert errors, "a failed auto-start must reach the server log at ERROR"
    event, fields = errors[0]
    assert event == payload["event"]
    assert fields["role"] == "coding"
    assert fields["reason"] == "crashed"
    assert "worker exploded" in fields["error"]
    assert fields["attempt"] == 1
    assert isinstance(fields["elapsed_ms"], int)


def test_engine_three_autostart_failed_give_three_events(
    project: Path, engine, errors: list[tuple[str, dict]]
) -> None:
    for expected in (1, 2, 3):
        _autostart(engine)
        assert _wait_until(lambda n=expected: len(_events(project)) == n), (
            f"auto-start #{expected} passed without its own event"
        )

    assert [p["attempt"] for p in _events(project)] == [1, 2, 3]
    assert len(errors) == 3
