"""COM-990: server start restores projections from their snapshot and folds only
the events after it.


"""

from __future__ import annotations

import json
import shutil
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.journal import store
from src.journal.models import JournalEvent, now_ts
from src.journal.projections import (
    PROJECTIONS,
    ProjectionCache,
    apply,
    get_projection,
    restore_to_journal_head,
    run_projection_writer,
)
from src.journal.projections.cache import take_last_save
from src.journal.reader import JournalReader
from src.mcp.server import restore_projections_on_start
from src.storage.content_store import ContentStore
from src.tracing import implements_module, verifies
from tests.installation_isolation import allocate_worker_port, start_mcp_http

implements_module("COM-990")


REPO_ROOT = Path(__file__).parent.parent
_FIXTURE_BYTES = 1 << 30
_START_BUDGET_S = 60.0


def _append(project: Path, n: int, start: int = 0) -> None:
    blobs = ContentStore(project)
    for i in range(start, start + n):
        store.append_event(
            project,
            JournalEvent(
                seq=1,
                ts=now_ts(),
                kind="element/changed",
                elements=[f"COM-{i % 7}"],
                payload={
                    "i": i,
                    "element_id": f"COM-{i % 7}",
                    "copy": "blue",
                    "action": "updated",
                    "after_hash": blobs.put(f"version {i}"),
                },
            ),
        )


@verifies("REQ-376", note="COM-2136: snapshots are database rows.")
def test_restore_projections_on_start_snapshot_fold_only_tail(tmp_path, monkeypatch):
    _append(tmp_path, 20)
    restore_projections_on_start(tmp_path)
    # COM-2724: the start leaves the large projections to the writer; this saves
    # every projection at the journal head, the restore's reports included.
    restore_to_journal_head(tmp_path)
    snapshot_seq = JournalReader(tmp_path).last_seq()
    _append(tmp_path, 5, start=20)

    seen: list[int] = []
    real = JournalReader.iter_events

    def spy(self, *args, **kwargs):
        if self._project_path.resolve() == tmp_path.resolve():
            seen.append(kwargs.get("min_seq", args[0] if args else 0))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(JournalReader, "iter_events", spy)
    restore_projections_on_start(tmp_path)

    assert seen, "projections with new events must fold the tail"
    assert all(m == snapshot_seq + 1 for m in seen), seen

    # restored state equals a full fold from scratch
    reader = JournalReader(tmp_path)
    for key, projection in PROJECTIONS.items():
        restored = get_projection(tmp_path, key)
        # Use the complete fold contract, including projection finalization
        # (COM-1596), just as the incremental cache does.
        full = apply(projection, real(reader))
        assert json.dumps(restored, sort_keys=True, default=str) == json.dumps(
            full, sort_keys=True, default=str
        ), key

    assert ProjectionCache(tmp_path)._slot_text("element_versions") is not None
    versions = get_projection(tmp_path, "element_versions")["elements"]
    assert len(versions) == 7
    assert sum(len(item["versions"]) for item in versions.values()) == 25


@verifies(
    "COM-2690",
    note="a stale read folds in memory and writes nothing; saving is refused in a sweep.",
)
def test_get_projection_stale_read_makes_no_journal_write(tmp_path):
    import pytest

    from src.journal.projections import ProjectionGetError, save_projection
    from src.journal.seq_cache import sweep_seq_reads

    _append(tmp_path, 5)
    restore_projections_on_start(tmp_path)
    saved_text = ProjectionCache(tmp_path)._slot_text("element_versions")
    _append(tmp_path, 3, start=5)

    versions = get_projection(tmp_path, "element_versions")["elements"]
    assert sum(len(item["versions"]) for item in versions.values()) == 8
    assert ProjectionCache(tmp_path)._slot_text("element_versions") == saved_text

    with sweep_seq_reads(), pytest.raises(ProjectionGetError):
        save_projection(tmp_path, "element_versions")
    assert ProjectionCache(tmp_path)._slot_text("element_versions") == saved_text

    save_projection(tmp_path, "element_versions")
    assert ProjectionCache(tmp_path)._slot_text("element_versions") != saved_text


def _free_port() -> int:
    return allocate_worker_port()


