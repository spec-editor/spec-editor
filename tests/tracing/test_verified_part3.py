import sys as _sys
import time
from pathlib import Path as _Path

import pytest

from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import (
    _REPO_ROOT,
    _bare,
    _exit_env,
    _record_admitted,
    _spill,
    _storage_ops_model,
    _stored_journal_payloads,
)


@verifies("COM-1059.stop_event_writer", note="a short-lived `spec-editor element")
def test_stop_event_writer_write_element_e2e(tmp_path):
    """
    add` writes through write_element and exits 0; the write's op event is stored."""
    import json
    import shutil
    import subprocess
    import sys

    project = tmp_path / "p"
    (project / "aspects").mkdir(parents=True)
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project / "methodology.yaml",
    )
    (project / "project.yaml").write_text("key: exit-probe\n")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "src",
            "element",
            "add",
            "-p",
            str(project),
            "--type",
            "module",
            "--title",
            "Exit flush probe",
            "--json",
        ],
        cwd=tmp_path,
        env=_exit_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output[-4000:]
    assert "Journal store is in shutdown" not in output
    new_id = next(
        json.loads(x)["id"] for x in proc.stdout.splitlines() if x.startswith("{")
    )
    import sqlite3

    from src.journal import store

    conn = sqlite3.connect(store.op_db_path(project))
    try:
        rows = conn.execute(
            "SELECT operation FROM op_events WHERE event = 'op/write_element' "
            "AND element_id = ?",
            (new_id,),
        ).fetchall()
    finally:
        conn.close()
    assert rows == [("write_element",)]


@pytest.mark.parametrize("where", [None, "own", "ancestor", "set_trace"])
@verifies("COM-1060", note="storage-level operations store no op event by")
def test_storage_ops_off_by_default(monkeypatch, tmp_path, where):
    """
    default; a trace level on the element, on an ancestor or from set_trace
    records them; op/started stays opt-in."""
    from src import tracing
    from src.journal.writer import JournalWriter
    from src.storage.filesystem import FilesystemStorage, _fast_parse_file

    modules = _storage_ops_model(tmp_path, where)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    monkeypatch.setattr(tracing, "_model_trace_cache", {})
    monkeypatch.setattr(tracing, "_host_trace_cache", {})
    monkeypatch.setattr(tracing, "_ancestor_chain_cache", {})
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)
    tracing.refresh_armed_state(
        {"MOD-004.read_element:ok": 1, "MOD-004.append_event:ok": 1}
    )
    storage = FilesystemStorage(tmp_path)
    events = _record_admitted(monkeypatch)

    assert storage.read_element("MOD-004").id == "MOD-004"
    assert storage.exists("MOD-004")
    assert _fast_parse_file(modules / "MOD-004.md") is not None
    JournalWriter(tmp_path).append("task/done", {})
    tracing.emit_op_event(
        "task/claimed",
        "info",
        "task/claimed",
        {"task_id": "t"},
        element_id="COM-365",
        delivery=True,
        operation="task/claimed",
        project_path=str(tmp_path),
    )

    # Only the operations called above; others may write events in this process.
    own = {"read_element", "exists", "_fast_parse_file", "append_event", "task/claimed"}
    stored = [
        (record["operation"], name)
        for name, record in events
        if record["operation"] in own
    ]
    if where is None:
        assert stored == []
    else:
        assert ("read_element", "op/finished") in stored
        assert ("append_event", "op/finished") in stored
        assert ("task/claimed", "task/claimed") in stored
    assert "op/started" not in [name for _, name in stored]


@verifies("COM-1064", note="a rate above the cap stores no more than the cap")
def test_op_event_rate_cap_overflow(monkeypatch, _in_model):
    """
    and leaves one op/overflow record per minute; a delivery event is still stored."""
    import types

    from src import tracing

    clock = [1000.0]
    monkeypatch.setattr(
        tracing,
        "time",
        types.SimpleNamespace(monotonic=lambda: clock[0], sleep=time.sleep),
    )
    monkeypatch.setattr(tracing, "_rate_window", [0.0, 0, False])
    journal: list[str] = []
    monkeypatch.setattr(
        tracing,
        "_write_delivery_event",
        lambda event, payload, fields: journal.append(event),
    )
    events = _record_admitted(monkeypatch)
    cap = tracing._OP_EVENT_RATE_CAP

    def flood() -> None:
        for _ in range(cap + 300):
            tracing.emit_op_event(
                "cache/miss",
                "info",
                "m",
                element_id="COM-9996",
                operation="op",
                trace_level="info",
            )

    def count(name: str) -> int:
        return sum(1 for event, _ in events if event == name)

    flood()
    assert (count("cache/miss"), count("op/overflow")) == (cap, 1)
    tracing.emit_op_event(
        "task/done",
        "info",
        "m",
        element_id="COM-9996",
        operation="op",
        trace_level="info",
        delivery=True,
    )
    assert journal == ["task/done"] and count("task/done") == 1

    clock[0] += 30.0  # same minute: still capped, no second marker
    flood()
    assert (count("cache/miss"), count("op/overflow")) == (cap, 1)
    clock[0] += 31.0  # next minute: a fresh budget, a second marker
    flood()
    assert (count("cache/miss"), count("op/overflow")) == (2 * cap, 2)


