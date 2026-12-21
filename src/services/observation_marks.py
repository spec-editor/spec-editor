"""record_observation_marks: the one server consumer of observations (COM-2628).

Reads new operation events from the operation event store by cursor and records each
observation in the trace storage as a mark: element, operation, outcome, code
fingerprint, level, first seen time and trace id. The level is the origin stamped by
COM-2423; one mark is kept per point, fingerprint and level, so a stand observation
followed by a live one records both. The armed bytes of this process are refreshed from
the live marks only (COM-2613.read_armed_state), never on the call path.

"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from src import tracing
from src.journal.store import (
    connect_op_store,
    is_unified_store,
    op_db_path,
    query_unified_op_events,
)
from src.tracing import EVENT_ORIGINS, implements, implements_module

implements_module("COM-2628")

MARKS_DB = "trace_marks.db"
_CURSOR = "op_events"
# Outcomes whose byte is an armed flag; the error byte counts records (COM-2611).
_FLAG_OUTCOMES = ("ok", "empty", "refused")
_DDL = (
    "CREATE TABLE IF NOT EXISTS observation_marks ("
    "element_id TEXT NOT NULL, operation TEXT NOT NULL, outcome TEXT NOT NULL, "
    "code_fingerprint TEXT NOT NULL, level TEXT NOT NULL, first_seen TEXT NOT NULL, "
    "trace_id TEXT, "
    "PRIMARY KEY (element_id, operation, outcome, code_fingerprint, level))",
    "CREATE TABLE IF NOT EXISTS mark_cursor (name TEXT PRIMARY KEY, seq INTEGER NOT NULL)",
)


def marks_db_path(project_path: str | Path) -> Path:
    """The trace storage of observation marks, beside the operation event store."""
    return op_db_path(project_path).parent / MARKS_DB


_FETCH_BATCH_SIZE = 10_000
OBSERVATION_MARKS_INTERVAL_S = 5.0


def _connect(project_path: str | Path) -> sqlite3.Connection:
    path = marks_db_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    for statement in _DDL:
        conn.execute(statement)
    return conn


def _fingerprint(address: str, payload: Any) -> str:
    stamped = None
    if isinstance(payload, dict):
        stamped = payload.get("code_fingerprint")
    elif payload and "code_fingerprint" in payload:
        try:
            stamped = json.loads(payload).get("code_fingerprint")
        except (ValueError, AttributeError):
            stamped = None
    if stamped:
        return str(stamped)
    base = tracing._point_index.get(address)
    outcomes = len(tracing._ARMED_OUTCOMES)
    if base is not None and base // outcomes < len(tracing._code_index):
        return tracing._code_index[base // outcomes]
    return ""


def _record_mark_batch(
    conn: sqlite3.Connection,
    batch: list[
        tuple[int, str, str, str | None, str | None, Any, str | None, str | None]
    ],
    cursor: int,
) -> tuple[int, int]:
    recorded = 0
    for seq, ts, element_id, operation, outcome, payload, run_id, origin in batch:
        cursor = seq
        if not operation or outcome not in tracing._ARMED_OUTCOMES:
            continue
        if origin not in EVENT_ORIGINS:
            continue
        fingerprint = _fingerprint(f"{element_id}.{operation}", payload)
        recorded += conn.execute(
            "INSERT OR IGNORE INTO observation_marks VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                element_id,
                operation,
                outcome,
                fingerprint,
                origin,
                ts,
                run_id,
            ),
        ).rowcount
    conn.execute(
        "INSERT INTO mark_cursor (name, seq) VALUES (?, ?) "
        "ON CONFLICT(name) DO UPDATE SET seq = MAX(mark_cursor.seq, excluded.seq)",
        (_CURSOR, cursor),
    )
    conn.commit()
    return cursor, recorded


def _fetch_unified_events_after(
    project_path: str | Path,
    cursor: int,
    max_events: int | None,
) -> list[dict[str, Any]]:
    collected: dict[int, dict[str, Any]] = {}
    page_cursor: int | None = None
    while True:
        res = query_unified_op_events(
            project_path,
            limit=2000,
            cursor=page_cursor,
        )
        page = res.get("events") or []
        if not page:
            break
        for ev in page:
            seq = int(ev["seq"])
            if seq > cursor:
                collected[seq] = ev
        oldest_seq = int(page[0]["seq"])
        next_cursor = res.get("next_cursor")
        if oldest_seq <= cursor or next_cursor is None:
            break
        page_cursor = int(next_cursor)
    ordered = [collected[seq] for seq in sorted(collected)]
    if max_events is not None:
        return ordered[:max_events]
    return ordered


@implements("COM-2628.record_observation_marks", "COM-2628", silent=True)
def record_observation_marks(
    project_path: str | Path,
    *,
    refresh: bool = True,
    max_events: int | None = None,
) -> dict[str, Any]:
    """Record the operation events after the cursor as marks, one per level (COM-2628).

    An event without an origin from EVENT_ORIGINS has no level and records no mark. With
    `refresh`, the armed bytes of this process are then refreshed from the live marks.
    Returns the events read, the marks recorded, the new cursor and the refreshed points.
    """
    conn = _connect(project_path)
    total_read = 0
    recorded = 0
    try:
        row = conn.execute(
            "SELECT seq FROM mark_cursor WHERE name = ?", (_CURSOR,)
        ).fetchone()
        cursor = row[0] if row else 0
        if is_unified_store(project_path):
            events = _fetch_unified_events_after(project_path, cursor, max_events)
            total_read = len(events)
            batch = [
                (
                    int(ev["seq"]),
                    str(ev["ts"]),
                    str(ev["element_id"]),
                    ev.get("operation"),
                    ev.get("outcome"),
                    ev.get("payload"),
                    ev.get("run_id"),
                    ev.get("origin"),
                )
                for ev in events
            ]
            if batch:
                cursor, batch_recorded = _record_mark_batch(conn, batch, cursor)
                recorded += batch_recorded
        else:
            op_conn = connect_op_store(project_path, create=False)
            if op_conn is not None:
                try:
                    query = (
                        "SELECT seq, ts, element_id, operation, outcome, payload, run_id, origin "
                        "FROM op_events WHERE seq > ? ORDER BY seq"
                    )
                    params: tuple[Any, ...] = (cursor,)
                    if max_events is not None:
                        query += " LIMIT ?"
                        params = (cursor, max_events)
                    op_cur = op_conn.execute(query, params)
                    while True:
                        batch = op_cur.fetchmany(_FETCH_BATCH_SIZE)
                        if not batch:
                            break
                        total_read += len(batch)
                        cursor, batch_recorded = _record_mark_batch(conn, batch, cursor)
                        recorded += batch_recorded
                finally:
                    op_conn.close()
        if total_read == 0:
            conn.execute(
                "INSERT INTO mark_cursor (name, seq) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET seq = MAX(mark_cursor.seq, excluded.seq)",
                (_CURSOR, cursor),
            )
            conn.commit()
    finally:
        conn.close()
    refreshed = refresh_armed_from_live_marks(project_path) if refresh else {}
    return {
        "read": total_read,
        "recorded": recorded,
        "cursor": cursor,
        "refreshed": refreshed,
    }


def read_observation_marks(
    project_path: str | Path, level: str | None = None
) -> list[dict[str, Any]]:
    """The marks of the trace storage, of every level or of `level` only."""
    if not marks_db_path(project_path).is_file():
        return []
    conn = _connect(project_path)
    try:
        query = (
            "SELECT element_id, operation, outcome, code_fingerprint, level, first_seen, "
            "trace_id FROM observation_marks"
        )
        args: tuple = ()
        if level is not None:
            query += " WHERE level = ?"
            args = (level,)
        rows = conn.execute(query + " ORDER BY first_seen, level", args).fetchall()
    finally:
        conn.close()
    keys = (
        "element_id",
        "operation",
        "outcome",
        "code_fingerprint",
        "level",
        "first_seen",
    )
    return [dict(zip((*keys, "trace_id"), row, strict=True)) for row in rows]


@implements("COM-2613.read_armed_state", silent=True)
def refresh_armed_from_live_marks(project_path: str | Path) -> dict[str, int]:
    """Disarm each point of this process whose live mark matches its code fingerprint.

    Only live marks disarm; a mark of another level leaves the point armed. A point with
    no live mark for its current fingerprint keeps its byte. Applied by dense index
    through COM-2613's refresh, off the call path.

    """
    outcomes = len(tracing._ARMED_OUTCOMES)
    names: dict[str, int] = {}
    for mark in read_observation_marks(project_path, "live"):
        if mark["outcome"] not in _FLAG_OUTCOMES:
            continue
        address = f"{mark['element_id']}.{mark['operation']}"
        base = tracing._point_index.get(address)
        if base is None or base // outcomes >= len(tracing._code_index):
            continue
        if tracing._code_index[base // outcomes] == mark["code_fingerprint"]:
            names[f"{address}:{mark['outcome']}"] = 0
    if names:
        tracing.refresh_armed_state(names)
    return names


def flush_observation_marks(
    project_path: str | Path,
    *,
    record_marks: bool = True,
    refresh: bool = True,
    max_events: int | None = None,
) -> dict[str, Any]:
    """Flush this process's observation buffer and (optionally) consume new marks."""
    batch = tracing.run_observation_writer(project_path)
    flushed = len(batch["records"]) if batch else 0
    if record_marks:
        result = record_observation_marks(
            project_path, refresh=refresh, max_events=max_events
        )
    else:
        refreshed = refresh_armed_from_live_marks(project_path) if refresh else {}
        result = {"read": 0, "recorded": 0, "cursor": None, "refreshed": refreshed}
    return {"flushed": flushed, **result}
