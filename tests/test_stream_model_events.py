"""Tests for the revisioned model events stream (COM-1510)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from src.journal.writer import JournalWriter
from src.mcp.sse_journal import JournalSseBridge
from src.tracing import implements_module, verifies
from tests.test_sse_journal_bridge import _make_element, _make_storage

implements_module("COM-1510")


class ModelHub:
    """Records notify_model() calls in arrival order."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.model: list[tuple[str, dict[str, Any]]] = []

    def notify(self, event_type: str, data: dict[str, Any]) -> None:
        pass

    def notify_model(self, event_type: str, data: dict[str, Any]) -> None:
        with self._lock:
            self.model.append((event_type, dict(data)))

    def snapshot(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return list(self.model)


def _wait_for(predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    pytest.fail(f"condition not met within {timeout}s")


def test_stream_model_events_external_write_patch(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    hub = ModelHub()
    bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.05)
    bridge.start()
    try:
        storage.write_element(_make_element("MOD-001"))
        _wait_for(lambda: hub.snapshot())
        time.sleep(0.3)
    finally:
        bridge.stop()
    events = hub.snapshot()
    assert len(events) == 1
    kind, data = events[0]
    assert kind == "patch"
    assert isinstance(data["revision"], int)
    assert data["ops"] == [{"op": "upsert", "id": "MOD-001", "aspect": "modules"}]


def test_stream_model_events_methodology_reload(tmp_path: Path) -> None:
    _make_storage(tmp_path)
    hub = ModelHub()
    bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.05)
    bridge.start()
    try:
        JournalWriter(tmp_path).append("methodology/changed", {})
        events = _wait_for(lambda: hub.snapshot())
    finally:
        bridge.stop()
    kind, data = events[0]
    assert kind == "reload"
    assert data["reason"] == "methodology/changed"
    assert isinstance(data["revision"], int)


def test_stream_model_events_monotonic_concurrent_revisions(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    hub = ModelHub()
    bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.05)
    bridge.start()
    count = 12
    try:
        threads = [
            threading.Thread(
                target=storage.write_element, args=(_make_element(f"MOD-{i:03d}"),)
            )
            for i in range(1, count + 1)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        _wait_for(lambda: len(hub.snapshot()) >= count)
        time.sleep(0.3)
    finally:
        bridge.stop()
    revisions = [data["revision"] for _, data in hub.snapshot()]
    assert len(revisions) == count
    assert revisions == sorted(set(revisions))


@verifies("COM-1511")
def test_resume_model_events_stale_id_reload() -> None:
    """COM-1511.resume_model_events: a stale Last-Event-ID gets a single reload."""
    from src.mcp.sse import SseHub

    hub = SseHub()
    hub.HISTORY_LIMIT = 3
    hub._history = type(hub._history)(maxlen=3)
    for _ in range(6):
        hub.notify_model("patch", {"ops": []})
    # id 1 is older than the retained history (4..6): stale
    events = hub.replay_since("1")
    assert [e.event_type for e in events] == ["reload"]
    assert events[0].data["reason"] == "stale"
    # a fresh id still gets the missed deltas in order
    assert [e.event_id for e in hub.replay_since("4")] == [5, 6]
