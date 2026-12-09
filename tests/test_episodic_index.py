"""Project-level episodic indexing acceptance tests (COM-1851/1852/1853)."""

import multiprocessing
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Lock

import pytest
import yaml
from click.testing import CliRunner

from src.journal import reset_journal_cache, store
from src.journal.models import JournalEvent
from src.journal.writer import JournalWriter
from src.memory.episodic import EpisodicProvider, rebuild_episodic_index
from src.memory.episodic_index import index_bytes
from src.memory.episodic_policy import EpisodicPolicy, select_indexed_events
from src.tracing import verifies


@pytest.fixture(autouse=True)
def clean_journal():
    reset_journal_cache()
    yield
    reset_journal_cache()


def config(project, enabled=True, **limits):
    (project / "local.yaml").write_text(
        yaml.safe_dump({"memory": {"episodic": enabled, "episodic_limits": limits}})
    )


def state(project):
    with sqlite3.connect(store.db_path(project)) as conn:
        return conn.execute("SELECT high_water FROM index_state WHERE id=1").fetchone()[
            0
        ]


def _concurrent_process(project, barrier, output):
    provider = EpisodicProvider(project)
    provider.initialize("agent")
    barrier.wait(timeout=20)
    output.put(provider.index_new())


def test_episodic_concurrent_start_processes(tmp_path):
    writer = JournalWriter(tmp_path)
    for _ in range(20):
        writer.append("run/start", {"label": "useful"}, elements=["REQ-1", "REQ-1"])
    context = multiprocessing.get_context("spawn")
    barrier, output = context.Barrier(2), context.Queue()
    processes = [
        context.Process(target=_concurrent_process, args=(tmp_path, barrier, output))
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    try:
        counts = [output.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=20)
            assert process.exitcode == 0
        assert sorted(counts) == [0, 20]
        with sqlite3.connect(store.db_path(tmp_path)) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT seq) FROM events"
            ).fetchone() == (20, 20)
            assert conn.execute("SELECT COUNT(*) FROM element_seq").fetchone()[0] == 20
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO element_seq VALUES('REQ-1', 1)")
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
        output.close()


def test_episodic_concurrent_start_connection_bound(tmp_path, monkeypatch):
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "useful"})
    providers = [EpisodicProvider(tmp_path) for _ in range(12)]
    assert len({id(provider._indexer) for provider in providers}) == 1
    original = providers[0]._indexer.connection
    active, peak = 0, 0
    guard = Lock()

    @contextmanager
    def connection(policy):
        nonlocal active, peak
        with original(policy) as conn:
            with guard:
                active += 1
                peak = max(peak, active)
            try:
                yield conn
            finally:
                with guard:
                    active -= 1

    monkeypatch.setattr(providers[0]._indexer, "connection", connection)
    for provider in providers:
        provider.initialize("agent")
    assert peak == 0
    barrier = Barrier(len(providers))

    def recall(provider):
        barrier.wait(timeout=10)
        provider.index_new()
        return provider.search("useful")

    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        assert all(pool.map(recall, providers))
    assert peak == 1
    assert active == 0


@pytest.mark.parametrize(
    "error",
    [
        sqlite3.OperationalError("database is locked"),
        sqlite3.DatabaseError("corrupt"),
        sqlite3.ProgrammingError("failed read"),
    ],
)
def test_episodic_lock_keeps_mark_read_error(tmp_path, monkeypatch, error):
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {})
    provider = EpisodicProvider(tmp_path)
    assert provider.index_new() == 1
    mark = state(tmp_path)
    writer.append("run/end", {})

    def fail(conn):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(provider._indexer, "_read_mark", fail)
        patch.setattr(
            "src.memory.episodic_index.JournalReader",
            lambda *args: pytest.fail("failed mark must skip journal access"),
        )
        assert provider.index_new() == 0
    assert state(tmp_path) == mark
    assert provider.index_new() == 1
    with sqlite3.connect(store.db_path(tmp_path)) as conn:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT high_water FROM index_state WHERE id=1"
        ).fetchall()
        assert "INTEGER PRIMARY KEY" in str(plan)
        assert "SCAN" not in str(plan)
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2


