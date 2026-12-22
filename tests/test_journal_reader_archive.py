""""""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from src.journal import store
from src.journal.models import JournalEvent
from src.journal.reader import JournalReader, hot_window_since
from src.tracing import implements_module, verifies

implements_module(
    "COM-1402",
    note="iter_events falls back to journal_archive.db for a range older than the live store.",
)


def test_iter_events_archive_fallback(tmp_path, monkeypatch):
    from src import tracing

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    for hours in (60, 40, 30, 1):
        store.append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts=(datetime.now(UTC) - timedelta(hours=hours)).isoformat(),
                kind="t/k",
                payload={},
            ),
        )
    monkeypatch.setattr(store, "JOURNAL_HOT_MAX_BYTES", 1)
    store.archive_hot_events(tmp_path)  # the byte bound moves every row older than 24 h
    live = (
        store.connect(tmp_path)
        .execute("SELECT MIN(seq) FROM journal_events")
        .fetchone()[0]
    )
    assert live == 4

    reader = JournalReader(tmp_path)
    window = list(reader.iter_events(kinds=["t/k"], since_ts=hot_window_since()))
    assert [e.seq for e in window] == [1, 2, 3, 4]  # no hole over the last 3 days
    assert [e.seq for e in reader.iter_events(kinds=["t/k"], min_seq=2)] == [2, 3, 4]
    # A range inside the live store does not reach into the archive.
    assert [e.seq for e in reader.iter_events(kinds=["t/k"], min_seq=4)] == [4]


def test_iter_events_archive_overlaps_cutoff_after_cache_primed(tmp_path, monkeypatch):
    """The archiver moves rows after the per-kind cache was read; the next read completes it."""
    from src import tracing

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    for hours in (60, 40, 30, 1):
        store.append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts=(datetime.now(UTC) - timedelta(hours=hours)).isoformat(),
                kind="t/k",
                payload={},
            ),
        )
    reader = JournalReader(tmp_path)
    assert [e.seq for e in reader.iter_events(kinds=["t/k"])] == [
        1,
        2,
        3,
        4,
    ]  # primes the cache
    monkeypatch.setattr(store, "JOURNAL_HOT_MAX_BYTES", 1)
    store.archive_hot_events(tmp_path)
    cutoff = (datetime.now(UTC) - timedelta(hours=48)).isoformat()
    assert [e.seq for e in reader.iter_events(kinds=["t/k"], since_ts=cutoff)] == [
        2,
        3,
        4,
    ]
    assert [e.seq for e in reader.iter_events(kinds=["t/k"])][-3:] == [2, 3, 4]


@verifies("COM-609", "COM-1402", note="an archive without its table yet holds no rows.")
def test_archive_file_without_table_reads_as_empty(tmp_path, monkeypatch):
    """A reader between the archiver's ATTACH, which creates the file, and its
    CREATE TABLE sees the live rows and no error."""
    from src import tracing

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1, ts=datetime.now(UTC).isoformat(), kind="t/k", elements=["COM-1"]
        ),
    )
    archive = store.db_path(tmp_path).with_name("journal_archive.db")
    with closing(sqlite3.connect(archive)) as conn:
        conn.execute("PRAGMA user_version")  # opens the file, creates no table
    assert archive.is_file()

    assert store.load_archived_events(tmp_path) == []
    window = JournalReader(tmp_path).iter_events(since_ts=hot_window_since())
    assert [e.seq for e in window if e.kind == "t/k"] == [1]
    assert store.element_outcome_seqs(tmp_path, ["t/k"], [])["COM-1"] == (1, 1)
    assert store.load_account_calls(tmp_path, ["a"], since_ts="2020") == []