@pytest.mark.perf
def test_restore_projections_on_start_startup_budget_1gb(tmp_path, loopback_listener):
    project = tmp_path / "proj"
    (project / "aspects").mkdir(parents=True)
    shutil.copy(
        REPO_ROOT / "data" / "methodologies" / "waterfall.yaml",
        project / "methodology.yaml",
    )
    conn = store.connect(project)
    assert conn is not None
    filler = "x" * 1000
    template = JournalEvent(
        seq=1,
        ts=now_ts(),
        kind="element/changed",
        elements=["COM-1"],
        payload={"pad": filler},
    )
    rows = max(1, _FIXTURE_BYTES // len(template.model_dump_json()))
    start = (store.last_seq(project) or 0) + 1
    conn.execute("BEGIN")
    for lo in range(start, start + rows, 50_000):
        conn.executemany(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            (
                (
                    s,
                    template.ts,
                    template.model_copy(update={"seq": s}).model_dump_json(),
                )
                for s in range(lo, min(lo + 50_000, start + rows))
            ),
        )
    conn.execute("COMMIT")
    conn.close()

    # Snapshot persisted by an earlier run; start folds only what follows.
    restore_projections_on_start(project)
    _append(project, 10, start=0)

    # The server refuses to start without the project key (COM-1361).
    (project / "project.yaml").write_text("key: restore-budget\n", encoding="utf-8")
    port = _free_port()
    proc = start_mcp_http(project, port)
    try:
        t0 = time.monotonic()
        status = None
        while time.monotonic() - t0 < _START_BUDGET_S:
            try:
                c = HTTPConnection("127.0.0.1", port, timeout=2)
                c.request("GET", "/capabilities")
                r = c.getresponse()
                r.read()
                c.close()
                status = r.status
                break
            except OSError:
                time.sleep(0.3)
        assert status == 200, f"no 200 from /capabilities within {_START_BUDGET_S}s"
    finally:
        proc.terminate()
        proc.wait(timeout=15)


def test_restore_projections_on_start_cold_fold_hot_window(tmp_path, monkeypatch):
    """No snapshot: only the hot window is read, in under 30 s."""
    from src.journal.reader import hot_window_since

    old = JournalEvent(
        seq=1,
        ts="2020-01-01T00:00:00.000Z",
        kind="element/changed",
        elements=["COM-1"],
        payload={"old": True},
    )
    store.append_event(tmp_path, old)
    _append(tmp_path, 5)
    seen: list[str | None] = []
    real = JournalReader.iter_events

    def spy(self, *args, **kwargs):
        seen.append(kwargs.get("since_ts"))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(JournalReader, "iter_events", spy)
    t0 = time.monotonic()
    restore_projections_on_start(tmp_path)
    assert time.monotonic() - t0 < 30
    assert hot_window_since() in seen


@verifies("COM-990", note="a snapshot is read from its row once at restore.")
def test_read_once_no_json_roundtrip(tmp_path, monkeypatch):
    """"""
    from src.journal.projections import cache as cache_module

    _append(tmp_path, 10)
    projection = PROJECTIONS["element_versions"]
    ProjectionCache(tmp_path).get(projection, JournalReader(tmp_path))
    reads: list[str] = []
    real = ProjectionCache._slot_text

    def spy(self, path, *args, **kwargs):
        reads.append(path)
        return real(self, path, *args, **kwargs)

    monkeypatch.setattr(ProjectionCache, "_slot_text", spy)
    cache_module._LIVE.clear()
    fresh = ProjectionCache(tmp_path)
    state = fresh.get(projection, JournalReader(tmp_path))
    assert len(state["elements"]) == 7
    assert reads.count("element_versions") <= 1, reads
    assert fresh.last_restore["tail_events"] == 0


@verifies(
    "COM-993", note="a restore reports read, fold, write, GC and lock-wait times."
)
def test_restore_report_step_times(tmp_path):
    """"""
    _append(tmp_path, 10)
    cache = ProjectionCache(tmp_path)
    cache.get(PROJECTIONS["element_versions"], JournalReader(tmp_path))
    for step in ("read_ms", "fold_ms", "write_ms", "gc_ms", "lock_wait_ms"):
        assert isinstance(cache.last_restore[step], float), step
    assert cache.last_restore["tail_events"] >= 10


def _task_done(project: Path, plan: str, tasks: list[str], attempt: int = 1) -> None:
    """One ``task/done`` event per task: each one is folded into ``task_records``."""
    for task in tasks:
        store.append_event(
            project,
            JournalEvent(
                seq=1,
                ts=now_ts(),
                kind="task/done",
                payload={
                    "task_id": f"{plan}::{task}",
                    "attempt": attempt,
                    "plan_id": plan,
                    "role": "coder",
                },
            ),
        )


def _record_written_rows(project: Path) -> None:
    """Triggers in the store log every ``projection_rows`` row any writer inserts or
    updates, so a test sees exactly which rows a save wrote."""
    conn = store.connect(project)
    assert conn is not None
    conn.executescript(
        "CREATE TABLE IF NOT EXISTS test_written_rows "
        "(key TEXT, section TEXT, row_key TEXT);"
        "CREATE TRIGGER IF NOT EXISTS test_rows_inserted AFTER INSERT ON projection_rows "
        "BEGIN INSERT INTO test_written_rows VALUES (NEW.key, NEW.section, NEW.row_key); END;"
        "CREATE TRIGGER IF NOT EXISTS test_rows_updated AFTER UPDATE ON projection_rows "
        "BEGIN INSERT INTO test_written_rows VALUES (NEW.key, NEW.section, NEW.row_key); END;"
    )
    conn.commit()


def _written_rows(project: Path, key: str) -> list[tuple[str, str]]:
    """The ``(section, row_key)`` rows of ``key`` written since the last call."""
    conn = store.connect(project)
    assert conn is not None
    rows = conn.execute(
        "SELECT section, row_key FROM test_written_rows WHERE key = ?", (key,)
    ).fetchall()
    conn.execute("DELETE FROM test_written_rows")
    conn.commit()
    return [tuple(row) for row in rows]


def _stored_rows(project: Path, key: str) -> dict[tuple[str, str], str]:
    """Every data row (not the meta row) of ``key`` in the store."""
    conn = store.connect(project)
    assert conn is not None
    return {
        (section, row_key): data
        for section, row_key, data in conn.execute(
            "SELECT section, row_key, data FROM projection_rows "
            "WHERE key = ? AND section != ''",
            (key,),
        )
    }


def _restore_reports(project: Path, key: str, after_seq: int) -> list[dict]:
    """Payloads of the ``projection/restore`` events of ``key`` journalled after a seq."""
    from src import tracing

    tracing.drain_op_events(timeout=10)
    return [
        event.payload
        for event in JournalReader(project).iter_events(min_seq=after_seq + 1)
        if event.kind == "projection/restore" and event.payload.get("projection") == key
    ]


def _server_start_and_sweep(project: Path) -> dict:
    """A fresh server process's start-up fold, as its entry point runs it (the
    ``journal_fold`` phase around ``restore_projections_on_start``),
    then one engine sweep reading the first sweep's projection."""
    import gc

    from src.journal import seq_cache
    from src.journal.projections import cache as cache_module
    from src.mcp import gc_maintain

    cache_module._LIVE.clear()  # nothing survives a restart but the store
    cache_module._READ_VIEWS.clear()
    with cache_module._ROW_SNAPSHOTS_LOCK:
        cache_module._ROW_SNAPSHOTS.clear()
        cache_module._ROW_VALUES.clear()
        cache_module._ROW_PENDING.clear()
    seq_cache.invalidate(project)
    try:
        with gc_maintain.report_startup_phase(project, "journal_fold"):
            gc_maintain.startup_fold(lambda: restore_projections_on_start(project))
    finally:
        gc.unfreeze()
    with seq_cache.sweep_seq_reads():  # one engine sweep
        return get_projection(project, "task_records")


def _writer_round(project: Path) -> dict:
    """The projection writer's first round after running, which saves the large
    projections the start left out (COM-2724). Returns what it wrote of
    ``task_records``."""
    take_last_save(project, "task_records")  # only this round's save
    run_projection_writer(project, once=True)
    return take_last_save(project, "task_records")


@verifies(
    "COM-2300",
    "REQ-410",
    note="save_changed_rows_only: server start and one engine sweep over a 400-event tail.",
)
def test_save_changed_rows_only(tmp_path):
    """Isolated project, real start entry point, one engine sweep and the writer's
    round with a 400-event tail: the save and the store show only the changed rows
    written; a tail that changed no content writes only the meta row (E2)."""
    tasks = [f"T-{i}" for i in range(200)]
    _task_done(tmp_path, "PLAN-A", tasks)
    _server_start_and_sweep(tmp_path)
    _writer_round(tmp_path)  # the snapshot the next start restores
    total_rows = len(_stored_rows(tmp_path, "task_records"))
    assert total_rows >= 2 * len(tasks), total_rows
    _record_written_rows(tmp_path)

    # A 400-event tail: 5 tasks get a second attempt, 395 events touch no task.
    before = _stored_rows(tmp_path, "task_records")
    mark = JournalReader(tmp_path).last_seq()
    _task_done(tmp_path, "PLAN-A", tasks[:5], attempt=2)
    _append(tmp_path, 395)
    assert JournalReader(tmp_path).last_seq() - mark == 400
    state = _server_start_and_sweep(tmp_path)
    assert all(
        "2" in state["task_records"][f"PLAN-A::{t}"]["attempts"] for t in tasks[:5]
    )
    save = _writer_round(tmp_path)
    after = _stored_rows(tmp_path, "task_records")
    changed = {row for row, data in after.items() if before.get(row) != data}
    assert changed, "the tail changed no task_records row"
    assert len(changed) < total_rows // 10, len(changed)
    written = _written_rows(tmp_path, "task_records")
    # the store: every changed data row written once, no unchanged one, plus the meta row
    assert sorted(row for row in written if row != ("", "")) == sorted(changed), written
    assert ("", "") in written
    # the journal: the start reports the tail; the save wrote exactly the changed rows
    reports = _restore_reports(tmp_path, "task_records", mark)
    assert len(reports) == 1, reports
    assert reports[0]["tail_events"] >= 400, reports[0]
    assert save["rows_written"] == len(changed), save
    assert save["rows_removed"] == 0, save
    assert save["full_rewrite"] is False, save
    assert save["meta_only"] is False, save

    # A 400-event tail that changes no task_records content: only the meta row.
    _append(tmp_path, 400, start=395)
    _server_start_and_sweep(tmp_path)
    save = _writer_round(tmp_path)
    assert _stored_rows(tmp_path, "task_records") == after
    assert set(_written_rows(tmp_path, "task_records")) == {("", "")}
    assert save["meta_only"] is True, save
    assert save["rows_written"] == 0, save
    assert save["rows_removed"] == 0, save
    assert save["full_rewrite"] is False, save


@verifies("COM-990", note="on a seeded store with a snapshot, the journal_fold")
def test_journal_fold_under_30s(tmp_path, monkeypatch):
    """
    start-up phase (restore + tail) ends in under 30 s."""
    from src.journal.projections import cache as cache_module
    from src.mcp import gc_maintain

    _append(tmp_path, 2000)
    restore_projections_on_start(tmp_path)  # persists the snapshots
    _append(tmp_path, 50, start=2000)
    cache_module._LIVE.clear()
    phases: list[dict] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda *a, **k: (
            phases.append(a[3]) if a and a[0] == "server/starting" else None
        ),
    )
    try:
        with gc_maintain.report_startup_phase(tmp_path, "journal_fold"):
            gc_maintain.startup_fold(lambda: restore_projections_on_start(tmp_path))
    finally:
        import gc

        gc.unfreeze()
    assert [p["phase"] for p in phases] == ["journal_fold"]
    assert phases[0]["duration_s"] < 30


