"""Bounded search content and FTS tables inside the journal's WAL database.

Only selected kinds and truncated searchable text are copied; the journal
remains authoritative. Budgets govern index pages, never the whole store.






"""

from __future__ import annotations

import fcntl
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from weakref import WeakValueDictionary

from src.config import get_logger
from src.journal import store
from src.journal.reader import JournalReader
from src.memory.episodic_policy import EpisodicPolicy, select_indexed_events
from src.tracing import implements, implements_module

implements_module("COM-1851", "COM-1852", "COM-2136", "COM-2176", "REQ-010")


logger = get_logger(__name__)
INDEX_BATCH = 250
REBUILD_CHUNK = 10
_indexers: WeakValueDictionary = WeakValueDictionary()
_registry_lock = threading.Lock()


def project_indexer(project: Path) -> EpisodicIndexer:
    project = project.resolve()
    with _registry_lock:
        indexer = _indexers.get(project)
        if indexer is None:
            indexer = EpisodicIndexer(project)
            _indexers[project] = indexer
        return indexer


def index_bytes(conn: sqlite3.Connection) -> int:
    """Allocated search pages, including content, postings and metadata."""
    # Query dbstat with equality `name = ?` per object: SQLite's dbstat vtable
    # uses its name index only on equality, whereas `IN (...) OR name GLOB ...`
    # scans every page of the entire journal database on every batch.
    names = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE "
            "name IN ('events', 'events_ts', 'element_seq', 'element_seq_seq', 'index_state') "
            "OR name GLOB 'events_fts*'"
        )
    ]
    return sum(
        conn.execute(
            "SELECT COALESCE(SUM(pgsize), 0) FROM dbstat WHERE name = ?",
            (name,),
        ).fetchone()[0]
        for name in names
    )


