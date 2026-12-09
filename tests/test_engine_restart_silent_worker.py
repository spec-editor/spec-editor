"""Regression tests for the ``restart_silent_worker`` incident path (COM-1378).

Liveness is the worker thread and its in-process tick, never the journal:
a killed analyst-manager is restarted, a frozen worker is restarted while a
live PM worker is untouched, a live worker whose journal heartbeats were
dropped is left alone, and a role the engine does not host is neither
restarted nor journalled.


"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.journal import service_share
from src.tracing import implements_module
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-1378")


SILENCE_MINUTES = 10.0
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def _symbol(module: str, name: str):
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


class FakeManager:
    def __init__(self, running: dict[str, int], dead: dict[str, int]):
        self.running, self.dead = running, dead
        self.stops: list[dict] = []

    def running_count(self, role):
        return self.running.get(role, 0)

    def dead_count(self, role):
        return self.dead.get(role, 0)

    def is_operator_stopped(self, role):
        return False

    def worker_failure(self, role):
        return None

    def stop(self, role, reason, error):
        self.stops.append({"role": role, "reason": reason, "error": error})
        self.running[role] = 0
        self.dead[role] = 0


@pytest.fixture
def harness(monkeypatch, tmp_path):
    engine_mod = _symbol("pipeline.engine", "DeliveryEngine")
    import sys

    module = sys.modules[engine_mod.__module__]
    topology = sys.modules[_symbol("delivery.loop_topology", "role_host").__module__]
    events: list[tuple[str, dict]] = []
    started: list[str] = []
    hosted = {"analyst-manager", "project-manager"}
    loop = _symbol("delivery.loop_topology", "Loop")

    monkeypatch.setattr(
        module, "emit_op_event", lambda kind, *a, **k: events.append((kind, a[2]))
    )
    monkeypatch.setattr(
        topology,
        "role_host",
        lambda role, **k: loop.CONTROL if role in hosted else loop.EXECUTION,
    )
    service_share._LAST_SIGNAL.clear()

    def tick(role, age_seconds):
        key = service_share._signal_key(role, str(tmp_path))
        service_share._LAST_SIGNAL[key] = (
            NOW - timedelta(seconds=age_seconds)
        ).isoformat()

    def autostart(manager, role, slots):
        started.append(role)
        manager.running[role] = 1
        return {"running": True}

    fake = SimpleNamespace(
        project_path=str(tmp_path),
        config=SimpleNamespace(
            workers=SimpleNamespace(
                auto_start=True, heartbeat_silence_minutes=SILENCE_MINUTES
            )
        ),
        _autostart_worker=autostart,
        slots_for_role=lambda role: 1,
    )

    def run(manager, role):
        return engine_mod.restart_silent_worker(fake, manager, role, now=NOW)

    yield SimpleNamespace(run=run, tick=tick, events=events, started=started)
    service_share._LAST_SIGNAL.clear()


def test_killed_analyst_manager_is_restarted_within_a_minute(harness):
    harness.tick("analyst-manager", 30)
    manager = FakeManager(running={"analyst-manager": 0}, dead={"analyst-manager": 1})
    record = harness.run(manager, "analyst-manager")
    assert record is not None and record["outcome"] == "running"
    assert record["age_seconds"] == 30
    assert harness.started == ["analyst-manager"]
    assert manager.stops[0]["reason"] == "crashed"
    assert "no longer alive" in manager.stops[0]["error"]["message"]
    assert "delivery/worker_restarted_silent" in [k for k, _ in harness.events]


def test_frozen_worker_restarted_and_live_pm_untouched(harness):
    harness.tick("analyst-manager", int(SILENCE_MINUTES * 60) + 60)
    harness.tick("project-manager", 5)
    manager = FakeManager(running={"analyst-manager": 1, "project-manager": 1}, dead={})
    assert harness.run(manager, "project-manager") is None
    record = harness.run(manager, "analyst-manager")
    assert record is not None and "silent for" in manager.stops[0]["error"]["message"]
    assert [s["role"] for s in manager.stops] == ["analyst-manager"]
    assert harness.started == ["analyst-manager"]


def test_live_worker_with_dropped_journal_heartbeats_is_not_restarted(harness):
    # The in-process tick is fresh; the journal never saw a heartbeat.
    harness.tick("analyst-manager", 3)
    manager = FakeManager(running={"analyst-manager": 1}, dead={})
    assert harness.run(manager, "analyst-manager") is None
    assert manager.stops == [] and harness.started == [] and harness.events == []


def test_role_not_hosted_by_engine_is_neither_restarted_nor_journalled(harness):
    harness.tick("coder", 3600)
    manager = FakeManager(running={"coder": 0}, dead={"coder": 1})
    assert harness.run(manager, "coder") is None
    assert manager.stops == [] and harness.started == [] and harness.events == []