@verifies("COM-1148", note="a second process is refused the writer and routes")
def test_journal_second_writer_refused(tmp_path, monkeypatch):
    """
    its events through its spill file; the owner stores them."""
    import os

    from src.journal import store
    from src.journal.models import JournalEvent, now_ts

    assert store.claim_journal_writer(tmp_path)
    owner_pid = os.getpid()
    monkeypatch.setattr(store.os, "getpid", lambda: owner_pid + 1)
    monkeypatch.setattr(store, "_pid_alive", lambda pid: True)
    assert not store.claim_journal_writer(tmp_path)
    store.append_event(
        tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="task/done", payload={})
    )
    assert store.spill_path(tmp_path).is_file()
    assert not store.db_path(tmp_path).exists()

    monkeypatch.undo()
    assert store.drain_journal_spill(tmp_path) == 1
    assert len(store.load_events(tmp_path)) == 1


@verifies("COM-1294", note="write_element's op event names the written element,")
def test_write_element_op_event_names_element(
    monkeypatch, tmp_path, op_events, _in_model
):
    """
    the operation, actor run and duration; MOD-004 is never the record's element."""
    from src import tracing
    from src.journal.context import run_context
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    storage = FilesystemStorage(tmp_path)
    with run_context(run_id="run-7", agent="analyst-manager"):
        with tracing.start_span("COM-9996.ok") as run_span:
            for element_id in ("COM-469", "COM-329"):
                storage.write_element(
                    Element(
                        id=element_id,
                        aspect="modules",
                        element_type="component",
                        title=f"T {element_id}",
                    )
                )
    events = [f for n, f in op_events if n == "op/write_element"]
    assert [f["element_id"] for f in events] == ["COM-469", "COM-329"]
    for fields in events:
        assert fields["element_id"] != "MOD-004"
        assert fields["operation"] == "write_element"
        assert _bare(fields["payload"]) == {
            "actor": "analyst-manager",
            "run_id": "run-7",
        }
        assert fields["run_id"] == "run-7"
        assert fields["parent_span_id"] == run_span
        assert fields["duration_ms"] >= 0
        for part in (fields["element_id"], "analyst-manager", "run-7", " ms"):
            assert part in fields["message"]
    assert events[0]["message"] != events[1]["message"]


@verifies("COM-1147", note="a lock outlasting the writer's busy wait drops no")
def test_journal_event_never_dropped_on_lock_30s(
    _write_locked_project, monkeypatch, _in_model
):
    """
    event, telemetry included: each is retried or spilled, stored after
    release, and no journal/dropped is written."""
    from src import tracing
    from src.journal import store

    project, release = _write_locked_project
    monkeypatch.setattr(tracing, "_process_project", project.resolve())
    from src.journal import get_journal

    (project / "project.yaml").write_text("key: test-project\n")
    get_journal(project)  # resolved up front, as the delivery tests do
    assert store._BUSY_TIMEOUT_S >= 5  # never a busy_timeout of 0
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 0.2)  # shortened for the test
    monkeypatch.setattr(tracing, "_OP_EVENT_RETRY_S", 0.1)

    for kind in ("agent/heartbeat", "mcp/tool_called"):
        tracing.emit_op_event(
            kind,
            "info",
            kind,
            {"role": "coding"},
            element_id="COM-1147",
            operation=kind,
            telemetry=True,
            project_path=str(project),
        )
    time.sleep(0.6)  # the lock outlasts the writer's first tries
    release()
    tracing._op_event_queue.join()
    store.drain_journal_spill(project)

    assert len(_stored_journal_payloads(project, "agent/heartbeat")) == 1
    assert len(_stored_journal_payloads(project, "mcp/tool_called")) == 1
    assert _stored_journal_payloads(project, "journal/dropped") == []
    assert store.dropped_events_last_hour() == 0