@verifies("REQ-410", note="a restart over a tail with no content change writes")
def test_changed_rows_end_to_end_isolated_project(tmp_path, monkeypatch):
    """
    no task_records rows."""
    from src.journal.projections import cache as cache_module

    _append(tmp_path, 20)
    restore_projections_on_start(tmp_path)
    saved: list[str] = []
    real = ProjectionCache._save_rows

    def spy(self, conn, key, *args, **kwargs):
        if key == "task_records":
            saved.append(key)
        return real(self, conn, key, *args, **kwargs)

    monkeypatch.setattr(ProjectionCache, "_save_rows", spy)
    store.append_event(
        tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="server/starting", payload={})
    )
    cache_module._LIVE.clear()
    restore_projections_on_start(tmp_path)
    assert saved == [], saved


@verifies("COM-990", note="the element_versions tail fold builds no content")
def test_tail_fold_cost_per_event(tmp_path, monkeypatch):
    """
    store per event and looks a found blob up once."""
    from src.journal.projections import cache as cache_module
    from src.storage import content_store

    _append(tmp_path, 100)
    restore_projections_on_start(tmp_path)
    _append(tmp_path, 200, start=100)
    cache_module._LIVE.clear()
    inits: list[int] = []
    real_init = content_store.ContentStore.__init__

    def spy(self, *args, **kwargs):
        inits.append(1)
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(content_store.ContentStore, "__init__", spy)
    t0 = time.monotonic()
    restore_projections_on_start(tmp_path)
    assert time.monotonic() - t0 < 30
    assert len(inits) < 20, len(inits)


