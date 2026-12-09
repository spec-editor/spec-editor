"""COM-2689: a journal read waits only for its own thread's queued events."""

import threading
import time

import pytest

from src.journal import store
from src.journal.models import JournalEvent, now_ts
from src.tracing import verifies


def _event() -> JournalEvent:
    return JournalEvent(seq=1, ts=now_ts(), kind="test/wait", elements=[], payload={})


def test_wait_ignores_other_threads_events(tmp_path):
    other = _event()
    t = threading.Thread(target=store.add_pending, args=(tmp_path, other))
    t.start()
    t.join()
    start = time.monotonic()
    store.wait_for_own_events(tmp_path, timeout=5)
    assert time.monotonic() - start < 1
    store.discard_pending(tmp_path, other)


def test_wait_returns_when_own_event_is_stored(tmp_path):
    own = _event()
    store.add_pending(tmp_path, own)
    threading.Timer(0.05, store.discard_pending, args=(tmp_path, own)).start()
    start = time.monotonic()
    store.wait_for_own_events(tmp_path, timeout=5)
    assert 0.03 < time.monotonic() - start < 2
    assert not store._pending.get(store._pending_key(tmp_path))


@verifies("COM-2689", "COM-897", note="the read resumes on the writer's signal.")
def test_load_waits_for_own_durable_write_without_polling(tmp_path, monkeypatch):
    """"""
    own = _event()
    store.add_pending(tmp_path, own)
    waiting = threading.Event()
    condition_wait = store._pending_changed.wait
    waits = []

    def wait(timeout=None):
        waits.append(timeout)
        waiting.set()
        return condition_wait(timeout)

    monkeypatch.setattr(store._pending_changed, "wait", wait)
    errors = []

    def write():
        try:
            assert waiting.wait(5)
            store.append_event(tmp_path, own)
        except BaseException as exc:
            errors.append(exc)
        finally:
            store.discard_pending(tmp_path, own)

    writer = threading.Thread(target=write)
    writer.start()
    try:
        events = store.load_events(tmp_path)
    finally:
        writer.join(5)
    assert not writer.is_alive() and not errors
    assert waits == [None]
    assert [e.kind for e in events] == [own.kind]
    assert not store._pending.get(store._pending_key(tmp_path))


@verifies("COM-2689", note="neither telemetry nor operation records delay reads.")
def test_load_ignores_telemetry_and_operation_queue(tmp_path, monkeypatch):
    """"""
    import queue

    from src import tracing

    queued = queue.Queue()
    with monkeypatch.context() as patch:
        patch.setattr(tracing, "_op_event_queue", queued)
        patch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
        patch.setattr(
            tracing,
            "drain_op_events",
            lambda *a, **k: pytest.fail("drained operation queue"),
        )
        patch.setattr(
            store._pending_changed,
            "wait",
            lambda *a, **k: pytest.fail("waited for telemetry"),
        )
        tracing._write_delivery_event(
            "test/telemetry",
            {},
            {"project_path": tmp_path, "telemetry": True, "batched": True},
        )
        queued.put((tmp_path, {"event": "test/operation"}))
        try:
            assert [e.kind for e in store.load_events(tmp_path)] == ["test/telemetry"]
            assert queued.qsize() == 2
        finally:
            for event in list(store._pending.get(store._pending_key(tmp_path), ())):
                store.discard_pending(tmp_path, event)


@verifies("COM-2689", note="a bounded barrier cannot claim an unfinished write.")
def test_explicit_barrier_timeout_does_not_silently_allow_read(tmp_path):
    """"""
    own = _event()
    store.add_pending(tmp_path, own)
    try:
        with pytest.raises(TimeoutError, match="own journal events"):
            store.wait_for_own_events(tmp_path, timeout=0)
    finally:
        store.discard_pending(tmp_path, own)


@verifies("COM-2689", note="the native adapter never drains operation events.")
def test_native_load_uses_own_barrier(tmp_path, monkeypatch):
    """"""
    import importlib.util
    from pathlib import Path

    from src import tracing

    pytest.importorskip("spec_editor_core_bridge")
    # Exercise the edited adapter, independently of the installed wheel's revision.
    source = (
        Path(__file__).resolve().parents[1]
        / "crates/se-core-py/python/spec_editor_core_bridge/journal.py"
    )
    spec = importlib.util.spec_from_file_location(
        "spec_editor_core_bridge._journal_barrier_test", source
    )
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)
    waited = []
    with monkeypatch.context() as patch:
        patch.setattr(store, "wait_for_own_events", waited.append)
        patch.setattr(native, "_query", lambda *a, **k: [])
        patch.setattr(
            tracing,
            "drain_op_events",
            lambda *a, **k: pytest.fail("drained operation queue"),
        )
        assert native.load_events(tmp_path) == []
    assert waited == [tmp_path]


@verifies(
    "COM-2689", note="a project without project.yaml never stalls wait_for_own_events."
)
def test_missing_project_manifest_does_not_stall_wait_for_own_events(tmp_path):
    from src import tracing

    bare = tmp_path / "bare"
    bare.mkdir()
    tracing._write_delivery_event(
        "element/changed",
        {"element_id": "MOD-001", "action": "updated"},
        {"project_path": str(bare), "delivery": True},
    )
    start = time.monotonic()
    store.wait_for_own_events(bare, timeout=2)
    assert time.monotonic() - start < 0.5
    assert not store._pending.get(store._pending_key(bare))
