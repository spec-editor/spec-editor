"""COM-572: trace_till_debug raises debug with ttl and returns run evidence."""

from __future__ import annotations

from pathlib import Path

from src.journal.store import append_op_event
from src.storage import trace_config as tc
from src.storage.trace_till_debug import trace_till_debug


def _seed(tmp_path: Path) -> None:
    """One failed operation of run t1 in the project op-event store (COM-571)."""
    append_op_event(
        tmp_path,
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "element_id": "COM-1",
            "operation": "run",
            "event": "run/done",
            "level": "error",
            "message": "m",
            "run_id": "t1",
            "outcome": "error",
            "payload": {"inputs": {"a": 1}, "outputs": {"b": 2}},
        },
    )


def test_trace_till_debug_raises_level_and_returns_evidence(tmp_path: Path) -> None:
    _seed(tmp_path)
    result = trace_till_debug(
        tmp_path, element="COM-1", host="dev", ttl=60, trace_id="t1"
    )
    assert result["operations"][0]["inputs"] == {"a": 1}
    assert result["operations"][0]["outputs"] == {"b": 2}
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] == "debug"


def test_trace_till_debug_level_returns_after_ttl(tmp_path: Path) -> None:
    trace_till_debug(tmp_path, element="COM-1", host="dev", ttl=0.001)
    import time

    time.sleep(0.01)
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] is None


def test_trace_till_debug_requires_ttl(tmp_path: Path) -> None:
    result = trace_till_debug(tmp_path, element="COM-1", host="dev", ttl=0)
    assert "error" not in result
    assert "ttl" in result["evidence_missing"]


def test_trace_till_debug_unknown_trace_id_does_not_block(tmp_path: Path) -> None:
    _seed(tmp_path)
    result = trace_till_debug(
        tmp_path, element="COM-1", host="dev", ttl=60, trace_id="nope"
    )
    assert "error" not in result
    assert "runtime_trace" in result["evidence_missing"]
    assert result["operations"] == []


def test_trace_till_debug_set_trace_refusal_still_collects(tmp_path: Path) -> None:
    _seed(tmp_path)
    result = trace_till_debug(
        tmp_path, element="COM-1", host="dev", ttl=0, trace_id="t1"
    )
    assert "set_trace" in result["evidence_missing"]
    assert result["operations"][0]["operation"] == "run"


def test_trace_till_debug_unified_store_attaches_trace_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    """Unified store uses query_unified_op_events without legacy DB reads and attaches evidence."""
    import sqlite3

    from src import legacy_db
    from src.journal.store import canonical_store_path
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    legacy_db.install()
    store_db = canonical_store_path(tmp_path)
    store_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(store_db) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS hosts(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS elements(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS observation_config("
            "element INTEGER NOT NULL REFERENCES elements,"
            "host INTEGER NOT NULL REFERENCES hosts,"
            "level INTEGER NOT NULL, flag INTEGER NOT NULL, expires_ms INTEGER,"
            "PRIMARY KEY(element, host)) WITHOUT ROWID"
        )

    storage = FilesystemStorage(tmp_path)
    bug = Element(
        aspect="sources",
        element_type="source",
        id="SRC-BUG-9999",
        title="Reproduced bug",
        status=ElementStatus.DRAFT,
    )
    storage.write_element(bug, dedupe_by_title=False)

    monkeypatch.setattr(
        "src.journal.store.query_unified_op_events",
        lambda project_path, **kwargs: {
            "events": [
                {
                    "element_id": "COM-1",
                    "operation": "execute",
                    "ts": "2026-12-19T00:00:00Z",
                    "outcome": "error",
                    "payload": {"inputs": {"x": 1}, "outputs": {"ok": False}},
                }
            ],
            "next_cursor": None,
        },
    )

    result = trace_till_debug(
        tmp_path,
        element="COM-1",
        host="HOST-1",
        ttl=60.0,
        trace_id="run-unified-1",
        storage=storage,
        attach_to="SRC-BUG-9999",
    )
    assert result["attached_to"] == "SRC-BUG-9999"
    assert len(result["operations"]) == 1
    assert result["operations"][0]["inputs"] == {"x": 1}
    assert tc.get_trace(tmp_path, element="COM-1", host="HOST-1")["level"] == "debug"

    updated = storage.read_element("SRC-BUG-9999")
    ev = updated.attributes["trace_evidence"]
    assert ev["trace_id"] == "run-unified-1"
    assert ev["operations"][0]["operation"] == "execute"