@verifies("COM-990", note="on each of three consecutive real server starts of an")
def test_three_restarts_journal_fold_under_30s(tmp_path):
    """
    isolated project, the journal_fold phase and every projection/restore fold
    read from the journal take under 30 s."""
    project = tmp_path / "proj"
    (project / "aspects").mkdir(parents=True)
    shutil.copy(
        REPO_ROOT / "data" / "methodologies" / "waterfall.yaml",
        project / "methodology.yaml",
    )
    (project / "project.yaml").write_text("key: restore-restarts\n", encoding="utf-8")
    _append(project, 200)
    restore_projections_on_start(project)  # persists the snapshots

    seen_seq = 0
    for attempt in range(3):
        port = _free_port()
        proc = start_mcp_http(project, port)
        folds: list[float] = []
        restores: list[float] = []
        try:
            deadline = time.monotonic() + _START_BUDGET_S
            while time.monotonic() < deadline and not (folds and restores):
                time.sleep(0.3)
                events = [
                    e
                    for e in JournalReader(project).window(
                        kinds=["server/starting", "projection/restore"]
                    )
                    if e.seq > seen_seq
                ]
                folds = [
                    e.payload["duration_s"]
                    for e in events
                    if e.kind == "server/starting"
                    and e.payload.get("phase") == "journal_fold"
                ]
                restores = [
                    e.payload["fold_s"]
                    for e in events
                    if e.kind == "projection/restore"
                ]
        finally:
            proc.terminate()
            proc.wait(timeout=15)
        seen_seq = JournalReader(project).last_seq()
        assert len(folds) == 1, f"restart {attempt}: journal_fold phases {folds}"
        assert folds[0] < 30, f"restart {attempt}: journal_fold {folds[0]} s"
        assert restores, f"restart {attempt}: no projection/restore events"
        assert max(restores) < 30, f"restart {attempt}: fold_s {restores}"


_LARGE_ROWS = 500_000


def _seed_task_record_rows(project: Path, rows: int = _LARGE_ROWS) -> None:
    """Store ``rows`` task_records rows, current with the journal's last seq."""
    from src.journal.projections import cache as cache_module

    _append(project, 5)
    projection = PROJECTIONS["task_records"]
    state = projection.initial()
    state["task_records"] = {f"T-{i}": {"n": i} for i in range(rows)}
    last_seq = JournalReader(project).last_seq()
    state["last_seq"] = last_seq
    ProjectionCache(project)._save(projection, state, last_seq)
    cache_module._LIVE.clear()
    with cache_module._ROW_SNAPSHOTS_LOCK:
        cache_module._ROW_SNAPSHOTS.clear()


class _CountingLock:
    """Wraps a connection's RLock and counts how often it is taken."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.taken = 0

    def __enter__(self):
        self.taken += 1
        return self.inner.__enter__()

    def __exit__(self, *exc):
        return self.inner.__exit__(*exc)


def _journalling_loop(project: Path, stop, latencies: list[float]) -> None:
    """Append an event every 10 ms until ``stop``, recording each append's time."""
    while not stop.is_set():
        started = time.monotonic()
        store.append_event(
            project,
            JournalEvent(seq=1, ts=now_ts(), kind="server/starting", payload={}),
        )
        latencies.append(time.monotonic() - started)
        stop.wait(0.01)


@verifies(
    "COM-2221", note="read_rows_lock_per_batch: one connection-lock hold per batch."
)
def test_read_rows_lock_per_batch(tmp_path):
    """Reading 500,000 rows takes the connection lock once per batch, not per row,
    and a concurrent writer is not starved."""
    import threading

    from src.journal.projections import cache as cache_module

    _seed_task_record_rows(tmp_path)
    conn = store.connect(tmp_path, create=False)
    assert conn is not None
    real_lock = conn._journal_lock
    counting = _CountingLock(real_lock)
    stop = threading.Event()
    latencies: list[float] = []
    writer = threading.Thread(
        target=_journalling_loop, args=(tmp_path, stop, latencies), daemon=True
    )
    conn._journal_lock = counting
    try:
        writer.start()
        text = ProjectionCache(tmp_path)._slot_text("task_records")
    finally:
        conn._journal_lock = real_lock
        stop.set()
        writer.join(30)
    assert text is not None
    assert len(json.loads(text)["state"]["task_records"]) == _LARGE_ROWS
    batches = _LARGE_ROWS // cache_module.READ_BATCH_ROWS
    assert counting.taken <= batches + 20, counting.taken
    assert latencies, "the concurrent writer never appended"
    assert max(latencies) < 5, max(latencies)


