""""""

from src.journal.models import JournalEvent
from src.journal.service_share import service_event_report
from src.tracing import implements_module

implements_module("REQ-074", note="service-event share check.")


def _ev(seq, kind, ts="2026-10-03T10:00:00.000Z", run_id=None, **payload):
    return JournalEvent(seq=seq, ts=ts, kind=kind, run_id=run_id, payload=payload)


def test_ok_when_rare():
    evs = [_ev(i, "run/start") for i in range(1, 20)]
    evs += [_ev(20, "agent/heartbeat", pid=1), _ev(21, "llm/role-fallback", run_id="r")]
    assert service_event_report(evs)["ok"]


def test_fails_on_duplicate_heartbeat_and_share():
    evs = [_ev(1, "agent/heartbeat", pid=1), _ev(2, "agent/heartbeat", pid=1)]
    rep = service_event_report(evs)
    assert rep["max_heartbeat_per_minute_per_process"] == 2 and not rep["ok"]
