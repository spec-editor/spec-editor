"""Explicit, reversible consolidation of the journal's storage artifacts.

Run with the engine stopped. The only cold history file is
runtime/journal_archive.db, attached by JournalReader. The compressed rollback
snapshot under runtime/migrations is offline and is never a reader source.







"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from src.journal import store
from src.tracing import implements, implements_module

implements_module(
    "MOD-004.consolidate_journal_store",
    "COM-2136",
    "COM-2137",
    "COM-2176",
    "COM-2177",
    "REQ-010",
)


_BACKUP = Path("runtime/migrations/journal-store-rollback.zip")
_REPORT = Path("runtime/migrations/journal-store-report.json")
_STATE = ("engine_cursor.json", "engine_fired_keys.json", "journal_marker.json")


def _sources(project: Path) -> list[Path]:
    journal = project / "journal"
    return (
        sorted(p for p in journal.rglob("*") if p.is_file()) if journal.is_dir() else []
    )


def _snapshot(project: Path) -> None:
    """Use SQLite backup so committed WAL pages are included in the rollback."""
    backup = project / _BACKUP
    if backup.exists():
        raise ValueError(
            "Rollback snapshot exists; restore it before starting another migration"
        )
    backup.parent.mkdir(parents=True, exist_ok=True)
    files = _sources(project) + [project / "runtime" / name for name in _STATE]
    files += [
        store.db_path(project),
        store.db_path(project).with_name("journal_archive.db"),
    ]
    with tempfile.TemporaryDirectory() as directory:
        temporary = Path(directory) / "snapshot.zip"
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                if not path.is_file() or path.name.endswith(("-wal", "-shm")):
                    continue
                if path.suffix in (".db", ".sqlite"):
                    target = Path(directory) / "database"
                    with sqlite3.connect(
                        path.resolve().as_uri() + "?mode=ro", uri=True
                    ) as source:
                        with sqlite3.connect(target) as destination:
                            source.backup(destination)
                    archive.write(target, path.relative_to(project).as_posix())
                    target.unlink()
                else:
                    archive.write(path, path.relative_to(project).as_posix())
        shutil.move(temporary, backup)


def _clear_read_caches(project: Path) -> None:
    from src.journal import seq_cache
    from src.journal.projections.cache import _LIVE, _LIVE_LOCK

    key = str(project.resolve())
    with _LIVE_LOCK:
        for slot in list(_LIVE):
            if slot[0] == key:
                del _LIVE[slot]
    seq_cache.invalidate(project)
    store._ENABLED_CACHE.clear()


@implements("COM-2136")
def rollback_journal_store(project_path: str | Path) -> None:
    """Restore the pre-migration files, including after an interrupted run."""
    project = Path(project_path).resolve()
    backup = project / _BACKUP
    if not backup.is_file():
        raise ValueError("No journal store rollback snapshot")
    store.close_all_journal_connections()
    with zipfile.ZipFile(backup) as archive:
        # Only migration-owned files are restored/removed; operation events stay apart.
        for path in (
            store.db_path(project),
            store.db_path(project).with_name("journal_archive.db"),
        ):
            for suffix in ("", "-wal", "-shm"):
                Path(str(path) + suffix).unlink(missing_ok=True)
        for name in _STATE:
            (project / "runtime" / name).unlink(missing_ok=True)
        for path in _sources(project):
            path.unlink()
        for name in archive.namelist():
            target = project / name
            if not target.resolve().is_relative_to(project):
                raise ValueError("Invalid rollback snapshot path")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(name))
    _clear_read_caches(project)
    backup.unlink()
    (project / _REPORT).unlink(missing_ok=True)


def _measure(project: Path) -> dict:
    """Measure actual read operations, once each, with fresh read caches."""
    from src.agents.tools import list_all_elements
    from src.mcp.journal_tools import delivery_board, load_card
    from src.storage.filesystem import shared_storage

    _clear_read_caches(project)
    storage = shared_storage(project)
    elements = storage.list_all()
    element_id = elements[0].id if elements else "__empty_project__"
    elapsed = {}
    for name, read in (
        ("load_card", lambda: load_card(project, storage, element_id=element_id)),
        ("list_all_elements", lambda: asyncio.run(list_all_elements(storage))),
        (
            "delivery_board",
            lambda: delivery_board(project, storage=storage, queue_entries={}),
        ),
    ):
        began = time.perf_counter()
        read()
        elapsed[name] = (time.perf_counter() - began) * 1000
    sizes = store.report_store_size(project)
    sizes["fts_bytes"] += sum(
        p.stat().st_size
        for p in _sources(project)
        if p.name in ("fts.sqlite", "fts.sqlite-wal")
    )
    sizes["disk_bytes"] = sizes["store_bytes"] + sum(
        p.stat().st_size for p in _sources(project)
    )
    return {
        **sizes,
        "read_ms": elapsed,
        "element_id": elements[0].id if elements else None,
    }


@implements("COM-2136")
def _verify_inputs(project: Path) -> None:
    """Account for every retired input, including an already-enabled store.

    Only explicit migration reads these files. A stored migration marker alone
    cannot prove that all files still beside the database were imported.

    """
    from src.journal.models import JournalEvent
    from src.journal.reader import read_events

    stored = {store._migration_key(event) for event in read_events(project, min_seq=0)}
    for path in _sources(project):
        if path.suffix != ".jsonl":
            continue
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    event = JournalEvent.model_validate_json(line)
                    if store._migration_key(event) not in stored:
                        raise ValueError(
                            f"Unimported journal event in {path.name}: seq={event.seq}"
                        )


@implements(
    "COM-2136",
    "COM-2137",
    "COM-2139",
    "COM-2171",
    "COM-2176",
    "COM-2177",
    note="(migrate_to_single_store); (import_missing_events); (rebuild_episodic_index): retained window, bounded batches.; (fold_projections_once): one journal pass for all.",
)
def consolidate_journal_store(project_path: str | Path) -> dict:
    """Migrate once, verify, retire old artifacts and publish before/after data.

    Any error restores the snapshot. After success the explicit rollback command
    can restore it; a restart with an incomplete snapshot requires rollback first.



    """
    from src.journal import continuity
    from src.journal.projections import get_merged_projections
    from src.journal.projections.cache import ProjectionCache
    from src.journal.reader import JournalReader
    from src.memory.episodic_index import project_indexer
    from src.memory.episodic_policy import EpisodicPolicy

    project = Path(project_path).resolve()
    if is_consolidated(project):
        return json.loads((project / _REPORT).read_text())
    _snapshot(project)
    try:
        before = _measure(project)
        was_enabled = store.is_enabled(project)
        from src.journal.rotation import migration_files

        if not was_enabled and not migration_files(project / "journal"):
            conn = store.connect(project)
            assert conn is not None
            conn.execute(
                "INSERT OR REPLACE INTO journal_meta VALUES ('store_enabled', '1')"
            )
            result: dict[str, Any] = {"enabled": True}
        else:
            archive = store.db_path(project).with_name("journal_archive.db")
            if not was_enabled and archive.exists():
                # Renumber cold and live history together when merging day-file
                # input, so the archive cannot retain obsolete sequence numbers.
                cold = store.load_archived_events(project, min_seq=0)
                conn = store.connect(project)
                assert conn is not None
                conn.executemany(
                    "INSERT OR IGNORE INTO journal_events VALUES (?, ?, ?)",
                    [(e.seq, e.ts, store._dump(e)) for e in cold],
                )
                result = store.migrate_journal_store(project)
                if result["enabled"]:
                    archive.unlink()
            else:
                result = store.migrate_journal_store(project)
                if was_enabled:
                    store.import_missing_events(project)
        if not result["enabled"]:
            raise ValueError("Journal histories differ; consolidation rolled back")
        _verify_inputs(project)
        conn = store.connect(project)
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        try:
            for path in (project / "journal" / ".projections").glob("*.json"):
                raw = json.loads(path.read_text())
                if was_enabled:
                    conn.execute(
                        "INSERT OR REPLACE INTO journal_projections VALUES (?, ?)",
                        (path.stem, json.dumps(raw)),
                    )
            if not was_enabled:
                conn.execute("DELETE FROM journal_projections")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        _clear_read_caches(project)
        # Rebuild the disposable index with the new sequences, even while recall is off.
        indexer = project_indexer(project)
        policy = EpisodicPolicy.load(project)

        with indexer.exclusive(), indexer.connection(policy) as conn:
            indexer.rebuild_retained(policy, conn)

        ProjectionCache(project).rebuild_all(
            list(get_merged_projections().values()), JournalReader(project)
        )
        continuity.save_marker(project)
        journal = project / "journal"
        # The snapshot is durable before any old data is retired.
        for path in _sources(project):
            if (
                path.suffix == ".jsonl"
                or path.name.startswith("fts.")
                or ".projections" in path.parts
                or ".index" in path.parts
            ):
                path.unlink()
        for name in (".projections", ".index", "archive"):
            directory = journal / name
            if directory.is_dir():
                shutil.rmtree(directory)
        conn = store.connect(project)
        assert conn is not None
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        after = _measure(project)
        report = {
            "before": before,
            "after": after,
            "rollback": str(_BACKUP),
            "backup_bytes": (project / _BACKUP).stat().st_size,
        }
        from src.storage.atomic_write import atomic_write_text

        atomic_write_text(project / _REPORT, json.dumps(report, indent=2))
        conn.execute(
            "INSERT OR REPLACE INTO journal_meta VALUES ('store_consolidated', '1')"
        )
        from src.journal.writer import JournalWriter

        JournalWriter(project, check_continuity=False).append(
            "journal/store_consolidated", report
        )
        return report
    except BaseException:
        rollback_journal_store(project)
        raise


# Conservative events-per-second rates of each consolidation step, measured on
# a 3.7 million event journal; the dry run divides the event count by them.
_STEP_RATES = {
    "snapshot": 200_000,
    "import_missing_events": 50_000,
    "verify_inputs": 100_000,
    "rebuild_episodic_index": 20_000,
    "fold_projections_once": 6_000,
    "measure_reads": 500_000,
}


@implements("COM-2172")
def expected_step_durations(project_path: str | Path) -> dict[str, float]:
    """Expected seconds per consolidation step, from the measured event count.

    Count the merged history once, including missing input events only once.
    Index rebuild covers only useful events in the policy's retained window.


    """
    from datetime import UTC, datetime

    from src.journal.reader import read_events
    from src.memory.episodic_policy import EpisodicPolicy

    project = Path(project_path).resolve()
    policy = EpisodicPolicy.load(project)
    cutoff = policy.cutoff(datetime.now(UTC))
    history = read_events(project, min_seq=0)
    known = {store._migration_key(event) for event in history}
    count = len(history)
    retained = sum(
        event.ts >= cutoff and event.kind in policy.indexed_kinds for event in history
    )
    for _, events in store._input_events_by_file(project):
        for event in events:
            key = store._migration_key(event)
            if key not in known:
                known.add(key)
                count += 1
                retained += event.ts >= cutoff and event.kind in policy.indexed_kinds
    rows, rate = _measure_index_rate(project, history, policy, retained, count)
    rates = {**_STEP_RATES, "rebuild_episodic_index": rate}
    return {
        name: round((rows if name == "rebuild_episodic_index" else count) / rate, 4)
        for name, rate in rates.items()
    }


@implements("COM-2172")
def _measure_index_rate(
    project: Path, history, policy, retained: int, count: int
) -> tuple[int, float]:
    """Rows the rebuild will index and rows per second, measured on this store.

    Indexes the newest sample of the project's own events into a scratch
    database and times one real window read and one page-budget check on the
    project's own store; the checks and window reads the rebuild repeats are
    then scaled to the rows that fit the policy's page budget.


    """
    import math
    from datetime import UTC, datetime

    from src.journal.reader import read_events
    from src.memory.episodic_index import INDEX_BATCH, REBUILD_CHUNK, index_bytes
    from src.memory.episodic_policy import select_indexed_events

    default = _STEP_RATES["rebuild_episodic_index"]
    sample = history[-INDEX_BATCH:]
    if not sample:
        return retained, default
    now = datetime.now(UTC)
    started = time.perf_counter()
    read_events(project, min_seq=sample[0].seq, since_ts=policy.cutoff(now))
    read_time = time.perf_counter() - started
    scratch_dir = tempfile.TemporaryDirectory()
    scratch = sqlite3.connect(str(Path(scratch_dir.name) / "scratch.db"))
    scratch.execute("PRAGMA journal_mode=WAL")
    scratch.executescript(
        "CREATE TABLE events (seq INTEGER PRIMARY KEY, ts TEXT, kind TEXT, agent TEXT,"
        " elements TEXT, payload_text TEXT, byte_size INTEGER);"
        "CREATE INDEX events_ts ON events(ts);"
        "CREATE TABLE element_seq (element TEXT, seq INTEGER,"
        " PRIMARY KEY(element, seq)) WITHOUT ROWID;"
        "CREATE VIRTUAL TABLE events_fts USING fts5(kind, agent, elements,"
        " payload_text, content='events', content_rowid='seq');"
        "CREATE TABLE index_state (id INTEGER PRIMARY KEY, retained_bytes INTEGER);"
        "INSERT INTO index_state VALUES (1, 0);"
        "CREATE TRIGGER events_insert AFTER INSERT ON events BEGIN"
        " INSERT INTO events_fts(rowid, kind, agent, elements, payload_text)"
        " VALUES(new.seq, new.kind, new.agent, new.elements, new.payload_text);"
        " UPDATE index_state SET retained_bytes=retained_bytes+new.byte_size WHERE id=1;"
        " END;"
    )
    started = time.perf_counter()
    done = 0
    for event, payload in select_indexed_events(sample, policy, now):
        elements = ",".join(dict.fromkeys(event.elements))
        scratch.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event.seq, event.ts, event.kind, event.agent or "", elements, payload, 0),
        )
        scratch.executemany(
            "INSERT INTO element_seq VALUES (?, ?)",
            [(e, event.seq) for e in set(event.elements)],
        )
        done += 1
    scratch.commit()
    insert_time = time.perf_counter() - started
    if not done or insert_time <= 0:
        scratch.close()
        scratch_dir.cleanup()
        return retained, default
    started = time.perf_counter()
    scratch.execute("UPDATE events SET byte_size = 1 WHERE seq = ?", (sample[-1].seq,))
    scratch.commit()
    commit_time = time.perf_counter() - started
    started = time.perf_counter()
    sample_bytes = index_bytes(scratch)
    check_time = time.perf_counter() - started
    scratch.close()
    scratch_dir.cleanup()
    rows = min(retained, int(policy.max_bytes / (sample_bytes / done)))
    if rows <= 0:
        return retained, default
    # The page-budget check scans every allocated page, so its cost grows
    # with the index: on average half the full-budget scan per chunk.
    index_check = check_time * policy.max_bytes / max(sample_bytes, 1) / 2
    live = store.connect(project, create=False)
    if live is None:
        check_full = max(check_time, index_check)
    else:
        # On the project's own store dbstat also walks every journal page, so
        # time one real check there, scaled to the store after the import.
        started = time.perf_counter()
        index_bytes(live)
        store_check = time.perf_counter() - started
        check_full = store_check * count / len(history) + index_check
    checks = math.ceil(rows / REBUILD_CHUNK) + 1
    batches = math.ceil(rows * len(sample) / (done * INDEX_BATCH)) + 1
    # the chunk that overflows the budget is inserted, then rolled back
    total = (
        (rows + REBUILD_CHUNK) * insert_time / done
        + checks * check_full
        + batches * (read_time + commit_time)
        + commit_time
    )
    return rows, rows / total


@implements("COM-905")
def pending_reason(project_path: str | Path) -> str:
    """Why the dry run lists «WOULD journal store»: day files still waiting for
    migration, else ``journal_meta.store_enabled`` not being ``1``.


    """
    project = Path(project_path)
    days = [p for p in _sources(project) if p.suffix == ".jsonl"]
    if days:
        return f"{len(days)} journal day file(s) still waiting for migration"
    if not store.is_enabled(project):
        return "journal_meta.store_enabled is not 1"
    return "the journal store is not consolidated"


def is_consolidated(project_path: str | Path) -> bool:
    from src.legacy_db import migrated
    from src.runtime_stores import store_root

    if migrated(store_root(project_path)) or migrated(project_path):
        return True
    conn = store.connect(project_path, create=False)
    return conn is not None and conn.execute(
        "SELECT value FROM journal_meta WHERE key='store_consolidated'"
    ).fetchone() == ("1",)