@verifies(
    "COM-2225",
    note="first_sweep_running_server_under_120s: the loop keeps journalling.",
)
def test_first_sweep_running_server_under_120s(tmp_path):
    """With about 500,000 projection rows and a busy journalling loop, the start-up
    restore and the first sweep's read end within 120 s and the loop keeps writing."""
    import threading

    from src.journal.projections import cache as cache_module
    from src.mcp import server

    _seed_task_record_rows(tmp_path)
    stop = threading.Event()
    latencies: list[float] = []
    loop = threading.Thread(
        target=_journalling_loop, args=(tmp_path, stop, latencies), daemon=True
    )
    loop.start()
    try:
        time.sleep(0.2)  # the server is busy before the start-up begins
        before = len(latencies)
        started = time.monotonic()
        server.restore_projections_on_start(tmp_path)
        cache_module._LIVE.clear()
        state = get_projection(tmp_path, "task_records")
        first_sweep_s = time.monotonic() - started
        time.sleep(0.2)
        during = len(latencies) - before
    finally:
        stop.set()
        loop.join(30)
    assert len(state["task_records"]) == _LARGE_ROWS
    assert first_sweep_s < 120, first_sweep_s
    assert during > 0, "the loop stopped journalling during the start-up"
    assert max(latencies) < 5, max(latencies)


@verifies("COM-2300", note="10 changed rows of 100,000 write 10 rows.")
def test_caught_up_writes_changed_rows_only(tmp_path, monkeypatch):
    """A caught-up projection saves only the rows that changed."""
    projection = PROJECTIONS["task_records"]
    state = projection.initial()
    state["task_records"] = {f"T-{i}": {"n": i} for i in range(100_000)}
    state["last_seq"] = 1
    cache = ProjectionCache(tmp_path)
    cache._save(projection, state, 1)
    written: list[int] = []
    real = ProjectionCache._save_changed_rows

    def spy(self, conn, key, removed, changed, meta_text):
        written.append(len(changed))
        return real(self, conn, key, removed, changed, meta_text)

    monkeypatch.setattr(ProjectionCache, "_save_changed_rows", spy)
    for i in range(10):
        state["task_records"][f"T-{i}"] = {"n": -i - 1}
    state["last_seq"] = 2
    cache._save(projection, state, 2)
    assert written == [10], written


@verifies("COM-2300", note="the write lock is released between batches.")
def test_save_rows_releases_lock_between_batches(tmp_path, monkeypatch):
    """A concurrent append completes while 100,000 changed rows are saved."""
    import threading

    from src.journal.projections import cache as cache_module

    projection = PROJECTIONS["task_records"]
    state = projection.initial()
    state["task_records"] = {f"T-{i}": {"n": i} for i in range(100_000)}
    state["last_seq"] = 1
    cache = ProjectionCache(tmp_path)
    cache._save(projection, state, 1)
    monkeypatch.setattr(cache_module, "BATCH_SECONDS", 0.0)
    for i in range(100_000):
        state["task_records"][f"T-{i}"] = {"n": -i - 1}
    state["last_seq"] = 2
    waited: list[float] = []

    def append() -> None:
        started = time.monotonic()
        store.append_event(
            tmp_path,
            JournalEvent(seq=1, ts=now_ts(), kind="server/starting", payload={}),
        )
        waited.append(time.monotonic() - started)

    thread = threading.Thread(target=append)
    real = ProjectionCache._save_changed_rows

    def spy(self, *args, **kwargs):
        thread.start()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ProjectionCache, "_save_changed_rows", spy)
    cache._save(projection, state, 2)
    thread.join(timeout=30)
    assert waited and waited[0] < 5, waited


@verifies(
    "COM-2300",
    note="save_changed_rows_engine_sweep_e2e: a caught-up projection, a busy journal.",
)
def test_save_changed_rows_engine_sweep_e2e(tmp_path):
    """Isolated project, real start entry point, one engine sweep and the writer's
    round over a caught-up 100,000-row projection while another writer journals: the
    save shows only the changed rows written, every write transaction commits within a second, and the
    concurrent append_event completes within 5 s (E1)."""
    import threading

    _seed_task_record_rows(tmp_path, rows=100_000)  # caught up with the journal
    _server_start_and_sweep(tmp_path)
    _record_written_rows(tmp_path)
    before = _stored_rows(tmp_path, "task_records")
    mark = JournalReader(tmp_path).last_seq()
    _task_done(tmp_path, "PLAN-B", [f"T-{i}" for i in range(10)])

    stop = threading.Event()
    latencies: list[float] = []
    writer = threading.Thread(
        target=_journalling_loop, args=(tmp_path, stop, latencies), daemon=True
    )
    writer.start()
    try:
        time.sleep(0.1)  # the journal is busy before the start-up begins
        started = time.monotonic()
        state = _server_start_and_sweep(tmp_path)
        report = _writer_round(tmp_path)
        elapsed = time.monotonic() - started
        time.sleep(0.1)
    finally:
        stop.set()
        writer.join(30)
    assert len(state["task_records"]) == 100_010
    assert elapsed < 120, elapsed

    after = _stored_rows(tmp_path, "task_records")
    changed = {row for row, data in after.items() if before.get(row) != data}
    assert 10 <= len(changed) < 100, len(changed)
    written = _written_rows(tmp_path, "task_records")
    assert sorted(row for row in written if row != ("", "")) == sorted(changed)

    assert len(_restore_reports(tmp_path, "task_records", mark)) == 1
    assert report["rows_written"] == len(changed), report
    assert report["full_rewrite"] is False, report
    assert report["transactions"] >= 1, report
    assert report["max_transaction_ms"] < 1000, report  # commits at least every second
    assert latencies, "the concurrent writer never appended"
    assert max(latencies) < 5, max(latencies)