def test_episodic_lock_keeps_mark_real_lock(tmp_path):
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {})
    provider = EpisodicProvider(tmp_path)
    provider.index_new()
    mark = state(tmp_path)
    writer.append("run/end", {})
    with sqlite3.connect(store.db_path(tmp_path)) as locked:
        locked.execute("BEGIN IMMEDIATE")
        token = store.busy_deadline.set(__import__("time").monotonic() + 0.05)
        try:
            assert provider.index_new() == 0
        finally:
            store.busy_deadline.reset(token)
        assert state(tmp_path) == mark
    assert provider.index_new() == 1


def test_episodic_kinds_truncation_retention(tmp_path, monkeypatch):
    config(tmp_path, payload_max_chars=80, retention_days=2, max_bytes=262144)
    writer = JournalWriter(tmp_path)
    for kind in ["agent/heartbeat", "sweep/profile", "code/snapshot"]:
        # Selection is independent of the journal's kind validation.
        event = JournalEvent.model_construct(
            seq=1, ts=datetime.now(UTC).isoformat(), kind=kind, payload={}
        )
        assert (
            list(
                select_indexed_events(
                    [event], EpisodicPolicy.load(tmp_path), datetime.now(UTC)
                )
            )
            == []
        )
    writer.append("run/start", {"text": "x" * 10000}, elements=["REQ-1"])
    provider = EpisodicProvider(tmp_path)
    provider.index_new()
    with sqlite3.connect(store.db_path(tmp_path)) as conn:
        assert len(conn.execute("SELECT payload_text FROM events").fetchone()[0]) == 80
        old = (datetime.now(UTC) - timedelta(days=3)).isoformat()
        conn.execute("UPDATE events SET ts=?", (old,))
    provider.index_new()
    assert provider.search("") == []
    assert provider.seqs_for_elements(["REQ-1"]) == set()
    for _ in range(200):
        writer.append("run/end", {"text": "retained " * 40}, elements=["REQ-1"])
    provider.index_new()
    with sqlite3.connect(store.db_path(tmp_path)) as conn:
        count, size = conn.execute(
            "SELECT COUNT(*), SUM(byte_size) FROM events"
        ).fetchone()
        assert 0 < count < 200
        assert size <= 262144 // 8
        assert (
            conn.execute("SELECT retained_bytes FROM index_state").fetchone()[0] == size
        )
    with sqlite3.connect(store.db_path(tmp_path)) as conn:
        assert index_bytes(conn) <= 262144
    assert provider.index_new() == 0


def test_episodic_off_switch_and_rebuild(tmp_path, monkeypatch):
    config(tmp_path, enabled=False)
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "unique"}, elements=["REQ-1", "REQ-1"])
    provider = EpisodicProvider(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(
            provider._indexer,
            "connection",
            lambda *a, **k: pytest.fail("memory off must not connect"),
        )
        provider.initialize("agent")
        assert provider.index_new() == 0
        assert provider.search("") == []
        assert provider.prefetch("", "agent") == ""
        assert provider.seqs_for_elements(["REQ-1"]) == set()
        from src.memory import create_memory_manager

        manager = create_memory_manager(tmp_path, "coding")
        manager.assemble(persona="Agent", query="unique")
        from src.mcp.journal_tools import journal_query

        assert journal_query(tmp_path, element="REQ-1")["count"] == 1
    db = store.db_path(tmp_path)
    with sqlite3.connect(db) as conn:
        assert not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='events_fts'"
        ).fetchone()
    assert rebuild_episodic_index(tmp_path) == 1
    assert EpisodicPolicy.load(tmp_path).enabled is False
    assert provider.search("unique") == []
    config(tmp_path)
    assert provider.index_new() == 0
    assert len(provider.search("unique")) == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT element, seq FROM element_seq").fetchall() == [
            ("REQ-1", 1)
        ]
    with pytest.raises(ValueError, match="false"):
        rebuild_episodic_index(tmp_path)


