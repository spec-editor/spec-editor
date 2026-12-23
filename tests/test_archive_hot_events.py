""""""

import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from src.config.project_runtime_paths import project_runtime_dir
from src.journal.store import archive_hot_events
from src.journal.store import connect_op_store as connect
from src.journal.store import op_db_path as db_path
from src.mcp.runtime_tools import query_runtime
from src.tracing import implements_module, verifies

implements_module(
    "COM-944",
    note="@implements COM-1062 — archive_hot_events: 24 h hot window, hot store under the cap.",
)


def _insert(project, ts, n):
    conn = connect(project)
    for i in range(n):
        conn.execute(
            "INSERT INTO op_events (ts, element_id, operation, event, level, message, host) "
            "VALUES (?, 'COM-1', 'op', 'op/finished', 'info', 'm', 'h')",
            [ts],
        )
    conn.close()


def test_archive_moves_old_rows_vacuums_and_truncates_wal(tmp_path):
    project = tmp_path / "target"
    old = (datetime.now(UTC) - timedelta(days=5)).isoformat()
    new = datetime.now(UTC).isoformat()
    _insert(project, old, 300)
    _insert(project, new, 2)
    assert archive_hot_events(project) == 300
    live = db_path(project)
    hot_conn = sqlite3.connect(live)
    arch_conn = sqlite3.connect(live.with_name("events_archive.db"))
    try:
        hot = hot_conn.execute("SELECT COUNT(*) FROM op_events").fetchone()[0]
        assert hot == 2
        assert arch_conn.execute("SELECT COUNT(*) FROM op_events").fetchone()[0] == 300
    finally:
        hot_conn.close()
        arch_conn.close()
    wal = live.with_name(live.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    assert archive_hot_events(project) == 0


def test_readers_see_only_hot_store(tmp_path):
    project = tmp_path / "target"
    old = (datetime.now(UTC) - timedelta(days=5)).isoformat()
    _insert(project, old, 3)
    _insert(project, datetime.now(UTC).isoformat(), 1)
    archive_hot_events(project)
    result = query_runtime(project)
    assert len(result["events"]) == 1


def test_archive_enforces_size_cap(tmp_path, monkeypatch):
    import src.journal.store as store

    _insert(tmp_path, datetime.now(UTC).isoformat(), 2000)
    monkeypatch.setattr(store, "HOT_STORE_MAX_BYTES", 1)
    assert archive_hot_events(tmp_path) > 0
    hot = (
        sqlite3.connect(db_path(tmp_path))
        .execute("SELECT COUNT(*) FROM op_events")
        .fetchone()[0]
    )
    assert hot < 2000


def test_window_is_24h_and_cap_is_200mb():
    import src.journal.store as store

    assert store.HOT_EVENT_HOURS == 24
    assert store.HOT_STORE_MAX_BYTES == 200 * 1024 * 1024


def test_archive_boundary_25h_moved_23h_kept(tmp_path):
    project = tmp_path / "target"
    _insert(project, (datetime.now(UTC) - timedelta(hours=25)).isoformat(), 4)
    _insert(project, (datetime.now(UTC) - timedelta(hours=23)).isoformat(), 3)
    assert archive_hot_events(project) == 4
    conn = sqlite3.connect(db_path(project))
    try:
        assert conn.execute("SELECT COUNT(*) FROM op_events").fetchone()[0] == 3
    finally:
        conn.close()


def test_archive_uses_own_file_and_leaves_journal_untouched(tmp_path):
    _insert(tmp_path, (datetime.now(UTC) - timedelta(days=2)).isoformat(), 5)
    journal = project_runtime_dir(tmp_path) / "events.db"
    jconn = sqlite3.connect(journal)
    jconn.execute("CREATE TABLE events (id INTEGER)")
    jconn.execute(
        "BEGIN IMMEDIATE"
    )  # journal writer held open: archive must not need it
    try:
        assert archive_hot_events(tmp_path) == 5
    finally:
        jconn.execute("ROLLBACK")
        jconn.close()
    assert db_path(tmp_path) != journal
    assert db_path(tmp_path).with_name("events_archive.db").is_file()


def test_archive_runs_with_live_writer_connection(tmp_path):
    _insert(tmp_path, (datetime.now(UTC) - timedelta(days=2)).isoformat(), 5)
    writer = connect(tmp_path)  # server stays up, connection open
    try:
        assert archive_hot_events(tmp_path) == 5
        writer.execute(
            "INSERT INTO op_events (ts, element_id, operation, event, level, message, host) "
            "VALUES (?, 'COM-1', 'op', 'op/finished', 'info', 'm', 'h')",
            [datetime.now(UTC).isoformat()],
        )
        # Own rows only: traced calls append their events to the same store.
        own = "SELECT COUNT(*) FROM op_events WHERE element_id = 'COM-1'"
        assert writer.execute(own).fetchone()[0] == 1
    finally:
        writer.close()


def test_hourly_loop_archives_without_operator(tmp_path, monkeypatch):
    import src.journal.store as store

    _insert(tmp_path, (datetime.now(UTC) - timedelta(days=2)).isoformat(), 5)

    class _StopLoop(Exception):
        """Ends the loop after one pass without signalling the process."""

    def stop(_):
        raise _StopLoop

    # Proxy the module's ``time`` so the shared time.sleep is left alone.
    class _Time:
        sleep = staticmethod(stop)

        def __getattr__(self, name):
            return getattr(time, name)

    stub = _Time()
    monkeypatch.setattr(store, "time", stub)
    with pytest.raises(_StopLoop):
        store.run_hourly_archive(tmp_path)
    assert (
        sqlite3.connect(db_path(tmp_path))
        .execute("SELECT COUNT(*) FROM op_events WHERE element_id = 'COM-1'")
        .fetchone()[0]
        == 0
    )


def test_archive_hot_events_archives_journal_store_after_3_days(tmp_path):
    from src.journal.models import JournalEvent
    from src.journal.store import append_event

    for days in (5, 4, 1, 0):
        append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts=(datetime.now(UTC) - timedelta(days=days)).isoformat(),
                kind="t/k",
                payload={},
            ),
        )
    _insert(tmp_path, (datetime.now(UTC) - timedelta(hours=30)).isoformat(), 2)
    assert archive_hot_events(tmp_path) == 2  # op window stays 24 h
    live = project_runtime_dir(tmp_path) / "events.db"
    assert (
        sqlite3.connect(live)
        .execute(
            "SELECT COUNT(*) FROM journal_events WHERE json_extract(data, '$.kind') = 't/k'"
        )
        .fetchone()[0]
        == 2
    )
    arch = sqlite3.connect(live.with_name("journal_archive.db"))
    assert (
        arch.execute(
            "SELECT COUNT(*) FROM journal_events WHERE json_extract(data, '$.kind') = 't/k'"
        ).fetchone()[0]
        == 2
    )


