"""COM-1409: events read back from the journal store are not re-validated."""

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from src.journal import models, store
from src.journal.models import JournalEvent
from src.tracing import verifies


def _event(n: int) -> JournalEvent:
    return JournalEvent(
        seq=1, ts=f"2026-10-14T10:00:{n:02d}.000Z", kind="test/read", payload={"n": n}
    )


@verifies("COM-1409")
def test_load_events_no_revalidate_on_read(tmp_path, monkeypatch):
    """"""
    for n in range(3):
        store._append_event(tmp_path, _event(n))
    calls: list[object] = []

    def counting_dumps(value, *args, **kwargs):
        calls.append(value)
        return json.dumps(value, *args, **kwargs)

    monkeypatch.setattr(
        models, "json", SimpleNamespace(dumps=counting_dumps, loads=json.loads)
    )
    events = store.load_events(tmp_path, kinds=["test/read"])
    assert [e.payload["n"] for e in events] == [0, 1, 2]
    assert calls == []  # the payload JSON check never ran on read

    # the check still runs on write: a non-JSON payload is refused
    with pytest.raises(ValidationError):
        JournalEvent(
            seq=1,
            ts="2026-10-14T10:00:09.000Z",
            kind="test/read",
            payload={"x": object()},
        )
    assert calls


@verifies("COM-1409")
def test_load_events_returns_dicts_for_model_free_fold(tmp_path):
    """"""
    for n in range(3):
        store._append_event(tmp_path, _event(n))
    rows = store.load_events(tmp_path, kinds=["test/read"], as_dicts=True)
    assert all(type(r) is dict for r in rows)
    assert [r["payload"]["n"] for r in rows] == [0, 1, 2]
    models_ = store.load_events(tmp_path, kinds=["test/read"])
    assert [m.model_dump(mode="json") for m in models_] == rows
