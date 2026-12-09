"""load_events applies the kinds filter in SQL: rows of other kinds are never decoded."""

from unittest import mock

from src.journal import store
from src.journal.models import JournalEvent


def test_load_events_kinds_filter_in_sql(tmp_path):
    for kind in ("a/one", "b/two", "a/one", "c/three"):
        store.append_event(
            tmp_path, JournalEvent(seq=1, kind=kind, ts="2026-01-01T00:00:00Z")
        )
    real = store.json.loads
    decoded: list[str] = []

    def spy(data, *a, **k):
        decoded.append(data)
        return real(data, *a, **k)

    with mock.patch.object(store.json, "loads", spy):
        events = store.load_events(tmp_path, kinds=["a/one"])
        dicts = store.load_events(tmp_path, kinds=["a/one"], as_dicts=True)
    assert [e.kind for e in events] == ["a/one", "a/one"]
    assert all(isinstance(d, dict) and d["kind"] == "a/one" for d in dicts)
    assert (
        len(decoded) == 4
    )  # two reads x two matching rows; b/two and c/three never decoded