@verifies(
    "COM-603", note="marker count = rows left, last_seq unchanged, after archiving."
)
def test_archive_hot_events_marker_rewritten_with_rows_left_and_last_seq(tmp_path):
    """"""
    from src.journal import continuity
    from src.journal.models import JournalEvent
    from src.journal.store import append_event

    for days in (5, 4, 1, 0):
        append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts=(datetime.now(UTC) - timedelta(days=days)).isoformat(),
                kind="t/k",
                payload={},
            ),
        )
    continuity._write_marker(tmp_path, 4, 4)
    before = continuity.read_marker(tmp_path)
    archive_hot_events(tmp_path)
    live = project_runtime_dir(tmp_path) / "events.db"
    left = (
        sqlite3.connect(live)
        .execute("SELECT COUNT(*) FROM journal_events")
        .fetchone()[0]
    )
    assert left == 2
    assert continuity.read_marker(tmp_path) == {
        "count": left,
        "last_seq": before["last_seq"],
    }


def _journal(project, n, ts):
    from src.journal import store

    conn = store.connect(project)
    conn.execute("BEGIN")
    conn.executemany(
        "INSERT INTO journal_events (ts, data) VALUES (?, ?)",
        [(ts, '{"kind": "t/k", "pad": "' + "x" * 400 + '"}') for _ in range(n)],
    )
    conn.execute("COMMIT")