@verifies("COM-2299", note="restore_projection_rows: each large projection read once.")
def test_restore_rows_read_once(tmp_path, monkeypatch):
    """@implements pytest -q tests/test_restore_projections_on_start.py -k restore_rows_read_once

    COM-2299: with snapshots stored, a restore assembles the rows of each large
    projection exactly once and never through a JSON text round trip."""
    from src.journal.projections import LARGE_PROJECTION_KEYS
    from src.journal.projections import cache as cache_module

    _append(tmp_path, 10)
    restore_projections_on_start(tmp_path)  # stores the snapshots
    cache_module._LIVE.clear()

    assembled: list[str] = []
    texts: list[str] = []
    real_assemble = ProjectionCache._assemble_rows
    real_text = ProjectionCache._slot_text

    def spy_assemble(conn, key, *, snapshot=None):
        assembled.append(key)
        return real_assemble(conn, key, snapshot=snapshot)

    def spy_text(self, slot, *args, **kwargs):
        texts.append(slot)
        return real_text(self, slot, *args, **kwargs)

    monkeypatch.setattr(ProjectionCache, "_assemble_rows", staticmethod(spy_assemble))
    monkeypatch.setattr(ProjectionCache, "_slot_text", spy_text)
    restore_projections_on_start(tmp_path)

    for key in LARGE_PROJECTION_KEYS:
        assert assembled.count(key) <= 1, (key, assembled)
        assert key not in texts, (key, texts)


@verifies(
    "COM-609",
    "COM-990",
    "COM-2221",
    note="only the hot window of task_records and run_metrics is loaded at start; old rows stay in tables for on-demand reads.",
)
def test_old_rows_not_loaded_at_start(tmp_path, monkeypatch):
    """Cold reads use the hot window; restored snapshots keep old rows out of
    hot state for both ``task_records`` and ``run_metrics`` while reading old
    rows from their tables on demand after ``drop_superseded_projection_versions``."""
    from src.journal import seq_cache
    from src.journal.projections import cache as cache_module
    from src.journal.projections import (
        drop_superseded_projection_versions,
        read_projection_rows,
        rebuild_projection_tables,
    )
    from src.journal.reader import hot_window_since

    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2020-01-01T00:00:00.000Z",
            kind="element/changed",
            elements=["COM-OLD"],
            payload={"element_id": "COM-OLD", "action": "updated"},
        ),
    )
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=2,
            ts="2020-01-01T00:00:00.000Z",
            kind="task/done",
            payload={
                "task_id": "PLAN-OLD::T-old",
                "attempt": 1,
                "plan_id": "PLAN-OLD",
                "role": "coder",
            },
        ),
    )
    old_seq = JournalReader(tmp_path).last_seq()
    _append(tmp_path, 5)
    _task_done(tmp_path, "PLAN-NEW", ["T-new"])
    seen: list[tuple[str | None, int | None]] = []
    real = JournalReader.iter_events

    def spy(self, *args, **kwargs):
        if self._project_path.resolve() == tmp_path.resolve():
            seen.append((kwargs.get("since_ts"), kwargs.get("min_seq")))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(JournalReader, "iter_events", spy)
    restore_projections_on_start(tmp_path)

    boundary = hot_window_since()
    assert any(since == boundary for since, _ in seen), seen
    assert all(
        since == boundary or (min_seq is not None and min_seq > old_seq)
        for since, min_seq in seen
    ), seen
    for key in ("task_records", "run_metrics", "element_versions"):
        assert "COM-OLD" not in json.dumps(get_projection(tmp_path, key), default=str)
    for key in ("task_records", "run_metrics"):
        hot_state = get_projection(tmp_path, key)
        assert "PLAN-NEW::T-new" in hot_state["task_records"], key
        assert "PLAN-OLD::T-old" not in hot_state["task_records"], key

    # Warm restart with both old and hot rows persisted in projection_rows:
    # superseded slots are dropped, only hot rows are loaded at start, and old
    # rows stay in their tables and are read on demand for both projections.
    monkeypatch.setattr(JournalReader, "iter_events", real)
    for key in ("task_records", "run_metrics"):
        rebuild_projection_tables(tmp_path, key)
    conn = store.connect(tmp_path)
    assert conn is not None
    conn.executemany(
        "INSERT OR REPLACE INTO journal_projections VALUES (?, '{}')",
        [("task_records.v0",), ("run_metrics.vNone",)],
    )
    conn.commit()
    assert drop_superseded_projection_versions(tmp_path) == 2

    cache_module._LIVE.clear()
    cache_module._READ_VIEWS.clear()
    with cache_module._ROW_SNAPSHOTS_LOCK:
        cache_module._ROW_SNAPSHOTS.clear()
        cache_module._ROW_VALUES.clear()
        cache_module._ROW_PENDING.clear()
    seq_cache.invalidate(tmp_path)

    restore_projections_on_start(tmp_path)
    for key in ("task_records", "run_metrics"):
        state = get_projection(tmp_path, key)
        assert "PLAN-NEW::T-new" in state["task_records"], (
            key,
            list(state["task_records"]),
        )
        assert "PLAN-OLD::T-old" not in state["task_records"], key
        assert "PLAN-OLD::T-old" not in json.dumps(state, default=str), key

    run_projection_writer(tmp_path, once=True)

    for key in ("task_records", "run_metrics"):
        row = conn.execute(
            "SELECT data FROM projection_rows "
            "WHERE key = ? AND section = 'task_records' AND row_key = 'PLAN-OLD::T-old'",
            (key,),
        ).fetchone()
        assert row is not None, f"old row missing from {key} table"
        expected = json.loads(row[0])
        assert read_projection_rows(
            tmp_path, key, "task_records", ["PLAN-OLD::T-old"]
        ) == {"PLAN-OLD::T-old": expected}, key
        assert get_projection(
            tmp_path, key, section="task_records", row_keys=["PLAN-OLD::T-old"]
        ) == {"task_records": {"PLAN-OLD::T-old": expected}}, key


