"""Read-only MCP tools over the project's single operation-event store.

Adds three tools to the MCP server (wired up in ``src/mcp/server.py``):

  - ``query_runtime``     — events of an element and all its descendants (the
                             whole project without an element), oldest to
                             newest, in pages with a cursor to the older page
  - ``summarize_runtime`` — event counts per time bin and level
  - ``trace_run``         — every event for one (required) run_id, in order
  - ``set_trace`` / ``get_trace`` — element/host trace level (COM-857)
  - ``runtime_trace`` (Python helper, not an MCP tool) — inputs and outputs of
    every operation of a run, in execution order (COM-571)

The events live in ``<project>/runtime/op_events.db``, their own store apart from the journal's indexed
store (``src/journal/store.py``); the columns come from its shared schema
``OP_EVENT_FIELDS``. The database is opened read-only.






"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.journal.store import OP_EVENT_FIELDS
from src.journal.store import db_path as journal_db_path
from src.journal.store import op_db_path as db_path
from src.tracing import implements, implements_module

implements_module("COM-555", "COM-571", "COM-843", "COM-857", "COM-1112", "COM-3056")


_DEFAULT_LIMIT = 200
_MAX_LIMIT = 2000
_DEFAULT_BIN_SECONDS = 60
_LEVELS = ("error", "warn", "info", "debug", "trace")

_PROJECT_PATH_PROPERTY = {
    "type": "string",
    "description": "Path to spec-editor project (directory with methodology.yaml)",
}

_SELECT = f"SELECT seq, {', '.join(OP_EVENT_FIELDS)} FROM op_events"


class StoreUnavailableError(Exception):
    """The event store cannot be opened or read."""


_MIGRATION_HINT = (
    "the event store needs migration: its schema is older than the record schema"
)


def _store_error(exc: sqlite3.Error) -> dict[str, Any]:
    """Error answer for a failed read: schema mismatch is an internal error, not unavailability."""
    detail = str(exc)
    if isinstance(exc, sqlite3.OperationalError) and re.search(
        r"no such (column|table)|has no column", detail
    ):
        return {"error": "internal error", "detail": detail, "hint": _MIGRATION_HINT}
    return {"error": "store unavailable", "detail": detail}


class StoreMissing(StoreUnavailableError):
    """The event store has no file, or its writer has created no table in it yet."""


class SchemaMismatch(StoreUnavailableError):
    """A column or table the reader selects is missing from the event store."""


@implements("COM-843", "REQ-223", silent=True)
def _read_conn(project_path: str | Path) -> sqlite3.Connection | None:
    """Open a read-only connection to the event store, or None if it does not exist yet.

    The writer creates the file before its first table, so a file without any
    table is a store that does not exist yet, not a schema mismatch.
    """
    path = db_path(project_path)
    from src.legacy_db import check

    check(path, __name__)
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        raise StoreUnavailableError(str(exc)) from exc
    try:
        created = conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        pass  # the caller's own read reports why the store cannot be read
    else:
        if created is None:
            conn.close()
            return None
    conn.row_factory = sqlite3.Row
    return conn


def _read_journal_conn(project_path: str | Path) -> sqlite3.Connection | None:
    """Open a read-only connection to the journal store, or None if absent/empty."""
    path = journal_db_path(project_path)
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        raise StoreUnavailableError(str(exc)) from exc
    try:
        created = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'journal_events'"
        ).fetchone()
    except sqlite3.Error:
        pass
    else:
        if created is None:
            conn.close()
            return None
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    event = {"seq": row["seq"], **{k: row[k] for k in OP_EVENT_FIELDS}}
    if event["payload"] is not None:
        try:
            event["payload"] = json.loads(event["payload"])
        except json.JSONDecodeError:
            pass
    return event


@implements("COM-843", "COM-3018")
def _subtree_ids(project_path: str | Path, roots: set[str]) -> set[str]:
    """``roots`` plus every descendant at any depth (COM-843).

    The tree is the one the process already holds: no model file is read, no
    storage is built and no event is written into the store being queried. A
    process holding no tree knows no descendants, so only ``roots`` come back.
    """
    if not roots:
        return set()
    try:
        from src.storage.filesystem import cached_shared_storage

        storage = cached_shared_storage(project_path)
        if storage is None:
            return set(roots)
        if hasattr(storage, "subtree_ids"):
            return storage.subtree_ids(roots)
        summaries = storage.list_all()
    except Exception:
        return set(roots)
    by_parent: dict[str, list[str]] = {}
    for summary in summaries:
        parent = getattr(summary, "parent", None)
        if parent:
            by_parent.setdefault(parent, []).append(summary.id)
    found, pending = set(roots), list(roots)
    while pending:
        for child in by_parent.get(pending.pop(), []):
            if child not in found:
                found.add(child)
                pending.append(child)
    return found


def _fetch(
    project_path: str | Path,
    clauses: list[str],
    params: list[Any],
    *,
    limit: int,
    before: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Newest ``limit`` matching events, returned oldest first, and whether older ones remain."""
    conn = _read_conn(project_path)
    if conn is None:
        raise StoreMissing("event store does not exist")
    if before is not None:
        clauses = [*clauses, "seq < ?"]
        params = [*params, before]
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        with conn:
            rows = conn.execute(
                f"{_SELECT}{where} ORDER BY seq DESC LIMIT ?", (*params, limit + 1)
            ).fetchall()
    except sqlite3.Error as exc:
        if "error" in (err := _store_error(exc)) and err["error"] == "internal error":
            raise SchemaMismatch(str(exc)) from exc
        raise StoreUnavailableError(str(exc)) from exc
    finally:
        conn.close()
    more = len(rows) > limit
    return [_row_to_event(r) for r in reversed(rows[:limit])], more


# ======================================================================
# query_runtime
# ======================================================================