@verifies("COM-1388", note="@implements COM-844 — archive_hot_events copies in small")
def test_archive_hot_events_batch_lock_idle_points_and_byte_bound(
    tmp_path, monkeypatch
):
    """
    batches, each holding the writer lock at most 100 ms with the lock released
    between them; concurrent writes succeed; no busy_timeout of 0; the archive and
    the WAL checkpoint wait for an idle point; past the byte bound the oldest rows go first."""
    import threading
    import time

    import src.journal.store as store

    old = (datetime.now(UTC) - timedelta(days=5)).isoformat()
    _journal(tmp_path, 3000, old)
    _insert(tmp_path, old, 3000)
    monkeypatch.setattr(store, "ARCHIVE_BATCH_ROWS", 200)

    held: list[float] = []
    for name in ("_move_journal_rows", "_move_op_rows"):
        real = getattr(store, name)

        def timed(*a, _real=real, **k):
            began = time.monotonic()
            try:
                return _real(*a, **k)
            finally:
                held.append(time.monotonic() - began)

        monkeypatch.setattr(store, name, timed)

    # Not at an idle point (a journal write in flight): nothing moves, no checkpoint.
    wal = db_path(tmp_path).with_name("op_events.db-wal")
    monkeypatch.setattr(store, "_write_started", [time.monotonic()])
    assert store.archive_hot_events(tmp_path) == 0
    assert held == [] and wal.stat().st_size > 0  # no wal_checkpoint(TRUNCATE) ran
    store._write_started[0] = 0.0

    # Another process's writer keeps writing while the archive runs.
    written, errors = [], []

    def writer():
        conn = sqlite3.connect(db_path(tmp_path), timeout=5)
        try:
            for _ in range(20):
                conn.execute(
                    "INSERT INTO op_events (ts, element_id, operation, event, level, message, host) "
                    "VALUES (?, 'COM-1', 'op', 'op/finished', 'info', 'm', 'h')",
                    [datetime.now(UTC).isoformat()],
                )
                conn.commit()
                written.append(1)
                time.sleep(0.001)
        except sqlite3.Error as exc:
            errors.append(exc)
        finally:
            conn.close()

    thread = threading.Thread(target=writer)
    thread.start()
    assert store.archive_hot_events(tmp_path) == 3000
    thread.join()
    assert errors == [] and len(written) == 20
    assert len(held) > 2 and max(held) <= store.ARCHIVE_BATCH_MAX_S
    live = project_runtime_dir(tmp_path) / "events.db"
    assert (
        sqlite3.connect(live)
        .execute(
            "SELECT COUNT(*) FROM journal_events WHERE json_extract(data, '$.kind') = 't/k'"
        )
        .fetchone()[0]
        == 1
    )

    # No connection the journal writes through ever waits 0.
    assert store._BUSY_TIMEOUT_S >= 5
    conn = store.connect(tmp_path)
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 5000
    token = store.busy_deadline.set(
        time.monotonic() - 10
    )  # an expired delivery deadline
    try:
        assert store._busy_timeout() > 0
        store._rearm_busy(conn)
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] > 0
    finally:
        store.busy_deadline.reset(token)
        store._rearm_busy(conn)
        conn.execute(f"PRAGMA busy_timeout = {int(store._BUSY_TIMEOUT_S * 1000)}")

    # Byte bound: rows inside the 3-day window but past the 24 h floor, over the bound -> oldest go first.
    project = tmp_path / "bytes"
    _journal(project, 2000, (datetime.now(UTC) - timedelta(days=2)).isoformat())
    jconn = store.connect(project)
    in_use = store._hot_bytes(jconn)
    monkeypatch.setattr(store, "JOURNAL_HOT_MAX_BYTES", in_use // 2)
    store.archive_hot_events(project)
    assert store._hot_bytes(jconn) <= in_use // 2
    arch = sqlite3.connect(project_runtime_dir(project) / "journal_archive.db")
    seqs = [r[0] for r in arch.execute("SELECT seq FROM journal_events ORDER BY seq")]
    assert seqs and seqs == list(range(1, len(seqs) + 1))  # the oldest, in order
    left = [r[0] for r in jconn.execute("SELECT seq FROM journal_events ORDER BY seq")]
    assert left[0] == seqs[-1] + 1 and left[-1] == 2000


@verifies("COM-1388", note="300 MB of op_events in the shared events.db and 1 000")
def test_archive_hot_events_byte_bound_journal_rows_only(tmp_path):
    """
    journal rows of today: the archive moves 0 journal rows; the bound counts
    journal_events rows only."""
    import src.journal.store as store

    _journal(tmp_path, 1000, datetime.now(UTC).isoformat())
    conn = store.connect(tmp_path)
    conn.execute("CREATE TABLE op_events (seq INTEGER PRIMARY KEY, payload BLOB)")
    conn.execute(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 300) "
        "INSERT INTO op_events (payload) SELECT zeroblob(1024 * 1024) FROM n"
    )
    assert store.db_path(tmp_path).stat().st_size > store.JOURNAL_HOT_MAX_BYTES
    assert store._hot_bytes(conn) < 1000 * 500  # the rows' data, not the file
    store.archive_hot_events(tmp_path)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM journal_events WHERE json_extract(data, '$.kind') = 't/k'"
        ).fetchone()[0]
        == 1000
    )
    arch = project_runtime_dir(tmp_path) / "journal_archive.db"
    assert (
        sqlite3.connect(arch)
        .execute("SELECT COUNT(*) FROM journal_events")
        .fetchone()[0]
        == 0
    )


