""""""

import copy
import sqlite3
import threading

import pytest

from src.journal import store
from src.journal.projections import PROJECTIONS, get_projection, save_projection
from src.journal.projections import cache as cache_module
from src.journal.projections.base import apply
from src.journal.projections.cache import ProjectionCache, projection_saves_forbidden
from src.journal.reader import JournalReader
from src.journal.seq_cache import sweep_seq_reads
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies

implements_module(
    "COM-2690", "REQ-476", note="projection reads and the sole writer boundary."
)


@pytest.mark.parametrize("key", ["duty", "task_records"])
@pytest.mark.parametrize("checkpoint", [False, True])
def test_projection_read_folds_without_any_database_write(
    tmp_path, monkeypatch, key, checkpoint
):
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "first"}, run_id="first")
    if checkpoint:
        save_projection(tmp_path, key)
    before = ProjectionCache(tmp_path)._slot_text(key)
    writer.append("run/start", {"label": "second"}, run_id="second")
    live_key = (str(tmp_path.resolve()), key)
    live_before = copy.deepcopy(cache_module._LIVE.get(live_key))
    expected = apply(PROJECTIONS[key], JournalReader(tmp_path).iter_events())
    from pathlib import Path

    from src import tracing

    tracing.drain_op_events(timeout=2.0)
    store.close_all_journal_connections()
    target_root = Path(tmp_path).resolve()
    owner_thread = threading.get_ident()
    opened = []
    writes = []
    statements = []
    real_open = store.open_journal_connection

    def authorize(action, arg1, arg2, database, source):
        if action in {
            sqlite3.SQLITE_INSERT,
            sqlite3.SQLITE_UPDATE,
            sqlite3.SQLITE_DELETE,
            sqlite3.SQLITE_CREATE_TABLE,
            sqlite3.SQLITE_CREATE_INDEX,
        }:
            writes.append((action, arg1))
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def open_read(path):
        conn = real_open(path)
        if threading.get_ident() == owner_thread and Path(
            path
        ).resolve().is_relative_to(target_root):
            conn.set_authorizer(authorize)
            conn.set_trace_callback(statements.append)
            opened.append(conn)
        return conn

    with monkeypatch.context() as reads:
        reads.setattr(cache_module, "FOLD_CHUNK", 1)
        reads.setattr(
            cache_module,
            "_report_rebuild",
            lambda *a: pytest.fail("read journaled progress"),
        )
        reads.setattr(store, "open_journal_connection", open_read)
        try:
            assert get_projection(tmp_path, key) == expected
            assert get_projection(tmp_path, key) == expected
            assert ProjectionCache(tmp_path)._slot_text(key) == before
            # COM-2299: with no live state yet, the read keeps what it loaded
            # (here nothing stored: the initial state), never its folded copy.
            kept = live_before or (PROJECTIONS[key].initial(), 0)
            assert cache_module._LIVE.get(live_key) == kept
            assert not writes
            assert not any("BEGIN IMMEDIATE" in sql.upper() for sql in statements)
        finally:
            for conn in opened:
                conn.set_authorizer(None)
                conn.set_trace_callback(None)
    assert save_projection(tmp_path, key) == expected
    assert ProjectionCache(tmp_path)._slot_text(key) != before


@verifies("COM-2868")
@pytest.mark.parametrize("checkpoint", [False, True])
def test_projection_read_resumes_its_view_without_changing_writer(
    tmp_path, monkeypatch, checkpoint
):
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {}, run_id="first")
    if checkpoint:
        save_projection(tmp_path, "duty")
    first = get_projection(tmp_path, "duty")
    live_key = (str(tmp_path.resolve()), "duty")
    kept = copy.deepcopy(cache_module._LIVE[live_key])
    appended = writer.append("run/start", {}, run_id="second")
    expected = apply(PROJECTIONS["duty"], JournalReader(tmp_path).iter_events())
    decoded = []
    construct = cache_module.JournalEvent.model_construct

    def counting(*args, **values):
        decoded.append(values["seq"])
        return construct(*args, **values)

    with monkeypatch.context() as reads:
        reads.setattr(cache_module.JournalEvent, "model_construct", counting)
        assert get_projection(tmp_path, "duty") == expected
        assert get_projection(tmp_path, "duty") == expected
    assert decoded == [appended.seq]
    assert first["last_seq"] < appended.seq
    assert cache_module._LIVE[live_key] == kept
    assert save_projection(tmp_path, "duty") == expected