@verifies("COM-1147", note="telemetry emitted under load while the store is")
def test_journal_event_never_dropped_under_load_spill_replay_in_order(
    _write_locked_project, monkeypatch, _in_model
):
    """
    locked is spilled and replayed in emit order, with zero drops."""
    from src import tracing
    from src.journal import store

    project, release = _write_locked_project
    monkeypatch.setattr(tracing, "_process_project", project.resolve())
    from src.journal import get_journal

    (project / "project.yaml").write_text("key: test-project\n")
    get_journal(project)  # resolved up front, as the delivery tests do
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(tracing, "_OP_EVENT_RETRY_S", 0.05)
    monkeypatch.setattr(
        tracing, "_OP_EVENT_BACKOFF_MAX_S", 0.1
    )  # spill after the short back-off

    kinds = ("agent/heartbeat", "run/transcript", "mcp/tool_called")
    for i in range(30):
        kind = kinds[i % 3]
        tracing.emit_op_event(
            kind,
            "info",
            kind,
            {"n": i},
            element_id="COM-1147",
            operation=kind,
            telemetry=True,
            project_path=str(project),
        )
    time.sleep(
        1.0
    )  # the 30 s hold, shortened: far longer than busy_timeout and back-off
    release()
    tracing._op_event_queue.join()
    store.drain_journal_spill(project)

    for offset, kind in enumerate(kinds):
        stored = _stored_journal_payloads(project, kind)
        assert [p["n"] for p in stored] == list(range(offset, 30, 3))
    assert _stored_journal_payloads(project, "journal/dropped") == []
    assert store.dropped_events_last_hour() == 0


@verifies("COM-1147", note="the journal writer never runs with busy_timeout 0.")
def test_busy_timeout_never_zero():
    """"""
    from src.journal import store

    assert store._BUSY_TIMEOUT_S >= 5
    assert store._busy_timeout() > 0


@verifies(
    "COM-1147",
    note="a telemetry event on a locked store is queued and stored after release.",
)
def test_telemetry_event_queued_and_retried(
    _write_locked_project, monkeypatch, _in_model
):
    """"""
    from src import tracing
    from src.journal import get_journal, store

    project, release = _write_locked_project
    monkeypatch.setattr(tracing, "_process_project", project.resolve())
    (project / "project.yaml").write_text("key: test-project\n")
    get_journal(project)
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 0.1)
    monkeypatch.setattr(tracing, "_OP_EVENT_RETRY_S", 0.05)
    tracing.emit_op_event(
        "agent/heartbeat",
        "info",
        "hb",
        {},
        element_id="COM-1147",
        operation="hb",
        telemetry=True,
        project_path=str(project),
    )
    time.sleep(0.3)
    release()
    tracing._op_event_queue.join()
    store.drain_journal_spill(project)
    assert len(_stored_journal_payloads(project, "agent/heartbeat")) == 1


@verifies(
    "COM-1147",
    note="a journal event lost with no journal to hold it is counted for agent_health.",
)
def test_agent_health_journal_event_lost_counted(tmp_path):
    """"""
    import os

    from src import tracing
    from src.journal import store
    from src.mcp.registry_tools import agent_health

    before = store.dropped_events_last_hour()
    tracing._count_telemetry_drop(tmp_path, "agent/heartbeat")
    assert store.dropped_events_last_hour() == before + 1
    health = agent_health(tmp_path)
    assert health["dropped_log_records_last_hour"][str(os.getpid())] >= before + 1