@verifies("COM-1400", note="over the byte bound only rows older than 24 h move;")
def test_archive_hot_events_archive_floor(tmp_path, monkeypatch):
    """
    the run that reaches the floor stops and journals journal/archive-floor {rows_left, bytes}."""
    import json

    import src.journal.store as store
    from src import tracing

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())

    _journal(tmp_path, 300, (datetime.now(UTC) - timedelta(hours=30)).isoformat())
    _journal(tmp_path, 200, (datetime.now(UTC) - timedelta(hours=2)).isoformat())
    monkeypatch.setattr(store, "JOURNAL_HOT_MAX_BYTES", 1)
    monkeypatch.setattr(store, "ARCHIVE_BATCH_ROWS", 64)
    assert store.JOURNAL_HOT_MIN_HOURS == 24
    store.archive_hot_events(tmp_path)
    conn = store.connect(tmp_path)
    floor = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
    kept = conn.execute(
        "SELECT COUNT(*) FROM journal_events WHERE json_extract(data, '$.kind') = 't/k'"
    ).fetchone()[0]
    assert kept == 200
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM journal_events WHERE ts < ?", [floor]
        ).fetchone()[0]
        == 0
    )
    arch = sqlite3.connect(project_runtime_dir(tmp_path) / "journal_archive.db")
    assert arch.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == 300
    floors = [
        json.loads(d)["payload"]
        for (d,) in conn.execute(
            "SELECT data FROM journal_events WHERE json_extract(data, '$.kind') = 'journal/archive-floor'"
        )
    ]
    assert len(floors) == 1
    assert floors[0]["rows_left"] == 200
    assert floors[0]["bytes"] > 0