@verifies(
    "COM-2299", note="restore_projection_rows: one rows query per large projection."
)
def test_restore_rows_query_count(tmp_path):
    """@implements pytest -q tests/test_restore_projections_on_start.py -k restore_rows_query_count

    COM-2299: restoring a large projection that has a snapshot issues exactly
    one query for its rows (the meta row is read separately, by key)."""
    from src.journal.projections import LARGE_PROJECTION_KEYS
    from src.journal.projections import cache as cache_module

    _append(tmp_path, 10)
    restore_projections_on_start(tmp_path)
    restore_to_journal_head(tmp_path)  # stores the large snapshots too (COM-2724)
    cache_module._LIVE.clear()

    has, last_seq, _version = ProjectionCache(tmp_path).restore_projection_rows(
        "task_records"
    )
    assert has and last_seq > 0

    conn = store.connect(tmp_path, create=False)
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        restore_projections_on_start(tmp_path)
    finally:
        conn.set_trace_callback(None)

    for key in LARGE_PROJECTION_KEYS:
        row_reads = [
            s
            for s in statements
            if "FROM projection_rows" in s and "section != " in s and f"'{key}'" in s
        ]
        assert len(row_reads) <= 1, (key, row_reads)


@verifies(
    "COM-2221",
    note="real start entry: old task_records and run_metrics rows are not loaded at start and are read from their tables on demand.",
)
def test_old_rows_not_loaded_at_start_real_entry(tmp_path, monkeypatch):
    """Through the real server start entry point (``server._run_startup_phases``)
    and one engine sweep: superseded versions are removed, ``task_records`` and
    ``run_metrics`` rows older than the hot window are not loaded into hot state,
    recent rows are loaded, and the old rows stay in their tables and are read on
    demand by ``read_projection_rows``."""
    import gc

    from src.journal import projections, seq_cache
    from src.journal.projections import cache as cache_module
    from src.journal.projections import (
        drop_superseded_projection_versions,
        read_projection_rows,
        rebuild_projection_tables,
    )
    from src.mcp import restart, server

    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2020-01-01T00:00:00.000Z",
            kind="task/done",
            payload={
                "task_id": "PLAN-OLD::T-old",
                "attempt": 1,
                "plan_id": "PLAN-OLD",
                "role": "coder",
            },
        ),
    )
    _task_done(tmp_path, "PLAN-NEW", ["T-new"])

    # Seed full projection_rows tables (containing both the old row outside the
    # hot window and the recent hot row) plus superseded JSON slots.
    for key in ("task_records", "run_metrics"):
        rebuild_projection_tables(tmp_path, key)
    conn = store.connect(tmp_path)
    assert conn is not None
    conn.executemany(
        "INSERT OR REPLACE INTO journal_projections VALUES (?, '{}')",
        [("task_records.v0",), ("run_metrics.vNone",)],
    )
    conn.commit()
    assert drop_superseded_projection_versions(tmp_path) == 2

    # Fresh server process state before invoking the real start entry point.
    cache_module._LIVE.clear()
    cache_module._READ_VIEWS.clear()
    with cache_module._ROW_SNAPSHOTS_LOCK:
        cache_module._ROW_SNAPSHOTS.clear()
        cache_module._ROW_VALUES.clear()
        cache_module._ROW_PENDING.clear()
    seq_cache.invalidate(tmp_path)

    sweep_states: dict[str, dict] = {}
    writers: list[tuple] = []
    real_steps = server._warmup_steps
    real_start = projections.start_projection_writer

    def first_sweep() -> None:
        with seq_cache.sweep_seq_reads():
            for key in ("task_records", "run_metrics"):
                sweep_states[key] = get_projection(tmp_path, key)

    def steps(*args, **kwargs):
        result = real_steps(*args, **kwargs)
        result[restart.WARMUP_BUILD_INDEXES] = lambda: None
        result[restart.WARMUP_FIRST_SWEEP] = first_sweep
        return result

    def start(project):
        writers.append(real_start(project))
        return writers[-1]

    monkeypatch.setattr(server, "_warmup_steps", steps)
    monkeypatch.setattr(projections, "start_projection_writer", start)
    monkeypatch.setattr(restart, "watch_starting_overrun", lambda *a: None)

    try:
        server._run_startup_phases(tmp_path)
    finally:
        gc.unfreeze()
        for thread, stop in writers:
            stop.set()
            thread.join(10)

    assert set(sweep_states) == {"task_records", "run_metrics"}
    for key, state in sweep_states.items():
        assert "PLAN-NEW::T-new" in state["task_records"], (
            key,
            list(state["task_records"]),
        )
        assert "PLAN-OLD::T-old" not in state["task_records"], key
        assert "PLAN-OLD::T-old" not in json.dumps(state, default=str), key

    # A writer round after start (even with another recent tail event) must keep
    # the old rows in projection_rows without loading them into hot state.
    _task_done(tmp_path, "PLAN-NEW", ["T-tail"])
    run_projection_writer(tmp_path, once=True)

    for key in ("task_records", "run_metrics"):
        hot_state = get_projection(tmp_path, key)
        assert "PLAN-NEW::T-new" in hot_state["task_records"], key
        assert "PLAN-NEW::T-tail" in hot_state["task_records"], key
        assert "PLAN-OLD::T-old" not in hot_state["task_records"], key

        # On demand: the old row outside the hot window is read from its table.
        row = conn.execute(
            "SELECT data FROM projection_rows "
            "WHERE key = ? AND section = 'task_records' AND row_key = 'PLAN-OLD::T-old'",
            (key,),
        ).fetchone()
        assert row is not None, f"old row missing from {key} projection_rows"
        expected = json.loads(row[0])
        assert read_projection_rows(
            tmp_path, key, "task_records", ["PLAN-OLD::T-old"]
        ) == {"PLAN-OLD::T-old": expected}, key
        assert get_projection(
            tmp_path, key, section="task_records", row_keys=["PLAN-OLD::T-old"]
        ) == {"task_records": {"PLAN-OLD::T-old": expected}}, key