def test_episodic_off_switch_and_rebuild_cli(tmp_path):
    from src.cli.commands_memory import memory_group

    config(tmp_path, enabled=False)
    JournalWriter(tmp_path).append("run/start", {})
    result = CliRunner().invoke(
        memory_group, ["rebuild-episodic", "--path", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert "remains off" in result.output


def test_episodic_kinds_truncation_retention_advances_past_noise(tmp_path):
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {})
    for _ in range(5):
        writer.append("loop/heartbeat", {"summary": "noise"})
        writer.append("profile/recorded", {"summary": "noise"})
        writer.append("code/changed", {"summary": "noise"})
    provider = EpisodicProvider(tmp_path)
    assert provider.index_new() == 1
    assert state(tmp_path) == 16
    assert provider.index_new() == 0
    assert len(provider.search("")) == 1


def test_episodic_kinds_truncation_retention_daily_growth(tmp_path):
    config(tmp_path, daily_growth_bytes=8192, max_bytes=1048576)
    provider = EpisodicProvider(tmp_path)
    provider.index_new()
    with sqlite3.connect(store.db_path(tmp_path)) as conn:
        initial = index_bytes(conn)
    writer = JournalWriter(tmp_path)
    for i in range(250):
        writer.append("run/start", {"text": f"word{i} " * 1000})
    provider.index_new()
    with sqlite3.connect(store.db_path(tmp_path)) as conn:
        size = index_bytes(conn)
    assert size - initial <= 8192
    with sqlite3.connect(store.db_path(tmp_path)) as conn:
        assert conn.execute(
            "SELECT COUNT(*)=COUNT(DISTINCT seq) FROM events"
        ).fetchone()[0]
    # The guard also caps an excessively large configured daily allowance.
    config(tmp_path, daily_growth_bytes=100_000_000)
    assert EpisodicPolicy.load(tmp_path).daily_growth_bytes < 50_000_000


def test_episodic_concurrent_start_factory_has_one_recall(tmp_path, monkeypatch):
    from src.memory import create_memory_manager

    manager = create_memory_manager(tmp_path, "coding")
    provider = next(p for p in manager._providers if p.name == "role_memory")._episodic
    calls = []
    monkeypatch.setattr(
        provider._indexer, "index_new", lambda policy: calls.append("refresh") or 0
    )
    manager.assemble(persona="Agent", query="recent work")
    assert calls == ["refresh"]


def test_episodic_kinds_truncation_retention_reduced_bound(tmp_path):
    config(tmp_path, max_bytes=2 * 1048576)
    writer = JournalWriter(tmp_path)
    for i in range(400):
        writer.append("run/start", {"text": f"token{i} " * 300})
    provider = EpisodicProvider(tmp_path)
    provider.index_new()
    db = store.db_path(tmp_path)
    journal_rows = (
        store.connect(tmp_path)
        .execute("SELECT COUNT(*) FROM journal_events")
        .fetchone()[0]
    )
    with sqlite3.connect(db) as conn:
        assert index_bytes(conn) > 262144
    config(tmp_path, max_bytes=262144)
    provider.index_new()
    with sqlite3.connect(db) as conn:
        assert index_bytes(conn) <= 262144
    assert (
        store.connect(tmp_path)
        .execute("SELECT COUNT(*) FROM journal_events")
        .fetchone()[0]
        == journal_rows
    )
    assert state(tmp_path) == 400


def test_episodic_lock_keeps_mark_failed_batch_is_atomic(tmp_path, monkeypatch):
    provider = EpisodicProvider(tmp_path)
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "original"})
    assert provider.index_new() == 1
    writer.append("run/end", {"label": "second"})
    writer.append("run/start", {"label": "third"})
    conn = store.connect(tmp_path)
    original = conn.execute

    def fail_mid_batch(sql, parameters=()):
        if sql.startswith("INSERT INTO events VALUES") and parameters[0] == 3:
            raise sqlite3.DatabaseError("injected write failure")
        return original(sql, parameters)

    with monkeypatch.context() as patch:
        patch.setattr(conn, "execute", fail_mid_batch)
        assert provider.index_new() == 0
    assert state(tmp_path) == 1
    assert len(provider.search("")) == 1
    assert provider.index_new() == 2
    assert len(provider.search("")) == 3


