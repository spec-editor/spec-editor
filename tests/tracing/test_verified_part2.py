import sys as _sys
import time
from pathlib import Path
from pathlib import Path as _Path

import pytest
from test_verified_part3 import (
    test_storage_ops_off_by_default as _ref_test_storage_ops_off_by_default,
)

from src.tracing import verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import (
    _IDLE_WRITES,
    _LOCKED_BUDGET_S,
    _REPO_ROOT,
    _REPORT_AT_EXIT,
    _assert_clean_exit,
    _assert_journal_not_delayed,
    _bare,
    _elapsed,
    _exit_env,
    _literal_event_kinds,
    _op_event_counts,
    _own_op_rows,
    _own_records,
    _QueueRecorder,
    _record_admitted,
    _run_judged_op_burst,
    _store_project,
    _stored_messages,
    _tables,
)


@verifies("COM-842.append_op_event", note="a decorated function at effective")
def test_op_event_stored_in_project_event_store(monkeypatch, tmp_path, _in_model):
    """
    level info leaves one record in runtime/op_events.db with level, message,
    element id, operation, run/span ids and host; runtime/events.db gets no
    op_events row."""
    import json
    import sqlite3

    from src import tracing
    from src.journal import store

    project = _store_project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    monkeypatch.delenv("SPEC_EDITOR_HOST", raising=False)
    tracing._op_stand_hosts.pop(str(project), None)
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: "info")

    def body():
        tracing.emit_op_event(
            "cache/miss", "info", "cache missed", {"key": "k"}, operation="op"
        )
        return 5

    try:
        assert tracing.implements("COM-9996.ok")(body)() == 5
    finally:
        tracing._operation_registry.pop("COM-9996.ok", None)
    tracing._op_event_queue.join()

    conn = sqlite3.connect(store.op_db_path(project))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        f"SELECT {', '.join(store.OP_EVENT_FIELDS)} FROM op_events"
    ).fetchall()
    conn.close()
    assert len(rows) == 2  # cache/miss + the always-recorded op/finished
    row = next(r for r in rows if r["event"] == "cache/miss")
    # COM-547: an explicitly passed operation is recorded; the marker's fills only a missing one.
    assert (row["element_id"], row["operation"], row["event"]) == (
        "COM-9996",
        "ok",
        "cache/miss",
    )
    assert (row["level"], row["message"]) == ("info", "cache missed")
    assert row["run_id"] and row["span_id"]
    assert row["host"] == "HOST-local"
    assert row["ts"] and _bare(json.loads(row["payload"])) == {"key": "k"}
    store.connect(project).close()
    assert "op_events" not in _tables(store.db_path(project))


@verifies("COM-842.append_op_event", note="a store failure is reported once")
def test_op_event_store_failure_reported_once_operation_returns(
    monkeypatch, tmp_path, capsys
):
    """
    and never reaches the operation."""
    from src.journal import store

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store, "connect_op_store", broken)
    monkeypatch.setattr(store, "_error_reported", False)
    record = {
        "element_id": "COM-9996",
        "operation": "op",
        "event": "e",
        "level": "info",
        "message": "m",
    }
    store.append_op_event(tmp_path, record)
    store.append_op_event(tmp_path, record)
    assert capsys.readouterr().err.count("event store failed: disk full") == 1


