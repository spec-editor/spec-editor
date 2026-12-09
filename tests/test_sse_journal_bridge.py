"""Tests for JournalSseBridge — journal-tailing daemon thread -> SSE hub.

Builds a temp project the same way tests/test_mcp_server.py's
`_make_storage` does, writes through the storage adapter (never through
MCP — the whole point of the bridge is to catch writes that don't go
through write_element/delete_element's own direct SSE notify), and
asserts the bridge picks the resulting journal events up on its own.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from src.mcp.sse_journal import JournalSseBridge, _small_payload
from src.storage.adapter import StorageAdapter

_POLL_TIMEOUT_SECONDS = 3.0


def _make_storage(tmp_path: Path) -> StorageAdapter:
    """Create a minimal FilesystemStorage with methodology.yaml (mirrors
    tests/test_mcp_server.py's helper of the same name)."""
    from src.storage.filesystem import FilesystemStorage

    (tmp_path / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    # A project without project.yaml drops every journal event, and one whose
    # key differs from the bound process project has its element writes refused
    # by guard_journal_owner; nested projects share the bound project's key.
    manifest = tmp_path / "project.yaml"
    if not manifest.exists():
        manifest.write_text("key: t\n", encoding="utf-8")
    return FilesystemStorage(tmp_path)


class FakeHub:
    """Records every notify() call, thread-safe (the bridge calls it from
    its own background thread while the test reads concurrently)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def notify(self, event_type: str, data: dict[str, Any]) -> None:
        with self._lock:
            self.calls.append((event_type, dict(data)))

    def notify_model(self, event_type: str, data: dict[str, Any]) -> None:
        """Record a revisioned model event of the hub contract (COM-1510)."""
        with self._lock:
            self.calls.append((f"model:{event_type}", dict(data)))

    def snapshot(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return list(self.calls)


def _wait_for(
    predicate, timeout: float = _POLL_TIMEOUT_SECONDS, interval: float = 0.05
):
    """Poll ``predicate()`` until truthy or ``timeout`` elapses; returns the
    truthy value, or fails the test."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    pytest.fail(f"condition not met within {timeout}s")


def _find_call(hub: FakeHub, event_type: str, **match: Any):
    """The data dict of the first ``hub`` call of ``event_type`` whose
    fields match ``match``, or ``None``."""
    for etype, data in hub.snapshot():
        if etype != event_type:
            continue
        if all(data.get(key) == value for key, value in match.items()):
            return data
    return None


def _make_element(element_id: str = "MOD-001"):
    from src.storage.models import Element, ElementStatus

    # Title is unique per id (not a shared constant) — write_element()
    # dedupes same-titled elements within the same aspect by default, which
    # would silently merge distinct ids written through the same storage
    # instance into one another instead of creating separate elements.
    return Element(
        id=element_id,
        aspect="modules",
        element_type="module",
        title=f"Test Module {element_id}",
        content="Test content",
        status=ElementStatus.DRAFT,
    )


class TestJournalSseBridgeElementWrites:
    def test_element_write_produces_element_updated_and_journal_event(
        self, tmp_path: Path
    ):
        storage = _make_storage(tmp_path)
        hub = FakeHub()
        bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
        bridge.start()
        try:
            storage.write_element(_make_element("MOD-001"))

            element_updated = _wait_for(
                lambda: _find_call(hub, "element_updated", elementId="MOD-001")
            )
            # "changed" is the kind suffix of "element/changed" (see
            # JournalSseBridge._publish) — payload["action"] is "created".
            assert element_updated["action"] == "changed"
            assert element_updated["aspect"] == "modules"
            assert element_updated["source"] == "journal"
            assert isinstance(element_updated["seq"], int)

            journal_event = _wait_for(
                lambda: _find_call(hub, "journal_event", kind="element/changed")
            )
            assert journal_event["elements"] == ["MOD-001"]
            assert journal_event["payload"]["action"] == "created"
            assert journal_event["payload"]["aspect"] == "modules"
        finally:
            bridge.stop()

    def test_stop_ends_the_thread(self, tmp_path: Path):
        _make_storage(tmp_path)
        hub = FakeHub()
        bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
        bridge.start()
        assert bridge.is_running()
        bridge.stop()
        assert not bridge.is_running()

    def test_does_not_replay_history(self, tmp_path: Path):
        """Events written before start() must never be emitted (no replay)."""
        storage = _make_storage(tmp_path)
        storage.write_element(_make_element("MOD-PRE"))

        hub = FakeHub()
        bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
        bridge.start()
        try:
            # Give it a few poll ticks — long enough that, if it *were*
            # going to replay history, it would have by now.
            time.sleep(0.5)
            assert _find_call(hub, "element_updated", elementId="MOD-PRE") is None

            # A write made *after* start() is still picked up normally.
            storage.write_element(_make_element("MOD-POST"))
            _wait_for(lambda: _find_call(hub, "element_updated", elementId="MOD-POST"))
        finally:
            bridge.stop()

    def test_survives_missing_journal_directory(self, tmp_path: Path):
        """A project with no journal/ directory yet must not crash the bridge."""
        _make_storage(tmp_path)
        assert not (tmp_path / "journal").exists()
        hub = FakeHub()
        bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
        bridge.start()
        try:
            time.sleep(0.3)
            assert bridge.is_running()
            assert hub.snapshot() == []
        finally:
            bridge.stop()


class TestJournalSseBridgeGenericEvents:
    def test_gate_decision_event_produces_journal_event_with_small_payload(
        self, tmp_path: Path
    ):
        from src.journal.writer import JournalWriter

        _make_storage(tmp_path)
        hub = FakeHub()
        bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
        bridge.start()
        try:
            writer = JournalWriter(tmp_path)
            writer.append(
                "gate/decision",
                {
                    "gate": "phase-review",
                    "decision": "approved",
                    "score": 92,
                    "confidence": 0.87,
                    "auto": True,
                    "notes": "n" * 500,  # must be truncated
                    "extra_list": ["dropped", "not scalar"],
                    "extra_dict": {"dropped": True},
                },
                agent="reviewer-1",
                run_id="run-123",
                elements=["MOD-001"],
            )

            journal_event = _wait_for(
                lambda: _find_call(hub, "journal_event", kind="gate/decision")
            )
            assert journal_event["agent"] == "reviewer-1"
            assert journal_event["run_id"] == "run-123"
            assert journal_event["elements"] == ["MOD-001"]
            payload = journal_event["payload"]
            assert payload["gate"] == "phase-review"
            assert payload["decision"] == "approved"
            assert payload["score"] == 92
            assert payload["auto"] is True
            assert len(payload["notes"]) == 200
            assert "extra_list" not in payload
            assert "extra_dict" not in payload

            # A gate/decision event carries no `elements`-scoped element/*
            # kind, so it must never produce an element_updated.
            assert not any(etype == "element_updated" for etype, _ in hub.snapshot())
        finally:
            bridge.stop()

    def test_non_element_event_without_elements_still_emits_journal_event(
        self, tmp_path: Path
    ):
        from src.journal.writer import JournalWriter

        _make_storage(tmp_path)
        hub = FakeHub()
        bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
        bridge.start()
        try:
            writer = JournalWriter(tmp_path)
            writer.append("agent/heartbeat", {"status": "alive"}, agent="worker-1")

            journal_event = _wait_for(
                lambda: _find_call(hub, "journal_event", kind="agent/heartbeat")
            )
            assert journal_event["agent"] == "worker-1"
            assert journal_event["elements"] == []
        finally:
            bridge.stop()


def test_switch_project_restarts_against_the_new_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from src import tracing

    def bind(project: Path) -> None:
        # Element events are journaled into the process project.
        tracing.drain_op_events()
        monkeypatch.setattr(tracing, "_process_project", project.resolve())

    project_a = tmp_path / "a"
    project_b = tmp_path / "b"
    project_a.mkdir()
    project_b.mkdir()
    storage_a = _make_storage(project_a)
    storage_b = _make_storage(project_b)

    hub = FakeHub()
    bridge = JournalSseBridge(project_a, hub, poll_interval=0.1)
    bridge.start()
    bind(project_a)
    try:
        storage_a.write_element(_make_element("A-001"))
        _wait_for(lambda: _find_call(hub, "element_updated", elementId="A-001"))

        bridge.switch_project(project_b)
        assert bridge.is_running()

        # A further write to project A must no longer be picked up ...
        storage_a.write_element(_make_element("A-002"))
        tracing.drain_op_events()
        # ... while a write to project B now is.
        bind(project_b)
        storage_b.write_element(_make_element("B-001"))
        _wait_for(lambda: _find_call(hub, "element_updated", elementId="B-001"))
        time.sleep(0.3)
        assert _find_call(hub, "element_updated", elementId="A-002") is None
    finally:
        bridge.stop()


class TestSmallPayloadHelper:
    def test_keeps_only_scalars_caps_keys_and_truncates_strings(self):
        payload = {f"k{i}": i for i in range(20)}
        payload["s"] = "x" * 500
        payload["nested"] = {"a": 1}
        payload["lst"] = [1, 2, 3]
        payload["flag"] = False

        small = _small_payload(payload)

        assert len(small) <= 12
        assert "nested" not in small
        assert "lst" not in small
        if "s" in small:
            assert len(small["s"]) == 200