def test_element_outcome_seqs_tracestorage_fallback(tmp_path, monkeypatch):
    """element_outcome_seqs falls back cleanly when legacy SQLite connect() is blocked."""
    from src import tracing
    from src.legacy_db import LegacyDatabaseReadError

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    now = datetime.now(UTC).isoformat()
    seeded = [
        JournalEvent(
            seq=1, ts=now, kind="delivery/blocked-noop", elements=["COM-1", "COM-2"]
        ),
        JournalEvent(seq=2, ts=now, kind="delivery/blocked-swept", elements=["COM-1"]),
        JournalEvent(
            seq=3,
            ts=now,
            kind="task/done",
            elements=["COM-1"],
            payload={
                "role": "delivery-coordinator",
                "action": "resume_blocked",
                "status": "ok",
            },
        ),
        JournalEvent(seq=4, ts=now, kind="element/changed", elements=["COM-1"]),
    ]
    for ev in seeded:
        store.append_event(tmp_path, ev)

    def blocked_connect(*_args, **_kwargs):
        raise LegacyDatabaseReadError("legacy SQLite blocked under Tracestorage")

    monkeypatch.setattr(store, "connect", blocked_connect)
    # In production, spec_editor_core_bridge replaces JournalReader.iter_events
    # with native Tracestorage reads; emulate that here.
    from src.journal.reader import JournalReader

    def native_iter_events(_self, *, element=None, min_seq=None, **_kwargs):
        for ev in seeded:
            if min_seq is not None and ev.seq < min_seq:
                continue
            if element is not None and element not in (ev.elements or ()):
                continue
            yield ev

    monkeypatch.setattr(JournalReader, "iter_events", native_iter_events)

    full = store.element_outcome_seqs(
        tmp_path, ["delivery/blocked-noop"], ["delivery/blocked-swept"], 1
    )
    assert full["COM-1"] == (1, 4)
    assert full["COM-2"] == (1, 1)

    filtered = store.element_outcome_seqs(
        tmp_path,
        ["delivery/blocked-noop"],
        ["delivery/blocked-swept"],
        1,
        elements=["COM-1"],
    )
    assert filtered == {"COM-1": (1, 4)}


def test_first_created_times_tracestorage_fallback(tmp_path, monkeypatch):
    """first_created_times falls back cleanly when legacy SQLite is blocked."""
    from src import tracing
    from src.journal.created_events import first_created_times
    from src.journal.reader import JournalReader
    from src.legacy_db import LegacyDatabaseReadError

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    ts_created = "2026-12-20T08:00:00+00:00"
    ts_updated = "2026-12-21T09:00:00+00:00"
    seeded = [
        JournalEvent(
            seq=1,
            ts=ts_created,
            kind="element/changed",
            elements=["COM-1"],
            payload={"element_id": "COM-1", "action": "created"},
        ),
        JournalEvent(
            seq=2,
            ts=ts_updated,
            kind="element/changed",
            elements=["COM-1"],
            payload={"element_id": "COM-1", "action": "updated"},
        ),
    ]
    store.append_event(tmp_path, seeded[0])

    def blocked_open(*_args, **_kwargs):
        raise LegacyDatabaseReadError("legacy SQLite blocked under Tracestorage")

    def native_iter_events(_self, *, kinds=None, element=None, **_kwargs):
        for ev in seeded:
            if kinds is not None and ev.kind not in kinds:
                continue
            if element is not None and element not in (ev.elements or ()):
                continue
            yield ev

    monkeypatch.setattr(store, "open_journal_connection", blocked_open)
    monkeypatch.setattr(JournalReader, "iter_events", native_iter_events)

    result = first_created_times(tmp_path, ["COM-1", "COM-MISSING"])
    assert result == {"COM-1": datetime.fromisoformat(ts_created)}