@verifies("COM-1371", "MOD-001.bind_process_project")
class TestBindProcessProject:
    """COM-1371: the project is bound at start, never found from the cwd."""

    @pytest.fixture(autouse=False)
    def unbound(self, monkeypatch):
        import src.tracing as tr

        monkeypatch.setattr(tr, "_process_project", None)
        return tr

    def test_bind_process_project_from_env_and_argument(self, unbound, tmp_path):
        assert (
            unbound.bind_process_project(env={"SPEC_EDITOR_PROJECT": str(tmp_path)})
            == tmp_path.resolve()
        )
        with pytest.raises(ValueError):
            unbound.bind_process_project(tmp_path / "other")

    def test_bind_process_project_requires_a_source(
        self, unbound, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("SPEC_EDITOR_PROJECT", str(tmp_path))
        with pytest.raises(ValueError):
            unbound.bind_process_project()

    def test_bind_process_project_unbound_write_refused(
        self, unbound, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        with pytest.raises(RuntimeError):
            unbound.emit_op_event(
                "op/x", "info", "m", element_id="MOD-001", operation="o"
            )
        assert unbound._op_event_queue.empty()

    def test_bind_process_project_cwd_a_key_b(self, unbound, tmp_path, monkeypatch):
        a, b = tmp_path / "A", tmp_path / "B"
        a.mkdir()
        b.mkdir()
        monkeypatch.chdir(a)
        monkeypatch.setattr(unbound, "_ensure_op_event_writer", lambda: None)
        monkeypatch.setattr(unbound, "get_trace", lambda *_a, **_k: "debug")
        monkeypatch.setattr(unbound, "_admit_op_event", lambda _p: True)
        unbound.bind_process_project(b)
        unbound.emit_op_event("op/x", "info", "m", element_id="MOD-001", operation="o")
        project, _record = unbound._op_event_queue.get_nowait()
        unbound._op_event_queue.task_done()
        assert project == b.resolve()

    def test_entry_point_binds_project_from_args_or_env(self, unbound, tmp_path):
        assert (
            unbound.bind_from_args_or_env(env={"SPEC_EDITOR_PROJECT": str(tmp_path)})
            == tmp_path.resolve()
        )
        assert unbound._process_project == tmp_path.resolve()

    def test_bind_process_project_unbound_emit_with_project_path_refused(
        self, unbound, tmp_path, monkeypatch
    ):
        """No fallback to the caller's project_path (REQ-010)."""
        calls = []
        monkeypatch.setattr(
            unbound, "_write_delivery_event", lambda e, p, f: calls.append((e, p, f))
        )
        with pytest.raises(RuntimeError):
            unbound.emit_op_event(
                "op/x",
                "info",
                "m",
                element_id="MOD-001",
                operation="o",
                project_path=str(tmp_path),
            )
        assert calls == []
        assert unbound._op_event_queue.empty()


@verifies("COM-1146", note="an event stored but still in the file (crash) is skipped.")
def test_journal_spill_drain_at_start_no_duplicates(tmp_path):
    """"""
    from src.journal import store

    _spill(tmp_path, 3)
    first = store.spill_path(tmp_path).read_text().splitlines()[0]
    assert store.drain_journal_spill(tmp_path) == 3
    store.spill_path(tmp_path).write_text(first + "\n")  # the line survived the crash
    assert store.drain_journal_spill(tmp_path) == 0
    assert len(store.load_events(tmp_path)) == 3


@verifies("COM-1146", note="an ended process's file is claimed by one drainer.")
def test_journal_spill_orphan_single_claimant(tmp_path, monkeypatch):
    """"""
    import os

    from src.journal import store

    _spill(tmp_path, 2)
    orphan = store.spill_path(tmp_path).with_name("999999.jsonl")
    store.spill_path(tmp_path).rename(orphan)
    monkeypatch.setattr(store, "_pid_alive", lambda pid: pid == os.getpid())
    assert store.drain_journal_spill(tmp_path) == 2
    assert store.drain_journal_spill(tmp_path) == 0
    assert len(store.load_events(tmp_path)) == 2


@verifies(
    "COM-1146", note="after a continuity refusal drain journals journal/spill-replayed."
)
def test_spill_replay_after_refusal(tmp_path):
    """"""
    from src.journal import store

    _spill(tmp_path, 2)
    store.record_refused_write()
    assert store.drain_journal_spill(tmp_path) == 2
    replayed = [
        e for e in store.load_events(tmp_path) if e.kind == "journal/spill-replayed"
    ]
    assert [e.payload["events"] for e in replayed] == [2]


@verifies("COM-1146", note="a replayed event keeps its emit ts.")
def test_journal_spill_keeps_original_ts(tmp_path):
    """"""
    from src.journal import store
    from src.journal.models import JournalEvent

    store.spill_event(
        tmp_path, JournalEvent(seq=1, ts="2020-01-01T00:00:00.000Z", kind="task/done")
    )
    store.drain_journal_spill(tmp_path)
    assert store.load_events(tmp_path)[0].ts == "2020-01-01T00:00:00.000Z"


@verifies("COM-1146", note="a telemetry-class event is spilled and drained in order.")
def test_telemetry_event_spilled_and_drained(tmp_path):
    """"""
    from src.journal import store

    _spill(tmp_path, 3, kind="agent/heartbeat")
    assert store.drain_journal_spill(tmp_path) == 3
    assert [e.payload["n"] for e in store.load_events(tmp_path)] == [0, 1, 2]


@verifies(
    "COM-1047",
    note="a failing tool call logs tool name, role, run id and failure reason at error level and emits ok false with error outcome and reason.",
)
def test_record_tool_call_error_logged(monkeypatch):
    """"""
    import time
    from unittest.mock import MagicMock

    from src.mcp.server import MCPHandler, _session_header

    log = MagicMock()
    monkeypatch.setattr("src.mcp.server.logger", log)
    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda event, level, message, payload=None, **kw: events.append(
            (event, payload, kw)
        ),
    )
    handler = MCPHandler.__new__(MCPHandler)
    handler._project_path = None
    result = {"content": [{"type": "text", "text": "boom"}], "isError": True}
    token = _session_header.set(
        {"role": "analyst", "run_id": "run-42", "task_id": "task-7"}
    )
    try:
        handler._record_tool_call({"name": "read_element"}, result, time.perf_counter())
    finally:
        _session_header.reset(token)

    log.error.assert_called_once()
    fmt, *log_args = log.error.call_args.args
    logged = fmt % tuple(log_args)
    assert "tool=read_element" in logged
    assert "role=analyst" in logged
    assert "run_id=run-42" in logged
    assert "error=boom" in logged

    assert len(events) == 1
    event_name, payload, kw = events[0]
    assert event_name == "mcp/tool_called"
    assert payload["tool"] == "read_element"
    assert payload["role"] == "analyst"
    assert payload["run_id"] == "run-42"
    assert payload["error"] == "boom"
    assert payload["ok"] is False
    assert kw["outcome"] == "error"
    assert kw["agent"] == "analyst"
    assert kw["run_id"] == "run-42"


@verifies(
    "COM-2424.roll_up_op_events",
    note="rollup holds count by outcome, first and last time per element and survives the hot window.",
)
def test_op_event_daily_rollup():
    """"""
    import tempfile
    from datetime import UTC, datetime, timedelta

    from src.journal import store

    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect_op_store(tmp)
        base = (datetime.now(UTC) - timedelta(hours=store.HOT_EVENT_HOURS + 2)).replace(
            hour=1, minute=0, second=0, microsecond=0
        )
        day = base.date().isoformat()
        ts1 = base.isoformat()
        ts2 = (base + timedelta(hours=1)).isoformat()
        ts3 = (base + timedelta(hours=2)).isoformat()
        ts4 = (base + timedelta(hours=3)).isoformat()
        for ts, outcome, origin in (
            (ts1, "ok", "live"),
            (ts2, "empty", "live"),
            (ts3, "refused", "live"),
            (ts4, "error", "live"),
            (ts4, "ok", "test_run"),
        ):
            conn.execute(
                "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
                "outcome, duration_ms, host, origin) VALUES (?, 'COM-1', 'run', 'op/finished', "
                "'info', 'm', ?, 5.0, 'h', ?)",
                (ts, outcome, origin),
            )
        conn.commit()
        assert store.rollup_op_events(conn) == 1
        assert store.rollup_op_events(conn) == 1  # idempotent
        row = conn.execute(
            "SELECT day, runs, ok, empty, refused, error, first_ts, last_ts, last_outcome "
            "FROM op_daily_rollup WHERE element_id = 'COM-1' AND operation = 'run'"
        ).fetchone()
        assert row == (day, 4, 1, 1, 1, 1, ts1, ts4, "error")
        retain = store.rollup_retention_days(conn)[("COM-1", "run")]
        assert retain is not None and retain > store.HOT_EVENT_HOURS / 24
        conn.close()

        assert store.archive_hot_events(tmp) >= 4
        conn = store.connect_op_store(tmp)
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM op_events WHERE origin = 'live'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT day, runs, ok, empty, refused, error, first_ts, last_ts, last_outcome "
                "FROM op_daily_rollup WHERE element_id = 'COM-1' AND operation = 'run'"
            ).fetchone()
            == row
        )
        conn.close()