@verifies("COM-2724", note="restore_to_journal_head persists every cursor;")
def test_second_restore_folds_zero(tmp_path, monkeypatch):
    """
    another restore with no intervening event folds nothing, even after restart."""
    from src import tracing
    from src.journal import projections
    from src.journal.projections import cache as cache_module

    _append(tmp_path, 10)
    assert projections.restore_to_journal_head(tmp_path) > 0
    # The restore journals its own incidents (COM-2734: one missing-slot per
    # projection); the journal head is the one after the restore.
    tracing.drain_op_events()
    head = JournalReader(tmp_path).last_seq()
    cache = ProjectionCache(tmp_path)
    for key in projections.get_merged_projections():
        assert cache.stored_last_seq(key) == head, key
    cache_module._LIVE.clear()
    folded = []
    real = JournalReader.iter_events

    def spy(self, *args, **kwargs):
        for event in real(self, *args, **kwargs):
            folded.append(event.seq)
            yield event

    monkeypatch.setattr(JournalReader, "iter_events", spy)
    assert projections.restore_to_journal_head(tmp_path) == 0
    assert folded == []
    assert JournalReader(tmp_path).last_seq() == head


@verifies("COM-2724", "COM-2690", note="the real server startup completes its")
def test_first_sweep_not_preceded_by_large_save(tmp_path, monkeypatch):
    """
    first sweep and enters running before the writer saves a large projection,
    including when there is no stored snapshot."""
    import threading

    from src.journal import projections
    from src.journal.projections import cache as cache_module
    from src.mcp import restart, server

    _append(tmp_path, 10)
    saved: list[str] = []
    errors: list[str] = []
    first_sweep_done = threading.Event()
    large_saved = threading.Event()
    writers = []
    real_save = ProjectionCache._save
    real_start = projections.start_projection_writer
    real_steps = server._warmup_steps

    def save(self, projection, *args, **kwargs):
        if projection.key in projections.LARGE_PROJECTION_KEYS:
            if not first_sweep_done.is_set():
                errors.append("large save preceded first sweep")
            if (
                restart.get_pipeline_lifecycle(tmp_path).state
                != restart.PIPELINE_RUNNING
            ):
                errors.append("large save preceded running")
        result = real_save(self, projection, *args, **kwargs)
        saved.append(projection.key)
        if projection.key in projections.LARGE_PROJECTION_KEYS:
            large_saved.set()
        return result

    def first_sweep():
        from src.journal.seq_cache import sweep_seq_reads

        with sweep_seq_reads():
            assert not set(saved) & projections.LARGE_PROJECTION_KEYS
            assert (
                projections.get_projection(tmp_path, "element_versions")["last_seq"] > 0
            )
        first_sweep_done.set()

    def steps(*args, **kwargs):
        result = real_steps(*args, **kwargs)
        result[restart.WARMUP_BUILD_INDEXES] = lambda: None
        result[restart.WARMUP_FIRST_SWEEP] = first_sweep
        return result

    def start(project):
        writers.append(real_start(project))
        return writers[-1]

    monkeypatch.setattr(ProjectionCache, "_save", save)
    monkeypatch.setattr(server, "_warmup_steps", steps)
    monkeypatch.setattr(projections, "start_projection_writer", start)
    monkeypatch.setattr(restart, "watch_starting_overrun", lambda *a: None)
    cache_module._LIVE.clear()
    try:
        server._run_startup_phases(tmp_path)
        assert large_saved.wait(10), "server did not start a projection writer"
    finally:
        for thread, stop in writers:
            stop.set()
            thread.join(10)
    assert not errors, errors
    assert set(saved) & projections.LARGE_PROJECTION_KEYS, saved