@verifies("COM-842.append_op_event", note="an event with an empty operation")
def test_append_op_event_refuses_empty_operation(tmp_path):
    """
    raises an error and adds no row to op_events."""
    import sqlite3

    from src.journal import store

    _store_project(tmp_path)
    # the store exists, so "no row" is checked, not "no db"
    store.connect_op_store(tmp_path).close()
    for operation in (None, ""):
        record = {
            "element_id": "COM-9996",
            "operation": operation,
            "event": "e",
            "level": "info",
            "message": "m",
        }
        with pytest.raises(ValueError, match="operation"):
            store.append_op_event(tmp_path, record)

    conn = sqlite3.connect(store.op_db_path(tmp_path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM op_events").fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.perf
@verifies("COM-842.append_op_event", note="a burst of 100k op events lands in")
def test_op_burst_lands_in_own_store_without_delaying_journal(
    monkeypatch, tmp_path, _in_model
):
    """
    runtime/op_events.db only, written in batches by one background thread, and
    delays no journal write by more than 100 ms."""
    import sqlite3
    import threading

    from src.journal import store

    project, burst, delays, batches, baseline = _run_judged_op_burst(
        monkeypatch, tmp_path
    )

    _assert_journal_not_delayed(delays, baseline)
    writers = {ident for ident, _ in batches}
    assert len(writers) == 1 and threading.get_ident() not in writers
    assert len(batches) < burst and sum(size for _, size in batches) == burst
    assert _own_op_rows(project) == burst
    assert "op_events" not in _tables(store.db_path(project))
    conn = sqlite3.connect(store.db_path(project))
    # The warm-up event and the idle baseline writes precede the burst.
    assert (
        conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0]
        == len(delays) + _IDLE_WRITES + 1
    )
    conn.close()


@pytest.mark.perf
@verifies("COM-842.append_op_event", note="while runtime/op_events.db is")
def test_op_burst_on_stalled_store_loses_only_op_events(
    monkeypatch, tmp_path, _in_model, _writer_retry_boundary
):
    """
    stalled a journal event is still written, only op events are lost, and the
    writer tries each batch once instead of retrying the locked store without end."""
    import queue
    import sqlite3

    from src import tracing
    from src.journal import store
    from src.journal.models import JournalEvent, now_ts

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(store, "_error_reported", False)
    monkeypatch.setattr(store, "_dropped_kinds", set())
    monkeypatch.setattr(store, "_dropped_ts", [])
    monkeypatch.setattr(tracing, "_dropped_tally", {})
    monkeypatch.setattr(tracing, "_OP_EVENT_RATE_CAP", 1000)
    monkeypatch.setattr(tracing, "_rate_window", [0.0, 0, False])
    monkeypatch.setattr(tracing, "_op_event_queue", queue.Queue())
    monkeypatch.setattr(tracing, "_op_event_writer", None)
    attempts: list[tuple[int, int]] = []  # (own records, batch size)
    real_append = store.append_op_events

    def recording_append(project, records):
        attempts.append((_own_records(records), len(records)))
        real_append(project, records)

    monkeypatch.setattr(store, "append_op_events", recording_append)

    def emit(count):
        for _ in range(count):
            tracing.emit_op_event(
                "cache/miss",
                "info",
                "m",
                element_id="COM-9996",
                operation="op",
                trace_level="info",
            )

    def settle():
        deadline = time.monotonic() + 10
        while tracing._op_event_queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)
        return tracing._op_event_queue.unfinished_tasks == 0

    import os

    store.connect_op_store(tmp_path).close()
    blocker = sqlite3.connect(store.op_db_path(tmp_path), isolation_level=None)
    blocker.execute("BEGIN EXCLUSIVE")  # the operation event store is stalled
    try:
        emit(250)
        began = time.monotonic()
        store.append_event(tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="task/done"))
        assert time.monotonic() - began < (0.25 if os.environ.get("CI") else 0.1)
        assert settle()  # the writer gave the batches up, it does not retry without end
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert sum(own for own, _ in attempts) == 250  # each tried in one batch, once
    # Every record of a stalled batch is counted, another operation's included.
    assert store.dropped_events_last_hour() == sum(size for _, size in attempts)

    emit(1)
    assert settle()
    assert _own_op_rows(tmp_path) == 1  # only the op burst is lost
    conn = sqlite3.connect(store.db_path(tmp_path))
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM journal_events "
            "WHERE json_extract(data, '$.kind') = 'task/done'"
        ).fetchone()[0]
        == 1
    )
    conn.close()