@verifies(
    "COM-2424.roll_up_op_events",
    note="retention follows each operation's observed interval and rollups count only live events.",
)
def test_op_event_rollup_retention_from_frequency():
    """"""
    import tempfile
    from datetime import UTC, datetime, timedelta

    from src.journal import store

    assert not hasattr(store, "ROLLUP_MIN_DAYS")
    assert not hasattr(store, "ROLLUP_MAX_DAYS")

    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect_op_store(tmp)
        today = datetime.now(UTC).date()
        ts_live_1 = f"{today.isoformat()}T01:00:00+00:00"
        ts_live_2 = f"{today.isoformat()}T05:00:00+00:00"
        ts_nonlive = f"{today.isoformat()}T09:00:00+00:00"
        for ts, origin in (
            (ts_live_1, "live"),
            (ts_live_2, "live"),
            (ts_nonlive, "test_run"),
            (ts_nonlive, "model_edit"),
        ):
            conn.execute(
                "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
                "outcome, duration_ms, host, origin) VALUES (?, 'E', 'op', 'op/finished', "
                "'info', 'm', 'ok', 5.0, 'h', ?)",
                (ts, origin),
            )
        conn.commit()
        store.rollup_op_events(conn)
        row = conn.execute(
            "SELECT runs, first_ts, last_ts FROM op_daily_rollup WHERE element_id = 'E'"
        ).fetchone()
        assert row == (2, ts_live_1, ts_live_2)
        conn.execute("DELETE FROM op_events")
        conn.execute("DELETE FROM op_daily_rollup")

        def put(element, step, n):
            start = today - timedelta(days=(n - 1) * step)
            for k in range(n):
                day = (start + timedelta(days=k * step)).isoformat()
                ts = f"{day}T12:00:00+00:00"
                conn.execute(
                    "INSERT INTO op_daily_rollup VALUES (?, ?, 'op', 1, 1, 0, 0, 0, 1.0, ?, ?, 'ok')",
                    (day, element, ts, ts),
                )

        put("daily", 1, 11)  # 10-day span, interval = 1 day
        put("weekly", 7, 3)  # 14-day span, interval = 7 days
        put("rare", 400, 3)  # 800-day span, interval = 400 days
        conn.commit()

        retain = store.rollup_retention_days(conn)
        assert retain[("daily", "op")] is not None
        assert retain[("weekly", "op")] is not None
        assert retain[("rare", "op")] is not None
        assert retain[("daily", "op")] > store.HOT_EVENT_HOURS / 24
        assert retain[("weekly", "op")] > 7
        assert retain[("rare", "op")] > 400
        assert (
            retain[("daily", "op")] < retain[("weekly", "op")] < retain[("rare", "op")]
        )

        store.rollup_op_events(conn)
        weekly_days = [
            r[0]
            for r in conn.execute(
                "SELECT day FROM op_daily_rollup WHERE element_id = 'weekly' ORDER BY day"
            ).fetchall()
        ]
        assert len(weekly_days) == 3
        daily_oldest = conn.execute(
            "SELECT MIN(day) FROM op_daily_rollup WHERE element_id = 'daily'"
        ).fetchone()[0]
        assert daily_oldest > (today - timedelta(days=10)).isoformat()
        conn.close()


