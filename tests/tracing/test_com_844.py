import sys as _sys
import threading
import time
from pathlib import Path as _Path

import pytest

from src.tracing import implements, implements_module, verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import (
    _DELIVERY_BUDGET_S,
    _bare,
    _elapsed,
    _emit_delivery,
    _QueueRecorder,
    _store_project,
    _stored_journal_payloads,
)


@verifies("COM-844", note="with the store failing, a decorated operation that")
def test_op_event_store_error_operation_returns_reported_once(
    monkeypatch, tmp_path, capsys, _in_model
):
    """
    emits events returns its normal result, and the store error is reported
    once for repeated calls."""
    from src import tracing
    from src.journal import store

    project = _store_project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: "info")

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store, "connect", broken)
    monkeypatch.setattr(
        store, "connect_op_store", broken
    )  # op events have their own store (COM-1058)
    monkeypatch.setattr(store, "_error_reported", False)
    monkeypatch.setattr(tracing, "_dropped_tally", {})

    def body():
        tracing.emit_op_event("cache/miss", "info", "cache missed", operation="op")
        return 7

    try:
        op = tracing.implements("COM-9996.ok")(body)
        assert [op(), op(), op()] == [7, 7, 7]
        tracing._op_event_queue.join()
    finally:
        tracing._operation_registry.pop("COM-9996.ok", None)
    assert capsys.readouterr().err.count("event store failed: disk full") == 1


@verifies("COM-844", note="a delivery event the store refuses is queued as")
def test_delivery_event_retried_never_dropped(monkeypatch, tmp_path, _in_model):
    """
    deferred, stays readable, is retried by the writer and finally stored."""
    from src import tracing
    from src.journal import context

    (tmp_path / "project.yaml").write_text("key: test-project\n")
    attempts: list[dict] = []
    results = iter(
        [None, None, 1]
    )  # inline write, first writer try fail, second succeeds

    def fake_emit(event, payload, **f):
        attempts.append(dict(payload))
        return next(results)

    class _FakeWriter:
        def append(self, event, payload, **f):
            return fake_emit(event, payload, **f)

    import src.journal as journal_pkg

    monkeypatch.setattr(context, "emit", fake_emit)
    monkeypatch.setattr(journal_pkg, "get_journal", lambda *a, **k: _FakeWriter())
    recorder = _QueueRecorder()
    monkeypatch.setattr(tracing, "_op_event_queue", recorder)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    assert (
        tracing.emit_op_event(
            "delivery/x",
            "info",
            "m",
            {"a": 1},
            element_id="COM-844",
            delivery=True,
            operation="op",
            project_path=str(tmp_path),
        )
        is None
    )
    assert len(recorder.journal_writes) == 1  # queued, not dropped
    with pytest.raises(RuntimeError):
        recorder.journal_writes[0]()  # failed try is signalled so the writer retries
    recorder.journal_writes[0]()  # the retry stores it
    assert _bare(attempts[-1]) == {"a": 1, "deferred": True}


@verifies("COM-844", note="(AC-2), REQ-088: a delivery emit on a locked store")
def test_delivery_emit_on_locked_store_returns_within_250ms_and_is_readable_after_release(
    _write_locked_project,
):
    """
    returns within 250 ms, the engine sweep completes meanwhile, and the event
    is stored once the lock is released."""
    import threading

    from src import tracing
    from src.journal import get_journal

    project, release = _write_locked_project
    get_journal(project)  # resolved up front: the budget is for the store wait only
    took, result = _elapsed(
        lambda: _emit_delivery(project, "delivery/locked", {"task": "T-1"})
    )
    assert result is None
    assert took < _DELIVERY_BUDGET_S

    # The engine sweep keeps completing under the lock.
    def sweep():
        for i in range(3):
            tracing.get_trace("COM-844", project_path=project)
            _emit_delivery(project, "delivery/sweep", {"i": i})

    thread = threading.Thread(target=sweep)
    thread.start()
    thread.join(timeout=3)
    assert not thread.is_alive()

    release()
    tracing._op_event_queue.join()
    assert _stored_journal_payloads(project, "delivery/locked") == [
        {"task": "T-1", "deferred": True}
    ]
    assert [p["i"] for p in _stored_journal_payloads(project, "delivery/sweep")] == [
        0,
        1,
        2,
    ]


@verifies("COM-844", "COM-2689", note="(AC-3), COM-897: a deferred delivery event.")
def test_deferred_delivery_event_marked_and_read_by_own_process(_write_locked_project):
    """
    locked store carries deferred: true and a journal read in this process
    includes it before the lock is released; the writing thread's read waits
    for its own event; afterwards it is read exactly once."""
    from concurrent.futures import ThreadPoolExecutor

    from src import tracing
    from src.journal.reader import JournalReader

    project, release = _write_locked_project
    _emit_delivery(project, "delivery/deferred", {"task": "T-2"})

    def read():
        return list(JournalReader(project).iter_events(kinds=["delivery/deferred"]))

    # Another thread does not wait for this thread's queued event (COM-2689).
    with ThreadPoolExecutor(max_workers=1) as pool:
        before = pool.submit(read).result(timeout=4)
    assert [_bare(e.payload) for e in before] == [{"task": "T-2", "deferred": True}]
    assert _stored_journal_payloads(project, "delivery/deferred") == []  # still queued

    unlock = threading.Timer(0.5, release)
    unlock.start()
    own = read()  # returns once the writer has stored this thread's event
    unlock.join()
    assert [_bare(e.payload) for e in own] == [{"task": "T-2", "deferred": True}]
    tracing._op_event_queue.join()
    after = list(JournalReader(project).iter_events(kinds=["delivery/deferred"]))
    assert [_bare(e.payload) for e in after] == [{"task": "T-2", "deferred": True}]
    assert _stored_journal_payloads(project, "delivery/deferred") == [
        {"task": "T-2", "deferred": True}
    ]