@verifies("COM-897", note="delivery events are written only by emit_op_event,")
def test_no_journal_emit_call_site_left():
    """
    so no `journal_emit` call (or alias import of journal.context.emit) is left
    in src or an installed plugin's src."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent.parent
    offenders = []
    for base in (root / "src", *sorted(root.glob("plugins/*/src"))):
        for path in base.rglob("*.py"):
            # The facade itself calls the journal's low-level append path.
            if path == root / "src" / "tracing.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            emitters = {
                alias.asname or alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
                and node.module == "src.journal.context"
                for alias in node.names
                if alias.name == "emit"
            }
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in emitters
                ):
                    offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    assert offenders == []


@verifies("COM-897", note="a delivery-flow guard writes its event through")
def test_stored_delivery_event_element_id_exists_in_model(monkeypatch, tmp_path):
    """
    emit_op_event; the stored event's element id exists in the model and the
    worked-on element (the task) is in its data."""
    from src import tracing
    from src.providers.coder_task import refuse_unnamed_added_files

    events = _record_admitted(monkeypatch)
    # An op_events row is written only when the trace level asks (COM-758, COM-1060).
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: "info")
    monkeypatch.setenv("SPEC_EDITOR_PROJECT", str(tmp_path))
    result = refuse_unnamed_added_files(
        ["a.py", "b.py"], [], 0, task_id="TASK-1", coder="fake", project_path=tmp_path
    )
    assert result["action"] == "refuse"
    assert events, "the delivery event was not written through emit_op_event"
    for kind, record in events:
        if kind in ("op/started", "op/finished", "op/failed"):
            continue  # begin/end events of marked code carry no task data (COM-838)
        assert tracing._model_has_element(record["element_id"]) is not False
        assert "TASK-1" in str(record["payload"])


@verifies("COM-897", note="a delivery event is written before emit_op_event returns.")
def test_delivery_journal_write_is_made_inline(monkeypatch, _in_model):
    """"""
    from src import tracing
    from src.journal import context

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        context, "emit", lambda event, payload, **f: calls.append((event, payload)) or 1
    )
    recorder = _QueueRecorder()
    monkeypatch.setattr(tracing, "_op_event_queue", recorder)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    assert (
        tracing.emit_op_event(
            "delivery/x",
            "info",
            "m",
            {"a": 1},
            element_id="COM-9996",
            delivery=True,
            operation="op",
        )
        is None
    )
    assert [(kind, _bare(payload)) for kind, payload in calls] == [
        ("delivery/x", {"a": 1})
    ]
    assert recorder.journal_writes == []


@verifies("COM-897", note="a failed inline write is queued with deferred: true.")
def test_delivery_journal_write_falls_back_to_queue_as_deferred(monkeypatch, _in_model):
    """"""
    from src import tracing
    from src.journal import context

    calls: list[tuple[str, dict]] = []
    results = iter([None, 1])
    monkeypatch.setattr(
        context,
        "emit",
        lambda event, payload, **f: calls.append((event, payload)) or next(results),
    )

    class Writer:
        def append(self, event, payload, **fields):
            return context.emit(event, payload, **fields)

    monkeypatch.setattr("src.journal.get_journal", lambda *_a, **_k: Writer())
    recorder = _QueueRecorder()
    monkeypatch.setattr(tracing, "_op_event_queue", recorder)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    tracing.emit_op_event(
        "delivery/x",
        "info",
        "m",
        {"a": 1},
        element_id="COM-9996",
        delivery=True,
        operation="op",
    )
    recorder.journal_writes[0]()
    assert calls[-1][0] == "delivery/x"
    assert _bare(calls[-1][1]) == {"a": 1, "deferred": True}


@verifies("COM-897.emit_op_event", note="(AC-4): after emit_op_event(delivery=True)")
def test_delivery_event_readable_immediately_after_emit(
    monkeypatch, tmp_path, _in_model
):
    """
    a journal read in the same process returns the event at once, with no
    sleep and no wait on the writer queue."""
    from src import tracing
    from src.journal.reader import JournalReader

    recorder = _QueueRecorder()
    monkeypatch.setattr(tracing, "_op_event_queue", recorder)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    tracing.emit_op_event(
        "gate/decision",
        "info",
        "decided",
        {"gate": "plan", "element": "COM-1"},
        element_id="COM-897",
        operation="op",
        delivery=True,
        project_path=str(tmp_path),
        elements=["COM-1"],
    )
    events = list(JournalReader(tmp_path).iter_events(kinds=["gate/decision"]))
    assert [_bare(e.payload) for e in events] == [{"gate": "plan", "element": "COM-1"}]
    assert events[0].elements == ["COM-1"]
    assert recorder.journal_writes == []  # written inline, not left to the writer


@verifies("COM-570.poll_trace_config")
def test_poll_trace_config_locked_store_keeps_snapshot_and_warns_once(
    tmp_path, monkeypatch
):
    """"""
    import warnings

    from src import tracing
    from src.storage import trace_config as tc

    tracing._host_trace_cache.clear()
    tracing._failing_polls.clear()
    tc.set_trace(tmp_path, element="COM-1", host="h", level="warn")
    assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] == "warn"
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)

    def locked(*a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(tc, "get_trace", locked)
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        for _ in range(3):
            assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] == "warn"
    assert len(w) == 1


@verifies(
    "COM-900", note="(AC-1): neither call waits for the lock; the sweep completes."
)
def test_get_trace_and_emit_op_event_return_within_50ms_while_locked(_locked_project):
    """"""
    import threading

    from src import tracing

    project, release = _locked_project
    took, _ = _elapsed(
        lambda: tracing.emit_op_event(
            "op/test", "error", "locked", element_id="COM-900", operation="op"
        )
    )
    assert took < _LOCKED_BUDGET_S

    took, level = _elapsed(lambda: tracing.get_trace("COM-900", project_path=project))
    assert took < _LOCKED_BUDGET_S
    assert level == "info"  # model default; the host snapshot is unreadable

    # The engine sweep (a thread of the server process) keeps completing under the lock.
    def sweep():
        for _ in range(20):
            tracing.get_trace("COM-900", project_path=project)
            tracing.emit_op_event(
                "op/test", "error", "sweep", element_id="COM-900", operation="op"
            )

    thread = threading.Thread(target=sweep)
    thread.start()
    thread.join(timeout=2)
    assert not thread.is_alive()

    release()
    tracing._op_event_queue.join()


@verifies(
    "COM-900", note="(AC-2): queued writes land in order after release; none is lost."
)
def test_emit_op_event_while_locked_is_queued_and_written_after_release(
    _locked_project,
):
    """"""
    from src import tracing

    project, release = _locked_project
    names = [f"locked-{i}" for i in range(5)]
    for name in names:
        tracing.emit_op_event(
            "op/test", "error", name, element_id="COM-900", operation="op"
        )

    release()
    tracing._op_event_queue.join()
    assert _stored_messages(project) == names


@verifies(
    "COM-900", note="a locked read keeps the snapshot and warns once, not per call."
)
def test_get_trace_while_locked_warns_once_per_outage(_locked_project):
    """"""
    from src import tracing

    project, _release = _locked_project
    with pytest.warns(UserWarning) as record:
        for _ in range(5):
            tracing.get_trace("COM-900", project_path=project)
    assert len([w for w in record if "poll failed" in str(w.message)]) == 1


@verifies("COM-954", note="every literal kind passed to emit_op_event or emit")
def test_event_kind_literals_match_pattern():
    """
    in an installed plugin's src and src matches <namespace>/<name>."""
    from src.journal.models import _KIND_PATTERN

    kinds = _literal_event_kinds()
    assert len(kinds) > 50  # the scan really reaches the call sites
    bad = [k for k in kinds if not _KIND_PATTERN.match(k[2])]
    assert bad == []