@verifies(
    "COM-2424.roll_up_op_events",
    note="an operation with one observed run keeps its rollup until a second run is observed.",
)
def test_op_event_rollup_single_run_kept():
    """"""
    import tempfile
    from datetime import UTC, datetime, timedelta

    from src.journal import store

    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect_op_store(tmp)
        today = datetime.now(UTC).date()
        old_day = (today - timedelta(days=500)).isoformat()
        old_ts = f"{old_day}T08:00:00+00:00"
        for element in ("COM-PRUNE", "COM-KEEP"):
            conn.execute(
                "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
                "outcome, duration_ms, host, origin) VALUES (?, ?, 'rare', 'op/finished', "
                "'info', 'm', 'ok', 5.0, 'h', 'live')",
                (old_ts, element),
            )
        conn.commit()

        assert store.rollup_op_events(conn) == 2
        retain = store.rollup_retention_days(conn)
        assert retain[("COM-PRUNE", "rare")] is None
        assert retain[("COM-KEEP", "rare")] is None

        # Clear hot rows and re-run rollup: single-run rollups still survive.
        conn.execute("DELETE FROM op_events")
        conn.commit()
        store.rollup_op_events(conn)
        kept = conn.execute(
            "SELECT element_id, day, runs FROM op_daily_rollup ORDER BY element_id"
        ).fetchall()
        assert kept == [("COM-KEEP", old_day, 1), ("COM-PRUNE", old_day, 1)]

        # Observe a second run: COM-PRUNE ran 1 day later (499d ago -> expired);
        # COM-KEEP ran today (500d interval -> kept).
        next_day_ts = f"{(today - timedelta(days=499)).isoformat()}T08:00:00+00:00"
        today_ts = f"{today.isoformat()}T08:00:00+00:00"
        conn.execute(
            "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
            "outcome, duration_ms, host, origin) VALUES (?, 'COM-PRUNE', 'rare', 'op/finished', "
            "'info', 'm', 'ok', 5.0, 'h', 'live')",
            (next_day_ts,),
        )
        conn.execute(
            "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
            "outcome, duration_ms, host, origin) VALUES (?, 'COM-KEEP', 'rare', 'op/finished', "
            "'info', 'm', 'ok', 5.0, 'h', 'live')",
            (today_ts,),
        )
        conn.commit()

        store.rollup_op_events(conn)
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM op_daily_rollup WHERE element_id = 'COM-PRUNE'"
            ).fetchone()[0]
            == 0
        )
        keep_days = [
            r[0]
            for r in conn.execute(
                "SELECT day FROM op_daily_rollup WHERE element_id = 'COM-KEEP' ORDER BY day"
            ).fetchall()
        ]
        assert keep_days == [old_day, today.isoformat()]
        keep_retain = store.rollup_retention_days(conn)[("COM-KEEP", "rare")]
        assert keep_retain is not None and keep_retain > 500
        conn.close()


@verifies(
    "COM-2426.query_element_ran", note="one query over op events and the journal."
)
def test_element_ran_one_query():
    """"""
    import tempfile

    from src.journal import store

    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect_op_store(tmp)
        conn.execute(
            "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
            "outcome, duration_ms, host, origin) VALUES ('2026-11-10T01:00:00', 'COM-1', 'run', "
            "'op/finished', 'info', 'm', 'ok', 5.0, 'h', 'live')"
        )
        conn.commit()
        conn.close()
        ran = store.element_ran_since(tmp, "COM-1", "2026-11-01")
        assert ran["ran"] and ran["outcome"] == "ok" and ran["source"] == "op_events"
        assert not store.element_ran_since(tmp, "COM-1", "2026-11-11")["ran"]
        assert not store.element_ran_since(tmp, "COM-9", "2026-11-01")["ran"]


@verifies(
    "COM-2425.check_observable", note="an operation emitting no event is unobservable."
)
def test_uninstrumented_operation_unobservable(monkeypatch):
    """"""
    from src import tracing
    from src.storage.models import Element

    monkeypatch.setattr(tracing, "_operation_registry", {})
    element = Element(
        id="COM-1", aspect="modules", element_type="component", title="Runtime"
    )
    assert tracing.check_observable(element)["verdict"] == "unobservable"
    assert (
        tracing.check_observable("COM-0.no_such_operation")["verdict"] == "unobservable"
    )