@pytest.mark.parametrize("boundary", [sweep_seq_reads, projection_saves_forbidden])
@pytest.mark.parametrize(
    "operation", ["get", "rebuild", "rebuild_all", "_save", "_save_meta"]
)
def test_all_projection_save_paths_refused_in_sweep_and_duty(
    tmp_path, boundary, operation
):
    JournalWriter(tmp_path).append("run/start", {}, run_id="first")
    save_projection(tmp_path, "task_records")
    cache = ProjectionCache(tmp_path)
    before = cache._slot_text("task_records")
    live_before = copy.deepcopy(cache_module._LIVE)
    projection = PROJECTIONS["task_records"]
    with boundary(), pytest.raises(RuntimeError, match="projection writer"):
        if operation == "rebuild_all":
            cache.rebuild_all([projection], JournalReader(tmp_path))
        elif operation == "_save":
            cache._save(projection, projection.initial(), 0)
        elif operation == "_save_meta":
            cache._save_meta(projection.key, projection.initial(), 0)
        else:
            getattr(cache, operation)(projection, JournalReader(tmp_path))
    assert cache._slot_text("task_records") == before
    assert live_before == cache_module._LIVE


def test_projection_writes_have_one_owner_across_keys(tmp_path, monkeypatch):
    JournalWriter(tmp_path).append("run/start", {}, run_id="first")
    entered = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()
    errors = []
    real_fold = ProjectionCache._get_locked

    def fold(self, projection, *args):
        if projection.key == "duty":
            entered.set()
            assert release.wait(5)
        else:
            second_entered.set()
        return real_fold(self, projection, *args)

    monkeypatch.setattr(ProjectionCache, "_get_locked", fold)

    def write(key):
        try:
            save_projection(tmp_path, key)
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=write, args=("duty",))
    second = threading.Thread(target=write, args=("task_attribution",))
    first.start()
    try:
        assert entered.wait(5)
        second.start()
        assert not second_entered.wait(0.05)
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive() and not errors
    assert second_entered.is_set()


def test_projection_read_ignores_provisional_pending_telemetry(tmp_path):
    """Pending telemetry (wait_on_read=False) must not advance _READ_VIEWS past
    the committed journal head and force full re-folds on subsequent reads."""
    from src.journal.models import JournalEvent, now_ts

    writer = JournalWriter(tmp_path)
    first = writer.append("run/start", {}, run_id="first")
    reader = JournalReader(tmp_path)
    cache = ProjectionCache(tmp_path)
    projection = PROJECTIONS["run_metrics"]
    pending = JournalEvent(
        seq=1, ts=now_ts(), kind="mcp/tool_called", payload={"tool": "projection_get"}
    )
    store.add_pending(tmp_path, pending, wait_on_read=False)
    try:
        state_1 = cache.read_projection_in_memory(projection, reader)
        live_key = (str(tmp_path.resolve()), "run_metrics")
        assert state_1["last_seq"] == first.seq
        assert cache_module._READ_VIEWS[live_key][2] == first.seq
        assert cache.last_restore["tail_events"] == first.seq

        state_2 = cache.read_projection_in_memory(projection, reader)
        assert state_2 is state_1
        assert cache.last_restore["tail_events"] == 0
        assert not cache.last_restore["full_fold"]
    finally:
        store.discard_pending(tmp_path, pending)


def test_projection_read_waits_for_own_events_before_cached_fast_return(tmp_path):
    """A thread that queued its own wait_on_read=True event must wait before
    taking the warm-cache fast return so it never reads stale state."""
    import threading
    import time

    from src.journal.models import JournalEvent, now_ts

    writer = JournalWriter(tmp_path)
    first = writer.append("run/start", {}, run_id="first")
    reader = JournalReader(tmp_path)
    cache = ProjectionCache(tmp_path)
    projection = PROJECTIONS["run_metrics"]

    # Warm the cache at first.seq.
    warm = cache.read_projection_in_memory(projection, reader)
    assert warm["last_seq"] == first.seq

    # Queue an own event (wait_on_read=True) and commit it from a background thread.
    own = JournalEvent(seq=1, ts=now_ts(), kind="run/start", run_id="second")
    store.add_pending(tmp_path, own, wait_on_read=True)

    def _commit_own():
        time.sleep(0.03)
        writer.append("run/start", {}, run_id="second")
        store.discard_pending(tmp_path, own)

    t = threading.Thread(target=_commit_own)
    t.start()
    try:
        fresh = cache.read_projection_in_memory(projection, reader)
        assert fresh["last_seq"] == first.seq + 1
    finally:
        t.join(5)
        store.discard_pending(tmp_path, own)
