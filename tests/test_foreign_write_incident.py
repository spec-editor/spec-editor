""""""

from datetime import UTC, datetime, timedelta

from src.agents.operator_on_duty import report_foreign_writes
from src.journal.models import JournalEvent
from src.tracing import implements_module

implements_module(
    "COM-1597",
    note="Ops raises one incident on 100 blob-less element/changed in 15 minutes.",
)


def _events(
    n: int, step_s: float, start: str = "2026-10-18T18:00:00+00:00"
) -> list[JournalEvent]:
    t0 = datetime.fromisoformat(start)
    return [
        JournalEvent(
            seq=i + 1,
            ts=(t0 + timedelta(seconds=i * step_s))
            .astimezone(UTC)
            .strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            kind="element/changed",
            payload={
                "element_id": f"COM-{i}",
                "action": "updated",
                "copy": "green",
                "pid": 4242,
                "after_hash": f"{i:064x}",
            },
        )
        for i in range(n)
    ]


def _run(events):
    incidents, records = [], []
    raised = report_foreign_writes(
        events, lambda _h: False, incidents.append, lambda k, p: records.append((k, p))
    )
    return raised, incidents, records


def test_foreign_write_incident_burst_names_writer():
    raised, incidents, records = _run(_events(100, 5))
    assert raised and len(incidents) == 1
    assert "pid 4242" in incidents[0] and "copy green" in incidents[0]
    assert records == [("ops/foreign-writes", {"count": 100})]


def test_foreign_write_incident_99_raise_none():
    raised, incidents, _ = _run(_events(99, 5))
    assert not raised and incidents == []


def test_foreign_write_incident_spread_over_window_raises_none():
    raised, incidents, _ = _run(_events(100, 60))
    assert not raised and incidents == []


def test_foreign_write_incident_fixture_reports_daily_count():
    events = _events(130, 3, start="2026-10-18T18:10:00+00:00")
    raised, incidents, records = _run(events)
    assert raised and len(incidents) == 1 and "pid 4242" in incidents[0]
    assert records == [("ops/foreign-writes", {"count": 130})]