@verifies("COM-964", note="one shutdown close; a closed handle is never reused.")
def test_journal_connection_lifetime_close_all_and_use_after_close(tmp_path):
    """"""
    from src.journal import store

    conn = store.connect(tmp_path)
    cursor = conn.execute("SELECT 1 UNION ALL SELECT 2")
    assert store.journal_connection_counts()["open"] >= 1
    store.close_all_journal_connections()
    assert store.journal_connection_counts() == {"open": 0, "threads": 0}
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        cursor.fetchone()
    store.close_all_journal_connections()  # repeated teardown is harmless
    fresh = store.connect(tmp_path)
    assert fresh is not conn
    assert fresh.execute("SELECT 1").fetchone()[0] == 1


def test_journal_connection_lifetime_close_waits_for_query(tmp_path):
    """COM-964: teardown cannot close SQLite underneath an active query."""
    from src.journal import store

    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    errors = []
    conn = store.connect(tmp_path)

    def blocked():
        entered.set()
        assert release.wait(5)
        return 1

    conn.create_function("blocked", 0, blocked)

    def query():
        try:
            conn.execute("SELECT blocked()")
        except BaseException as exc:
            errors.append(exc)

    def close():
        try:
            store.close_all_journal_connections()
        finally:
            closed.set()

    reader = threading.Thread(target=query)
    closer = threading.Thread(target=close)
    reader.start()
    try:
        assert entered.wait(5)
        closer.start()
        assert not closed.wait(0.05)
    finally:
        release.set()
        reader.join(timeout=5)
        if closer.ident is not None:
            closer.join(timeout=5)
    assert not reader.is_alive() and not closer.is_alive()
    assert not errors
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_journal_connection_lifetime_shutdown_blocks_connections_and_cursors(
    tmp_path, monkeypatch
):
    """COM-964: a cached cursor cannot touch SQLite during interpreter teardown."""
    from src.journal import store

    conn = store.connect(tmp_path)
    cursor = conn.execute("SELECT 1 UNION ALL SELECT 2")
    monkeypatch.setattr(sys, "is_finalizing", lambda: True)
    for use in (
        lambda: conn.execute("SELECT 1"),
        cursor.fetchone,
        cursor.fetchall,
        lambda: next(cursor),
        lambda: store.connect(tmp_path),
    ):
        with pytest.raises(sqlite3.ProgrammingError, match="shutdown"):
            use()