# silent: a read of the runtime store writes no event into it (COM-843, E3).
@implements("COM-843.query_runtime", "COM-985", "COM-3117", silent=True)
def query_runtime(
    project_path: str | Path,
    *,
    element: str | None = None,
    operation: str | None = None,
    outcome: str | None = None,
    run_id: str | None = None,
    level: str | None = None,
    since: str | None = None,
    until: str | None = None,
    exclude_events: list[str] | None = None,
    event: str | None = None,
    signature: str | None = None,
    origin: str | None = None,
    limit: int = _DEFAULT_LIMIT,
    cursor: int | None = None,
) -> dict[str, Any]:
    """Events of ``element`` and its descendants (all events without one), in pages.

    Events inside a page, and pages themselves, run oldest to newest by the
    store's ``seq``; the first page is the newest one and ``next_cursor``
    points at the next older page (``None`` on the last). ``level`` keeps
    events at least that severe; ``since``/``until`` bound ``ts`` (ISO).
    ``exclude_events`` drops events with those names before paging, so a page
    stays full; pass the same list with ``next_cursor`` to keep the exclusion.
    ``origin`` keeps only events of that origin, also before paging (COM-2423).
    A missing store is an empty result, an unreadable one an error.



    """
    try:
        limit_n = int(limit) if limit else _DEFAULT_LIMIT
    except (TypeError, ValueError):
        limit_n = _DEFAULT_LIMIT
    limit_n = max(1, min(limit_n, _MAX_LIMIT))

    from src.journal.store import is_unified_store, query_unified_op_events

    if is_unified_store(project_path):
        try:
            res = query_unified_op_events(
                project_path,
                element=element,
                operation=operation,
                outcome=outcome,
                run_id=run_id,
                level=level,
                since=since,
                until=until,
                exclude_events=exclude_events,
                event=event,
                signature=signature,
                limit=limit_n,
                cursor=cursor,
            )
        except Exception as exc:
            return {"error": "store unavailable", "detail": str(exc)}
        if "error" in res:
            return res
        events = list(res.get("events", []))
        if origin:
            events = [ev for ev in events if ev.get("origin") == origin]
        return {
            "events": events,
            "count": len(events),
            "next_cursor": res.get("next_cursor"),
        }

    clauses: list[str] = []
    params: list[Any] = []
    if element:
        ids = sorted(_subtree_ids(project_path, {element}))
        clauses.append(f"element_id IN ({', '.join('?' for _ in ids)})")
        params.extend(ids)
    for column, value in (
        ("operation", operation),
        ("outcome", outcome),
        ("run_id", run_id),
        ("event", event),
        ("signature", signature),
        ("origin", origin),
    ):
        if value:
            clauses.append(f"{column} = ?")
            params.append(value)
    if level:
        if level not in _LEVELS:
            return {"error": f"unknown level '{level}'", "levels": list(_LEVELS)}
        admitted = _LEVELS[: _LEVELS.index(level) + 1]
        clauses.append(f"level IN ({', '.join('?' for _ in admitted)})")
        params.extend(admitted)
    if since:
        clauses.append("ts >= ?")
        params.append(since)
    if until:
        clauses.append("ts <= ?")
        params.append(until)
    if exclude_events:
        clauses.append(f"event NOT IN ({', '.join('?' for _ in exclude_events)})")
        params.extend(exclude_events)

    try:
        events, more = _fetch(
            project_path, clauses, params, limit=limit_n, before=cursor
        )
    except StoreUnavailableError as exc:
        if isinstance(exc, StoreMissing) or not db_path(project_path).is_file():
            return {"events": [], "count": 0, "next_cursor": None}
        if isinstance(exc, SchemaMismatch):
            return {
                "error": "internal error",
                "detail": str(exc),
                "hint": _MIGRATION_HINT,
            }
        return {"error": "store unavailable", "detail": str(exc)}
    return {
        "events": events,
        "count": len(events),
        "next_cursor": events[0]["seq"] if more and events else None,
    }


def query_runtime_schema() -> dict[str, Any]:
    return {
        "name": "query_runtime",
        "description": (
            "[Runtime] Operation events of an element and all its descendants "
            "(the whole project without element), oldest to newest, in pages: "
            "pass next_cursor back as cursor for the next older page. Filter "
            "by level (at least that severe) and a since/until time window."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element": {
                    "type": "string",
                    "description": "Element id; its descendants are included.",
                },
                "operation": {
                    "type": "string",
                    "description": "Filter to one operation.",
                },
                "outcome": {"type": "string", "description": "Filter to one outcome."},
                "run_id": {"type": "string", "description": "Filter to one run id."},
                "level": {
                    "type": "string",
                    "enum": list(_LEVELS),
                    "description": "Keep events at least this severe.",
                },
                "since": {
                    "type": "string",
                    "description": "ISO time, inclusive lower bound.",
                },
                "until": {
                    "type": "string",
                    "description": "ISO time, inclusive upper bound.",
                },
                "exclude_events": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Event names to leave out, applied before paging; "
                    "pass again with cursor.",
                },
                "event": {"type": "string", "description": "Filter to one event name."},
                "signature": {
                    "type": "string",
                    "description": "Filter to one warning/error log signature.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Page size (default 200, max 2000).",
                },
                "cursor": {
                    "type": "integer",
                    "description": "next_cursor of the previous page.",
                },
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# summarize_runtime
# ======================================================================