@verifies("COM-3112")
def test_compressed_monthly_archive_on_demand_read(tmp_path, monkeypatch):
    """read_compressed_archive, load_archived_events, read_events, iter_events and
    projection rebuilds transparently decompress closed monthly zstd archives on demand."""
    from src import tracing
    from src.journal.projections import Projection, ProjectionCache
    from src.journal.reader import read_events

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())

    # Seed events across two closed months (2025-08, 2025-09), an active month
    # (2025-10, kept uncompressed in journal_archive.db), and live rows (2025-10).
    seeded = [
        ("2025-08-10T10:00:00+00:00", "t/a", ["COM-1"], "run-1"),
        ("2025-08-20T12:00:00+00:00", "t/b", ["COM-2"], "run-1"),
        ("2025-09-05T09:00:00+00:00", "t/a", ["COM-1"], "run-2"),
        ("2025-09-18T15:00:00+00:00", "t/b", ["COM-3"], "run-2"),
        ("2025-10-02T08:00:00+00:00", "t/a", ["COM-1"], "run-3"),
        ("2025-10-20T08:00:00+00:00", "t/a", ["COM-1"], "run-4"),
    ]
    for ts, kind, elements, run_id in seeded:
        store.append_event(
            tmp_path,
            JournalEvent(
                seq=1, ts=ts, kind=kind, elements=elements, run_id=run_id, payload={}
            ),
        )

    # Archive seqs 1..5 to journal_archive.db (keeping seq 6 live), then roll
    # closed months (< 2025-10) into zstd-compressed monthly archives.
    monkeypatch.setattr(store, "JOURNAL_HOT_MAX_BYTES", 1)
    # Prevent archive_hot_events from rolling 2025-10 using real wall-clock now.
    real_rollover = store.rollover_monthly_archives
    monkeypatch.setattr(
        store,
        "rollover_monthly_archives",
        lambda project_path, **kw: real_rollover(
            project_path, now=datetime(2025, 10, 21, tzinfo=UTC), **kw
        ),
    )
    store.archive_hot_events(tmp_path)

    aug_zst = store.monthly_archive_path(tmp_path, "journal_archive", "2025-08")
    sep_zst = store.monthly_archive_path(tmp_path, "journal_archive", "2025-09")
    assert aug_zst.is_file() and aug_zst.read_bytes()[:4] == b"\x28\xb5\x2f\xfd"
    assert sep_zst.is_file() and sep_zst.read_bytes()[:4] == b"\x28\xb5\x2f\xfd"
    assert not store.monthly_archive_path(
        tmp_path, "journal_archive", "2025-10"
    ).exists()

    # Confirm the three tiers hold disjoint seqs: zst (1..4), archive.db (5), live (6).
    with closing(sqlite3.connect(store.db_path(tmp_path))) as live_conn:
        assert [
            r[0]
            for r in live_conn.execute(
                "SELECT seq FROM journal_events "
                "WHERE json_extract(data, '$.kind') IN ('t/a', 't/b') ORDER BY seq"
            )
        ] == [6]
    with closing(
        sqlite3.connect(store.db_path(tmp_path).with_name("journal_archive.db"))
    ) as arch_conn:
        assert [
            r[0]
            for r in arch_conn.execute("SELECT seq FROM journal_events ORDER BY seq")
        ] == [5]

    # Direct read_compressed_archive call with filters and as_dicts.
    aug_events = store.read_compressed_archive(aug_zst)
    assert [e.seq for e in aug_events] == [1, 2]
    assert [
        e["seq"]
        for e in store.read_compressed_archive(aug_zst, element="COM-2", as_dicts=True)
    ] == [2]

    # load_archived_events merges closed zstd archives and active journal_archive.db.
    archived = store.load_archived_events(tmp_path)
    assert [e.seq for e in archived] == [1, 2, 3, 4, 5]
    assert [e.seq for e in store.load_archived_events(tmp_path, head=3)] == [1, 2, 3]
    assert [e.seq for e in store.load_archived_events(tmp_path, tail=2)] == [4, 5]
    assert [e.seq for e in store.load_archived_events(tmp_path, element="COM-1")] == [
        1,
        3,
        5,
    ]

    # On-demand pruning: reading from 2025-09 onward must not decompress 2025-08.
    decompressed: list[str] = []
    real_read_zst = store.read_compressed_archive

    def spy_read_zst(path, **kw):
        decompressed.append(path.name)
        return real_read_zst(path, **kw)

    monkeypatch.setattr(store, "read_compressed_archive", spy_read_zst)
    sep_onward = read_events(
        tmp_path, kinds=["t/a", "t/b"], since_ts="2025-09-01T00:00:00+00:00"
    )
    assert [e.seq for e in sep_onward] == [3, 4, 5, 6]
    assert decompressed == ["journal_archive-2025-09.db.zst"]

    # JournalReader.iter_events / events_by_kind transparently read all three tiers.
    reader = JournalReader(tmp_path)
    assert [e.seq for e in reader.iter_events(kinds=["t/a", "t/b"], min_seq=0)] == [
        1,
        2,
        3,
        4,
        5,
        6,
    ]
    assert [e.seq for e in reader.events_by_kind(["t/a"])] == [1, 3, 5, 6]
    assert [e.seq for e in reader.events_by_seqs([1, 4, 6])] == [1, 4, 6]

    # Projection rebuild folds closed monthly zstd archives, active archive, and live rows.
    class _SeqListProjection(Projection):
        key = "test_monthly_zst_rebuild"
        version = 1

        def initial(self):
            return {"seqs": [], "last_seq": 0}

        def fold(self, state, event):
            if event.kind in ("t/a", "t/b"):
                state["seqs"].append(event.seq)
            state["last_seq"] = event.seq
            return state

    rebuilt = ProjectionCache(tmp_path).rebuild(_SeqListProjection(), reader)
    assert rebuilt["seqs"] == [1, 2, 3, 4, 5, 6]
    assert rebuilt["last_seq"] >= 6

    # Works even when active journal_archive.db is removed and only .db.zst + live remain.
    store.db_path(tmp_path).with_name("journal_archive.db").unlink()
    assert [e.seq for e in reader.iter_events(kinds=["t/a", "t/b"], min_seq=0)] == [
        1,
        2,
        3,
        4,
        6,
    ]


