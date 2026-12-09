"""Inbox, gate and projection changes reach the web UI over SSE, not polling."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.journal.writer import JournalWriter
from src.mcp.sse_journal import JournalSseBridge
from src.tracing import implements_module
from tests.test_sse_journal_bridge import FakeHub, _find_call, _make_storage, _wait_for

implements_module("COM-941")


@pytest.mark.parametrize(
    "kind",
    ["question/asked", "gate/requested", "gate/decision", "projection/updated"],
)
def test_push_ui_updates_journal_event_per_inbox_gate_projection_kind(
    tmp_path: Path, kind: str
):
    _make_storage(tmp_path)
    hub = FakeHub()
    bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
    bridge.start()
    try:
        JournalWriter(tmp_path).append(kind, {"id": "X-1"}, agent="a-1")
        event = _wait_for(lambda: _find_call(hub, "journal_event", kind=kind))
        assert event["payload"]["id"] == "X-1"
    finally:
        bridge.stop()


def test_push_ui_updates_no_replay_of_history(tmp_path: Path):
    _make_storage(tmp_path)
    JournalWriter(tmp_path).append("gate/decision", {"id": "OLD"})
    hub = FakeHub()
    bridge = JournalSseBridge(tmp_path, hub, poll_interval=0.1)
    bridge.start()
    try:
        JournalWriter(tmp_path).append("gate/decision", {"id": "NEW"})
        _wait_for(lambda: _find_call(hub, "journal_event", kind="gate/decision"))
        assert all(
            d["payload"]["id"] == "NEW"
            for t, d in hub.snapshot()
            if t == "journal_event"
        )
    finally:
        bridge.stop()