@implements("COM-555.summarize_runtime", "WID-100", "COM-915", "COM-985")
def summarize_runtime(
    project_path: str | Path,
    *,
    element: str | None = None,
    run_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    bin_seconds: int = _DEFAULT_BIN_SECONDS,
) -> dict[str, Any]:
    """Event counts per time bin and level, grouped by the store (no raw events).

    ``element`` selects it and its descendants (the whole system without one).
    Returns ``{"bin_seconds", "event_count", "bins": [{"start", "counts":
    {level: n}}], "outcomes": {outcome: n}}``, bins oldest first; ``start`` is
    the bin's UTC ISO time.





    """
    try:
        width = int(bin_seconds) if bin_seconds else _DEFAULT_BIN_SECONDS
    except (TypeError, ValueError):
        width = _DEFAULT_BIN_SECONDS
    width = max(1, width)

    from src.journal.store import is_unified_store, summarize_unified_op_events

    if is_unified_store(project_path):
        try:
            return summarize_unified_op_events(
                project_path,
                element=element,
                run_id=run_id,
                since=since,
                until=until,
                bin_seconds=width,
            )
        except Exception as exc:
            return {"error": "store unavailable", "detail": str(exc)}

    clauses: list[str] = []
    params: list[Any] = []
    if element:
        ids = sorted(_subtree_ids(project_path, {element}))
        clauses.append(f"element_id IN ({', '.join('?' for _ in ids)})")
        params.extend(ids)
    if run_id:
        clauses.append("run_id = ?")
        params.append(run_id)
    if since:
        clauses.append("ts >= ?")
        params.append(since)
    if until:
        clauses.append("ts <= ?")
        params.append(until)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

    conn = _read_conn(project_path)
    if conn is None:
        return {"bin_seconds": width, "event_count": 0, "outcomes": {}, "bins": []}
    try:
        with conn:
            rows = conn.execute(
                "SELECT CAST(strftime('%s', ts) AS INTEGER) / ? * ? AS bin, level, "
                f"COUNT(*) AS n FROM op_events{where} GROUP BY bin, level ORDER BY bin",
                (width, width, *params),
            ).fetchall()
            outcome_rows = conn.execute(
                f"SELECT outcome, COUNT(*) AS n FROM op_events{where} GROUP BY outcome",
                params,
            ).fetchall()
    except sqlite3.Error as exc:
        return _store_error(exc)
    finally:
        conn.close()

    bins: dict[int, dict[str, int]] = {}
    for row in rows:
        bins.setdefault(row["bin"], {})[row["level"]] = row["n"]
    return {
        "bin_seconds": width,
        "event_count": sum(row["n"] for row in rows),
        "outcomes": {row["outcome"]: row["n"] for row in outcome_rows},
        "bins": [
            {
                "start": datetime.fromtimestamp(start, UTC).isoformat(),
                "counts": counts,
            }
            for start, counts in bins.items()
        ],
    }


def summarize_runtime_schema() -> dict[str, Any]:
    return {
        "name": "summarize_runtime",
        "description": (
            "[Runtime] Event counts per time bin and level, computed by the "
            "event store (no raw events), for an element and its descendants "
            "or the whole system."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element": {
                    "type": "string",
                    "description": "Element id; its descendants are included.",
                },
                "run_id": {"type": "string", "description": "Filter to one run id."},
                "since": {
                    "type": "string",
                    "description": "ISO time, inclusive lower bound.",
                },
                "until": {
                    "type": "string",
                    "description": "ISO time, inclusive upper bound.",
                },
                "bin_seconds": {
                    "type": "integer",
                    "description": "Bin width in seconds (default 60).",
                },
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# query_slowest_operations / query_overlap (COM-3056)
# ======================================================================

_DEFAULT_SLOWEST_LIMIT = 50


def _parse_iso_ts(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _coerce_duration_ms(value: Any, payload: dict[str, Any]) -> float | None:
    raw = value if value is not None else payload.get("duration_ms")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _event_interval(
    ts: Any, duration_ms: float | None, payload: dict[str, Any]
) -> tuple[datetime | None, datetime | None]:
    end_dt = _parse_iso_ts(ts)
    if end_dt is None:
        return None, None
    start_dt = _parse_iso_ts(payload.get("started_at") or payload.get("start_ts"))
    if start_dt is None:
        if duration_ms is not None and duration_ms > 0:
            start_dt = end_dt - timedelta(milliseconds=duration_ms)
        else:
            start_dt = end_dt
    if start_dt > end_dt:
        start_dt = end_dt
    return start_dt, end_dt


def _intervals_overlap(
    a_start: datetime,
    a_end: datetime,
    b_start: datetime | None,
    b_end: datetime | None,
) -> bool:
    if b_start is not None and a_end < b_start:
        return False
    if b_end is not None and a_start > b_end:
        return False
    return True


def _extract_caller(
    payload: dict[str, Any],
    *,
    run_id: str | None = None,
    agent: str | None = None,
) -> dict[str, Any]:
    raw_caller = payload.get("caller")
    caller_obj: dict[str, Any] = raw_caller if isinstance(raw_caller, dict) else {}
    role = caller_obj.get("role") or payload.get("role") or agent or None
    run = (
        caller_obj.get("run")
        or caller_obj.get("run_id")
        or payload.get("run")
        or payload.get("run_id")
        or run_id
        or None
    )
    if caller_obj.get("process") is not None:
        process = caller_obj.get("process")
    elif caller_obj.get("pid") is not None:
        process = caller_obj.get("pid")
    elif payload.get("process") is not None:
        process = payload.get("process")
    else:
        process = payload.get("pid")
    connection = caller_obj.get("connection") or payload.get("connection") or None
    return {
        "role": role,
        "run": run,
        "process": process,
        "connection": connection,
    }


def _extract_thread(payload: dict[str, Any]) -> str | int | None:
    raw_caller = payload.get("caller")
    caller_obj: dict[str, Any] = raw_caller if isinstance(raw_caller, dict) else {}
    for container in (payload, caller_obj):
        for key in ("thread", "thread_name", "thread_id"):
            val = container.get(key)
            if val is not None and val != "":
                return val
    return None


def _is_tool_call_op_event(event: dict[str, Any], payload: dict[str, Any]) -> bool:
    ev_name = event.get("event") or ""
    if ev_name in ("mcp/tool_called", "tool/call"):
        return True
    if event.get("operation") == "record_tool_call":
        return True
    return bool(
        payload.get("tool")
        and (ev_name.startswith("mcp/") or isinstance(payload.get("caller"), dict))
    )


def _clamp_limit(limit: int, default: int) -> int:
    try:
        n = int(limit) if limit else default
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, _MAX_LIMIT))