@verifies("COM-1402")
def test_hot_window_agrees_with_store_boundary(tmp_path, monkeypatch):
    """hot_window_since aligns with the live hot store oldest boundary when trimmed
    below HOT_WINDOW_DAYS by JOURNAL_HOT_MAX_BYTES, falls back to HOT_WINDOW_DAYS
    when the live store is absent/empty or spans >= HOT_WINDOW_DAYS, and earlier
    explicit cutoffs still fall back to the archive (with consistent UTC comparisons)."""
    from src import tracing
    from src.journal import seq_cache
    from src.utils.timeutil import _iso

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())

    fallback = hot_window_since()
    # Absent live store falls back to HOT_WINDOW_DAYS.
    assert hot_window_since(project_path=tmp_path) == fallback

    # Empty live store falls back to HOT_WINDOW_DAYS.
    conn = store.connect(tmp_path, create=True)
    assert conn is not None
    conn.close()
    assert hot_window_since(project_path=tmp_path) == fallback

    now = datetime.now(UTC)
    timestamps = [
        _iso(now - timedelta(days=5)),  # seq 1: older than 3 days
        _iso(now - timedelta(hours=60)),  # seq 2: inside 3 days, > 24h
        (now - timedelta(hours=40)).isoformat(),  # seq 3: +00:00 format, > 24h
        _iso(now - timedelta(hours=12)),  # seq 4: inside 24h floor (stays live)
        _iso(now - timedelta(hours=1)),  # seq 5: inside 24h floor (stays live)
    ]
    for ts in timestamps:
        store.append_event(
            tmp_path,
            JournalEvent(seq=1, ts=ts, kind="t/k", payload={}),
        )

    # Before archiving, live store holds rows older than HOT_WINDOW_DAYS -> capped at fallback.
    assert hot_window_since(project_path=tmp_path) == fallback

    # Byte bound trims live store below 3 days (moves rows older than 24h floor).
    monkeypatch.setattr(store, "JOURNAL_HOT_MAX_BYTES", 1)
    store.archive_hot_events(tmp_path)

    live_oldest = (
        store.connect(tmp_path)
        .execute("SELECT MIN(ts) FROM journal_events")
        .fetchone()[0]
    )
    assert live_oldest == timestamps[3]

    # hot_window_since aligns with the hot store's actual oldest boundary (narrower than 3 days).
    aligned = hot_window_since(project_path=tmp_path)
    assert aligned == live_oldest
    assert aligned > fallback

    reader = JournalReader(tmp_path)
    # Reading from the aligned hot boundary stays inside the live hot store.
    assert [e.seq for e in reader.iter_events(kinds=["t/k"], since_ts=aligned)] == [
        4,
        5,
    ]

    # Earlier explicit cutoffs still fall back to journal_archive.db.
    cutoff_48h = _iso(now - timedelta(hours=48))
    assert [e.seq for e in reader.iter_events(kinds=["t/k"], since_ts=cutoff_48h)] == [
        3,
        4,
        5,
    ]
    assert [e.seq for e in reader.iter_events(kinds=["t/k"], since_ts=fallback)] == [
        2,
        3,
        4,
        5,
    ]

    # Consistent UTC comparison in seq_cache._trim across +00:00 vs Z boundary.
    seq_cache.invalidate(tmp_path)
    boundary_event = JournalEvent(
        seq=10,
        ts=fallback.replace(".000Z", "+00:00"),
        kind="t/k",
        payload={},
    )
    ev_store = seq_cache._EventStore()
    ev_store.by_kind["t/k"] = [boundary_event]
    seq_cache._trim(ev_store, fallback)
    assert ev_store.by_kind["t/k"] == [boundary_event]