@verifies("COM-844", note="(AC-4): with the store locked past the writer's")
def test_delivery_event_retried_never_dropped_on_locked_store(
    _write_locked_project, monkeypatch, caplog, _writer_retry_boundary
):
    """
    busy wait, a delivery=True event, an event journalled the way the engine's
    _journal_rule does and a task queue event (task/claimed) are each queued,
    retried by the writer and stored after release, none dropped; the log
    line names the kind, seq or run and the outcome."""
    import logging
    import re

    from src import tracing
    from src.journal import store

    project, release = _write_locked_project
    monkeypatch.setattr(tracing, "_process_project", project.resolve())
    from src.journal import get_journal

    (project / "project.yaml").write_text("key: test-project\n")
    get_journal(project)  # resolved up front, as the delivery tests do
    assert store._BUSY_TIMEOUT_S >= 5  # the writer's busy_timeout
    assert tracing._OP_EVENT_BACKOFF_MAX_S == 30
    # Shortened here so the writer's tries fail and back off within the test.
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 0.2)
    monkeypatch.setattr(tracing, "_OP_EVENT_RETRY_S", 0.1)
    monkeypatch.setattr(store, "_dropped_kinds", set())

    def emit(kind, payload, operation, **fields):
        tracing.emit_op_event(
            kind,
            "info",
            kind,
            payload,
            element_id="COM-844",
            operation=operation,
            delivery=True,
            project_path=str(project),
            **fields,
        )

    with caplog.at_level(logging.WARNING, logger="src.tracing"):
        emit("delivery/retried", {"task": "T-1"}, "op", run_id="run-435")
        emit(
            "engine/reconciliation",
            {"rule": "E1", "action": "reconcile", "element_ids": ["COM-1"]},
            "engine/rule",
            elements=["COM-1"],
        )
        emit("task/claimed", {"task_id": "T-1", "agent": "coding"}, "task/claimed")
        time.sleep(0.6)  # the lock outlasts the writer's first tries
        release()
        tracing._op_event_queue.join()

    assert _stored_journal_payloads(project, "delivery/retried") == [
        {"task": "T-1", "deferred": True}
    ]
    assert [
        p["rule"] for p in _stored_journal_payloads(project, "engine/reconciliation")
    ] == ["E1"]
    assert [
        p["task_id"] for p in _stored_journal_payloads(project, "task/claimed")
    ] == ["T-1"]
    lines = [
        r.getMessage() for r in caplog.records if "event write failed" in r.getMessage()
    ]
    assert any("kind=delivery/retried" in m and "outcome=retrying" in m for m in lines)
    written = [m for m in lines if "outcome=written after retry" in m]
    assert len(written) == 1
    assert "kind=delivery/retried" in written[0] and "run=run-435" in written[0]
    assert re.search(r"seq=\d+", written[0])
    assert not any("outcome=dropped" in m for m in lines)


@verifies("COM-844", note="spilled events are stored in order, each line leaves")
def test_journal_spill_drain_in_order(tmp_path):
    """
    the spill file only after it is stored, and a second drain stores no duplicates."""
    from src.journal import store
    from src.journal.models import JournalEvent, now_ts

    for i in range(3):
        store.spill_event(
            tmp_path,
            JournalEvent(seq=1, ts=now_ts(), kind="task/done", payload={"n": i}),
        )
    path = store.spill_path(tmp_path)
    assert path.parent == tmp_path / "runtime" / "journal_spill"
    assert len(path.read_text().splitlines()) == 3

    assert store.drain_journal_spill(tmp_path) == 3
    assert not path.exists() or path.read_text() == ""
    assert store.drain_journal_spill(tmp_path) == 0
    stored = store.load_events(tmp_path)
    assert [e.payload["n"] for e in stored] == [0, 1, 2]
    assert [e.seq for e in stored] == [1, 2, 3]


@verifies(
    "COM-844", note="a failed journal write logs 'written after retry' or 'spilled'."
)
def test_failed_write_log_outcome_never_dropped(
    _write_locked_project, monkeypatch, _in_model, caplog, _writer_retry_boundary
):
    """"""
    import logging

    from src import tracing
    from src.journal import get_journal, store

    project, release = _write_locked_project
    monkeypatch.setattr(tracing, "_process_project", project.resolve())
    (project / "project.yaml").write_text("key: test-project\n")
    get_journal(project)
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 0.1)
    monkeypatch.setattr(tracing, "_OP_EVENT_RETRY_S", 0.05)
    with caplog.at_level(logging.WARNING):
        tracing.emit_op_event(
            "agent/heartbeat",
            "info",
            "hb",
            {},
            element_id="COM-844",
            operation="hb",
            telemetry=True,
            project_path=str(project),
        )
        time.sleep(0.4)
        release()
        tracing._op_event_queue.join()
    outcomes = [
        r.getMessage().rsplit("outcome=", 1)[-1].split()[0]
        for r in caplog.records
        if "outcome=" in r.getMessage()
    ]
    assert "dropped" not in outcomes
    assert outcomes[-1] in ("written", "spilled")