@implements("COM-3056.query_slowest_operations", silent=True)
def query_slowest_operations(
    project_path: str | Path,
    *,
    since: str | None = None,
    until: str | None = None,
    limit: int = _DEFAULT_SLOWEST_LIMIT,
) -> dict[str, Any]:
    """Return operations in ``op_events.db`` ordered by total and maximum duration.

    Reads the operation-event store read-only. Every tool call included carries
    its caller metadata (``role``, ``run``, ``process``, ``connection``).
    """
    limit_n = _clamp_limit(limit, _DEFAULT_SLOWEST_LIMIT)
    clauses: list[str] = []
    params: list[Any] = []
    if since:
        clauses.append("ts >= ?")
        params.append(since)
    if until:
        clauses.append("ts <= ?")
        params.append(until)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

    try:
        conn = _read_conn(project_path)
    except StoreUnavailableError as exc:
        return {"error": "store unavailable", "detail": str(exc)}
    if conn is None:
        return {
            "since": since,
            "until": until,
            "count": 0,
            "operations": [],
            "by_max_duration": [],
        }

    try:
        with conn:
            rows = conn.execute(f"{_SELECT}{where} ORDER BY seq ASC", params).fetchall()
    except sqlite3.Error as exc:
        return _store_error(exc)
    finally:
        conn.close()

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        event = _row_to_event(row)
        payload = event["payload"] if isinstance(event["payload"], dict) else {}
        dur = _coerce_duration_ms(event["duration_ms"], payload)
        if dur is None:
            continue
        is_tool = _is_tool_call_op_event(event, payload)
        tool_name = payload.get("tool") if is_tool else None
        op_name = (
            str(tool_name)
            if tool_name and event["operation"] in (None, "", "record_tool_call")
            else (event["operation"] or event["event"])
        )
        key = (event["element_id"], op_name)
        entry = groups.get(key)
        if entry is None:
            entry = {
                "element_id": event["element_id"],
                "operation": op_name,
                "count": 0,
                "total_duration_ms": 0.0,
                "max_duration_ms": -1.0,
                "error_count": 0,
                "slowest_span_id": None,
                "slowest_ts": None,
                "slowest_run_id": None,
                "is_tool_call": is_tool,
                "tool": tool_name,
                "_caller_keys": set(),
                "callers": [],
                "caller": None,
            }
            groups[key] = entry

        entry["count"] += 1
        entry["total_duration_ms"] += dur
        if event["outcome"] == "error" or event["level"] == "error":
            entry["error_count"] += 1
        if is_tool:
            entry["is_tool_call"] = True
            if tool_name and not entry["tool"]:
                entry["tool"] = tool_name
            caller = _extract_caller(payload, run_id=event["run_id"])
            ckey = (
                caller["role"],
                caller["run"],
                caller["process"],
                caller["connection"],
            )
            if ckey not in entry["_caller_keys"]:
                entry["_caller_keys"].add(ckey)
                entry["callers"].append(caller)
        else:
            caller = None

        if dur > entry["max_duration_ms"]:
            entry["max_duration_ms"] = dur
            entry["slowest_span_id"] = event["span_id"]
            entry["slowest_ts"] = event["ts"]
            entry["slowest_run_id"] = event["run_id"]
            if is_tool:
                entry["caller"] = caller

    entries: list[dict[str, Any]] = []
    for entry in groups.values():
        entry.pop("_caller_keys", None)
        total = round(entry["total_duration_ms"], 3)
        mx = round(entry["max_duration_ms"], 3)
        avg = round(total / entry["count"], 3)
        item: dict[str, Any] = {
            "element_id": entry["element_id"],
            "operation": entry["operation"],
            "count": entry["count"],
            "total_duration_ms": total,
            "max_duration_ms": mx,
            "avg_duration_ms": avg,
            "error_count": entry["error_count"],
            "slowest_span_id": entry["slowest_span_id"],
            "slowest_ts": entry["slowest_ts"],
            "slowest_run_id": entry["slowest_run_id"],
        }
        if entry["is_tool_call"]:
            item["tool"] = entry["tool"] or entry["operation"]
            item["caller"] = entry["caller"]
            item["callers"] = entry["callers"]
        entries.append(item)

    by_total = sorted(
        entries,
        key=lambda e: (-e["total_duration_ms"], -e["max_duration_ms"], e["operation"]),
    )[:limit_n]
    by_max = sorted(
        entries,
        key=lambda e: (-e["max_duration_ms"], -e["total_duration_ms"], e["operation"]),
    )[:limit_n]

    return {
        "since": since,
        "until": until,
        "count": len(by_total),
        "operations": by_total,
        "by_max_duration": by_max,
    }


def query_slowest_operations_schema() -> dict[str, Any]:
    return {
        "name": "query_slowest_operations",
        "description": (
            "[Runtime] Slowest operations in the operation-event store for a time "
            "window, ordered by total duration and maximum duration. Tool calls "
            "include caller metadata (role, run, process, connection). Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "since": {
                    "type": "string",
                    "description": "ISO time, inclusive lower bound.",
                },
                "until": {
                    "type": "string",
                    "description": "ISO time, inclusive upper bound.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max operations to return (default 50, max 2000).",
                },
            },
            "required": ["project_path"],
        },
    }