@verifies("COM-2425", "COM-2425.check_observable")
def test_unobservable_runtime_element_refused(tmp_path, monkeypatch, _in_model):
    """Runtime claims require a decorated operation at verification."""
    from src import tracing
    from src.code_index.bindings import refresh_held_index
    from src.config.engine import MethodologyEngine
    from src.storage.models import Element

    monkeypatch.setattr(tracing, "_operation_registry", {})
    runtime = Element(
        id="COM-9996",
        aspect="modules",
        element_type="component",
        title="Runtime",
        status="tested",
    )
    assert tracing.check_observable(runtime)["verdict"] == "unobservable"
    engine = object.__new__(MethodologyEngine)
    # Operator change 2026-11-20: «unobservable» is a finding, not a failed verify -- the element is
    # tested on passing criteria and stays unconfirmed (a user project has no decorated operations).
    from src.storage.models import ElementStatus

    assert (
        engine.settle_element_status(runtime, criteria_passed=True)
        == ElementStatus.TESTED
    )
    operation = tracing.implements("COM-9996.run")(lambda: 1)
    assert tracing.check_observable(runtime)["operations"] == ["COM-9996.run"]
    assert tracing.get_implementation("COM-9996.run") is operation
    code = tmp_path / "runtime.py"
    code.write_text('def run():\n    """@implements COM-9996.run"""\n    pass\n')
    assert (
        tracing.check_observable(runtime, project_path=tmp_path)["verdict"]
        == "unobservable"
    )
    code.write_text(
        '@implements("COM-9996.run", note="actual declaration")\ndef run():\n    pass\n'
    )
    refresh_held_index(tmp_path)  # the change notification (COM-2590)
    assert (
        tracing.check_observable(runtime, project_path=tmp_path)["verdict"]
        == "observable"
    )


@pytest.mark.parametrize("element_type", ["document", "data", "configuration"])
@verifies("COM-2425", "COM-2425.check_observable")
def test_document_element_not_refused_unobservable(tmp_path, monkeypatch, element_type):
    """Non-runtime elements confirm through passed criteria and shipping."""
    from src import tracing
    from src.config.engine import MethodologyEngine
    from src.storage.models import Element, ElementStatus

    monkeypatch.setattr(tracing, "_operation_registry", {})
    element = Element(
        id="DOC-9996",
        aspect="modules",
        element_type=element_type,
        title="Non-runtime element",
        status="tested",
    )
    observable = tracing.check_observable(element, project_path=tmp_path)
    assert observable["verdict"] == "observable"
    assert observable["runtime"] is False
    assert observable["operations"] == []

    engine = object.__new__(MethodologyEngine)
    promotion = {
        "ts": "2026-11-18T12:00:00+00:00",
        "payload": {
            "element_ids": [element.id],
            "revision": "shipped-revision",
        },
    }
    assert (
        engine.settle_element_status(
            element,
            criteria_passed=False,
            promotion=promotion,
            project_path=tmp_path,
        )
        == ElementStatus.TESTED
    )
    assert (
        engine.settle_element_status(
            element,
            criteria_passed=True,
            project_path=tmp_path,
        )
        == ElementStatus.TESTED
    )
    assert (
        engine.settle_element_status(
            element,
            criteria_passed=True,
            promotion=promotion,
            project_path=tmp_path,
        )
        == ElementStatus.CONFIRMED
    )