def test_journal_connection_lifetime_repeated_process_start_stop(tmp_path):
    """COM-964: real stand lifetimes close held handles before module teardown."""
    script = textwrap.dedent(
        """
        import atexit
        import sqlite3
        import sys
        import threading

        handles = []

        def verify_shutdown():
            for handle in handles:
                try:
                    handle.execute('SELECT 1')
                except sqlite3.ProgrammingError:
                    pass
                else:
                    raise AssertionError('journal handle survived shutdown')
            try:
                store.connect(sys.argv[1])
            except sqlite3.ProgrammingError:
                print('closed-before-teardown', flush=True)
            else:
                raise AssertionError('journal reopened during shutdown')

        # Registered first, this verifies the store's later atexit hook ran.
        atexit.register(verify_shutdown)
        from src.journal import store

        conn = store.connect(sys.argv[1])
        handles.extend([conn, conn.execute('SELECT 1')])

        def read():
            c = store.connect(sys.argv[1])
            assert c.execute('SELECT 1').fetchone() == (1,)

        threads = [threading.Thread(target=read) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert store.journal_connection_counts() == {'open': 1, 'threads': 1}
        """
    )
    for _ in range(3):
        result = subprocess.run(
            [sys.executable, "-X", "faulthandler", "-c", script, str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert "closed-before-teardown" in result.stdout
        assert "Exception ignored in atexit" not in result.stderr


def test_move_journal_rows_uses_ts_index_and_skips_write_lock_when_empty(tmp_path):
    from src.journal import store

    old_ts = (datetime.now(UTC) - timedelta(days=5)).isoformat()
    fresh_ts = datetime.now(UTC).isoformat()
    _journal(tmp_path, 3, fresh_ts)

    conn = store.connect(tmp_path)
    assert conn is not None
    try:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT seq FROM main.journal_events "
            "WHERE ts < ? ORDER BY ts, seq LIMIT ?",
            [old_ts, 100],
        ).fetchall()
        plan_text = " ".join(str(row) for row in plan)
        assert "journal_events_ts" in plan_text

        # Hold the SQLite write lock from an independent handle: the pre-check
        # returns (0, 0) using the covering index without waiting for BEGIN IMMEDIATE.
        blocker = sqlite3.connect(store.db_path(tmp_path), timeout=0.05)
        blocker.execute("BEGIN IMMEDIATE")
        try:
            assert store._move_journal_rows(conn, tmp_path, old_ts, 100) == (0, 0)
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()

        # Archive eligible old rows while keeping MAX(seq) intact even when
        # the newest row itself has a timestamp older than cutoff.
        older_ts = (datetime.now(UTC) - timedelta(days=6)).isoformat()
        _journal(tmp_path, 2, older_ts)
        max_before = conn.execute(
            "SELECT MAX(seq) FROM main.journal_events"
        ).fetchone()[0]
        arch_path = project_runtime_dir(tmp_path) / "journal_archive.db"
        conn.execute(f"ATTACH DATABASE '{arch_path}' AS jarch")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS jarch.journal_events ("
            "seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, data TEXT NOT NULL)"
        )
        try:
            moved, size = store._move_journal_rows(conn, tmp_path, old_ts, 100)
        finally:
            conn.execute("DETACH DATABASE jarch")
        assert moved == 1
        assert size > 0
        assert (
            conn.execute("SELECT MAX(seq) FROM main.journal_events").fetchone()[0]
            == max_before
        )
    finally:
        conn.close()


def test_journal_connection_uses_wal_normal_synchronous(tmp_path):
    from src.journal import store

    conn = store.connect(tmp_path)
    assert conn is not None
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
    finally:
        conn.close()

    op_conn = connect(tmp_path)
    assert op_conn is not None
    try:
        assert op_conn.execute("PRAGMA synchronous").fetchone()[0] == 0
    finally:
        op_conn.close()


@verifies("COM-3111", "COM-3111.rollover_monthly_archives")
def test_monthly_archive_rollover_zstd_retention(tmp_path, monkeypatch):
    """Calendar-month rollover, zstd level 19 compression, unlimited default and retention pruning."""
    import src.journal.store as store
    from src.config.settings_model import (
        ARCHIVE_RETENTION_MONTHS_SETTING,
        SettingRefusedError,
        apply_setting,
        read_setting_origin,
    )

    project = tmp_path / "monthly"
    assert store.ARCHIVE_ZSTD_LEVEL == 19
    assert read_setting_origin(project, ARCHIVE_RETENTION_MONTHS_SETTING) == {
        "path": ARCHIVE_RETENTION_MONTHS_SETTING,
        "value": None,
        "origin": "default",
    }
    for bad in (0, -2, "nope", True):
        with pytest.raises(SettingRefusedError):
            apply_setting(project, ARCHIVE_RETENTION_MONTHS_SETTING, bad)

    # Seed 3 closed calendar months + 1 current hot row in both stores.
    months = ("2025-08", "2025-09", "2025-10")
    for month in months:
        ts = f"{month}-15T12:00:00+00:00"
        _journal(project, 3, ts)
        _insert(project, ts, 4)
    now_ts = datetime.now(UTC).isoformat()
    _journal(project, 1, now_ts)
    _insert(project, now_ts, 1)

    levels_used: list[int] = []
    real_compress = store._compress_zstd

    def spy_compress(src, dst, *, level=store.ARCHIVE_ZSTD_LEVEL):
        levels_used.append(level)
        return real_compress(src, dst, level=level)

    monkeypatch.setattr(store, "_compress_zstd", spy_compress)

    assert archive_hot_events(project) == 12
    assert levels_used and all(lvl == 19 for lvl in levels_used)

    # All 3 closed months rolled over and compressed with zstd; kept indefinitely by default.
    runtime_dir = project_runtime_dir(project)
    for month in months:
        j_zst = store.monthly_archive_path(project, "journal_archive", month)
        op_zst = store.monthly_archive_path(project, "events_archive", month)
        assert j_zst.is_file()
        assert op_zst.is_file()
        assert j_zst.read_bytes()[:4] == b"\x28\xb5\x2f\xfd"
        assert op_zst.read_bytes()[:4] == b"\x28\xb5\x2f\xfd"

        j_out = tmp_path / f"check_j_{month}.db"
        store._decompress_zstd(j_zst, j_out)
        j_conn = sqlite3.connect(j_out)
        try:
            assert (
                j_conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == 3
            )
        finally:
            j_conn.close()

        op_out = tmp_path / f"check_op_{month}.db"
        store._decompress_zstd(op_zst, op_out)
        op_conn = sqlite3.connect(op_out)
        try:
            assert op_conn.execute("SELECT COUNT(*) FROM op_events").fetchone()[0] == 4
        finally:
            op_conn.close()

    # Closed-month rows were removed from the active archive files.
    for archive_name, table in (
        ("journal_archive.db", "journal_events"),
        ("events_archive.db", "op_events"),
    ):
        conn = sqlite3.connect(runtime_dir / archive_name)
        try:
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        finally:
            conn.close()

    # Late-arriving rows for an already-closed month merge into its existing .db.zst.
    _journal(project, 2, "2025-10-20T09:00:00+00:00")
    _journal(project, 1, now_ts)  # keep MAX(seq) hot so both 2025-10 rows move
    _insert(project, "2025-10-20T09:00:00+00:00", 2)
    assert archive_hot_events(project) == 2
    j_oct = tmp_path / "check_j_2025-10_merged.db"
    store._decompress_zstd(
        store.monthly_archive_path(project, "journal_archive", "2025-10"), j_oct
    )
    with sqlite3.connect(j_oct) as conn:
        assert conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == 5

    # Configured retention in local.yaml prunes closed months older than N months.
    applied = apply_setting(project, ARCHIVE_RETENTION_MONTHS_SETTING, 2)
    assert applied["value"] == 2 and applied["origin"] == "local.yaml"
    res = store.rollover_monthly_archives(
        project, now=datetime(2025, 11, 15, tzinfo=UTC)
    )
    assert res["retention_months"] == 2
    assert res["level"] == 19
    assert res["pruned"]["journal_archive"] == ["2025-08"]
    assert res["pruned"]["events_archive"] == ["2025-08"]
    assert not store.monthly_archive_path(
        project, "journal_archive", "2025-08"
    ).exists()
    assert not store.monthly_archive_path(project, "events_archive", "2025-08").exists()
    for kept in ("2025-09", "2025-10"):
        assert store.monthly_archive_path(project, "journal_archive", kept).is_file()
        assert store.monthly_archive_path(project, "events_archive", kept).is_file()

    # Tightening retention to 1 month prunes 2025-09 and keeps 2025-10.
    apply_setting(project, ARCHIVE_RETENTION_MONTHS_SETTING, 1)
    res2 = store.rollover_monthly_archives(
        project, now=datetime(2025, 11, 15, tzinfo=UTC)
    )
    assert res2["pruned"]["journal_archive"] == ["2025-09"]
    assert res2["pruned"]["events_archive"] == ["2025-09"]
    assert not store.monthly_archive_path(
        project, "journal_archive", "2025-09"
    ).exists()
    assert not store.monthly_archive_path(project, "events_archive", "2025-09").exists()
    assert store.monthly_archive_path(project, "journal_archive", "2025-10").is_file()
    assert store.monthly_archive_path(project, "events_archive", "2025-10").is_file()
