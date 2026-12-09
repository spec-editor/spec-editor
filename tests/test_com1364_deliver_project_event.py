""""""

from __future__ import annotations

import json

from src.mcp.sse import SseConnection, SseHub
from src.mcp.sse_journal import JournalSseBridge
from src.tracing import implements_module

implements_module("COM-1364.deliver_project_event")


def _data(raw: bytes) -> dict:
    line = [x for x in raw.decode().splitlines() if x.startswith("data: ")][0]
    return json.loads(line[6:])


def test_deliver_project_event_stamps_key_and_isolates_projects():
    hub_a, hub_b = SseHub("proj-a"), SseHub("proj-b")
    sub_a, sub_b = SseConnection("proj-a"), SseConnection("proj-b")
    hub_a.add_connection(sub_a)
    hub_b.add_connection(sub_b)
    hub_a.notify("element_updated", {"elementId": "X-1"})
    assert _data(sub_a.read(0.1))["project"] == "proj-a"
    assert sub_b.read(0.1).startswith(b": keepalive")


def test_deliver_project_event_foreign_subscriber_on_shared_hub():
    hub = SseHub("proj-a")
    foreign = SseConnection("proj-b")
    hub.add_connection(foreign)
    hub.notify("journal_event", {"seq": 1})
    assert foreign.read(0.1).startswith(b": keepalive")


def test_deliver_project_event_journal_events_carry_key(tmp_path):
    hub_a, hub_b = SseHub("proj-a"), SseHub("proj-b")
    sub_a, sub_b = SseConnection("proj-a"), SseConnection("proj-b")
    hub_a.add_connection(sub_a)
    hub_b.add_connection(sub_b)
    from src.journal.reader import JournalEvent  # noqa: F401

    bridge = JournalSseBridge(tmp_path, hub_a)

    class Ev:
        kind, seq, ts, elements, agent, run_id, payload = "x/y", 1, "t", [], "", "", {}

    bridge._publish(Ev())
    assert _data(sub_a.read(0.1))["project"] == "proj-a"
    assert sub_b.read(0.1).startswith(b": keepalive")
