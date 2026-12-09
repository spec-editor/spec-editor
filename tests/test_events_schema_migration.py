"""COM-978: the operation event store migrates its own schema on open."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src.journal import store
from src.tracing import implements_module

implements_module("COM-978", "MOD-004.migrate_schema")


@pytest.fixture(autouse=True)
def migration_step(monkeypatch):
    """Exercise a real, ordered schema change without an obsolete production shim."""

    def add_column(conn):
        conn.execute("ALTER TABLE journal_events ADD COLUMN migration_probe TEXT")
        return True

    monkeypatch.setattr(store, "MIGRATION_STEPS", (add_column,))
    monkeypatch.setattr(store, "SCHEMA_VERSION", 1)


def _old_db(project: Path) -> None:
    """Create the pre-step schema before the application's first open.

    COM-964 reuses connections, and COM-1059 initializes a cached handle's
    schema only once. Building through store.connect() would already mark
    the handle ready before this test changes the schema underneath it.
    """
    path = store.db_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE journal_events ("
            "seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, data TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )


def _migrated_events(project: Path) -> list:
    return [
        e for e in store.load_events(project) if e.kind == "journal/schema-migrated"
    ]


def test_store_schema_migration_old_db_is_migrated_on_open(tmp_path: Path) -> None:
    _old_db(tmp_path)
    store._migrated.clear()
    conn = store.connect(tmp_path)
    assert conn is not None
    cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_events)")}
    assert "migration_probe" in cols
    version = conn.execute(
        "SELECT value FROM journal_meta WHERE key='schema_version'"
    ).fetchone()
    assert version[0] == str(store.SCHEMA_VERSION)
    events = _migrated_events(tmp_path)
    assert len(events) == 1
    assert {k: events[0].payload[k] for k in ("from", "to")} == {
        "from": 0,
        "to": store.SCHEMA_VERSION,
    }


def test_store_schema_migration_second_open_is_a_noop(tmp_path: Path) -> None:
    _old_db(tmp_path)
    store._migrated.clear()
    conn = store.connect(tmp_path)
    assert conn is not None
    assert len(_migrated_events(tmp_path)) == 1
    store._migrated.clear()
    assert store.migrate_schema(tmp_path, conn) is False
    store._migrated.clear()
    assert store.connect(tmp_path) is not None
    assert len(_migrated_events(tmp_path)) == 1