class EpisodicIndexer:
    def __init__(self, project: Path):
        self.project = project
        self.path = store.db_path(project)
        self.lock = threading.RLock()

    @contextmanager
    def exclusive(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.with_suffix(".lock").open("a+b") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    @contextmanager
    def connection(self, policy: EpisodicPolicy):
        conn = store.connect(self.project)
        assert conn is not None  # create=True never returns None
        try:
            if policy.max_bytes < 32 * conn.execute("PRAGMA page_size").fetchone()[0]:
                raise ValueError(
                    "episodic max_bytes must allow at least 32 SQLite pages"
                )
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='index_state'"
            ).fetchone():
                conn.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS events (
                        seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT,
                        agent TEXT, elements TEXT, payload_text TEXT, byte_size INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
                    CREATE TABLE IF NOT EXISTS element_seq (
                        element TEXT NOT NULL, seq INTEGER NOT NULL,
                        PRIMARY KEY(element, seq)
                    ) WITHOUT ROWID;
                    CREATE INDEX IF NOT EXISTS element_seq_seq ON element_seq(seq);
                    CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
                        kind, agent, elements, payload_text, content='events', content_rowid='seq'
                    );
                    CREATE TRIGGER IF NOT EXISTS events_insert AFTER INSERT ON events BEGIN
                        INSERT INTO events_fts(rowid, kind, agent, elements, payload_text)
                        VALUES(new.seq, new.kind, new.agent, new.elements, new.payload_text);
                        UPDATE index_state SET retained_bytes=retained_bytes+new.byte_size WHERE id=1;
                    END;
                    CREATE TRIGGER IF NOT EXISTS events_delete AFTER DELETE ON events BEGIN
                        INSERT INTO events_fts(events_fts, rowid, kind, agent, elements, payload_text)
                        VALUES('delete', old.seq, old.kind, old.agent, old.elements, old.payload_text);
                        DELETE FROM element_seq WHERE seq=old.seq;
                        UPDATE index_state SET retained_bytes=retained_bytes-old.byte_size WHERE id=1;
                    END;
                    CREATE TABLE IF NOT EXISTS index_state (
                        id INTEGER PRIMARY KEY CHECK(id=1), high_water INTEGER NOT NULL,
                        retained_bytes INTEGER NOT NULL, growth_day TEXT NOT NULL,
                        day_page_limit INTEGER NOT NULL
                    );
                    INSERT OR IGNORE INTO index_state VALUES(1, 0, 0, '', 0);
                    COMMIT;
                """)
            yield conn
        finally:
            conn.close()

    def _read_mark(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT high_water FROM index_state WHERE id=1").fetchone()
        if row is None:
            raise sqlite3.DatabaseError(
                "Episodic high-water mark missing; rebuild required"
            )
        try:
            return int(row[0])
        except (TypeError, ValueError) as error:
            raise sqlite3.DatabaseError("Invalid episodic high-water mark") from error

    def _prune(self, conn, policy, now, incoming=0):
        conn.execute("DELETE FROM events WHERE ts < ?", (policy.cutoff(now),))
        total = conn.execute(
            "SELECT retained_bytes FROM index_state WHERE id=1"
        ).fetchone()[0]
        while total + incoming > policy.max_bytes // 8:
            row = conn.execute(
                "SELECT seq, byte_size FROM events ORDER BY seq LIMIT 1"
            ).fetchone()
            if row is None:
                break
            conn.execute("DELETE FROM events WHERE seq=?", (row[0],))
            total -= row[1]

    def _index_new(self, policy, conn, *, atomic=False):
        """Fold bounded batches; an atomic rebuild leaves commit to its caller."""
        mark = self._read_mark(conn)
        now = datetime.now(UTC)
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        if not atomic:
            conn.execute("BEGIN IMMEDIATE")
        day, ceiling = conn.execute(
            "SELECT growth_day, day_page_limit FROM index_state WHERE id=1"
        ).fetchone()
        if day != now.date().isoformat():
            ceiling = (index_bytes(conn) + policy.daily_growth_bytes) // page_size
            conn.execute(
                "UPDATE index_state SET growth_day=?, day_page_limit=? WHERE id=1",
                (now.date().isoformat(), ceiling),
            )
        self._prune(conn, policy, now)
        if index_bytes(conn) > policy.max_bytes:
            conn.execute("INSERT INTO events_fts(events_fts) VALUES('optimize')")
        if not atomic:
            conn.commit()
        reader = JournalReader(self.project)
        target = reader.last_seq()
        count = 0
        while mark < target:
            if not atomic and not EpisodicPolicy.load(self.project).enabled:
                break
            batch = [
                e
                for e in reader.window(min_seq=mark + 1, head=INDEX_BATCH)
                if e.seq <= target
            ]
            if not batch:
                break
            rows = []
            incoming = 0
            for event, payload in reversed(
                list(select_indexed_events(batch, policy, now))
            ):
                values = (
                    event.seq,
                    event.ts,
                    event.kind,
                    event.agent or "",
                    ",".join(dict.fromkeys(event.elements)),
                    payload,
                )
                size = sum(len(str(v).encode("utf-8")) for v in values) + 128
                if incoming + size <= policy.max_bytes // 8:
                    rows.append((event, values, size))
                    incoming += size
            if not atomic:
                conn.execute("BEGIN IMMEDIATE")
            self._prune(conn, policy, now, incoming)
            for event, values, size in reversed(rows):
                conn.execute(
                    "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)", (*values, size)
                )
                conn.executemany(
                    "INSERT INTO element_seq VALUES (?, ?)",
                    [(e, event.seq) for e in set(event.elements)],
                )
            # A bound on allocated index pages cannot limit journal/projection writes.
            budget = min(policy.max_bytes, ceiling * page_size)
            if index_bytes(conn) > budget:
                raise sqlite3.DatabaseError("Episodic index page budget exhausted")
            mark = max(e.seq for e in batch)
            conn.execute("UPDATE index_state SET high_water=? WHERE id=1", (mark,))
            if not atomic:
                conn.commit()
            count += len(rows)
        return count

    @implements("COM-2176", "COM-1852")
    def rebuild_retained(self, policy: EpisodicPolicy, conn: sqlite3.Connection) -> int:
        """Rebuild the index over the retained window, newest event first.

        Batches are indexed from the newest event backwards and indexing stops
        once the page budget is full, so the time grows with the budget, not
        with the history. A row is never indexed and later trimmed: there is
        no optimize and no trim per batch. Only a stale index is cleared first,
        INDEX_BATCH rows per short transaction so freed pages stay reusable.

        @implements rebuild_episodic_index


        """
        self._read_mark(conn)
        stale = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        while stale:
            conn.execute("BEGIN IMMEDIATE")
            deleted = conn.execute(
                "DELETE FROM events WHERE seq IN "
                "(SELECT seq FROM events ORDER BY seq LIMIT ?)",
                (INDEX_BATCH,),
            ).rowcount
            conn.commit()
            if deleted < INDEX_BATCH:
                break
        if stale:
            # Compact the cleared segments so they cannot use the new window's pages.
            conn.execute("INSERT INTO events_fts(events_fts) VALUES('optimize')")
        now = datetime.now(UTC)
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        reader = JournalReader(self.project)
        target = reader.last_seq()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE index_state SET high_water=?, retained_bytes=0, growth_day=?, "
            "day_page_limit=? WHERE id=1",
            (target, now.date().isoformat(), policy.max_bytes // page_size),
        )
        conn.commit()
        hi = target
        while hi > 0:
            lo = max(1, hi - INDEX_BATCH + 1)
            batch = [
                e
                for e in reader.window(min_seq=lo, since_ts=policy.cutoff(now))
                if e.seq <= hi
            ]
            hi = lo - 1
            if not batch:
                break  # timestamps grow with seq: older ranges are outside the window
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("SAVEPOINT chunk")
            full = False
            pending = 0
            # Newest first; the page budget is checked every few rows so a chunk
            # that overflows is discarded unindexed rather than trimmed later.
            for event, payload in reversed(
                list(select_indexed_events(batch, policy, now))
            ):
                values = (
                    event.seq,
                    event.ts,
                    event.kind,
                    event.agent or "",
                    ",".join(dict.fromkeys(event.elements)),
                    payload,
                )
                size = sum(len(str(v).encode("utf-8")) for v in values) + 128
                conn.execute(
                    "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)", (*values, size)
                )
                conn.executemany(
                    "INSERT INTO element_seq VALUES (?, ?)",
                    [(e, event.seq) for e in set(event.elements)],
                )
                pending += 1
                if pending == REBUILD_CHUNK:
                    pending = 0
                    if index_bytes(conn) > policy.max_bytes:
                        conn.execute("ROLLBACK TO chunk")
                        full = True
                        break
                    conn.execute("RELEASE chunk")
                    conn.execute("SAVEPOINT chunk")
            if not full and pending and index_bytes(conn) > policy.max_bytes:
                conn.execute("ROLLBACK TO chunk")
                full = True
            conn.commit()
            if full:
                break
        return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    @implements("COM-1851")
    def index_new(self, policy: EpisodicPolicy) -> int:
        """Refresh under one project lock."""
        try:
            with self.exclusive():
                if not EpisodicPolicy.load(self.project).enabled:
                    return 0
                with self.connection(policy) as conn:
                    return self._index_new(policy, conn)
        except sqlite3.Error:
            logger.warning("episodic_index_pass_skipped", exc_info=True)
            return 0
