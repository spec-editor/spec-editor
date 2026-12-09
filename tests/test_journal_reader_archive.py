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
