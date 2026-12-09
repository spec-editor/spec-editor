""""""

from src.journal import store
from src.tracing import implements_module

implements_module("COM-1410", note="run_housekeeping runs only in the store owner.")


def test_run_housekeeping_not_store_owner_skips(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda kind, *a, **k: events.append(kind)
    )
    ran = []
    assert store.run_housekeeping(tmp_path, [lambda: ran.append(1)]) is False
    assert ran == [] and events == ["housekeeping/skipped"]


def test_run_housekeeping_store_owner_runs(tmp_path):
    store.take_store_ownership(tmp_path)
    ran = []
    assert store.run_housekeeping(tmp_path, [lambda: ran.append(1)]) is True
    assert ran == [1]