@verifies("COM-2425", "COM-2425.check_observable")
def test_document_element_confirmed_by_promotion(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/test_tracing.py -k document_element_confirmed_by_promotion -- stub: fill it, do not rename it."""
    from src import tracing
    from src.config.engine import MethodologyEngine
    from src.storage.models import Element, ElementStatus

    monkeypatch.setattr(tracing, "_operation_registry", {})
    element = Element(
        id="DOC-9995",
        aspect="modules",
        element_type="document",
        title="Shipped document",
        status="tested",
        attributes={"tested_at": "2026-11-18T11:00:00+00:00"},
    )
    observable = tracing.check_observable(element, project_path=tmp_path)
    assert observable["verdict"] == "observable"
    assert observable["reason"] == "no runtime behaviour"

    promotion = {
        "ts": "2026-11-18T12:00:00+00:00",
        "payload": {"element_ids": [element.id], "revision": "shipped-revision"},
    }
    evidence = tracing.derive_live_evidence(element, promotion, project_path=tmp_path)
    assert evidence["verdict"] == "confirmed"
    assert evidence["promotion"] == promotion
    assert "observation" not in evidence

    for unlisted in (
        {**promotion, "payload": {**promotion["payload"], "element_ids": ["DOC-x"]}},
        {**promotion, "payload": {"revision": "shipped-revision"}},
    ):
        unlisted_evidence = tracing.derive_live_evidence(
            element, unlisted, project_path=tmp_path
        )
        assert unlisted_evidence["verdict"] == "confirmed"
        assert unlisted_evidence["promotion"] == unlisted

    for unshipped in (
        None,
        {**promotion, "payload": {"element_ids": [element.id]}},
        {**promotion, "ts": "2026-11-18T10:00:00+00:00"},
    ):
        assert (
            tracing.derive_live_evidence(element, unshipped, project_path=tmp_path)[
                "verdict"
            ]
            == "waiting"
        )

    engine = object.__new__(MethodologyEngine)
    assert (
        engine.settle_element_status(
            element, criteria_passed=False, promotion=promotion, project_path=tmp_path
        )
        == ElementStatus.TESTED
    )
    assert (
        engine.settle_element_status(
            element, criteria_passed=True, promotion=promotion, project_path=tmp_path
        )
        == ElementStatus.CONFIRMED
    )


@verifies("COM-2425", "COM-2425.check_observable")
def test_unobservable_project_without_markers_reaches_tested(
    tmp_path, monkeypatch, op_events
):
    """A project made by init with an undecorated calc.py: flagged once, never refused, tested."""
    from src import tracing
    from src.cli.commands_init import _scaffold_working_project
    from src.config.engine import MethodologyEngine
    from src.storage.models import Element, ElementStatus

    monkeypatch.setattr(tracing, "_operation_registry", {})
    _scaffold_working_project(tmp_path, seed_model=False)
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    element = Element(
        id="COM-001",
        aspect="modules",
        element_type="component",
        title="Calc",
        status=ElementStatus.REVIEWED,
    )
    found = tracing.check_observable(element, project_path=tmp_path)
    assert found["verdict"] == "unobservable"
    assert found["operations"] == []

    engine = object.__new__(MethodologyEngine)
    assert (
        engine.settle_element_status(
            element, criteria_passed=True, project_path=tmp_path
        )
        == ElementStatus.TESTED
    )
    flagged = [e for e in op_events if e[1].get("operation") == "element/unobservable"]
    assert len(flagged) == 1, op_events
    assert "COM-001" in str(flagged[0])


@verifies("COM-2523.stamp_build_revision", note="a module under a revisions directory")
def test_build_revision_from_pinned_dir(tmp_path, monkeypatch, op_events):
    """
    is stamped with the directory name, in the payload and writer_id.revision."""
    from src import tracing

    revision = "3a75890d1787f837a73460f203cbad89d5c4c33e4c811abfa80d462f562f3af7"
    module = (
        tmp_path / "builds" / "project" / "revisions" / revision / "src" / "tracing.py"
    )
    module.parent.mkdir(parents=True)
    module.write_text("")
    monkeypatch.delenv("SPEC_EDITOR_REVISION", raising=False)
    monkeypatch.setattr(tracing, "__file__", str(module))
    assert tracing.stamp_build_revision() == revision

    tracing.emit_op_event(
        "op/finished", "info", "done", {"a": 1}, element_id="COM-2523", operation="op"
    )
    [(_event, record)] = [e for e in op_events if e[1]["operation"] == "op"]
    assert record["payload"] == {"a": 1, "build_revision": revision}
    assert record["writer_id"] == {"revision": revision}


@verifies(
    "COM-2523.stamp_build_revision",
    note="emits one op/finished event with outcome ok per process start.",
)
def test_stamp_build_revision_emits_op_finished(monkeypatch, op_events):
    """COM-2523.stamp_build_revision emits one op/finished event with outcome ok per process start."""
    from src import tracing

    monkeypatch.setenv("SPEC_EDITOR_REVISION", "rev-process-start")
    monkeypatch.setattr(tracing, "_once_per_process_emitted", set())
    ok_index = tracing.stamp_build_revision.__armed_index__ + tracing._OK
    prev_armed = tracing._armed_state[ok_index]
    tracing._armed_state[ok_index] = 1
    try:
        assert tracing.stamp_build_revision.__emits_op_events__ is True
        assert tracing.current_code_fingerprint("COM-2523.stamp_build_revision")

        # Before a project is bound, no event is emitted and the process-start emission is preserved.
        bound = tracing._process_project
        monkeypatch.setattr(tracing, "_process_project", None)
        assert tracing.stamp_build_revision() == "rev-process-start"
        assert op_events == []

        # Once bound, repeated calls emit exactly one op/finished event with outcome ok.
        monkeypatch.setattr(tracing, "_process_project", bound)
        assert tracing.stamp_build_revision() == "rev-process-start"
        assert tracing.stamp_build_revision() == "rev-process-start"
        assert tracing.stamp_build_revision() == "rev-process-start"
    finally:
        tracing._armed_state[ok_index] = prev_armed

    finished = [
        record
        for kind, record in op_events
        if kind == "op/finished"
        and record["element_id"] == "COM-2523"
        and record["operation"] == "stamp_build_revision"
    ]
    assert len(finished) == 1, op_events
    assert finished[0]["outcome"] == "ok"
    assert finished[0]["payload"]["build_revision"] == "rev-process-start"
    assert finished[0]["writer_id"] == {"revision": "rev-process-start"}