@implements("COM-3056.query_overlap", silent=True)
def query_overlap(
    project_path: str | Path,
    *,
    span_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Return operations, MCP tool calls and threads overlapping a span or time window.

    Reads ``op_events.db`` and ``events.db`` read-only. Every returned tool call
    includes its caller metadata (``role``, ``run``, ``process``, ``connection``).
    """
    limit_n = _clamp_limit(limit, _DEFAULT_LIMIT)
    if not span_id and not since and not until:
        return {"error": "span_id or a since/until time window is required"}

    win_start = _parse_iso_ts(since) if since else None
    win_end = _parse_iso_ts(until) if until else None
    if since and win_start is None:
        return {"error": f"invalid since timestamp: {since}"}
    if until and win_end is None:
        return {"error": f"invalid until timestamp: {until}"}

    target_info: dict[str, Any] | None = None
    op_rows: list[sqlite3.Row] = []

    try:
        op_conn = _read_conn(project_path)
    except StoreUnavailableError as exc:
        return {"error": "store unavailable", "detail": str(exc)}

    if op_conn is not None:
        try:
            with op_conn:
                if span_id:
                    span_rows = op_conn.execute(
                        f"{_SELECT} WHERE span_id = ? ORDER BY seq ASC", (span_id,)
                    ).fetchall()
                    if not span_rows:
                        return {
                            "error": f"span not found: {span_id}",
                            "span_id": span_id,
                        }
                    span_events = [_row_to_event(r) for r in span_rows]
                    starts: list[datetime] = []
                    ends: list[datetime] = []
                    target_dur: float | None = None
                    target_thread: str | int | None = None
                    for ev in span_events:
                        payload = (
                            ev["payload"] if isinstance(ev["payload"], dict) else {}
                        )
                        dur = _coerce_duration_ms(ev["duration_ms"], payload)
                        s_dt, e_dt = _event_interval(ev["ts"], dur, payload)
                        if s_dt is not None and e_dt is not None:
                            starts.append(s_dt)
                            ends.append(e_dt)
                        if dur is not None and (target_dur is None or dur > target_dur):
                            target_dur = dur
                        if target_thread is None:
                            target_thread = _extract_thread(payload)
                    if not starts or not ends:
                        return {
                            "error": f"span has no valid timestamp: {span_id}",
                            "span_id": span_id,
                        }
                    span_start, span_end = min(starts), max(ends)
                    if win_start is None:
                        win_start = span_start
                    if win_end is None:
                        win_end = span_end
                    last_ev = span_events[-1]
                    target_info = {
                        "span_id": span_id,
                        "element_id": last_ev["element_id"],
                        "operation": last_ev["operation"] or last_ev["event"],
                        "event": last_ev["event"],
                        "run_id": last_ev["run_id"],
                        "ts": last_ev["ts"],
                        "start": span_start.isoformat(),
                        "end": span_end.isoformat(),
                        "duration_ms": (
                            round(target_dur, 3)
                            if target_dur is not None
                            else round(
                                (span_end - span_start).total_seconds() * 1000, 3
                            )
                        ),
                        "outcome": last_ev["outcome"],
                        "thread": target_thread,
                    }

                clauses: list[str] = []
                params: list[Any] = []
                if win_start is not None:
                    clauses.append("julianday(ts) >= julianday(?) - (1.0 / 86400.0)")
                    params.append(win_start.isoformat())
                if win_end is not None:
                    clauses.append(
                        "(julianday(ts) - COALESCE(duration_ms, 0) / 86400000.0) "
                        "<= julianday(?) + (1.0 / 86400.0)"
                    )
                    params.append(win_end.isoformat())
                where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
                op_rows = op_conn.execute(
                    f"{_SELECT}{where} ORDER BY seq ASC", params
                ).fetchall()
        except sqlite3.Error as exc:
            return _store_error(exc)
        finally:
            op_conn.close()
    elif span_id:
        return {"error": f"span not found: {span_id}", "span_id": span_id}

    operations: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    seen_tool_calls: set[tuple[Any, ...]] = set()
    thread_map: dict[str, dict[str, Any]] = {}

    def _note_thread(
        thread_val: str | int | None,
        *,
        operation: str | None = None,
        tool: str | None = None,
    ) -> None:
        if thread_val is None:
            return
        key = str(thread_val)
        bucket = thread_map.setdefault(
            key,
            {
                "thread": thread_val,
                "count": 0,
                "operations": [],
                "tool_calls": [],
            },
        )
        bucket["count"] += 1
        if operation and operation not in bucket["operations"]:
            bucket["operations"].append(operation)
        if tool and tool not in bucket["tool_calls"]:
            bucket["tool_calls"].append(tool)

    for row in op_rows:
        ev = _row_to_event(row)
        if span_id and ev["span_id"] == span_id:
            continue
        payload = ev["payload"] if isinstance(ev["payload"], dict) else {}
        dur = _coerce_duration_ms(ev["duration_ms"], payload)
        ev_start, ev_end = _event_interval(ev["ts"], dur, payload)
        if ev_start is None or ev_end is None:
            continue
        if not _intervals_overlap(ev_start, ev_end, win_start, win_end):
            continue
        thread_val = _extract_thread(payload)

        if _is_tool_call_op_event(ev, payload):
            if len(tool_calls) < limit_n:
                tool_name = str(
                    payload.get("tool")
                    or payload.get("name")
                    or ev["operation"]
                    or ev["event"]
                )
                caller = _extract_caller(payload, run_id=ev["run_id"])
                dedup_key = (
                    ev["ts"],
                    tool_name,
                    caller["role"],
                    caller["run"],
                    caller["connection"],
                )
                if dedup_key not in seen_tool_calls:
                    seen_tool_calls.add(dedup_key)
                    tool_calls.append(
                        {
                            "ts": ev["ts"],
                            "start": ev_start.isoformat(),
                            "end": ev_end.isoformat(),
                            "duration_ms": round(dur, 3) if dur is not None else None,
                            "tool": tool_name,
                            "outcome": ev["outcome"]
                            or ("ok" if payload.get("ok", True) else "error"),
                            "ok": bool(payload.get("ok", ev["outcome"] != "error")),
                            "caller": caller,
                            "thread": thread_val,
                            "source": "op_events",
                        }
                    )
                    _note_thread(thread_val, tool=tool_name)
        else:
            if len(operations) < limit_n:
                op_name = ev["operation"] or ev["event"]
                operations.append(
                    {
                        "seq": ev["seq"],
                        "ts": ev["ts"],
                        "start": ev_start.isoformat(),
                        "end": ev_end.isoformat(),
                        "duration_ms": round(dur, 3) if dur is not None else None,
                        "element_id": ev["element_id"],
                        "operation": op_name,
                        "event": ev["event"],
                        "run_id": ev["run_id"],
                        "span_id": ev["span_id"],
                        "parent_span_id": ev["parent_span_id"],
                        "outcome": ev["outcome"],
                        "level": ev["level"],
                        "host": ev["host"],
                        "thread": thread_val,
                    }
                )
                _note_thread(thread_val, operation=op_name)

    # Also read tool calls from the journal store (events.db) read-only.
    try:
        j_conn = _read_journal_conn(project_path)
    except StoreUnavailableError as exc:
        return {"error": "store unavailable", "detail": str(exc)}

    if j_conn is not None:
        try:
            with j_conn:
                j_clauses = [
                    "json_extract(data, '$.kind') IN ('mcp/tool_called', 'tool/call')"
                ]
                j_params: list[Any] = []
                if win_start is not None:
                    j_clauses.append("julianday(ts) >= julianday(?) - (1.0 / 86400.0)")
                    j_params.append(win_start.isoformat())
                j_where = " WHERE " + " AND ".join(j_clauses)
                j_rows = j_conn.execute(
                    f"SELECT seq, ts, data FROM journal_events{j_where} ORDER BY seq ASC",
                    j_params,
                ).fetchall()
        except sqlite3.Error as exc:
            return _store_error(exc)
        finally:
            j_conn.close()

        for row in j_rows:
            if len(tool_calls) >= limit_n:
                break
            try:
                raw = json.loads(row["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            raw_payload = raw.get("payload")
            payload = raw_payload if isinstance(raw_payload, dict) else {}
            dur = _coerce_duration_ms(None, payload)
            ev_ts = raw.get("ts") or row["ts"]
            ev_start, ev_end = _event_interval(ev_ts, dur, payload)
            if ev_start is None or ev_end is None:
                continue
            if not _intervals_overlap(ev_start, ev_end, win_start, win_end):
                continue
            tool_name = str(
                payload.get("tool") or payload.get("name") or raw.get("kind") or ""
            )
            caller = _extract_caller(
                payload, run_id=raw.get("run_id"), agent=raw.get("agent")
            )
            dedup_key = (
                ev_ts,
                tool_name,
                caller["role"],
                caller["run"],
                caller["connection"],
            )
            if dedup_key in seen_tool_calls:
                continue
            seen_tool_calls.add(dedup_key)
            thread_val = _extract_thread(payload)
            ok = bool(payload.get("ok", payload.get("outcome") != "error"))
            tool_calls.append(
                {
                    "ts": ev_ts,
                    "start": ev_start.isoformat(),
                    "end": ev_end.isoformat(),
                    "duration_ms": round(dur, 3) if dur is not None else None,
                    "tool": tool_name,
                    "outcome": payload.get("outcome") or ("ok" if ok else "error"),
                    "ok": ok,
                    "caller": caller,
                    "thread": thread_val,
                    "source": "journal",
                }
            )
            _note_thread(thread_val, tool=tool_name)

    threads = sorted(thread_map.values(), key=lambda t: str(t["thread"]))
    return {
        "window": {
            "since": win_start.isoformat() if win_start else None,
            "until": win_end.isoformat() if win_end else None,
        },
        "target": target_info,
        "operations": operations,
        "tool_calls": tool_calls,
        "threads": threads,
        "counts": {
            "operations": len(operations),
            "tool_calls": len(tool_calls),
            "threads": len(threads),
        },
    }


def query_overlap_schema() -> dict[str, Any]:
    return {
        "name": "query_overlap",
        "description": (
            "[Runtime] Operations, MCP tool calls (with caller metadata: role, "
            "run, process, connection) and threads that overlapped a slow "
            "operation (by span_id) or a since/until time window. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "span_id": {
                    "type": "string",
                    "description": "Span id of a slow operation whose window to inspect.",
                },
                "since": {
                    "type": "string",
                    "description": "ISO time, inclusive lower bound.",
                },
                "until": {
                    "type": "string",
                    "description": "ISO time, inclusive upper bound.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max items per category (default 200, max 2000).",
                },
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# trace_run
# ======================================================================


@implements("COM-555.trace_run")
def trace_run(project_path: str | Path, *, run_id: str) -> dict[str, Any]:
    """Return every operation event for ``run_id``, oldest first.

    ``run_id`` is required: there is no "current trace" of a project.


    """
    if not run_id:
        return {"error": "run_id is required"}

    result = query_runtime(project_path, run_id=run_id, limit=_MAX_LIMIT)
    if "error" in result:
        return result
    return {
        "run_id": run_id,
        "events": result["events"],
        "count": result["count"],
        "truncated": result["next_cursor"] is not None,
    }


def trace_run_schema() -> dict[str, Any]:
    return {
        "name": "trace_run",
        "description": (
            "[Runtime] Every operation event of one run_id from the project "
            "event store, oldest first. run_id is required."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "run_id": {
                    "type": "string",
                    "description": "Run id to fetch.",
                },
            },
            "required": ["project_path", "run_id"],
        },
    }


# ======================================================================
# set_trace / get_trace
# ======================================================================


#: Roles that may set a trace level besides the owner; every role may read it
#: (``get_trace`` is in the common read allowlist).
TRACE_WRITE_ROLES = frozenset({"delivery-manager", "tester", "devops"})


def _may_set_trace(caller: str) -> bool:
    """True for the owner and for the delivery manager, tester and devops roles."""
    from src.delegation.role_switch import OWNER_CALLER

    name = (caller or "").strip().casefold().replace("_", "-").replace(" ", "-")
    head, _, tail = name.rpartition("-")
    if head and tail.isdigit():
        name = head
    return name == OWNER_CALLER or name in TRACE_WRITE_ROLES


def _recent_element_hosts(project_path: str | Path, element: str) -> list[str]:
    """Distinct hosts that recorded op events for ``element`` (or its subtree) in the last 24 hours."""
    try:
        conn = _read_conn(project_path)
    except StoreUnavailableError:
        return []
    if conn is None:
        return []
    ids = sorted(_subtree_ids(project_path, {element}))
    cutoff = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
    placeholders = ", ".join("?" for _ in ids)
    try:
        with conn:
            rows = conn.execute(
                f"SELECT DISTINCT host FROM op_events "
                f"WHERE element_id IN ({placeholders}) AND ts >= ? "
                f"ORDER BY host ASC",
                (*ids, cutoff),
            ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [str(r["host"]) for r in rows if r["host"]]


@implements("COM-857")
def set_trace(
    project_path: str | Path,
    *,
    element: str,
    host: str,
    level: str,
    ttl: float | None = None,
    _caller: str = "",
) -> dict[str, Any]:
    """Set the trace level of ``element`` on ``host`` through the COM-569 store.

    Allowed for the owner (MCP dispatcher and the ``trace set`` CLI both land
    here) and the delivery manager, tester and devops roles; any other caller
    is refused without a write. Reports ``warning`` and ``recent_hosts`` when
    ``element`` has no emitter on ``host`` in the last 24 hours.
    """
    from src.agents.tools import get_tool_caller
    from src.storage.trace_config import TraceStorageUnavailableError
    from src.storage.trace_config import set_trace as _store_set_trace

    if not _may_set_trace(_caller or get_tool_caller()):
        return {
            "error": "set_trace is allowed only for the owner, delivery manager, "
            "tester and devops roles",
            "code": "forbidden",
        }
    if not element or not host:
        return {"error": "element and host are required"}
    try:
        result = _store_set_trace(
            project_path, element=element, host=host, level=level, ttl=ttl
        )
    except TraceStorageUnavailableError as exc:
        return {"error": str(exc)}
    if "error" in result:
        return result
    recent_hosts = _recent_element_hosts(project_path, element)
    if host not in recent_hosts:
        if recent_hosts:
            warning = (
                f"Element {element} has no emitter on host {host!r} in the last 24 hours; "
                f"recent hosts: {', '.join(recent_hosts)}"
            )
        else:
            warning = (
                f"Element {element} has no emitter on host {host!r} in the last 24 hours; "
                "no hosts recorded events for it recently"
            )
        result = {**result, "warning": warning, "recent_hosts": recent_hosts}
    return result


@implements("COM-857")
def get_trace(
    project_path: str | Path, storage: Any, *, element: str, host: str
) -> dict[str, Any]:
    """Effective level of ``element`` on ``host`` with its origin.

    ``origin`` is ``own`` (record of the element itself), ``inherited`` (record or
    default of an ancestor, named in ``from_element``) or ``default`` (methodology
    default, COM-537).


    """
    from src.storage.trace_config import resolve_trace_level

    if not element or not host:
        return {"error": "element and host are required"}
    resolved = resolve_trace_level(project_path, storage, element=element, host=host)
    if resolved["source"] == "default":
        origin = "default"
    elif resolved["from_element"] == element:
        origin = "own"
    else:
        origin = "inherited"
    return {**resolved, "origin": origin}


@implements("COM-1329")
def list_trace(
    project_path: str | Path, storage: Any, *, host: str | None = None
) -> dict[str, Any]:
    """Elements whose effective level comes from a host record, with origin.

    Reads the records through ``MOD-004.list_trace``. Each record yields an
    ``own`` entry; every other element whose nearest record-bearing ancestor
    (``resolve_trace_level``) is that record's element yields an ``inherited``
    entry naming it in ``from_element``. Read-only for every role.


    """
    from src.storage.trace_config import (
        TraceStorageUnavailableError,
    )
    from src.storage.trace_config import (
        list_trace as _store_list_trace,
    )

    try:
        records = _store_list_trace(project_path, host)
    except TraceStorageUnavailableError as exc:
        return {"error": str(exc)}

    entries: list[dict[str, Any]] = [
        {
            "element": r["element"],
            "host": r["host"],
            "level": r["level"],
            "expires_ms": r["ttl_expires_ms"],
            "origin": "own",
            "from_element": r["element"],
        }
        for r in records
    ]
    record_by_key = {(r["element"], r["host"]): r for r in records}
    by_host = sorted({r["host"] for r in records})
    if by_host:
        summaries = storage.list_all()
        parent_of: dict[str, str | None] = {
            s.id: getattr(s, "parent", None) for s in summaries
        }
        for summary in summaries:
            # Walk the ancestor chain once from memory (falls back to storage
            # only for ancestors absent from list_all).
            ancestors: list[str] = []
            seen: set[str] = set()
            cur: str | None = summary.id
            while cur and cur not in seen:
                seen.add(cur)
                ancestors.append(cur)
                if cur in parent_of:
                    cur = parent_of[cur]
                else:
                    try:
                        cur = getattr(storage.read_element(cur), "parent", None)
                    except Exception:
                        break
            for h in by_host:
                if (summary.id, h) in record_by_key:
                    continue
                matched = None
                for anc in ancestors[1:]:
                    rec = record_by_key.get((anc, h))
                    if rec is not None:
                        matched = rec
                        break
                if matched is None:
                    continue
                entries.append(
                    {
                        "element": summary.id,
                        "host": h,
                        "level": matched["level"],
                        "expires_ms": matched["ttl_expires_ms"],
                        "origin": "inherited",
                        "from_element": matched["element"],
                    }
                )
    return {"entries": entries}


def list_trace_schema() -> dict[str, Any]:
    return {
        "name": "list_trace",
        "description": (
            "[Runtime] Elements with a host trace level: element, host, level, expiry "
            "and origin (own, or inherited from the nearest ancestor)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "host": {"type": "string", "description": "Only this host."},
            },
            "required": ["project_path"],
        },
    }


def set_trace_schema() -> dict[str, Any]:
    return {
        "name": "set_trace",
        "description": (
            "[Runtime] Set the trace level of an element on a host. debug/trace "
            "require ttl (seconds). Warns with recent_hosts when the element has "
            "no emitter on the host in the last 24 hours."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element": {"type": "string", "description": "Element id."},
                "host": {"type": "string", "description": "Host name."},
                "level": {"type": "string", "enum": list(_LEVELS)},
                "ttl": {
                    "type": "number",
                    "description": "Seconds; required for debug/trace.",
                },
            },
            "required": ["project_path", "element", "host", "level"],
        },
    }


def get_trace_schema() -> dict[str, Any]:
    return {
        "name": "get_trace",
        "description": (
            "[Runtime] Effective trace level of an element on a host and its origin "
            "(own, inherited from an ancestor id, or methodology default)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element": {"type": "string", "description": "Element id."},
                "host": {"type": "string", "description": "Host name."},
            },
            "required": ["project_path", "element", "host"],
        },
    }


# ======================================================================
# runtime_trace
# ======================================================================


@implements("COM-571")
def runtime_trace(project_path: str | Path, *, trace_id: str) -> dict[str, Any]:
    """Return the inputs and outputs of every operation of run ``trace_id``.

    Reads the run's events from the project event store in execution order;
    ``inputs`` and ``outputs`` come from the event payload. An unknown
    ``trace_id`` is an error ("run not found"), an unreadable store is an
    error ("store unavailable"), and an operation whose payload has no
    inputs/outputs is still listed, with ``data_missing`` set to ``True``.


    """
    if not trace_id:
        return {"error": "trace_id is required"}

    from src.journal.store import is_unified_store, query_unified_op_events

    if is_unified_store(project_path):
        try:
            res = query_unified_op_events(
                project_path, run_id=trace_id, limit=_MAX_LIMIT
            )
        except Exception:
            return {"error": "store unavailable", "trace_id": trace_id}
        events = list(res.get("events") or [])
    else:
        try:
            events, _ = _fetch(
                project_path, ["run_id = ?"], [trace_id], limit=_MAX_LIMIT
            )
        except StoreUnavailableError:
            return {"error": "store unavailable", "trace_id": trace_id}

    if not events:
        return {"error": "run not found", "trace_id": trace_id}

    operations = []
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        inputs = payload.get("inputs")
        outputs = payload.get("outputs")
        operations.append(
            {
                "element_id": event.get("element_id") or event.get("element"),
                "operation": event.get("operation"),
                "ts": event.get("ts"),
                "outcome": event.get("outcome"),
                "inputs": inputs,
                "outputs": outputs,
                "data_missing": inputs is None and outputs is None,
            }
        )
    return {"trace_id": trace_id, "operations": operations, "count": len(operations)}


# ======================================================================
# run_transcript_get
# ======================================================================

_TRANSCRIPT_PARTS = ("system", "user", "response", "tools", "all")


def _transcript_view(record: dict[str, Any], part: str) -> dict[str, Any]:
    """One record cut down to ``part``; truncation markers always stay."""
    if part == "all":
        return record
    prompt = record.get("prompt") or {}
    view: dict[str, Any] = {
        k: record[k] for k in ("ts", "kind", "role", "run_id", "attempt") if k in record
    }
    if part == "system":
        view["prompt.system"] = prompt.get("system")
    elif part == "user":
        view["prompt.user"] = prompt.get("user")
    elif part == "response":
        view["response"] = record.get("response")
    else:
        view["tool_calls"] = record.get("tool_calls", [])
        for k in ("tool", "args", "ok", "error", "duration_ms"):
            if k in record:
                view[k] = record[k]
    for k in ("truncated", "original_length"):
        if k in record:
            view[k] = record[k]
    return view


@implements(
    "COM-1112",
    "REQ-214",
    note="optional text chunks preserve verbatim records below 1 MB per call.",
)
def run_transcript_get(
    project_path: str | Path,
    *,
    run_id: str,
    part: str = "all",
    chunk_offset: int | None = None,
) -> dict[str, Any]:
    """Return the recorder's jsonl records of ``run_id``, read-only.

    The file comes from the run's ``run/transcript`` event; when it is gone
    the answer is ``trace_run`` for the same run id.



    """
    if not run_id:
        return {"error": "run_id is required"}
    if chunk_offset is not None and chunk_offset < 0:
        return {"error": "chunk_offset must be non-negative"}
    if part not in _TRANSCRIPT_PARTS:
        return {"error": f"part must be one of {', '.join(_TRANSCRIPT_PARTS)}"}

    found = query_runtime(project_path, run_id=run_id, limit=_MAX_LIMIT)
    if "error" in found:
        return found
    root = Path(project_path).resolve()
    rel = None
    for event in reversed(found["events"]):
        payload = event.get("payload")
        if event.get("operation") == "run/transcript" and isinstance(payload, dict):
            rel = payload.get("path")
            if rel:
                break
    path = (root / rel).resolve() if rel else None
    if path is None or not path.is_relative_to(root) or not path.is_file():
        return _transcript_chunk(trace_run(project_path, run_id=run_id), chunk_offset)

    records: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict):
                    records.append(_transcript_view(rec, part))
    except OSError:
        return _transcript_chunk(trace_run(project_path, run_id=run_id), chunk_offset)
    return _transcript_chunk(
        {
            "run_id": run_id,
            "part": part,
            "path": rel,
            "records": records,
            "count": len(records),
        },
        chunk_offset,
    )


@implements("REQ-214", note="transfer JSON in bounded, lossless chunks.")
def _transcript_chunk(result: dict[str, Any], offset: int | None) -> dict[str, Any]:
    """"""
    if offset is None or "error" in result:
        return result
    encoded = json.dumps(result, ensure_ascii=True)
    end = min(offset + 100_000, len(encoded))
    return {
        "chunk": encoded[offset:end],
        "next_offset": end if end < len(encoded) else None,
    }


def run_transcript_get_schema() -> dict[str, Any]:
    return {
        "name": "run_transcript_get",
        "description": (
            "[Runtime] The recorder's jsonl transcript records of one run, by part "
            "(system|user|response|tools|all, default all). Truncation markers are "
            "kept; falls back to trace_run when the transcript file is gone. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "run_id": {"type": "string", "description": "Run id to fetch."},
                "part": {"type": "string", "enum": list(_TRANSCRIPT_PARTS)},
                "chunk_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Read lossless JSON text chunks below 1 MB; continue at next_offset until null.",
                },
            },
            "required": ["project_path", "run_id"],
        },
    }
