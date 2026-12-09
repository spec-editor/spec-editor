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
from src.journal.store import connect_op_store, op_db_path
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


def _connect(project_path: str | Path) -> sqlite3.Connection:
    path = marks_db_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    for statement in _DDL:
        conn.execute(statement)
    return conn


def _fingerprint(address: str, payload: str | None) -> str:
    try:
        stamped = json.loads(payload).get("code_fingerprint") if payload else None
    except (ValueError, AttributeError):
        stamped = None
    if stamped:
        return str(stamped)
    base = tracing._point_index.get(address)
    outcomes = len(tracing._ARMED_OUTCOMES)
    if base is not None and base // outcomes < len(tracing._code_index):
        return tracing._code_index[base // outcomes]
    return ""


@implements("COM-2628.record_observation_marks", "COM-2628", silent=True)
def record_observation_marks(
    project_path: str | Path, *, refresh: bool = True
) -> dict[str, Any]:
    """Record the operation events after the cursor as marks, one per level (COM-2628).

    An event without an origin from EVENT_ORIGINS has no level and records no mark. With
    `refresh`, the armed bytes of this process are then refreshed from the live marks.
    Returns the events read, the marks recorded, the new cursor and the refreshed points.
    """
    conn = _connect(project_path)
    try:
        row = conn.execute(
            "SELECT seq FROM mark_cursor WHERE name = ?", (_CURSOR,)
        ).fetchone()
        cursor = row[0] if row else 0
        events: list[tuple] = []
        op_conn = connect_op_store(project_path, create=False)
        if op_conn is not None:
            try:
                events = op_conn.execute(
                    "SELECT seq, ts, element_id, operation, outcome, payload, run_id, origin "
                    "FROM op_events WHERE seq > ? ORDER BY seq",
                    (cursor,),
                ).fetchall()
            finally:
                op_conn.close()
        recorded = 0
        for seq, ts, element_id, operation, outcome, payload, run_id, origin in events:
            cursor = seq
            if not operation or outcome not in tracing._ARMED_OUTCOMES:
                continue
            if origin not in EVENT_ORIGINS:
                continue
            fingerprint = _fingerprint(f"{element_id}.{operation}", payload)
            recorded += conn.execute(
                "INSERT OR IGNORE INTO observation_marks VALUES (?, ?, ?, ?, ?, ?, ?)",
                (element_id, operation, outcome, fingerprint, origin, ts, run_id),
            ).rowcount
        conn.execute(
            "INSERT INTO mark_cursor (name, seq) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET seq = excluded.seq",
            (_CURSOR, cursor),
        )
        conn.commit()
    finally:
        conn.close()
    refreshed = refresh_armed_from_live_marks(project_path) if refresh else {}
    return {
        "read": len(events),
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