def test_episodic_off_switch_and_rebuild_failure_preserves_existing(
    tmp_path, monkeypatch
):
    config(tmp_path)
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "original"})
    provider = EpisodicProvider(tmp_path)
    provider.index_new()
    db = store.db_path(tmp_path)
    original = db.read_bytes()
    config(tmp_path, enabled=False)

    def fail(conn):
        raise sqlite3.DatabaseError("injected rebuild failure")

    monkeypatch.setattr(provider._indexer, "_read_mark", fail)
    with pytest.raises(sqlite3.DatabaseError):
        rebuild_episodic_index(tmp_path)
    assert db.read_bytes() == original
    assert not list(db.parent.glob("episodic-rebuild-*"))
    assert not EpisodicPolicy.load(tmp_path).enabled


def test_episodic_off_no_provider_at_agent_start(tmp_path, monkeypatch):
    """memory.episodic: false -> RoleMemoryProvider builds no EpisodicProvider."""
    from src.memory import episodic_index
    from src.memory.role_memory import RoleMemoryProvider

    config(tmp_path, enabled=False)
    JournalWriter(tmp_path).append("run/start", {"label": "unique"})
    monkeypatch.setattr(
        episodic_index.sqlite3,
        "connect",
        lambda *a, **k: pytest.fail("memory off must not open an index connection"),
    )
    provider = RoleMemoryProvider(tmp_path)
    assert provider._episodic is None
    provider.initialize("agent")
    assert provider.prefetch("unique", "agent") == ""
    assert provider.search("unique") == []
    assert not (tmp_path / "journal" / "fts.sqlite").exists()


@verifies("COM-2083", note="shipped local.yaml enables episodic memory and the")
def test_episodic_on_in_local_yaml(tmp_path):
    """
    provider is built at agent start."""
    from src.memory.role_memory import RoleMemoryProvider
    from tests.installation_isolation import SERVED_PROJECT

    # local.yaml is gitignored: a verify copy has none, the served project does.
    # A public snapshot has neither, so the test writes its own switched-on file.
    root = Path(__file__).resolve().parent.parent
    local = root / "local.yaml"
    if not local.is_file() and SERVED_PROJECT:
        local = Path(SERVED_PROJECT) / "local.yaml"
    if local.is_file():
        shipped = yaml.safe_load(local.read_text())
        assert shipped["memory"]["episodic"] is True
        (tmp_path / "local.yaml").write_text(local.read_text())
    else:
        config(tmp_path)
    assert EpisodicPolicy.load(tmp_path).enabled
    assert RoleMemoryProvider(tmp_path)._episodic is not None


@verifies(
    "COM-2084", note="one index pass costs far less CPU than 5 % of a day's core time."
)
def test_episodic_cpu_budget(tmp_path):
    """

    A day's budget is 0.05 * 86400 s = 4320 CPU-s; at one pass per minute
    (1440 passes) a pass may use 3 s. The pass over a small journal must stay
    well inside it.
    """
    import time

    provider = EpisodicProvider(tmp_path)
    start = time.process_time()
    provider.index_new()
    provider.index_new()
    per_pass = (time.process_time() - start) / 2
    assert per_pass < 0.05 * 86400 / 1440
