"""COM-411: the delivery engine retries a dead worker auto-start after a delay,
reports the role unavailable and raises one incident once the retries run out.

The engine lives in the cycle plugin, reached through :func:`plugin_symbol`, so
a checkout without the plugin skips these tests instead of failing collection.

"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from src import tracing
from src.config._data_path import data_path
from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.journal import reset_journal_cache
from src.journal.reader import JournalReader
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-411")

ROLE = "coding"
DELAY_S = 0.1


def _symbol(module: str, name: str) -> Any:
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engines = _symbol("pipeline.engine", "_ENGINES")
    managers = _symbol("pipeline.workers", "_MANAGERS")
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "local.yaml").write_text(
        "llm:\n  provider: fake\n  model: echo\n"
        "queue_url: file://tasks\n"
        "delivery:\n"
        "  engine:\n    auto: false\n"
        "  workers:\n"
        "    auto_start: true\n"
        "    autostart_grace_seconds: 0.4\n"
        "    autostart_max_attempts: 3\n"
        f"    autostart_retry_delay_seconds: {DELAY_S}\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
    monkeypatch.setattr(tracing, "_process_project", None)
    reset_journal_cache()
    tracing.bind_process_project(tmp_path)
    engines.clear()
    managers.clear()
    yield tmp_path
    for manager in list(managers.values()):
        manager.stop_all()
    managers.clear()
    engines.clear()
    reset_journal_cache()


@verifies("COM-411")
def test_autostart_retries_then_reports_unavailable_with_one_incident(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _symbol("pipeline.engine", "DeliveryEngine")(
        project, FilesystemStorage(project)
    )
    monkeypatch.setitem(
        _symbol("pipeline.engine", "_ENGINES"), str(project.resolve()), engine
    )
    manager = _symbol("pipeline.workers", "get_worker_manager")(project)
    starts: list[float] = []
    deaths: list[float] = []

    async def _boom(self) -> None:
        starts.append(time.monotonic())
        await asyncio.sleep(0.05)
        deaths.append(time.monotonic())
        raise RuntimeError("worker exploded")

    monkeypatch.setattr(_symbol("persistent_agent", "AgentWorker"), "run", _boom)

    def _events(kind: str) -> list[dict]:
        return [e.payload for e in JournalReader(project).iter_events(kinds=[kind])]

    def _status() -> dict:
        return next(s for s in manager.status([ROLE]) if s["role"] == ROLE)

    deadline = time.monotonic() + 8
    while not _events("delivery/incident") and time.monotonic() < deadline:
        asyncio.run(engine._ensure_worker_running(ROLE))
        time.sleep(0.02)
    # Further sweeps of the unavailable role start and raise nothing.
    for _ in range(3):
        time.sleep(DELAY_S)
        asyncio.run(engine._ensure_worker_running(ROLE))

    failed = _events("delivery/engine_worker_autostart_failed")
    assert [e["attempt"] for e in failed] == [1, 2, 3]
    assert len(starts) == 3
    assert all(start - death >= DELAY_S for death, start in zip(deaths, starts[1:]))
    status = _status()
    assert status["unavailable"] is True
    assert status["last_autostart_failure"] == "crashed"
    incidents = _events("delivery/incident")
    assert len(incidents) == 1
    assert incidents[0]["role"] == ROLE
    assert incidents[0]["attempts"] == 3
    assert incidents[0]["exit_reason"] == "crashed"
    assert "worker exploded" in incidents[0]["exit_path"]
    assert incidents[0]["claimed_tasks"] == []
    assert incidents[0]["last_fatal_error"] is None