@verifies("COM-954", note="emit_op_event called three times with an invalid")
def test_invalid_kind_logged_error_once(monkeypatch, op_events, _in_model, caplog):
    """
    kind is rejected and logs one error record naming the kind, no debug record."""
    import logging

    from src import tracing
    from src.journal import store

    monkeypatch.setattr(store, "_dropped_kinds", set())
    monkeypatch.setattr(store, "_dropped_ts", [])
    caplog.set_level(logging.DEBUG)
    for _ in range(3):
        tracing.emit_op_event(
            "bad_kind", "error", "m", element_id="COM-9996", operation="op"
        )

    assert op_events == []
    named = [r for r in caplog.records if "bad_kind" in r.getMessage()]
    assert [r.levelno for r in named] == [logging.ERROR]
    assert "<namespace>/<name>" in named[0].getMessage()
    assert store.dropped_events_last_hour() == 3


@verifies("COM-1058", note="op events go to op_events.db, never to events.db.")
def test_op_events_own_store(tmp_path):
    """One admitted op event is one row in op_events.db and none in events.db;
    with op_events.db locked, a journal event is still written."""
    import sqlite3

    from src.journal import store
    from src.journal.models import JournalEvent, now_ts

    store.append_op_event(
        tmp_path,
        {
            "element_id": "MOD-004",
            "operation": "op",
            "event": "e",
            "level": "info",
            "message": "m",
        },
    )
    store.connect(tmp_path).close()
    assert _own_op_rows(tmp_path) == 1
    tables = {
        r[0]
        for r in sqlite3.connect(store.db_path(tmp_path)).execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert "op_events" not in tables

    lock = sqlite3.connect(store.op_db_path(tmp_path), isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        store.append_event(
            tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="test/while-op-locked")
        )
    finally:
        lock.execute("ROLLBACK")
        lock.close()
    written = (
        sqlite3.connect(store.db_path(tmp_path))
        .execute(
            "SELECT COUNT(*) FROM journal_events "
            "WHERE json_extract(data, '$.kind') = 'test/while-op-locked'"
        )
        .fetchone()[0]
    )
    assert written == 1


@verifies(
    "COM-1058",
    note="a temp project's op events go to its own op_events.db, never events.db.",
)
def test_op_event_temp_project_isolated(tmp_path):
    """append_op_event in a test bound to a temporary project adds no row to the
    live installation's runtime/op_events.db."""
    import sqlite3
    import uuid

    from src import tracing
    from src.journal.store import append_op_event, db_path, op_db_path

    assert Path(tracing._process_project).resolve() == tmp_path.resolve()
    live = op_db_path(Path(__file__).resolve().parents[2])
    marker = f"isolated-{uuid.uuid4().hex}"
    record = {
        "element_id": "COM-1058",
        "operation": "append_op_event",
        "event": "op/x",
        "level": "info",
        "message": marker,
    }
    append_op_event(tmp_path, record)
    tracing.drain_op_events()
    assert op_db_path(tmp_path).is_file()
    assert not db_path(tmp_path).exists()
    conn = sqlite3.connect(op_db_path(tmp_path))
    own = "SELECT COUNT(*) FROM op_events WHERE message = ?"
    assert conn.execute(own, (marker,)).fetchone()[0] == 1
    conn.close()
    if live.is_file():
        conn = sqlite3.connect(f"file:{live}?mode=ro", uri=True, timeout=5)
        try:
            leaked = conn.execute(
                "SELECT COUNT(*) FROM op_events WHERE element_id = 'COM-1058' "
                "AND message = ?",
                (marker,),
            ).fetchone()[0]
        finally:
            conn.close()
        assert leaked == 0


@verifies("COM-1058", note="element_ran_since counts only events of the asked build.")
@verifies("COM-2561", note="health counts only the released build's events.")
def test_health_ignores_unreleased_build(tmp_path):
    from src.journal.store import (
        append_op_event,
        count_released_build_events,
        element_ran_since,
    )

    base = {
        "element_id": "COM-1058",
        "operation": "append_op_event",
        "event": "op/x",
        "level": "info",
        "message": "m",
        "origin": "live",
        "ts": "2026-11-19T10:00:00+00:00",
    }
    append_op_event(tmp_path, {**base, "payload": {"build_revision": "dev"}})
    since = "2026-11-19T00:00:00+00:00"
    assert (
        element_ran_since(tmp_path, "COM-1058", since, build_revision="rel1")["ran"]
        is False
    )
    assert (
        element_ran_since(tmp_path, "COM-1058", since, build_revision="dev")["ran"]
        is True
    )
    failed = {**base, "outcome": "error"}
    append_op_event(tmp_path, {**failed, "payload": {"build_revision": "dev"}})
    counted = count_released_build_events(tmp_path, since, released_revision="rel1")
    assert counted["no_data"] is True and counted["alarm"] is False
    append_op_event(
        tmp_path, {**base, "outcome": "ok", "payload": {"build_revision": "rel1"}}
    )
    counted = count_released_build_events(
        tmp_path, since, element_id="COM-1058", released_revision="rel1"
    )
    assert (counted["runs"], counted["failed"], counted["alarm"]) == (1, 0, False)


@pytest.mark.parametrize(
    "counting", ["own_store", "burst", "stop_flush", "storage_off_by_default"]
)
@verifies("COM-1058", note="a foreign operation's events change no counting test.")
def test_counting_ignores_foreign_op_events(monkeypatch, tmp_path, _in_model, counting):
    """An extra operation writing events in the same process is not counted."""
    from src import tracing
    from src.journal import store
    from src.journal.writer import JournalWriter

    if counting == "storage_off_by_default":
        # The extra operation runs beside the journal write the test makes.
        real_append = JournalWriter.append
        emitted = []

        def append_beside_foreign(self, *args, **kwargs):
            emitted.append(True)
            tracing.emit_op_event(
                "cache/miss",
                "info",
                "m",
                element_id="COM-9996",
                operation="foreign",
                trace_level="info",
            )
            return real_append(self, *args, **kwargs)

        monkeypatch.setattr(JournalWriter, "append", append_beside_foreign)
        _ref_test_storage_ops_off_by_default(monkeypatch, tmp_path, None)
        assert emitted
        return
    store.append_op_event(
        tmp_path,
        {
            "element_id": "COM-9996",
            "operation": "foreign",
            "event": "cache/miss",
            "level": "info",
            "message": "m",
        },
    )
    if counting == "own_store":
        test_op_events_own_store(tmp_path)
    elif counting == "burst":
        test_op_event_burst_journal_latency(monkeypatch, tmp_path, None)
    else:
        test_stop_event_writer_flushes_queue(monkeypatch, tmp_path, None)
    assert _own_op_rows(tmp_path, "foreign") == 1


@pytest.mark.perf
@verifies("COM-1059", note="a burst of 100k op events is written in batches by")
def test_op_event_burst_journal_latency(monkeypatch, tmp_path, _in_model):
    """
    one background thread and delays no journal write by more than 100 ms."""
    import threading

    project, burst, delays, batches, baseline = _run_judged_op_burst(
        monkeypatch, tmp_path
    )

    _assert_journal_not_delayed(delays, baseline)
    writers = {ident for ident, _ in batches}
    assert len(writers) == 1 and threading.get_ident() not in writers
    assert sum(size for _, size in batches) == burst
    assert max(size for _, size in batches) > 1  # batches, not one write per event
    assert _own_op_rows(project) == burst


@verifies("COM-1059.stop_event_writer", note="queued op events are written,")
def test_stop_event_writer_flushes_queue(monkeypatch, tmp_path, _in_model):
    """
    the writer thread is joined, and nothing is written afterwards."""
    import queue

    from src import tracing

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_OP_EVENT_RATE_CAP", 1000)
    monkeypatch.setattr(tracing, "_rate_window", [0.0, 0, False])
    monkeypatch.setattr(tracing, "_op_event_queue", queue.Queue())
    monkeypatch.setattr(tracing, "_op_event_writer", None)
    monkeypatch.setattr(tracing, "_op_event_stopped", False)
    for _ in range(50):
        tracing.emit_op_event(
            "cache/miss",
            "info",
            "m",
            element_id="COM-9996",
            operation="op",
            trace_level="info",
        )
    writer = tracing._op_event_writer
    assert writer is not None
    tracing._stop_event_writer_at_exit()
    assert not writer.is_alive()
    # An event emitted after the stop (a late exit hook) starts no second writer.
    tracing.emit_op_event(
        "cache/miss",
        "info",
        "late",
        element_id="COM-9996",
        operation="op",
        trace_level="info",
    )
    assert tracing._op_event_writer is writer and not writer.is_alive()
    assert _own_op_rows(tmp_path) == 50


@verifies("COM-1059.stop_event_writer", note="a writer still retrying after the")
def test_stop_event_writer_abandons_a_stuck_write(monkeypatch, tmp_path):
    """
    stop's join timeout writes nothing more and is joined."""
    import queue
    import threading

    from src import tracing

    written: list[int] = []
    stuck = threading.Event()

    def failing_append(project, records):
        stuck.set()
        raise OSError("store locked")

    events: queue.Queue = queue.Queue()
    monkeypatch.setattr(tracing, "_op_event_queue", events)
    monkeypatch.setattr(tracing, "_op_event_abandon", threading.Event())
    monkeypatch.setattr(tracing, "_OP_EVENT_RETRY_S", 30.0)
    record = {"element_id": "COM-9996", "operation": "op", "event": "cache/miss"}
    events.put(lambda: failing_append(tmp_path, [record]))
    events.put((tmp_path, record))
    writer = threading.Thread(
        target=tracing._op_event_loop,
        args=(events, lambda p, r: written.append(len(r))),
        daemon=True,
    )
    monkeypatch.setattr(tracing, "_op_event_writer", writer)
    writer.start()
    assert stuck.wait(5)
    started = time.monotonic()
    tracing.stop_event_writer(timeout=0.2)
    assert not writer.is_alive()
    assert time.monotonic() - started < 5
    assert written == []  # the queued op event behind the stuck write is not written


@verifies("COM-1059.stop_event_writer", note="a process that emits op events and")
def test_stop_event_writer_at_exit(tmp_path):
    """
    exits normally exits 0, with the writer joined before finalization and every
    event stored."""
    import subprocess
    import sys

    script = (
        "import sys\n"
        "from src import tracing\n"
        + _REPORT_AT_EXIT
        + "tracing.bind_process_project(sys.argv[1])\n"
        "for i in range(500):\n"
        "    tracing.emit_op_event('cache/miss', 'info', f'm{i}', element_id='COM-9996',\n"
        "        operation='op', element_in_model=True, trace_level='info')\n"
    )
    project = tmp_path / "p"
    project.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", script, str(project)],
        cwd=tmp_path,
        env=_exit_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    _assert_clean_exit(proc)
    assert _op_event_counts(project) == {"cache/miss": 500}


@verifies("COM-1059.stop_event_writer", note="scripts/e2e_fixture.py, run as a")
def test_stop_event_writer_fixture_entry_point(tmp_path):
    """
    subprocess in a temporary project, exits 0 with every op event it queued stored."""
    import json
    import subprocess
    import sys

    launcher = (
        "import collections, json, runpy, sys\n"
        "from src import tracing\n"
        + _REPORT_AT_EXIT
        + "queued = collections.Counter()\n"
        "_put = tracing._op_event_queue.put\n"
        "def _counting_put(item, *args, **kwargs):\n"
        "    if isinstance(item, tuple):\n"
        "        queued[item[1]['event']] += 1\n"
        "    return _put(item, *args, **kwargs)\n"
        "tracing._op_event_queue.put = _counting_put\n"
        "atexit.register(lambda: print('QUEUED', json.dumps(dict(queued))))\n"
        "sys.argv = [sys.argv[1], *sys.argv[2:]]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    project = tmp_path / "p"
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            launcher,
            str(_REPO_ROOT / "scripts" / "e2e_fixture.py"),
            str(project),
            "--perf-elements",
            "200",
        ],
        cwd=tmp_path,
        env=_exit_env(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    _assert_clean_exit(proc)
    assert str(project.resolve()) in proc.stdout
    line = next(x for x in proc.stdout.splitlines() if x.startswith("QUEUED "))
    queued = json.loads(line.removeprefix("QUEUED "))
    assert queued, "the fixture queued no op event"
    stored = _op_event_counts(project)
    lost = {k: n - stored.get(k, 0) for k, n in queued.items() if stored.get(k, 0) < n}
    assert not lost, f"queued op events missing from the store: {lost}"
