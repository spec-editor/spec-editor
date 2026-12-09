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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.journal.store import OP_EVENT_FIELDS
from src.journal.store import op_db_path as db_path
from src.tracing import implements, implements_module

implements_module("COM-555", "COM-571", "COM-843", "COM-857", "COM-1112")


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


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    event = {"seq": row["seq"], **{k: row[k] for k in OP_EVENT_FIELDS}}
    if event["payload"] is not None:
        try:
            event["payload"] = json.loads(event["payload"])
        except json.JSONDecodeError:
            pass
    return event


@implements("COM-843")
def _subtree_ids(project_path: str | Path, roots: set[str]) -> set[str]:
    """``roots`` plus every descendant at any depth (COM-843).


    The tree is the one the process already holds (the shared storage's summaries,
    each carrying its element's parent): no model file is read, no storage is built
    and no event is written into the store being queried. A process holding no tree
    knows no descendants, so only ``roots`` come back.
    """
    try:
        from src.storage import filesystem as _fs

        storage = _fs._shared_storage_cache.get(str(Path(project_path).resolve()))
        summaries = storage.list_all() if storage is not None else []
    except Exception:
        summaries = []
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
@implements("COM-843.query_runtime", "COM-985", silent=True)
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
    is refused without a write.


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
        return _store_set_trace(
            project_path, element=element, host=host, level=level, ttl=ttl
        )
    except TraceStorageUnavailableError as exc:
        return {"error": str(exc)}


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
        resolve_trace_level,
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
            "require ttl (seconds)."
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

    try:
        events, _ = _fetch(project_path, ["run_id = ?"], [trace_id], limit=_MAX_LIMIT)
    except StoreUnavailableError:
        return {"error": "store unavailable", "trace_id": trace_id}

    if not events:
        return {"error": "run not found", "trace_id": trace_id}

    operations = []
    for event in events:
        payload = event["payload"] if isinstance(event["payload"], dict) else {}
        inputs = payload.get("inputs")
        outputs = payload.get("outputs")
        operations.append(
            {
                "element_id": event["element_id"],
                "operation": event["operation"],
                "ts": event["ts"],
                "outcome": event["outcome"],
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
