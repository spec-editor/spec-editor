"""Journal event stream inside the tracestorage database (COM-556).

Journal events live in ``<project>/runtime/events.db`` as the ``journal_events``
stream; operation events live apart in ``runtime/op_events.db`` (COM-1058). Writers hand events to this store and readers/projections read them
from it. ``journal/*.jsonl`` is only an export produced on demand by
:func:`export_jsonl`; nothing reads it back.






"""

from __future__ import annotations

from src.journal.native_streams import source_policy as _native_source_policy
from src.tracing import implements, implements_module

implements_module(
    "COM-556",
    "COM-602",
    "COM-842",
    "COM-1058",
    "COM-2136",
    "COM-1008",
    "COM-2180",
    "COM-3117",
    "COM-3117.unify_trace_event_store",
    "COM-3153",
    "COM-3235",
    "COM-3235.query_remote_journal_events",
)


try:
    from spec_editor_core_bridge import receiver as _native_receiver
except ImportError:
    _native_receiver = None


import atexit
import contextvars
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any

try:
    import compression.zstd as _zstd
except ModuleNotFoundError:  # Python < 3.14
    _zstd = None  # type: ignore[assignment]

from src.journal.models import JournalEvent


@implements("COM-3153")
def _journal_runtime_dir(project_path: str | Path) -> Path:
    from src.config.project_runtime_paths import project_runtime_dir
    from src.runtime_stores import store_root

    return project_runtime_dir(store_root(project_path))


@implements("COM-3153")
def db_path(project_path: str | Path) -> Path:
    return _journal_runtime_dir(project_path) / "events.db"


@implements("COM-3153")
def op_db_path(project_path: str | Path) -> Path:
    """The operation event store, a file of its own with its own WAL (COM-1058)."""
    return _journal_runtime_dir(project_path) / "op_events.db"


def _is_migrated(project_path: str | Path) -> bool:
    from src.legacy_db import migrated
    from src.runtime_stores import store_root

    return migrated(store_root(project_path)) or migrated(project_path)


@implements("COM-3153")
def projection_db_path(project_path: str | Path) -> Path:
    """Location for folded SQLite projection caches (avoids legacy ``events.db`` after migration)."""
    if _is_migrated(project_path):
        return _journal_runtime_dir(project_path) / "projections_cache.db"
    return db_path(project_path)


@contextmanager
@implements(
    "COM-2690",
    note="read committed projection snapshots without legacy DB access after migration.",
)
def projection_read_snapshot(
    project_path: str | Path,
) -> Iterator[sqlite3.Connection | None]:
    """Read committed WAL pages of the projection cache store without locks."""
    if not _is_migrated(project_path):
        with read_snapshot(project_path) as conn:
            yield conn
        return
    path = projection_db_path(project_path)
    if not path.is_file():
        yield None
        return
    conn = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=_BUSY_TIMEOUT_S,
        isolation_level=None,
    )
    try:
        conn.execute("PRAGMA mmap_size = 0")
        conn.execute("BEGIN")
        yield conn
    finally:
        conn.rollback()
        conn.close()


def projection_connect(
    project_path: str | Path, *, create: bool = True
) -> sqlite3.Connection | None:
    """Open this thread's connection to the projection cache store."""
    if not _is_migrated(project_path):
        return connect(project_path, create=create)
    path = projection_db_path(project_path)
    if not create and not path.is_file():
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_journal_connection(path)
    if not create or getattr(conn, "schema_ready", False):
        _rearm_busy(conn)
        return conn
    _rearm_busy(conn)
    conn.execute("PRAGMA journal_mode = WAL")
    _rearm_busy(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    _rearm_busy(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS journal_projections "
        "(slot TEXT PRIMARY KEY, data TEXT NOT NULL)"
    )
    _rearm_busy(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS projection_rows (key TEXT NOT NULL, "
        "section TEXT NOT NULL, row_key TEXT NOT NULL, data TEXT NOT NULL, "
        "PRIMARY KEY (key, section, row_key)) WITHOUT ROWID"
    )
    _rearm_busy(conn)
    from src.journal.projections import card_rows

    card_rows.ensure_tables(conn)
    conn.schema_ready = True  # type: ignore[attr-defined]
    return conn


@implements("COM-3117", "COM-3117.unify_trace_event_store", "COM-3153", silent=True)
def canonical_store_path(project_path: str | Path) -> Path:
    """Canonical unified trace and journal event store shared by Python and Rust se-server."""
    return _journal_runtime_dir(project_path) / "tracestorage" / "events.sqlite"


@implements("COM-3117", "COM-3117.unify_trace_event_store", silent=True)
def is_unified_store(project_path: str | Path) -> bool:
    """True when the project uses the unified ``runtime/tracestorage/events.sqlite`` store."""
    return canonical_store_path(project_path).is_file()


@implements("COM-3117", "COM-3117.unify_trace_event_store", silent=True)
def query_unified_op_events(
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
    limit: int = 200,
    cursor: int | None = None,
) -> dict[str, Any]:
    """Query operation/trace events from the canonical unified store via ``se-server``."""
    from src.runtime_stores import store_root

    root = store_root(project_path).resolve()
    args: dict[str, Any] = {"limit": limit}
    for key, val in (
        ("element", element),
        ("operation", operation),
        ("outcome", outcome),
        ("run_id", run_id),
        ("level", level),
        ("since", since),
        ("until", until),
        ("exclude_events", exclude_events),
        ("event", event),
        ("signature", signature),
        ("cursor", cursor),
    ):
        if val is not None:
            args[key] = val

    reply = _post_system_command(root, "op_query", args, timeout=5.0)
    if isinstance(reply, dict) and isinstance(reply.get("value"), dict):
        return reply["value"]

    from spec_editor_core_bridge import tracestorage as _ts

    return _ts.query_runtime(root, **args)


_UNKNOWN_SYSTEM_COMMANDS: set[tuple[str, Any, Any, Any, str]] = set()
_PROJECT_KEY_CACHE: dict[str, str] = {}


def _project_key_for_root(root: Path) -> str:
    key_str = str(root.resolve())
    cached = _PROJECT_KEY_CACHE.get(key_str)
    if cached is not None:
        return cached
    try:
        from src.config.project_identity import load_project_identity

        project_key = str(load_project_identity(root).key or "")
    except Exception:
        project_key = ""
    _PROJECT_KEY_CACHE[key_str] = project_key
    return project_key


@implements(
    "COM-3117", "COM-3117.unify_trace_event_store", "COM-3235", "COM-3236", silent=True
)
def _post_system_command(
    project_path: str | Path,
    command: str,
    args: dict[str, Any],
    *,
    timeout: float = 5.0,
    extra_arguments: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Post a `spec_editor_system` command to running `se-server` if `mcp-http.json` exists."""
    from src.runtime_stores import store_root
    from src.storage import remote

    root = store_root(project_path).resolve()
    from src.config.project_runtime_paths import project_runtime_dir

    record_path = project_runtime_dir(root) / "mcp-http.json"
    if not record_path.is_file():
        return None
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if record.get("pid") == os.getpid():
        return None
    socket_path = record.get("socket")
    norm_socket = socket_path if isinstance(socket_path, str) and socket_path else None
    cache_key = (
        str(record_path),
        record.get("pid"),
        record.get("port"),
        norm_socket,
        command,
    )
    if cache_key in _UNKNOWN_SYSTEM_COMMANDS:
        return None
    arguments: dict[str, Any] = {
        "command": command,
        "project_path": str(root),
        "args": args,
    }
    if extra_arguments:
        arguments.update(extra_arguments)
    if "project_key" not in arguments:
        project_key = _project_key_for_root(root)
        if project_key:
            arguments["project_key"] = project_key
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "spec_editor_system",
                "arguments": arguments,
            },
        }
    ).encode("utf-8")
    if norm_socket is not None:
        reply = remote._post_unix(norm_socket, body, timeout=timeout)
    else:
        port = int(record["port"])
        reply = remote._post(port, body, timeout=timeout)
    if reply.get("status") == "ok":
        return reply
    message = str(reply.get("message") or "")
    if message.startswith("Unknown command"):
        _UNKNOWN_SYSTEM_COMMANDS.add(cache_key)
        return None
    raise RuntimeError(message or f"se-server {command} failed")


@implements("COM-3117", "COM-3117.unify_trace_event_store", silent=True)
def summarize_unified_op_events(
    project_path: str | Path,
    *,
    element: str | None = None,
    run_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    bin_seconds: int = 3600,
) -> dict[str, Any]:
    """Summarize operation/trace events from the canonical unified store via ``se-server``."""
    args: dict[str, Any] = {"bin_seconds": bin_seconds}
    for key, val in (
        ("element", element),
        ("run_id", run_id),
        ("since", since),
        ("until", until),
    ):
        if val is not None:
            args[key] = val

    reply = _post_system_command(project_path, "op_summarize", args)
    if reply is not None and isinstance(reply.get("value"), dict):
        raw = reply["value"]
        pairs = raw.get("outcome_pairs")
        outcomes = dict(pairs) if isinstance(pairs, list) else raw.get("outcomes") or {}
        return {
            "bin_seconds": raw.get("bin_seconds", bin_seconds),
            "event_count": raw.get("event_count", 0),
            "outcomes": outcomes,
            "bins": raw.get("bins", []),
        }

    from spec_editor_core_bridge import tracestorage as _ts

    return _ts.summarize_runtime(project_path, **args)


# The one schema of an operation event; the writer and every reader
# (query_runtime, summarize_runtime, runtime_trace) take columns from here (COM-842).
OP_EVENT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("ts", "TEXT NOT NULL"),
    ("element_id", "TEXT NOT NULL"),
    ("operation", "TEXT"),
    ("event", "TEXT NOT NULL"),
    ("level", "TEXT NOT NULL"),
    ("message", "TEXT NOT NULL"),
    ("run_id", "TEXT"),
    ("span_id", "TEXT"),
    ("parent_span_id", "TEXT"),
    ("outcome", "TEXT"),
    ("duration_ms", "REAL"),
    ("payload", "TEXT"),
    ("host", "TEXT NOT NULL"),
    ("signature", "TEXT"),
    ("origin", "TEXT"),  # COM-2423: live | model_edit | test_run | verification_copy
)
OP_EVENT_FIELDS: tuple[str, ...] = tuple(name for name, _ in OP_EVENT_COLUMNS)
DEFAULT_HOST = "default"

_stand_cache: dict[str, str] = {}


@implements("COM-842")
def default_host(project_path: str | Path) -> str:
    """Id of the project's single stand (host element), else ``DEFAULT_HOST``."""
    key = str(project_path)
    if key not in _stand_cache:
        stands = [
            path.stem
            for path in (Path(project_path) / "aspects" / "implementation").glob("*.md")
            if "\nelement_type: host\n" in path.read_text(encoding="utf-8")
        ]
        _stand_cache[key] = stands[0] if len(stands) == 1 else DEFAULT_HOST
    return _stand_cache[key]


_OP_EVENTS_DDL = (
    "CREATE TABLE IF NOT EXISTS op_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
    + ", ".join(f"{n} {t}" for n, t in OP_EVENT_COLUMNS)
    + ")"
)


# The writer thread retries a queued delivery event with this wait (>= 5 s, COM-844).
_BUSY_TIMEOUT_S = 30.0

#: Pages after which SQLite checkpoints the WAL by itself; set explicitly on open
#: (``SPEC_EDITOR_WAL_AUTOCHECKPOINT`` overrides) --
_WAL_AUTOCHECKPOINT_PAGES = 1000


def _wal_autocheckpoint() -> int:
    try:
        return max(0, int(os.environ.get("SPEC_EDITOR_WAL_AUTOCHECKPOINT", "")))
    except ValueError:
        return _WAL_AUTOCHECKPOINT_PAGES


#: Autocheckpoint spans the WAL file keeps once a checkpoint resets it.
_WAL_LIMIT_SPANS = 16


@implements("COM-1008", note="SQLite never shrinks a WAL file by itself, and the")
def _wal_size_limit(conn: sqlite3.Connection) -> int:
    """Bytes the WAL file is cut back to when it is reset; -1 (no limit) with
    autocheckpoint off.

    housekeeping checkpoint waits for a quiet moment a loaded server may not
    have, so every journal-store and operation-store connection caps the WAL
    file itself (SRC-BUG-1837).
    """
    return wal_size_limit_bytes(int(conn.execute("PRAGMA page_size").fetchone()[0]))


def wal_size_limit_bytes(page_size: int = 4096) -> int:
    """16 autocheckpoint spans in bytes (65 536 000 at 1 000 pages of 4 096); -1 with autocheckpoint off."""
    pages = _wal_autocheckpoint()
    return -1 if pages <= 0 else _WAL_LIMIT_SPANS * pages * page_size


# Monotonic moment after which no connection waits on a locked store; a
# delivery write sets it so all its connections together wait at most 200 ms
# (COM-844). Unset, each connection waits _BUSY_TIMEOUT_S.
busy_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "busy_deadline", default=None
)

# Set by the journal writer once it has spilled an event the continuity check
# refused, so the caller neither queues nor spills it again (COM-1146: stored once).
refused_spilled: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "refused_spilled", default=False
)

# A secondary writer queues an event for the owner without storing a row.
# JournalWriter must only advance continuity after an actual stored append.
append_stored: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "append_stored", default=False
)


#: The least busy wait a connection ever gets: a busy timeout of 0 is never set (COM-1147).
_MIN_BUSY_TIMEOUT_S = 0.001


def _busy_timeout() -> float:
    deadline = busy_deadline.get()
    if deadline is None:
        return _BUSY_TIMEOUT_S
    return max(_MIN_BUSY_TIMEOUT_S, deadline - time.monotonic())


def _rearm_busy(conn: sqlite3.Connection) -> None:
    """Shrink the connection's busy wait to what is left of the delivery deadline."""
    if busy_deadline.get() is not None:
        conn.execute(f"PRAGMA busy_timeout = {max(1, int(_busy_timeout() * 1000))}")


def report_error_once(where: str, exc: BaseException) -> None:
    """Report a store error on stderr the first time only; never raises."""
    global _error_reported
    if _error_reported:
        return
    _error_reported = True
    try:
        print(f"{where}: event store failed: {exc}", file=sys.stderr)
    except Exception:
        pass


_dropped_ts: list[float] = []
_dropped_kinds: set[str] = set()
_dropped_by_kind: list[tuple[float, str]] = []


@implements("COM-954")
def record_dropped_event(kind: str, exc: BaseException) -> None:
    """Count a dropped journal event; log its kind at error once per kind (COM-954)."""
    now = time.time()
    _dropped_ts.append(now)
    _dropped_by_kind.append((now, kind))
    if kind in _dropped_kinds:
        return
    _dropped_kinds.add(kind)
    import logging

    logging.getLogger(__name__).error(
        "journal event dropped: kind=%s error=%s", kind, exc
    )


@implements("COM-955")
def dropped_events_last_hour() -> int:
    """Events dropped in this process during the last hour, 0 when none."""
    cutoff = time.time() - 3600
    _dropped_ts[:] = [t for t in _dropped_ts if t >= cutoff]
    return len(_dropped_ts)


#: Moments this process waited for the journal writer lock, and spilled an event.
_lock_wait_ts: list[float] = []
_spilled_ts: list[float] = []
_stored_ts: list[float] = []
#: Spilled share of the hour's journal writes, in percent: norm under 1, incident above 10 (COM-1403).
SPILL_SHARE_INCIDENT_PCT = 10.0
#: A BEGIN IMMEDIATE slower than this waited for another writer's lock.
LOCK_WAIT_S = 0.05


def record_lock_wait() -> None:
    _lock_wait_ts.append(time.time())


@implements("COM-1403")
def journal_spill_share() -> float:
    """Percent of this process's journal writes in the last hour that were spilled."""
    cutoff = time.time() - 3600
    _spilled_ts[:] = [t for t in _spilled_ts if t >= cutoff]
    _stored_ts[:] = [t for t in _stored_ts if t >= cutoff]
    total = len(_spilled_ts) + len(_stored_ts)
    return round(100.0 * len(_spilled_ts) / total, 2) if total else 0.0


@implements("COM-1063")
def journal_pressure_last_hour() -> dict[str, int]:
    """Journal lock waits, spilled and dropped events of this process in the last hour."""
    cutoff = time.time() - 3600
    _lock_wait_ts[:] = [t for t in _lock_wait_ts if t >= cutoff]
    _spilled_ts[:] = [t for t in _spilled_ts if t >= cutoff]
    return {
        "lock_waits": len(_lock_wait_ts),
        "spilled": len(_spilled_ts),
        "dropped": dropped_events_last_hour(),
    }


#: Moments this process had a journal write refused by the continuity check.
_refused_ts: list[float] = []


_refused_unreplayed = [
    0
]  # refusals whose spilled events drain has not yet reported (COM-1146)


def record_refused_write() -> None:
    """Count one journal write the continuity check refused (COM-1403)."""
    _refused_ts.append(time.time())
    _refused_unreplayed[0] += 1


@implements("COM-1403")
def journal_archive_kpis(project_path: str | Path) -> dict[str, int]:
    """Live journal rows, archived rows inside the 3-day hot window (norm 0), refused writes per hour.

    The archive is opened read-only and never created here.


    """
    cutoff = time.time() - 3600
    _refused_ts[:] = [t for t in _refused_ts if t >= cutoff]
    if is_unified_store(project_path):
        live_rows = 0
        try:
            if _native_receiver is not None and _native_receiver.enabled(project_path):
                live_rows = int(
                    _native_receiver.continuity(project_path).get("count", 0)
                )
            else:
                reply = _post_system_command(project_path, "continuity", {})
                if isinstance(reply, dict) and isinstance(reply.get("value"), dict):
                    live_rows = int(reply["value"].get("count", 0))
        except Exception:
            live_rows = 0
        return {
            "journal_live_rows": live_rows,
            "journal_archive_rows_in_hot_window": 0,
            "journal_writes_refused_per_hour": len(_refused_ts),
        }
    live_rows = in_hot_window = 0
    conn = connect(project_path, create=False)
    if conn is not None:
        live_rows = conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0]
    archive = db_path(project_path).with_name("journal_archive.db")
    if archive.is_file():
        since = (datetime.now(UTC) - timedelta(days=JOURNAL_HOT_DAYS)).isoformat()
        arch = sqlite3.connect(f"{archive.resolve().as_uri()}?mode=ro", uri=True)
        try:
            in_hot_window = arch.execute(
                "SELECT COUNT(*) FROM journal_events WHERE ts >= ?", [since]
            ).fetchone()[0]
        except sqlite3.Error:
            in_hot_window = 0  # no journal_events table yet
        finally:
            arch.close()
    return {
        "journal_live_rows": live_rows,
        "journal_archive_rows_in_hot_window": in_hot_window,
        "journal_writes_refused_per_hour": len(_refused_ts),
    }


@implements("COM-1361")
def project_mismatch_last_hour(project_path: str | Path) -> int:
    """Calls the engine refused as ``server/project_mismatch`` in the last hour."""
    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    from src.journal.reader import read_events

    return len(
        read_events(
            project_path,
            since_ts=since,
            kinds=["server/project_mismatch"],
            as_dicts=True,
        )
    )


@implements("COM-1057")
def permit_timeouts_per_hour(project_path: str | Path) -> dict[str, int]:
    """KPI ``permit_timeouts_per_hour`` per role, counted from the last hour's
    ``worker/permit-timeout`` events; a role with none reports 0.


    """
    from src.agents.registry import AgentRegistry

    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    counts = {role.name: 0 for role in AgentRegistry.load(project_path).list_roles()}
    from src.journal.reader import read_events

    for ev in read_events(
        project_path, since_ts=since, kinds=["worker/permit-timeout"], as_dicts=True
    ):
        role = (ev.get("payload") or {}).get("role")
        if role:
            counts[role] = counts.get(role, 0) + 1
    return counts


@implements("COM-1063", "COM-1403", "COM-1057")
def record_journal_kpis(project_path: str | Path) -> dict[str, float]:
    """The Ops tick's KPI values: journal lock waits, spilled and dropped events per hour,
    and the journal archive's live rows, archived hot-window rows and refused writes.




    """
    from src.tracing import emit_op_event

    values: dict[str, float] = {
        f"journal_{k}_per_hour": v for k, v in journal_pressure_last_hour().items()
    }
    values["journal_spill_share"] = journal_spill_share()
    values.update(journal_archive_kpis(project_path))
    for role, count in permit_timeouts_per_hour(project_path).items():
        values[f"permit_timeouts_per_hour.{role}"] = count
    values["project_mismatch_per_hour"] = project_mismatch_last_hour(project_path)
    emit_op_event(
        "ops/journal-kpis",
        "info",
        "ops/journal-kpis",
        values,
        project_path=str(project_path),
        element_id="COM-1063",
        delivery=True,
        operation="ops/journal-kpis",
        outcome="ok",
    )
    return values


@implements("COM-955")
def dropped_kinds_last_hour() -> list[str]:
    """Sorted distinct kinds dropped in this process during the last hour."""
    cutoff = time.time() - 3600
    _dropped_by_kind[:] = [(t, k) for t, k in _dropped_by_kind if t >= cutoff]
    return sorted({k for _, k in _dropped_by_kind})


_journal_shutdown = False


@implements("COM-2749", "COM-2180")
class _FifoLock:
    """A lock granted to waiters in the order they asked for it (COM-2749).

    A waiter is served before any later arrival, so with N writers a waiting
    writer commits after at most N-1 other transactions.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._queue: deque[object] = deque()
        self._held = False

    def acquire(self, timeout: float) -> bool:
        ticket = object()
        deadline = time.monotonic() + timeout
        with self._cond:
            self._queue.append(ticket)
            while self._held or self._queue[0] is not ticket:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._queue.remove(ticket)
                    self._cond.notify_all()
                    return False
                self._cond.wait(remaining)
            self._queue.popleft()
            self._held = True
            return True

    def release(self) -> None:
        with self._cond:
            self._held = False
            self._cond.notify_all()


#: db path -> the first-come-first-served queue for its write lock within this process.
_write_queues: dict[str, _FifoLock] = {}


def _is_locked(exc: BaseException) -> bool:
    return (
        isinstance(exc, sqlite3.OperationalError)
        and "database is locked" in str(exc).lower()
    )


@implements("COM-2306")
def journal_lock_holder(path: str | Path, where: str, waited: float) -> None:
    """Journal the writer holding the write lock of ``path``: transaction and duration."""
    from src.tracing import emit_op_event

    holder = write_lock_holder(path) or {}
    try:
        emit_op_event(
            "journal/lock-holder",
            "warn",
            f"{where} blocked by a write lock",
            {"where": where, "waited_s": round(waited, 3), **holder},
            project_path=str(Path(path).parent.parent),
            element_id="COM-2306",
            operation="journal_lock_holder",
            outcome="ok",  # COM-2422: the holder was found; a warning, not an error
            duration_ms=round(waited * 1000, 2),
        )
    except Exception:
        pass


def _journal_operation(method):
    """Serialize SQLite calls, including cursor steps, with handle teardown."""

    @wraps(method)
    def guarded(self, *args, **kwargs):
        conn = self.connection if isinstance(self, sqlite3.Cursor) else self
        with conn._journal_lock:
            if _journal_shutdown or sys.is_finalizing():
                raise sqlite3.ProgrammingError("Journal store is in shutdown")
            if conn._journal_closed:
                raise sqlite3.ProgrammingError(
                    "Cannot operate on a closed journal database"
                )
            return method(self, *args, **kwargs)

    return guarded


class _SharedCursor(sqlite3.Cursor):
    execute = _journal_operation(sqlite3.Cursor.execute)
    executemany = _journal_operation(sqlite3.Cursor.executemany)
    executescript = _journal_operation(sqlite3.Cursor.executescript)
    fetchone = _journal_operation(sqlite3.Cursor.fetchone)
    fetchmany = _journal_operation(sqlite3.Cursor.fetchmany)
    fetchall = _journal_operation(sqlite3.Cursor.fetchall)
    close = _journal_operation(sqlite3.Cursor.close)
    __next__ = _journal_operation(sqlite3.Cursor.__next__)


#: db path -> the in-process writer holding its write lock.
_write_holders: dict[str, dict[str, Any]] = {}

#: db path -> transactions committed in this process (REQ-478: a lock-wait event
#: reports how many committed while a rule waited).
_commit_counts: dict[str, int] = {}


@implements("REQ-478")
def committed_transactions(path: str | Path) -> int:
    """Transactions committed on ``path`` by this process so far."""
    return _commit_counts.get(str(path), 0)


@implements("COM-2306")
def write_lock_holder(path: str | Path) -> dict[str, Any] | None:
    """The in-process writer now holding the write lock of ``path``: pid, thread,
    the transaction's last statement and how long it has held the lock.


    """
    holder = _write_holders.get(str(path))
    if holder is None:
        return None
    held = {k: v for k, v in holder.items() if k != "started"}
    held["held_s"] = round(time.monotonic() - holder["started"], 3)
    return held


@implements("COM-964")
class _SharedConnection(sqlite3.Connection):
    """Thread-cached handle; SQLite calls and teardown share one lock.

    ``close()`` only ends a transaction; the registry owns the handle's lifetime.

    """

    def __init__(self, *args, **kwargs):
        self._journal_lock = threading.RLock()
        self._journal_closed = False
        self._journal_path = args[0] if args else kwargs.get("database", "")
        # Absolute, so a later change of directory does not read as a removed file (COM-2765).
        self._journal_file = os.path.abspath(self._journal_path)
        self._write_queue: _FifoLock | None = None
        self.schema_ready: bool = False
        super().__init__(*args, **kwargs)

    def _leave_write_queue(self, force: bool = False) -> None:
        """Hand the write lock to the next waiter once this transaction has ended."""
        queue = self._write_queue
        if queue is not None and (force or not self.in_transaction):
            self._write_queue = None
            queue.release()

    @_journal_operation
    def cursor(self):
        return super().cursor(factory=_SharedCursor)

    @_journal_operation
    def execute(self, *args, **kwargs):
        sql = str(args[0]).lstrip() if args else ""
        key = str(self._journal_path)
        begins = sql[:15].upper() == "BEGIN IMMEDIATE"
        if begins and self._write_queue is None:
            queue = _write_queues.setdefault(key, _FifoLock())
            if not queue.acquire(_busy_timeout()):
                journal_lock_holder(key, "write queue", _busy_timeout())
                raise sqlite3.OperationalError("database is locked")
            self._write_queue = queue
        try:
            result = self.cursor().execute(*args, **kwargs)
        except sqlite3.OperationalError as exc:
            if begins and _is_locked(exc):
                journal_lock_holder(key, "store call", _busy_timeout())
            self._leave_write_queue()
            raise
        except BaseException:
            self._leave_write_queue()
            raise
        self._leave_write_queue()
        if begins:
            _write_holders[key] = {
                "pid": os.getpid(),
                "thread": threading.current_thread().name,
                "txn": sql[:200],
                "started": time.monotonic(),
            }
        elif key in _write_holders and sql[:6].upper() in (
            "INSERT",
            "UPDATE",
            "DELETE",
        ):
            _write_holders[key]["txn"] = sql[:200]
        elif sql[:6].upper() == "COMMIT":
            if key in _write_holders:
                _commit_counts[key] = _commit_counts.get(key, 0) + 1
            _write_holders.pop(key, None)
        elif sql[:8].upper() == "ROLLBACK" and not sql[:11].upper().startswith(
            "ROLLBACK TO"
        ):
            _write_holders.pop(key, None)
        return result

    @_journal_operation
    def executemany(self, *args, **kwargs):
        try:
            return self.cursor().executemany(*args, **kwargs)
        finally:
            self._leave_write_queue()

    @_journal_operation
    def executescript(self, *args, **kwargs):
        try:
            return self.cursor().executescript(*args, **kwargs)
        finally:
            self._leave_write_queue()

    @_journal_operation
    def commit(self):
        key = str(self._journal_path)
        _write_holders.pop(key, None)
        try:
            result = super().commit()
            _commit_counts[key] = _commit_counts.get(key, 0) + 1
            return result
        finally:
            self._leave_write_queue()

    @_journal_operation
    def rollback(self):
        _write_holders.pop(str(self._journal_path), None)
        try:
            return super().rollback()
        finally:
            self._leave_write_queue()

    create_function = _journal_operation(sqlite3.Connection.create_function)
    __enter__ = _journal_operation(sqlite3.Connection.__enter__)

    @_journal_operation
    def __exit__(self, *exc_info):
        try:
            return super().__exit__(*exc_info)
        finally:
            self._leave_write_queue()

    @implements("COM-964", note="cleanup stays harmless after registry teardown.")
    def close(self) -> None:
        """"""
        with self._journal_lock:
            # The registry may have closed it (COM-2764, COM-2765): nothing is left to end.
            if not self._journal_closed and self.in_transaction:
                self.rollback()

    def really_close(self) -> None:
        with self._journal_lock:
            if not self._journal_closed and not sys.is_finalizing():
                super().close()
                self._journal_closed = True
            self._leave_write_queue(force=True)


_local = threading.local()
_registry_lock = threading.RLock()
# thread -> its connection cache; swept of dead threads on every open
_thread_caches: dict[threading.Thread, dict] = {}
# The parent's connections inherited by a forked child: held, never used or closed.
_parent_connections_after_fork: list[dict] = []


@implements("COM-2038.run_continuous_validation", silent=True)
def _reinit_after_fork_in_child() -> None:
    """

    A forked validation child gets fresh locks (a parent thread may have held one
    at the fork) and opens its own connections; the inherited ones are kept
    referenced, so neither use nor finalisation touches the parent's handles.
    """
    global _local, _registry_lock, _pending_changed
    _parent_connections_after_fork.extend(_thread_caches.values())
    _thread_caches.clear()
    _write_queues.clear()
    _local = threading.local()
    _registry_lock = threading.RLock()
    _pending_changed = threading.Condition()


os.register_at_fork(after_in_child=_reinit_after_fork_in_child)


@implements("COM-2765", note="every open sweeps live threads too")
def _close_dead_thread_connections() -> None:
    with _registry_lock:
        dead = [t for t in _thread_caches if not t.is_alive()]
        caches = [_thread_caches.pop(t) for t in dead]
        connections = [conn for cache in caches for conn, _ in cache.values()]
        for cache in caches:
            cache.clear()
    for conn in connections:
        conn.really_close()
    with _registry_lock:
        stale = bool(_removed_file_entries())
    if stale:
        close_removed_file_connections()


def _removed_file_entries() -> list[tuple[dict, tuple, _SharedConnection]]:
    """``(cache, key, connection)`` of every cached connection whose file was
    removed or replaced; the caller holds ``_registry_lock``."""
    current: dict[str, tuple | None] = {}  # one stat per file, however many threads
    found = []
    for cache in _thread_caches.values():
        for key, (conn, ident) in cache.items():
            path = conn._journal_file
            if path not in current:
                try:
                    st = os.stat(path)
                    current[path] = (st.st_dev, st.st_ino)
                except (FileNotFoundError, NotADirectoryError):
                    current[path] = ()
                except OSError:
                    current[path] = None  # unknown: the connection is kept
            if current[path] is not None and current[path] != ident:
                found.append((cache, key, conn))
    return found


@implements("COM-2765.close_removed_file_connections", "COM-2765", storage_level=True)
def close_removed_file_connections() -> int:
    """Close, in every thread, the connections to removed or replaced files.


    A connection in the middle of a call is left to the next sweep, so a sweep
    never waits for another thread. Returns the number closed.
    """
    taken = []
    with _registry_lock:
        for cache, key, conn in _removed_file_entries():
            if conn._journal_lock.acquire(blocking=False):
                del cache[key]
                taken.append(conn)
    for conn in taken:
        try:
            conn.really_close()
        finally:
            conn._journal_lock.release()
    return len(taken)


@implements("COM-2764")
def close_journal_connections_under(directory: str | Path) -> int:
    """Close, in every thread, the journal and operation-event store connections
    to files under ``directory``, each under its lock: a call in progress ends
    first. Returns the number closed.

    """
    root = Path(os.path.realpath(directory))
    with _registry_lock:
        found = [
            (cache, key, conn)
            for cache in _thread_caches.values()
            for key, (conn, _) in cache.items()
            if Path(os.path.realpath(conn._journal_file)).is_relative_to(root)
        ]
        for cache, key, _ in found:
            del cache[key]
    for _, _, conn in found:
        conn.really_close()
    return len(found)


@implements("COM-964")
def close_all_journal_connections() -> None:
    """Close every journal connection once, before module teardown.

    The atexit shutdown hook calls this before the interpreter tears modules
    down. Explicit calls also let a running process discard its cached handles.


    """
    with _registry_lock:
        caches = list(_thread_caches.values())
        _thread_caches.clear()
        connections = [conn for cache in caches for conn, _ in cache.values()]
        for cache in caches:
            cache.clear()
    for conn in connections:
        conn.really_close()


def _shutdown_journal_connections() -> None:
    """Stop opening or using handles before the atexit close, ahead of module teardown."""
    global _journal_shutdown
    with _registry_lock:
        _journal_shutdown = True
    close_all_journal_connections()


atexit.register(_shutdown_journal_connections)


@implements("COM-964")
def journal_connection_counts() -> dict[str, int]:
    """Open journal connections and the live threads holding them."""
    _close_dead_thread_connections()
    with _registry_lock:
        return {
            "open": sum(len(c) for c in _thread_caches.values()),
            "threads": len(_thread_caches),
        }


@implements("COM-964", "COM-1195")
def journal_connection_report() -> dict[str, Any]:
    """Open journal connections by thread, the ones of ended threads, and ``PRAGMA cache_size``.

    Taken before the dead threads' connections are swept, so a heap profile
    shows what they held.



    """
    by_thread: dict[str, int] = {}
    dead_threads = dead_connections = 0
    cache_size: int | None = None
    with _registry_lock:
        entries = [
            (thread, list(cache.values())) for thread, cache in _thread_caches.items()
        ]
    for thread, connections in entries:
        if not connections:
            continue
        if thread.is_alive():
            by_thread[f"{thread.name}#{thread.ident}"] = len(connections)
        else:
            dead_threads += 1
            dead_connections += len(connections)
        if cache_size is None:
            conn = connections[0][0]
            try:
                (cache_size,) = conn.execute("PRAGMA cache_size").fetchone()
            except sqlite3.Error:
                pass
    return {
        "open": sum(by_thread.values()) + dead_connections,
        "by_thread": by_thread,
        "dead_threads": dead_threads,
        "dead_connections": dead_connections,
        "cache_size": cache_size,
    }


@implements("COM-1008")
def _cached_connection(path: Path) -> sqlite3.Connection:
    _close_dead_thread_connections()
    with _registry_lock:
        if _journal_shutdown or sys.is_finalizing():
            raise sqlite3.ProgrammingError("Journal store is in shutdown")
        cache: dict[tuple[int, str], tuple[sqlite3.Connection, tuple]] = (
            getattr(_local, "conns", None) or {}
        )
        _local.conns = cache
        _thread_caches[threading.current_thread()] = cache
        key = (os.getpid(), str(path))
        st = path.stat() if path.exists() else None
        ident = (st.st_dev, st.st_ino) if st else ()
        hit = cache.get(key)
        if hit is not None:
            if ident and hit[1] == ident and not hit[0]._journal_closed:  # type: ignore[attr-defined]  # attribute set on the connection subclass
                return hit[0]
            hit[0].really_close()  # type: ignore[attr-defined]  # file replaced or removed: drop the stale handle
            del cache[key]
        conn = sqlite3.connect(
            path,
            timeout=_BUSY_TIMEOUT_S,  # COM-2180: never the shrunken delivery deadline
            isolation_level=None,
            factory=_SharedConnection,
            uri=True,  # COM-2136: allow read-only archive URI attachments.
            check_same_thread=False,  # all connection/cursor operations share its lock
        )
        conn.execute("PRAGMA mmap_size = 0")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute(f"PRAGMA wal_autocheckpoint = {_wal_autocheckpoint()}")
        conn.execute(f"PRAGMA journal_size_limit = {_wal_size_limit(conn)}")
        st = path.stat()
        cache[key] = (conn, (st.st_dev, st.st_ino))
        return conn


# Kind-filtered reads use this index on the live journal and the archive (COM-1833).
_KIND_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS journal_events_kind "
    "ON journal_events (json_extract(data, '$.kind'))"
)

# The account-narrowed model-call read walks this partial index (COM-2868).
_ACCOUNT_CALLS_KIND = "llm/call-finished"
_ACCOUNT_CALLS_WHERE = f"json_extract(data, '$.kind') = '{_ACCOUNT_CALLS_KIND}'"
_ACCOUNT_ID_SQL = "json_extract(data, '$.payload.account_id')"
_ACCOUNT_CALLS_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS journal_events_account_calls "
    f"ON journal_events ({_ACCOUNT_ID_SQL}, ts) WHERE {_ACCOUNT_CALLS_WHERE}"
)


@implements(
    "MOD-004.open_journal_connection",
    "COM-964",
    "COM-1833",
    "COM-2180",
    storage_level=True,
)
def open_journal_connection(path: Path) -> sqlite3.Connection:
    """One sqlite connection per process and thread, PRAGMA mmap_size=0."""
    from src.legacy_db import check

    check(path)  # also reject handles cached before cut-over
    conn = _cached_connection(path)
    if busy_deadline.get() is None:
        # A handle re-armed by a delivery deadline gets the configured wait back.
        conn.execute(f"PRAGMA busy_timeout = {int(_BUSY_TIMEOUT_S * 1000)}")
    return conn


@contextmanager
@implements("REQ-399")
def read_snapshot(project_path: str | Path) -> Iterator[sqlite3.Connection | None]:
    """Read committed WAL pages without schema setup, writer locks or busy waits."""
    path = db_path(project_path)
    if not path.is_file():
        yield None
        return
    conn = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=_BUSY_TIMEOUT_S,
        isolation_level=None,
    )
    try:
        conn.execute("PRAGMA mmap_size = 0")
        conn.execute("BEGIN")
        yield conn
    finally:
        conn.rollback()
        conn.close()


@implements("COM-2690", note="a reader never initializes or migrates the database.")
def connect(
    project_path: str | Path, *, create: bool = True
) -> sqlite3.Connection | None:
    path = db_path(project_path)
    if not create and not path.is_file():
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_journal_connection(path)
    if not create or getattr(conn, "schema_ready", False):
        # The schema is ensured once per cached handle: every DDL statement
        # releases the GIL, and a busy thread then holds each write (COM-1059).
        _rearm_busy(conn)
        return conn
    _rearm_busy(conn)
    conn.execute("PRAGMA journal_mode = WAL")  # COM-2136: one database with its WAL
    _rearm_busy(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS journal_events ("
        "seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, data TEXT NOT NULL)"
    )
    _rearm_busy(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    _rearm_busy(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS journal_projections "
        "(slot TEXT PRIMARY KEY, data TEXT NOT NULL)"
    )  # COM-2136: projection state lives beside the events, not in JSON files
    _rearm_busy(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS projection_rows (key TEXT NOT NULL, "
        "section TEXT NOT NULL, row_key TEXT NOT NULL, data TEXT NOT NULL, "
        "PRIMARY KEY (key, section, row_key)) WITHOUT ROWID"
    )  # COM-2221: the large projections are indexed rows read by query
    _rearm_busy(conn)
    from src.journal.projections import card_rows

    card_rows.ensure_tables(conn)  # COM-2127: indexed card projection tables
    _rearm_busy(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS journal_events_ts ON journal_events (ts)")
    _rearm_busy(conn)
    conn.execute(_KIND_INDEX_SQL)  # COM-1833
    _rearm_busy(conn)
    conn.execute(_ACCOUNT_CALLS_INDEX_SQL)  # COM-2868
    _rearm_busy(conn)
    from src.journal.created_events import CREATED_INDEX_SQL

    conn.execute(
        CREATED_INDEX_SQL
    )  # COM-1860: first creation by element, without a history scan.
    _rearm_busy(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS journal_events_spill_id "
        "ON journal_events (json_extract(data, '$.payload.spill_id'))"
    )
    _rearm_busy(conn)
    _ensure_element_index(conn)
    _rearm_busy(conn)
    _migrate_schema_once(project_path, path, conn)
    conn.schema_ready = True  # type: ignore[attr-defined]  # marker attribute on the connection
    return conn


@implements("COM-1407", "COM-1402")
def _ensure_element_index(conn: sqlite3.Connection) -> None:
    """Side table ``journal_event_elements(element_id, seq)`` kept by triggers.

    Serves ``iter_events(element=...)`` from an index instead of a scan; the
    table is backfilled once when it is first created.



    """
    exists_sql = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'journal_event_elements'"
    seq_idx_sql = "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'journal_event_elements_seq'"
    if conn.execute(exists_sql).fetchone():
        if not conn.execute(seq_idx_sql).fetchone():
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute(seq_idx_sql).fetchone():
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS journal_event_elements_seq "
                    "ON journal_event_elements (seq)"
                )
            conn.commit()
        return
    # Check and create under the write lock: another process may create it meanwhile.
    conn.execute("BEGIN IMMEDIATE")
    if conn.execute(exists_sql).fetchone():
        if not conn.execute(seq_idx_sql).fetchone():
            conn.execute(
                "CREATE INDEX IF NOT EXISTS journal_event_elements_seq "
                "ON journal_event_elements (seq)"
            )
            conn.commit()
        else:
            conn.rollback()
        return
    conn.execute(
        "CREATE TABLE journal_event_elements ("
        "element_id TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY (element_id, seq)"
        ") WITHOUT ROWID"
    )
    conn.execute(
        "CREATE INDEX journal_event_elements_seq ON journal_event_elements (seq)"
    )
    conn.execute(
        "CREATE TRIGGER journal_event_elements_ins AFTER INSERT ON journal_events BEGIN "
        "INSERT OR IGNORE INTO journal_event_elements (element_id, seq) "
        "SELECT value, NEW.seq FROM json_each(NEW.data, '$.elements') WHERE type = 'text'; END"
    )
    conn.execute(
        "CREATE TRIGGER journal_event_elements_del AFTER DELETE ON journal_events BEGIN "
        "DELETE FROM journal_event_elements WHERE seq = OLD.seq; END"
    )
    conn.execute(
        "INSERT OR IGNORE INTO journal_event_elements (element_id, seq) "
        "SELECT j.value, e.seq FROM journal_events e, json_each(e.data, '$.elements') j "
        "WHERE j.type = 'text'"
    )
    conn.commit()


@implements("COM-1058", "COM-1059")
def connect_op_store(
    project_path: str | Path, *, create: bool = True
) -> sqlite3.Connection | None:
    """Connection to ``runtime/op_events.db``, tables and indexes ensured."""
    path = op_db_path(project_path)
    if not create and not path.is_file():
        return None
    from src.runtime_stores import OP_STORE_VERSION, ensure_store_version

    ensure_store_version(path, OP_STORE_VERSION)
    conn = open_journal_connection(path)
    if getattr(conn, "schema_ready", False):
        return conn
    conn.execute("PRAGMA journal_mode = WAL")
    # COM-1059: no fsync on op-event writes or WAL auto-checkpoints, or a burst
    # stalls the journal's commits on the same disk; only a power loss can lose
    # the last operation telemetry events.
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute("PRAGMA wal_autocheckpoint = 10000")
    conn.execute(_OP_EVENTS_DDL)
    have = {r[1] for r in conn.execute("PRAGMA table_info(op_events)")}
    for name, decl in OP_EVENT_COLUMNS:
        if name not in have:
            conn.execute(
                f"ALTER TABLE op_events ADD COLUMN {name} {decl.replace(' NOT NULL', '')}"
            )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS op_events_element ON op_events (element_id, seq)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS op_events_run ON op_events (run_id, seq)")
    conn.execute("CREATE INDEX IF NOT EXISTS op_events_ts ON op_events (ts)")
    if isinstance(conn, _SharedConnection):
        conn.schema_ready = True
    return conn


OP_EVENTS_SINCE_SQL = "SELECT COUNT(*) FROM op_events WHERE ts >= ?"

_op_store_ready: set[tuple[int, str, int, int]] = set()


def _op_store_key(path: Path) -> tuple[int, str, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (os.getpid(), str(path), st.st_dev, st.st_ino)


@implements("COM-2876", "REQ-409")
def count_op_events_since(project_path: str | Path, cutoff: str) -> int:
    """Operation events stored at or after ``cutoff``, read through the time index.

    An existing store gets the index here on its first read in this process;
    subsequent reads reuse the verified schema without re-running DDL or WAL
    pragmas against a busy writer. A missing store counts 0 and is not created.
    """
    path = op_db_path(project_path)
    key = _op_store_key(path)
    if key is None:
        return 0
    if key in _op_store_ready:
        conn = open_journal_connection(path)
        try:
            return conn.execute(OP_EVENTS_SINCE_SQL, (cutoff,)).fetchone()[0]
        except sqlite3.OperationalError:
            _op_store_ready.discard(key)
        finally:
            conn.close()
    op_conn = connect_op_store(project_path, create=False)
    if op_conn is None:
        return 0
    try:
        count = op_conn.execute(OP_EVENTS_SINCE_SQL, (cutoff,)).fetchone()[0]
    finally:
        op_conn.close()
    ready_key = _op_store_key(path)
    if ready_key is not None:
        _op_store_ready.add(ready_key)
    return count


# Versioned, ordered, idempotent steps; step N brings the schema to version N.
# A change to the record schema appends its step here in the same change (COM-978).
MIGRATION_STEPS: tuple[Callable[[sqlite3.Connection], bool], ...] = ()
SCHEMA_VERSION = len(MIGRATION_STEPS)

_migrated: set[tuple[int, str]] = set()


def _migrate_schema_once(
    project_path: str | Path, path: Path, conn: sqlite3.Connection
) -> None:
    key = (os.getpid(), str(path))
    if key in _migrated:
        return
    _migrated.add(key)  # before migrating: the journal append reconnects through here
    try:
        migrate_schema(project_path, conn)
    except BaseException:
        _migrated.discard(key)
        raise


# Journals its own migration event; opening the journal adds no op event (COM-1058).
@implements("COM-978", "MOD-004.migrate_schema", silent=True)
def migrate_schema(project_path: str | Path, conn: sqlite3.Connection) -> bool:
    """Bring an existing events.db to the current record schema; journal it.

    Applies, in order, every step newer than the stored ``schema_version``,
    then records the new version. Returns True when a step changed the
    schema (and the migration was journaled).



    """
    _rearm_busy(conn)
    row = conn.execute(
        "SELECT value FROM journal_meta WHERE key = 'schema_version'"
    ).fetchone()
    current = int(row[0]) if row else 0
    if current >= SCHEMA_VERSION:
        return False
    applied = [step(conn) for step in MIGRATION_STEPS[current:]]
    conn.execute(
        "INSERT OR REPLACE INTO journal_meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    if not any(applied):
        return False
    from src.journal.models import now_ts

    append_event(
        project_path,
        JournalEvent(
            seq=1,  # placeholder: append_event assigns the real seq
            ts=now_ts(),
            kind="journal/schema-migrated",
            payload={"from": current, "to": SCHEMA_VERSION},
        ),
    )
    return True


# The op event writer records no op event of its own: one admitted event is one row.
@implements("COM-842.append_op_event", "COM-844", "COM-1058", silent=True)
def append_op_event(project_path: str | Path, record: dict[str, Any]) -> None:
    """Write one admitted operation event to ``<project>/runtime/op_events.db``.

    A store failure is reported once on stderr and never raised, so the
    decorated operation returns its normal result. An event with an empty
    element id or operation name is refused with ValueError; nothing is stored.




    """
    append_op_events(project_path, [record])


_OP_EVENT_INSERT_SQL = (
    f"INSERT INTO op_events ({', '.join(OP_EVENT_FIELDS)}) "
    f"VALUES ({', '.join('?' * len(OP_EVENT_FIELDS))})"
)


def _is_non_leaf_owner_error(exc: BaseException) -> bool:
    return "operation owner must be a known model leaf" in str(exc)


def send_op_events_with_leaf_isolation(
    send_fn: Callable[[list[dict[str, Any]]], Any],
    records: list[dict[str, Any]],
) -> None:
    """Send operation events while isolating any non-leaf element owners.

    Splitting any batch that fails with ``operation owner must be a known model
    leaf`` ensures a non-leaf marker never rolls back valid leaf records in the
    same batch, while allowing standalone leaf modules (e.g. minimal test models)
    to succeed normally.
    """
    if not records:
        return

    def _send_split(batch: list[dict[str, Any]]) -> None:
        try:
            send_fn(batch)
        except Exception as exc:
            if not _is_non_leaf_owner_error(exc):
                raise
            if len(batch) > 1:
                mid = len(batch) // 2
                _send_split(batch[:mid])
                _send_split(batch[mid:])

    _send_split(records)


@implements("COM-1059")
def append_op_events(project_path: str | Path, records: list[dict[str, Any]]) -> None:
    """Write a batch of admitted operation events in one transaction.

    Same refusal and failure rules as :func:`append_op_event`; a refused
    record refuses the whole batch before anything is stored.


    """
    for record in records:
        if not record.get("element_id") or not record.get("operation"):
            raise ValueError("op event needs a non-empty element_id and operation")
    try:
        if _native_receiver is not None and _native_receiver.enabled(project_path):
            send_op_events_with_leaf_isolation(
                lambda batch: _native_receiver.append_operations(project_path, batch),
                records,
            )
            return
        if is_unified_store(project_path):
            send_op_events_with_leaf_isolation(
                lambda batch: _post_system_command(
                    project_path,
                    "append_operations",
                    {},
                    extra_arguments={"events": batch},
                ),
                records,
            )
            return
        host = None
        fallback_ts: str | None = None
        params: list[tuple[Any, ...]] = []
        for record in records:
            ts = record.get("ts")
            if not ts:
                if fallback_ts is None:
                    fallback_ts = datetime.now(UTC).isoformat()
                ts = fallback_ts
            row_host = record.get("host")
            if not row_host:
                host = host or default_host(project_path)
                row_host = host
            payload = record.get("payload")
            if payload is not None and not isinstance(payload, str):
                payload = json.dumps(payload, default=str)
            get = record.get
            params.append(
                (
                    ts,
                    get("element_id"),
                    get("operation"),
                    get("event"),
                    get("level"),
                    get("message"),
                    get("run_id"),
                    get("span_id"),
                    get("parent_span_id"),
                    get("outcome"),
                    get("duration_ms"),
                    payload,
                    row_host,
                    get("signature"),
                    get("origin"),
                )
            )
        conn = connect_op_store(project_path)
        assert conn is not None
        try:
            conn.execute("BEGIN")
            try:
                conn.executemany(_OP_EVENT_INSERT_SQL, params)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
    except Exception as exc:
        report_error_once("append_op_event", exc)
        from src.runtime_stores import report_store_refused

        report_store_refused(
            project_path, op_db_path(project_path), f"{type(exc).__name__}: {exc}"
        )
        # An op event the store refused is dropped, never silently: counted per kind (COM-1147).
        from src.tracing import _count_telemetry_drop

        for record in records:
            _count_telemetry_drop(project_path, str(record.get("event")), exc)


HOT_EVENT_HOURS = 24
HOT_STORE_MAX_BYTES = 200 * 1024 * 1024
JOURNAL_HOT_DAYS = 3
#: Period of the archive move (COM-1062); ``run_hourly_archive`` sleeps this long between runs.
ARCHIVE_PERIOD_S = 3600.0


ARCHIVE_BATCH_ROWS = 500
ARCHIVE_BATCH_MAX_S = (
    0.1  # one batch holds the writer lock for at most 100 ms (COM-844)
)
JOURNAL_HOT_MAX_BYTES = 200 * 1024 * 1024
#: The byte bound never shortens the journal's hot window below this (COM-1400).
JOURNAL_HOT_MIN_HOURS = 24
#: Default zstd compression level for closed monthly archive files (COM-3111).
ARCHIVE_ZSTD_LEVEL = 19
_ARCHIVE_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_ARCHIVE_STEMS = ("journal_archive", "events_archive")
_ARCHIVE_CHUNK_BYTES = 1024 * 1024
_UNSET = object()

# Bytes of the rows each archive governs: never the pages of the file they share (COM-1388).
_JOURNAL_ROW_BYTES = "COALESCE(SUM(LENGTH(CAST(data AS BLOB))), 0)"
_OP_ROW_BYTES = (
    "COALESCE(SUM("
    + " + ".join(f"COALESCE(LENGTH(CAST({n} AS BLOB)), 0)" for n in OP_EVENT_FIELDS)
    + "), 0)"
)


@implements(
    "MOD-004.archive_hot_events",
    "COM-1229",
    "COM-844",
    "COM-1388",
    "COM-1400",
    "COM-1833",
    "COM-3111",
    storage_level=True,
)
def _archive_journal_events(
    project_path: str | Path, days: float = JOURNAL_HOT_DAYS
) -> int:
    """Move journal events older than ``days`` days (or beyond the byte bound) to ``runtime/journal_archive.db``.

    Rows are copied in small batches, each its own transaction that holds the
    writer lock for at most 100 ms; the lock is released between batches. It
    runs only at an idle point (no journal write in progress or queued) and
    waits for the lock like every other writer (busy_timeout never 0). The
    oldest rows go first; the newest event stays hot so ``MAX(seq)`` never
    moves backwards. A batch that held the lock over half of 100 ms halves the
    next one. The byte bound counts the ``journal_events`` rows only and never
    moves a row younger than ``JOURNAL_HOT_MIN_HOURS``: still over the bound
    at that floor, the archive stops and journals ``journal/archive-floor``.
    Returns the number moved.







    """
    live = db_path(project_path)
    if not live.is_file() or not journal_writes_quiet(project_path):
        return 0
    from src.journal import continuity
    from src.utils.timeutil import _iso

    now = datetime.now(UTC)
    floor = _iso(now - timedelta(hours=JOURNAL_HOT_MIN_HOURS))
    cutoff = min(_iso(now - timedelta(days=days)), floor)
    conn = open_journal_connection(live)
    moved = 0
    floor_hit = False
    try:
        # Measured outside any write transaction, then kept by subtracting what moves.
        governed = _hot_bytes(conn)
        conn.execute(
            "ATTACH DATABASE ? AS jarch", [str(live.with_name("journal_archive.db"))]
        )
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS jarch.journal_events ("
                "seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, data TEXT NOT NULL)"
            )
            # Readers' time-window fallback walks this index (COM-1402).
            conn.execute(
                "CREATE INDEX IF NOT EXISTS jarch.journal_events_ts ON journal_events (ts)"
            )
            conn.execute(
                _KIND_INDEX_SQL.replace(
                    "EXISTS journal_events_kind", "EXISTS jarch.journal_events_kind"
                )
            )
            conn.execute(
                _ACCOUNT_CALLS_INDEX_SQL.replace(
                    "EXISTS journal_events_account_calls",
                    "EXISTS jarch.journal_events_account_calls",
                )
            )
            from src.journal.created_events import CREATED_INDEX_SQL

            conn.execute(
                CREATED_INDEX_SQL.replace(
                    "EXISTS journal_events_created",
                    "EXISTS jarch.journal_events_created",
                )
            )
            limit = ARCHIVE_BATCH_ROWS
            while journal_writes_quiet(project_path):
                over = governed > JOURNAL_HOT_MAX_BYTES
                began = time.monotonic()
                with continuity._marker_lock(project_path):
                    n, size = _move_journal_rows(
                        conn, project_path, floor if over else cutoff, limit
                    )
                held = time.monotonic() - began
                moved += n
                governed -= size
                if n < limit:
                    # Over the bound with nothing older than the floor left: stop there.
                    floor_hit = over and governed > JOURNAL_HOT_MAX_BYTES
                    break
                if (
                    held > ARCHIVE_BATCH_MAX_S / 2
                ):  # keep the next batch well under 100 ms
                    limit = max(1, limit // 2)
                time.sleep(0)  # lock released: a waiting writer goes first
        finally:
            conn.execute("DETACH DATABASE jarch")
        rows_left = conn.execute("SELECT COUNT(*) FROM main.journal_events").fetchone()[
            0
        ]
    except sqlite3.Error as exc:
        report_error_once("archive_journal_events", exc)
        floor_hit = False
    finally:
        _rearm_busy(conn)
    if floor_hit:
        _journal_archive_floor(project_path, rows_left, governed)
    try:
        rollover_monthly_archives(project_path, targets=("journal_archive",))
    except Exception as exc:
        report_error_once("rollover_monthly_archives", exc)
    return moved


def _journal_archive_floor(
    project_path: str | Path, rows_left: int, governed: int
) -> None:
    """Journal one ``journal/archive-floor {rows_left, bytes}`` event (COM-1400)."""
    from src.journal.writer import JournalWriter

    try:
        JournalWriter(project_path).append(
            "journal/archive-floor",
            {
                "rows_left": rows_left,
                "bytes": governed,
                "floor_hours": JOURNAL_HOT_MIN_HOURS,
            },
        )
    except Exception as exc:  # the archive itself already finished
        report_error_once("journal_archive_floor", exc)


def _hot_bytes(conn: sqlite3.Connection) -> int:
    """Data bytes of the live ``journal_events`` rows, nothing else in the file (COM-1388)."""
    return conn.execute(
        f"SELECT {_JOURNAL_ROW_BYTES} FROM main.journal_events"
    ).fetchone()[0]


def _op_hot_bytes(conn: sqlite3.Connection) -> int:
    """Data bytes of the live ``op_events`` rows (COM-1388)."""
    return conn.execute(f"SELECT {_OP_ROW_BYTES} FROM main.op_events").fetchone()[0]


@implements(
    "COM-1229",
    "COM-1388",
    "COM-1400",
    "COM-2383",
    note="relative, so a pending record_write stays in step.",
)
def _move_journal_rows(
    conn: sqlite3.Connection, project_path: str | Path, cutoff: str, limit: int
) -> tuple[int, int]:
    """Copy-and-delete one batch of the oldest journal rows older than ``cutoff`` in one short transaction.

    The caller passes the day cutoff, or the 24 h floor while over the byte
    bound. The marker keeps ``last_seq`` and drops ``count`` by the rows moved,
    never above the rows left (COM-603). A row committed by a writer whose
    ``record_write`` is still waiting for the marker lock is not yet in the
    marker: counting it here as well would leave the marker one past the store
    once that ``record_write`` lands, and every writer would be refused.
    Returns ``(rows moved, their data bytes)``.





    """
    from src.journal import continuity

    if (
        conn.execute(
            "SELECT 1 FROM main.journal_events WHERE ts < ? LIMIT 1", [cutoff]
        ).fetchone()
        is None
    ):
        return 0, 0

    conn.execute("BEGIN IMMEDIATE")
    try:
        (max_seq,) = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM main.journal_events"
        ).fetchone()
        candidates = [
            row[0]
            for row in conn.execute(
                "SELECT seq FROM main.journal_events WHERE ts < ? "
                "ORDER BY ts, seq LIMIT ?",
                [cutoff, int(limit) + 1],
            ).fetchall()
        ]
        batch_seqs = [seq for seq in candidates if seq < max_seq][: int(limit)]
        if not batch_seqs:
            conn.execute("COMMIT")
            return 0, 0
        placeholders = ",".join("?" for _ in batch_seqs)
        size = conn.execute(
            f"SELECT {_JOURNAL_ROW_BYTES} FROM main.journal_events WHERE seq IN ({placeholders})",
            batch_seqs,
        ).fetchone()[0]
        conn.execute(
            "INSERT OR IGNORE INTO jarch.journal_events (seq, ts, data) "
            f"SELECT seq, ts, data FROM main.journal_events WHERE seq IN ({placeholders})",
            batch_seqs,
        )
        moved = conn.execute(
            f"DELETE FROM main.journal_events WHERE seq IN ({placeholders})",
            batch_seqs,
        ).rowcount
        prev = continuity._read_marker_state(project_path)
        if moved and prev is not None:
            left = conn.execute("SELECT COUNT(*) FROM main.journal_events").fetchone()[
                0
            ]

            count = max(0, min(prev["count"] - moved, left))
            continuity._write_marker(
                project_path, count, prev["last_seq"], prev["counted_to"]
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return moved, size


@implements("COM-1388")
def _move_op_rows(
    conn: sqlite3.Connection, cutoff: str | None, limit: int
) -> tuple[int, int]:
    """Copy-and-delete one batch of the oldest op events in one short transaction.

    A row is eligible when older than ``cutoff``; ``None`` (over the byte
    bound) makes every row eligible, oldest first. Returns ``(rows moved,
    their data bytes)``.


    """
    if (
        cutoff is not None
        and conn.execute(
            "SELECT 1 FROM main.op_events WHERE ts < ? LIMIT 1", [cutoff]
        ).fetchone()
        is None
    ):
        return 0, 0

    cols = ", ".join(("seq", *OP_EVENT_FIELDS))
    conn.execute("BEGIN IMMEDIATE")
    try:
        if cutoff is None:
            batch_sql = "SELECT seq FROM main.op_events ORDER BY seq LIMIT ?"
            batch_args: list[Any] = [int(limit)]
        else:
            batch_sql = (
                "SELECT seq FROM main.op_events WHERE ts < ? ORDER BY ts, seq LIMIT ?"
            )
            batch_args = [cutoff, int(limit)]
        batch_seqs = [row[0] for row in conn.execute(batch_sql, batch_args).fetchall()]
        if not batch_seqs:
            conn.execute("COMMIT")
            return 0, 0
        placeholders = ",".join("?" for _ in batch_seqs)
        size = conn.execute(
            f"SELECT {_OP_ROW_BYTES} FROM main.op_events WHERE seq IN ({placeholders})",
            batch_seqs,
        ).fetchone()[0]
        conn.execute(
            f"INSERT OR IGNORE INTO arch.op_events ({cols}) "
            f"SELECT {cols} FROM main.op_events WHERE seq IN ({placeholders})",
            batch_seqs,
        )
        moved = conn.execute(
            f"DELETE FROM main.op_events WHERE seq IN ({placeholders})", batch_seqs
        ).rowcount
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return moved, size


ORIGIN_LIVE = "live"

_ROLLUP_DDL = (
    "CREATE TABLE IF NOT EXISTS op_daily_rollup (day TEXT NOT NULL, "
    "element_id TEXT NOT NULL, operation TEXT NOT NULL, runs INTEGER NOT NULL, "
    "ok INTEGER NOT NULL, empty INTEGER NOT NULL, refused INTEGER NOT NULL, "
    "error INTEGER NOT NULL, duration_ms REAL NOT NULL, first_ts TEXT NOT NULL, "
    "last_ts TEXT NOT NULL, "
    "last_outcome TEXT, PRIMARY KEY (day, element_id, operation))"
)


def _parse_iso_ts(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@implements("COM-2424", "COM-2424.roll_up_op_events")
def rollup_op_events(
    conn: sqlite3.Connection, hot_hours: float = HOT_EVENT_HOURS
) -> int:
    """Fold live op events per (day, element, operation) into ``op_daily_rollup``.

    Only rows whose origin is live count; a day is re-folded from the hot rows
    still present, so the call is idempotent. A day past the retention derived
    from the operation's observed run interval and the hot window is deleted
    (:func:`rollup_retention_days`); operations with a single observed run have
    no interval yet and are kept until a second run is observed.
    Returns the number of day rows written.
    """
    conn.execute(_ROLLUP_DDL)
    have_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(op_daily_rollup)").fetchall()
    }
    if "first_ts" not in have_cols:
        conn.execute(
            "ALTER TABLE op_daily_rollup ADD COLUMN first_ts TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            "UPDATE op_daily_rollup SET first_ts = last_ts WHERE first_ts = ''"
        )
    written = conn.execute(
        "INSERT OR REPLACE INTO op_daily_rollup ("
        "day, element_id, operation, runs, ok, empty, refused, error, "
        "duration_ms, first_ts, last_ts, last_outcome"
        ") SELECT substr(ts, 1, 10), element_id, "
        "operation, COUNT(*), SUM(outcome = 'ok'), SUM(outcome = 'empty'), "
        "SUM(outcome = 'refused'), SUM(outcome = 'error'), "
        "COALESCE(SUM(duration_ms), 0), MIN(ts), MAX(ts), "
        "outcome "  # bare column: SQLite takes it from the MAX(ts) row
        "FROM op_events WHERE origin = ? AND outcome IS NOT NULL "
        "AND operation IS NOT NULL GROUP BY substr(ts, 1, 10), element_id, operation",
        [ORIGIN_LIVE],
    ).rowcount
    for (element_id, operation), retain in rollup_retention_days(
        conn, hot_hours=hot_hours
    ).items():
        if retain is None:
            continue
        conn.execute(
            "DELETE FROM op_daily_rollup WHERE element_id = ? AND operation = ? "
            "AND day < date('now', ?)",
            [element_id, operation, f"-{retain} days"],
        )
    conn.commit()
    return written


@implements("COM-2424")
def rollup_retention_days(
    conn: sqlite3.Connection, hot_hours: float = HOT_EVENT_HOURS
) -> dict[tuple[str, str], int | None]:
    """Days to keep each operation's rollup rows, from its observed run interval.

    For each ``(element_id, operation)`` with at least two observed runs, the
    mean interval between runs is computed from ``MIN(first_ts)``,
    ``MAX(last_ts)``, and ``SUM(runs)``. Retention is derived from that
    interval and the hot window (``hot_hours``) with no fixed retention
    constants, and always exceeds both. A single-run operation has no observed
    interval yet and maps to ``None`` so its rollup is kept until a second run
    is observed.
    """
    hot_days = hot_hours / 24.0
    out: dict[tuple[str, str], int | None] = {}
    for element_id, operation, total_runs, first_ts, last_ts in conn.execute(
        "SELECT element_id, operation, SUM(runs), MIN(first_ts), MAX(last_ts) "
        "FROM op_daily_rollup GROUP BY element_id, operation"
    ).fetchall():
        if not total_runs or total_runs < 2:
            out[(element_id, operation)] = None
            continue
        span_days = max(
            0.0,
            (_parse_iso_ts(last_ts) - _parse_iso_ts(first_ts)).total_seconds()
            / 86400.0,
        )
        interval_days = span_days / (total_runs - 1)
        out[(element_id, operation)] = math.ceil(2 * max(hot_days, interval_days))
    return out


@implements("COM-2426", "COM-2426.query_element_ran", "COM-1058", "MOD-005", "COM-2423")
def element_ran_since(
    project_path: str | Path,
    element_id: str,
    since: str,
    operation: str | None = None,
    build_revision: str | None = None,
) -> dict[str, Any]:
    """Whether ``element_id`` ran since ``since`` (ISO ts), and with what outcome.

    One answer over both stores: live operation events (origin live; the hot
    rows, then the daily rollup for older days) and live journal events that name
    the element. Returns ``{"ran", "last_ts", "outcome", "source"}``; the newest
    evidence wins. Model edits, test runs and verification copies never count.
    With ``build_revision`` only operation events stamped with that build count
    (the daily rollup keeps no build, so it is not read); the project's own
    store is the only one read (COM-1058).




    """
    found: dict[str, Any] = {
        "ran": False,
        "last_ts": None,
        "outcome": None,
        "source": None,
    }

    def consider(ts: str | None, outcome: str | None, source: str) -> None:
        if ts and (found["last_ts"] is None or ts > found["last_ts"]):
            found.update(ran=True, last_ts=ts, outcome=outcome, source=source)

    op_args: list[Any] = [element_id, since, ORIGIN_LIVE]
    op_filter = ""
    if operation:
        op_filter = " AND operation = ?"
        op_args.append(operation)
    if build_revision:
        op_filter += " AND json_extract(payload, '$.build_revision') = ?"
        op_args.append(build_revision)
    conn = connect_op_store(project_path, create=False)
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT ts, outcome FROM op_events WHERE element_id = ? AND ts >= ? "
                f"AND origin = ?{op_filter} ORDER BY seq DESC LIMIT 1",
                op_args,
            ).fetchone()
            if row:
                consider(row[0], row[1], "op_events")
            has = (
                not build_revision
                and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'op_daily_rollup'"
                ).fetchone()
            )
            if has:
                row = conn.execute(
                    "SELECT last_ts, last_outcome FROM op_daily_rollup WHERE "
                    f"element_id = ? AND last_ts >= ?{op_filter} "
                    "ORDER BY last_ts DESC LIMIT 1",
                    [element_id, since, *op_args[3:]],
                ).fetchone()
                if row:
                    consider(row[0], row[1], "op_daily_rollup")
        finally:
            conn.close()
    if operation is None and db_path(project_path).is_file():
        jconn = sqlite3.connect(f"file:{db_path(project_path)}?mode=ro", uri=True)
        try:
            row = jconn.execute(
                "SELECT ts, data FROM journal_events WHERE ts >= ? "
                "AND json_extract(data, '$.payload.origin') = ? AND EXISTS "
                "(SELECT 1 FROM json_each(data, '$.elements') WHERE value = ?) "
                "ORDER BY seq DESC LIMIT 1",
                [since, ORIGIN_LIVE, element_id],
            ).fetchone()
            if row:
                consider(row[0], json.loads(row[1]).get("kind"), "journal")
        finally:
            jconn.close()
    return found


@implements("COM-2561", "COM-2561.count_released_build_events")
def count_released_build_events(
    project_path: str | Path,
    since: str,
    element_id: str | None = None,
    operation: str | None = None,
    released_revision: str | None = None,
    max_failure_ratio: float = 0.0,
) -> dict[str, Any]:
    """Runs and failures of an operation since ``since``, released build and live project only.

    Counted are live operation events (origin live) stamped with the released
    build revision (``released_revision``, else ``SPEC_EDITOR_RELEASED_REVISION``)
    whose payload names no project or this project. Events of another build, of a
    test run and of a temporary or test project are ignored. Returns
    ``{"runs", "failed", "ratio", "no_data", "alarm"}``; with no counted event (or
    no known released build) ``no_data`` is True and ``alarm`` False; otherwise
    ``alarm`` is ``failed / runs > max_failure_ratio``.
    """
    released = (
        released_revision or os.environ.get("SPEC_EDITOR_RELEASED_REVISION", "")
    ).strip()
    result: dict[str, Any] = {
        "runs": 0,
        "failed": 0,
        "ratio": None,
        "no_data": True,
        "alarm": False,
    }
    if not released:
        return result
    try:
        from src.config.project_identity import load_project_identity

        key = load_project_identity(Path(project_path), store_id=False).key
    except Exception:
        key = str(Path(project_path).resolve())
    sql = (
        "SELECT COUNT(*), COALESCE(SUM(outcome = 'error'), 0) FROM op_events "
        "WHERE ts >= ? AND origin = ? AND outcome IS NOT NULL "
        "AND json_extract(payload, '$.build_revision') = ? "
        "AND COALESCE(json_extract(payload, '$.project'), ?) = ?"
    )
    args: list[Any] = [since, ORIGIN_LIVE, released, key, key]
    if element_id:
        sql += " AND element_id = ?"
        args.append(element_id)
    if operation:
        sql += " AND operation = ?"
        args.append(operation)
    conn = connect_op_store(project_path, create=False)
    if conn is None:
        return result
    try:
        runs, failed = conn.execute(sql, args).fetchone()
    finally:
        conn.close()
    if runs:
        ratio = failed / runs
        result.update(
            runs=runs,
            failed=failed,
            ratio=ratio,
            no_data=False,
            alarm=ratio > max_failure_ratio,
        )
    return result


@implements(
    "COM-1388",
    "COM-1400",
    "COM-842",
    "COM-944",
    "COM-1058",
    "COM-1062",
    "COM-3111",
    "MOD-004.archive_hot_events",
)
def archive_hot_events(project_path: str | Path, hours: float = HOT_EVENT_HOURS) -> int:
    """Move op events older than ``hours`` hours from ``op_events.db`` to ``runtime/events_archive.db``.

    Journal events older than 3 days (``JOURNAL_HOT_DAYS``) move from
    ``events.db`` to ``runtime/journal_archive.db`` in the same run.
    Rows move in small batches, each one transaction holding the writer lock
    for at most 100 ms, oldest first; past the byte bound (each archive counts
    only the bytes of its own rows) the oldest rows go too, journal rows never
    younger than ``JOURNAL_HOT_MIN_HOURS``. It runs only at an idle point. The first run, which creates the
    archive file, ends with VACUUM of the live store; a run ends with
    ``PRAGMA wal_checkpoint(TRUNCATE)`` when it is at an idle point.
    Returns the number of op events moved.








    """
    _archive_journal_events(project_path)
    live = op_db_path(project_path)
    if not live.is_file():
        _mark_archive_run(project_path)
        return 0
    archive = live.with_name("events_archive.db")
    first_run = not archive.exists()
    cutoff = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    conn = connect_op_store(project_path)
    assert conn is not None
    try:
        conn.execute("ATTACH DATABASE ? AS arch", [str(archive)])
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS arch.op_events (seq INTEGER PRIMARY KEY, "
                + ", ".join(f"{n} {t}" for n, t in OP_EVENT_COLUMNS)
                + ")"
            )
            have = {r[1] for r in conn.execute("PRAGMA arch.table_info(op_events)")}
            for name, decl in OP_EVENT_COLUMNS:
                if name not in have:
                    conn.execute(
                        f"ALTER TABLE arch.op_events ADD COLUMN {name} "
                        f"{decl.replace(' NOT NULL', '')}"
                    )
            if hours == HOT_EVENT_HOURS:
                rollup_op_events(conn)  # COM-2424: daily counts outlive the hot rows
            else:
                rollup_op_events(
                    conn, hot_hours=hours
                )  # COM-2424: daily counts outlive the hot rows
            moved, limit = 0, ARCHIVE_BATCH_ROWS
            governed = _op_hot_bytes(conn)  # measured outside any write transaction
            while journal_writes_quiet(project_path):
                began = time.monotonic()
                over = governed > HOT_STORE_MAX_BYTES
                n, size = _move_op_rows(conn, None if over else cutoff, limit)
                held = time.monotonic() - began
                moved += n
                governed -= size
                if n < limit:
                    break
                if (
                    held > ARCHIVE_BATCH_MAX_S / 2
                ):  # keep the next batch well under 100 ms
                    limit = max(1, limit // 2)
                time.sleep(0)  # lock released: a waiting writer goes first
        finally:
            if conn.in_transaction:
                conn.rollback()
            conn.execute("DETACH DATABASE arch")
        if first_run:
            conn.execute("VACUUM")
        try:
            rollover_monthly_archives(project_path, targets=("events_archive",))
        except Exception as exc:
            report_error_once("rollover_monthly_archives", exc)
        _mark_archive_run(project_path)
        return moved
    finally:
        try:
            if journal_writes_quiet(
                project_path
            ):  # the checkpoint waits for an idle point
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()


def _month_index(month: str) -> int:
    year, mon = int(month[:4]), int(month[5:7])
    return year * 12 + (mon - 1)


def _next_month(month: str) -> str:
    idx = _month_index(month) + 1
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _month_is_expired(month: str, current_month: str, retention_months: int) -> bool:
    return _month_index(month) < _month_index(current_month) - retention_months


def monthly_archive_path(
    project_path: str | Path,
    stem: str,
    month: str,
    *,
    compressed: bool = True,
) -> Path:
    """Path of a monthly archive file (``<stem>-YYYY-MM.db[.zst]``) in ``runtime/``."""
    base = (
        db_path(project_path).parent
        if stem == "journal_archive"
        else op_db_path(project_path).parent
    )
    suffix = ".db.zst" if compressed else ".db"
    return base / f"{stem}-{month}{suffix}"


def list_monthly_archives(
    project_path: str | Path, stem: str = "journal_archive"
) -> list[tuple[str, Path]]:
    """Sorted ``(YYYY-MM, path)`` list of monthly archive files for ``stem``."""
    base = (
        db_path(project_path).parent
        if stem == "journal_archive"
        else op_db_path(project_path).parent
    )
    if not base.is_dir():
        return []
    prefix = f"{stem}-"
    found: list[tuple[str, Path]] = []
    for path in base.iterdir():
        name = path.name
        if not name.startswith(prefix):
            continue
        if name.endswith(".db.zst"):
            month = name[len(prefix) : -len(".db.zst")]
        elif name.endswith(".db"):
            month = name[len(prefix) : -len(".db")]
        else:
            continue
        if _ARCHIVE_MONTH_RE.match(month):
            found.append((month, path))
    found.sort(key=lambda item: (item[0], item[1].name))
    return found


@implements("COM-3111")
def archive_retention_months(project_path: str | Path) -> int | None:
    """Optional closed-month archive retention in months from local settings (``None`` = unlimited)."""
    from src.config.settings_model import (
        ARCHIVE_RETENTION_MONTHS_SETTING,
        read_setting_origin,
    )

    raw = read_setting_origin(project_path, ARCHIVE_RETENTION_MONTHS_SETTING)["value"]
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return None
    try:
        months = int(raw)
    except (TypeError, ValueError):
        return None
    return months if months >= 1 else None


def _compress_zstd(src: Path, dst: Path, *, level: int = ARCHIVE_ZSTD_LEVEL) -> None:
    tmp = dst.with_name(f".{dst.name}.{uuid.uuid4().hex}.tmp")
    try:
        if _zstd is not None:
            with src.open("rb") as fin, _zstd.open(tmp, "wb", level=level) as fout:
                while True:
                    chunk = fin.read(_ARCHIVE_CHUNK_BYTES)
                    if not chunk:
                        break
                    fout.write(chunk)
        else:
            try:
                import zstandard
            except ModuleNotFoundError:
                import subprocess

                subprocess.run(
                    ["zstd", f"-{level}", "-f", "-q", "-o", str(tmp), str(src)],
                    check=True,
                )
            else:
                cctx = zstandard.ZstdCompressor(level=level)
                with src.open("rb") as fin, tmp.open("wb") as fout:
                    cctx.copy_stream(fin, fout, read_size=_ARCHIVE_CHUNK_BYTES)
        os.replace(tmp, dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _decompress_zstd(src: Path, dst: Path) -> None:
    if _zstd is not None:
        with _zstd.open(src, "rb") as fin, dst.open("wb") as fout:
            while True:
                chunk = fin.read(_ARCHIVE_CHUNK_BYTES)
                if not chunk:
                    break
                fout.write(chunk)
        return
    try:
        import zstandard
    except ModuleNotFoundError:
        import subprocess

        subprocess.run(["zstd", "-d", "-f", "-q", "-o", str(dst), str(src)], check=True)
    else:
        dctx = zstandard.ZstdDecompressor()
        with src.open("rb") as fin, dst.open("wb") as fout:
            dctx.copy_stream(fin, fout, read_size=_ARCHIVE_CHUNK_BYTES)


def _unlink_sqlite_with_sidecars(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _ensure_monthly_journal_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS journal_events ("
        "seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, data TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS journal_events_ts ON journal_events (ts)")
    conn.execute(_KIND_INDEX_SQL)
    conn.execute(_ACCOUNT_CALLS_INDEX_SQL)
    from src.journal.created_events import CREATED_INDEX_SQL

    conn.execute(CREATED_INDEX_SQL)


def _ensure_monthly_op_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS op_events (seq INTEGER PRIMARY KEY, "
        + ", ".join(f"{n} {t}" for n, t in OP_EVENT_COLUMNS)
        + ")"
    )
    have = {r[1] for r in conn.execute("PRAGMA table_info(op_events)")}
    for name, decl in OP_EVENT_COLUMNS:
        if name not in have:
            conn.execute(
                f"ALTER TABLE op_events ADD COLUMN {name} "
                f"{decl.replace(' NOT NULL', '')}"
            )


def _extract_closed_month(
    archive_path: Path, stem: str, month: str, *, level: int
) -> None:
    zst_path = archive_path.with_name(f"{stem}-{month}.db.zst")
    tmp_db = archive_path.with_name(f".{stem}-{month}.{uuid.uuid4().hex}.tmp.db")
    start = f"{month}-01"
    end = f"{_next_month(month)}-01"
    try:
        if zst_path.is_file():
            _decompress_zstd(zst_path, tmp_db)
        with closing(sqlite3.connect(tmp_db, timeout=_BUSY_TIMEOUT_S)) as out:
            if stem == "journal_archive":
                _ensure_monthly_journal_schema(out)
            else:
                _ensure_monthly_op_schema(out)
            out.execute("ATTACH DATABASE ? AS src", [str(archive_path)])
            try:
                if stem == "journal_archive":
                    out.execute(
                        "INSERT OR IGNORE INTO main.journal_events (seq, ts, data) "
                        "SELECT seq, ts, data FROM src.journal_events "
                        "WHERE ts >= ? AND ts < ?",
                        [start, end],
                    )
                else:
                    src_cols = [
                        r[1] for r in out.execute("PRAGMA src.table_info(op_events)")
                    ]
                    valid = {"seq", *OP_EVENT_FIELDS}
                    cols = [c for c in src_cols if c in valid]
                    col_list = ", ".join(cols)
                    out.execute(
                        f"INSERT OR IGNORE INTO main.op_events ({col_list}) "
                        f"SELECT {col_list} FROM src.op_events "
                        "WHERE ts >= ? AND ts < ?",
                        [start, end],
                    )
                out.commit()
            finally:
                out.execute("DETACH DATABASE src")
        _compress_zstd(tmp_db, zst_path, level=level)
    finally:
        _unlink_sqlite_with_sidecars(tmp_db)


def _rollover_single_archive(
    project_path: str | Path,
    stem: str,
    current_month: str,
    *,
    level: int,
    retention_months: int | None,
) -> tuple[list[str], list[str]]:
    archive_path = (
        db_path(project_path).with_name("journal_archive.db")
        if stem == "journal_archive"
        else op_db_path(project_path).with_name("events_archive.db")
    )
    table = "journal_events" if stem == "journal_archive" else "op_events"
    rolled: set[str] = set()
    pruned: set[str] = set()

    if archive_path.is_file():
        with closing(sqlite3.connect(archive_path, timeout=_BUSY_TIMEOUT_S)) as conn:
            has_table = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    [table],
                ).fetchone()
                is not None
            )
            if has_table:
                rows = conn.execute(
                    f"SELECT DISTINCT substr(ts, 1, 7) FROM {table} "
                    "WHERE ts >= '0001-01-01' AND ts < ? ORDER BY 1",
                    [f"{current_month}-01"],
                ).fetchall()
                closed_months = [
                    r[0]
                    for r in rows
                    if isinstance(r[0], str)
                    and _ARCHIVE_MONTH_RE.match(r[0])
                    and r[0] < current_month
                ]
                deleted_any = False
                for month in closed_months:
                    start = f"{month}-01"
                    end = f"{_next_month(month)}-01"
                    if retention_months is not None and _month_is_expired(
                        month, current_month, retention_months
                    ):
                        pruned.add(month)
                    else:
                        _extract_closed_month(archive_path, stem, month, level=level)
                        rolled.add(month)
                    conn.execute(
                        f"DELETE FROM {table} WHERE ts >= ? AND ts < ?",
                        [start, end],
                    )
                    conn.commit()
                    deleted_any = True
                if deleted_any:
                    conn.execute("VACUUM")

    # Compress any stray uncompressed closed-month .db files and enforce retention.
    for month, path in list_monthly_archives(project_path, stem):
        if month >= current_month:
            continue
        if retention_months is not None and _month_is_expired(
            month, current_month, retention_months
        ):
            _unlink_sqlite_with_sidecars(path)
            pruned.add(month)
        elif path.name.endswith(".db"):
            zst_path = path.with_name(f"{stem}-{month}.db.zst")
            _compress_zstd(path, zst_path, level=level)
            _unlink_sqlite_with_sidecars(path)
            rolled.add(month)

    return sorted(rolled), sorted(pruned)


@implements("COM-3111", "COM-3111.rollover_monthly_archives")
def rollover_monthly_archives(
    project_path: str | Path,
    *,
    now: datetime | None = None,
    level: int = ARCHIVE_ZSTD_LEVEL,
    retention_months: int | None | object = _UNSET,
    targets: tuple[str, ...] = _ARCHIVE_STEMS,
) -> dict[str, Any]:
    """Roll journal and operation-event archives over by calendar month.

    Closed calendar months (strictly before ``now``'s ``YYYY-MM``) are split
    into standalone monthly SQLite archives and compressed with zstd (level 19
    by default) as ``<stem>-YYYY-MM.db.zst``. Closed months are kept
    indefinitely by default; when ``journal.archive.retention_months`` is set
    in local configuration (or passed via ``retention_months``), closed months
    older than that many months are pruned.
    """
    current_dt = datetime.now(UTC) if now is None else now
    current_month = current_dt.strftime("%Y-%m")
    retention: int | None = (
        archive_retention_months(project_path)
        if retention_months is _UNSET
        else retention_months  # type: ignore[assignment]
    )
    rolled_map: dict[str, list[str]] = {}
    pruned_map: dict[str, list[str]] = {}
    for stem in targets:
        rolled, pruned = _rollover_single_archive(
            project_path,
            stem,
            current_month,
            level=level,
            retention_months=retention,
        )
        rolled_map[stem] = rolled
        pruned_map[stem] = pruned
    return {
        "current_month": current_month,
        "level": level,
        "retention_months": retention,
        "rolled": rolled_map,
        "pruned": pruned_map,
    }


def archive_marker_path(project_path: str | Path) -> Path:
    """File whose mtime is the end of the last archive move (COM-1062)."""
    return op_db_path(project_path).with_name("events_archive.last_run")


def _mark_archive_run(project_path: str | Path) -> None:
    marker = archive_marker_path(project_path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    os.utime(marker)


@implements("COM-1062", "COM-1062.report_overdue_archive")
def archive_last_run(project_path: str | Path) -> float | None:
    """Epoch seconds of the last finished archive move, or None when it never ran."""
    try:
        return archive_marker_path(project_path).stat().st_mtime
    except OSError:
        return None


@implements("COM-944", "COM-1058", "COM-1062")
def run_hourly_archive(
    project_path: str | Path, interval_s: float = ARCHIVE_PERIOD_S
) -> None:
    """Block forever, running :func:`archive_hot_events` every ``interval_s`` seconds."""
    while True:
        try:
            archive_hot_events(project_path)
        except Exception as exc:
            report_error_once("archive_hot_events", exc)
        time.sleep(interval_s)


_EMPTY_DEFAULTS = {"level": "info", "message": "", "host": "", "ts": "", "event": ""}


@implements("COM-842")
def migrate_op_events(project_path: str | Path) -> dict[str, int]:
    """Bring stored ``op_events`` rows to the unified schema, once, losing none.

    Columns the table predates are added; empty ``level`` becomes ``info``,
    empty ``message`` the event name, empty ``host`` the project's stand.
    Rows with an empty operation move with their ``seq`` to
    ``runtime/events_archive.db``. A re-run finds nothing to change.


    """
    path = op_db_path(project_path)
    if not path.is_file():
        return {"columns": 0, "populated": 0, "archived": 0}
    # Not connect(): its indexes need the columns this migration adds.
    conn = open_journal_connection(path)
    try:
        have = {r[1] for r in conn.execute("PRAGMA table_info(op_events)")}
        added = 0
        empty = (
            "operation" not in have
            or conn.execute(
                "SELECT COUNT(*) FROM op_events WHERE operation IS NULL OR operation = ''"
            ).fetchone()[0]
        )
        if empty:  # ATTACH cannot run inside a transaction
            archive = path.with_name("events_archive.db")
            conn.execute("ATTACH DATABASE ? AS arch", [str(archive)])
            attached = True
            conn.execute(
                "CREATE TABLE IF NOT EXISTS arch.op_events (seq INTEGER PRIMARY KEY, "
                + ", ".join(f"{n} {t}" for n, t in OP_EVENT_COLUMNS)
                + ")"
            )
        else:
            attached = False
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name, decl in OP_EVENT_COLUMNS:
                if name not in have:
                    default = _EMPTY_DEFAULTS.get(name)
                    ddl = decl if default is None else f"{decl} DEFAULT '{default}'"
                    conn.execute(f"ALTER TABLE op_events ADD COLUMN {name} {ddl}")
                    added += 1
            populated = conn.execute(
                "UPDATE op_events SET level = 'info' WHERE level IS NULL OR level = ''"
            ).rowcount
            populated += conn.execute(
                "UPDATE op_events SET message = event "
                "WHERE (message IS NULL OR message = '') AND event != ''"
            ).rowcount
            populated += conn.execute(
                "UPDATE op_events SET host = ? WHERE host IS NULL OR host = ''",
                [default_host(project_path)],
            ).rowcount
        except Exception:
            conn.execute("ROLLBACK")
            raise
        try:
            archived = 0
            if empty:
                cols = ", ".join(("seq", *OP_EVENT_FIELDS))
                where = "operation IS NULL OR operation = ''"
                conn.execute(
                    f"INSERT OR IGNORE INTO arch.op_events ({cols}) "
                    f"SELECT {cols} FROM main.op_events WHERE {where}"
                )
                archived = conn.execute(
                    f"DELETE FROM main.op_events WHERE {where}"
                ).rowcount
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if attached:
            conn.execute("DETACH DATABASE arch")
            attached = False
        conn.close()
        op_conn = connect_op_store(project_path)
        assert op_conn is not None
        op_conn.close()  # create the tables and indexes still missing
        return {"columns": added, "populated": populated, "archived": archived}
    finally:
        if "attached" in locals() and attached:
            if conn.in_transaction:
                conn.rollback()
            conn.execute("DETACH DATABASE arch")
        conn.close()


DEAD_OP_OBJECTS: tuple[str, ...] = ("op_events", "op_events_run", "op_events_element")


@implements("MOD-004", "COM-842", "COM-2740", "COM-2740.drop_dead_op_tables")
def drop_dead_op_tables(project_path: str | Path) -> list[str]:
    """Archive unarchived dead ``op_events`` rows, drop dead op objects, and compact ``runtime/events.db``.

    Operation events live in ``runtime/op_events.db`` (COM-1058); the copies in
    the journal store are dead. Any rows in ``events.db:op_events`` absent from
    ``runtime/events_archive.db`` are copied there before dropping ``op_events``,
    ``op_events_run`` and ``op_events_element``, and ``runtime/events.db`` is
    compacted. Returns the names dropped; a re-run finds none and changes nothing.
    """
    path = db_path(project_path)
    if not path.is_file():
        return []
    conn = open_journal_connection(path)
    attached = False
    try:
        found = {
            (kind, name)
            for kind, name in conn.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index') "
                f"AND name IN ({', '.join('?' * len(DEAD_OP_OBJECTS))})",
                DEAD_OP_OBJECTS,
            )
        }
        if not found:
            return []
        has_rows = ("table", "op_events") in found and conn.execute(
            "SELECT 1 FROM op_events LIMIT 1"
        ).fetchone() is not None
        insert_sql: str | None = None
        insert_params: list[Any] = []
        if has_rows:
            archive = path.with_name("events_archive.db")
            conn.execute("ATTACH DATABASE ? AS arch", [str(archive)])
            attached = True
            conn.execute(
                "CREATE TABLE IF NOT EXISTS arch.op_events (seq INTEGER PRIMARY KEY, "
                + ", ".join(f"{n} {t}" for n, t in OP_EVENT_COLUMNS)
                + ")"
            )
            arch_have = {
                r[1] for r in conn.execute("PRAGMA arch.table_info(op_events)")
            }
            for name, decl in OP_EVENT_COLUMNS:
                if name not in arch_have:
                    conn.execute(
                        f"ALTER TABLE arch.op_events ADD COLUMN {name} "
                        f"{decl.replace(' NOT NULL', '')}"
                    )
            src_cols = {r[1] for r in conn.execute("PRAGMA main.table_info(op_events)")}
            target_cols: list[str] = []
            select_exprs: list[str] = []
            if "seq" in src_cols:
                target_cols.append("seq")
                select_exprs.append("seq")
            for name, decl in OP_EVENT_COLUMNS:
                if name in src_cols:
                    target_cols.append(name)
                    if "NOT NULL" in decl:
                        select_exprs.append(f"COALESCE({name}, ?)")
                        insert_params.append(_EMPTY_DEFAULTS.get(name, ""))
                    else:
                        select_exprs.append(name)
                elif "NOT NULL" in decl:
                    target_cols.append(name)
                    select_exprs.append("?")
                    insert_params.append(_EMPTY_DEFAULTS.get(name, ""))
            insert_sql = (
                f"INSERT OR IGNORE INTO arch.op_events ({', '.join(target_cols)}) "
                f"SELECT {', '.join(select_exprs)} FROM main.op_events"
            )
        conn.execute("BEGIN IMMEDIATE")
        try:
            if insert_sql is not None:
                conn.execute(insert_sql, insert_params)
            for (
                name
            ) in DEAD_OP_OBJECTS:  # the indexes first: the table drop removes the rest
                if ("index", name) in found:
                    conn.execute(f'DROP INDEX IF EXISTS "{name}"')
                if ("table", name) in found:
                    conn.execute(f'DROP TABLE IF EXISTS "{name}"')
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if attached:
            conn.execute("DETACH DATABASE arch")
            attached = False
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return sorted({name for _, name in found})
    finally:
        if attached:
            if conn.in_transaction:
                conn.rollback()
            conn.execute("DETACH DATABASE arch")
        conn.close()


COMPACT_UNUSED_SHARE = 0.20  # chosen here; F3 observed 531 of 859 MB unused


@implements(
    "MOD-004",
    "COM-1062",
    "MOD-004.compact_at_start",
    "COM-2741",
    "COM-2741.compact_journal_at_start",
)
def compact_journal_at_start(project_path: str | Path) -> bool:
    """VACUUM ``runtime/events.db`` when its unused page share exceeds 20 percent.

    Called at server start, before the engine starts. Below the share nothing
    is done. Returns True when the store was compacted.
    """
    path = db_path(project_path)
    if not path.is_file():
        return False
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, isolation_level=None)
    try:
        total = conn.execute("PRAGMA page_count").fetchone()[0]
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
        if not total or free / total <= COMPACT_UNUSED_SHARE:
            return False
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return True
    finally:
        conn.close()


_error_reported = False

# Deferred delivery events this process queued for the writer, per project;
# load_events includes them until they are stored (COM-844).
_pending: dict[str, list[JournalEvent]] = {}


def _pending_key(project_path: str | Path) -> str:
    return str(Path(project_path).resolve())


# Event listeners notified on in-process store writes and pending appends (COM-2463).
_event_listeners: list[Callable[[str | Path, JournalEvent, bool], None]] = []


def register_event_listener(
    callback: Callable[[str | Path, JournalEvent, bool], None],
) -> None:
    """Register ``callback(project_path, event, stored)`` for journal writes."""
    if callback not in _event_listeners:
        _event_listeners.append(callback)


def _notify_event_listeners(
    project_path: str | Path, event: JournalEvent, *, stored: bool = True
) -> None:
    for cb in list(_event_listeners):
        try:
            cb(project_path, event, stored)
        except Exception:
            pass


@implements(
    "COM-844", "COM-2689", note="telemetry stays readable without delaying a read."
)
def add_pending(
    project_path: str | Path, event: JournalEvent, *, wait_on_read: bool = True
) -> None:
    """Make a queued (deferred) event readable by this process before it is stored."""
    with _pending_changed:
        _pending.setdefault(_pending_key(project_path), []).append(event)
        if wait_on_read:
            _pending_owner[id(event)] = threading.current_thread()
    _notify_event_listeners(project_path, event, stored=False)


def discard_pending(project_path: str | Path, event: JournalEvent) -> None:
    """Forget a deferred event once the writer has stored it (COM-844)."""
    with _pending_changed:
        events = _pending.get(_pending_key(project_path), [])
        events[:] = [e for e in events if e is not event]
        _pending_owner.pop(id(event), None)
        _pending_changed.notify_all()


# Thread that queued each pending event (by id), and the signal raised when one is stored.
_pending_owner: dict[int, threading.Thread] = {}
_pending_changed = threading.Condition()


@implements("COM-2689", "COM-897", note="wait for the calling thread's journal writes.")
def wait_for_own_events(project_path: str | Path, timeout: float | None = None) -> None:
    """

    Waits on a condition signalled by the writer, never polls on a timer, and
    Ignores telemetry and other threads' events. An explicit timeout raises
    instead of allowing a read to overtake its own queued writes.
    """
    me = threading.current_thread()
    key = _pending_key(project_path)

    def own_pending() -> bool:
        return any(_pending_owner.get(id(e)) == me for e in _pending.get(key, ()))

    with _pending_changed:
        if not _pending_changed.wait_for(lambda: not own_pending(), timeout):
            raise TimeoutError("own journal events have not been stored")


#: Journal write latency of this process: recent (monotonic end, seconds) samples
#: and the start of the write in flight (0.0 when none).
_write_samples: list[tuple[float, float]] = []
_write_started = [0.0]


@implements("COM-1058", "COM-1063")
def journal_write_latency() -> dict[str, float]:
    """Last/max journal write latency over the last hour and the age of a write still in flight."""
    now = time.monotonic()
    _write_samples[:] = [x for x in _write_samples if now - x[0] <= 3600]
    started = _write_started[0]
    return {
        "last_s": _write_samples[-1][1] if _write_samples else 0.0,
        "max_s": max((d for _, d in _write_samples), default=0.0),
        "in_flight_s": (now - started) if started else 0.0,
    }


@implements("COM-1008")
def journal_writes_quiet(project_path: str | Path) -> bool:
    """``True`` when no journal write is in progress or queued for the writer."""
    return not _write_started[0] and not _pending.get(_pending_key(project_path))


def spill_dir(project_path: str | Path) -> Path:
    return Path(project_path) / "runtime" / "journal_spill"


def spill_path(project_path: str | Path) -> Path:
    """This process's spill file ``runtime/journal_spill/<pid>.jsonl``."""
    return spill_dir(project_path) / f"{os.getpid()}.jsonl"


@implements("COM-844")
def spill_event(project_path: str | Path, event: JournalEvent) -> None:
    """Append ``event`` as one line to this process's spill file (store unreachable)."""
    path = spill_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if (
        "spill_id" not in event.payload
    ):  # the id drain uses to store the event once (COM-1146)
        event = event.model_copy(
            update={"payload": {**event.payload, "spill_id": uuid.uuid4().hex}}
        )
    with path.open("a", encoding="utf-8") as fh:
        fh.write(_dump(event) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    _spilled_ts.append(time.time())  # COM-1063


_draining = threading.local()


from src.utils.fs import pid_alive as _pid_alive  # noqa: E402


def owner_path(project_path: str | Path) -> Path:
    return Path(project_path) / "runtime" / "events.owner"


def journal_owner_pid(project_path: str | Path) -> int | None:
    """Pid of the live process owning the events.db writer, or None."""
    try:
        pid = int(owner_path(project_path).read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if _pid_alive(pid) else None


@implements("COM-1148")
def claim_journal_writer(project_path: str | Path) -> bool:
    """Become the single owner of the events.db writer; False if another live process owns it."""
    owner = journal_owner_pid(project_path)
    if owner is not None and owner != os.getpid():
        return False
    path = owner_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()))
    return True


@implements("COM-1410")
def run_housekeeping(
    project_path: str | Path, steps: Iterable[Callable[[], Any]]
) -> bool:
    """Run the journal housekeeping steps (archive, checkpoint, trim) in the store owner only.

    Any other process journals one ``housekeeping/skipped`` event and runs nothing.
    Returns True when the steps ran.


    """
    if journal_owner_pid(project_path) == os.getpid():
        for step in steps:
            step()
        return True
    from src.tracing import emit_op_event

    emit_op_event(
        "housekeeping/skipped",
        "info",
        "housekeeping/skipped",
        {
            "copy": process_role(),
            "pid": os.getpid(),
            "reason": "another process owns the store",
        },
        project_path=str(project_path),
        element_id="COM-1410",
        delivery=True,
        operation="run_housekeeping",
        outcome="empty",
    )
    return False


@implements("COM-1148")
def take_store_ownership(project_path: str | Path) -> None:
    """Re-take ``runtime/events.owner`` for this process, whoever held it before.

    Called by the blue control server at start-up (it is the store owner).


    """
    path = owner_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()))


def process_role() -> str:
    """Copy label of this process: blue, green:<revision12>, loop or tool."""
    if os.environ.get("SPEC_EDITOR_COPY") == "green":
        revision = os.environ.get("SPEC_EDITOR_REVISION", "")[:12]
        return f"green:{revision}" if revision else "green"
    role = os.environ.get("SPEC_EDITOR_ROLE", "")
    return role if role in ("loop", "tool") else "blue"


def stamp_copy(event: JournalEvent) -> JournalEvent:
    """Tag ``event`` with ``payload["copy"]`` derived from the process role."""
    if "copy" in event.payload:
        return event
    return event.model_copy(
        update={"payload": {**event.payload, "copy": process_role()}}
    )


def _blob_stored(project_path: str | Path, sha: object) -> bool:
    """Whether ``sha`` is a version blob of this project's ``journal/blobs`` (COM-524)."""
    if not sha or not isinstance(sha, str):
        return False
    from src.storage.content_store import ContentStore

    return ContentStore(project_path, subdir="blobs").exists(sha)


@implements("MOD-004.guard_journal_owner", "COM-1595", "COM-2523", storage_level=True)
def guard_journal_owner(
    project_path: str | Path, event: JournalEvent
) -> JournalEvent | None:
    """Stamp the writer identity on ``event`` and keep non-owner writes out of the version history.

    The record carries ``payload["writer_id"]`` = project key, copy, pid and build
    revision; an identity already on it (a spilled record) is kept. An
    ``element/changed`` of a non-owner writer (copy not blue, or a version blob
    not stored under this project's ``journal/blobs``) is marked ``foreign`` so
    it is metadata only. Returns ``None`` when the record's writer belongs to
    another project: that record is refused.




    """
    from src.tracing import stamp_build_revision

    event = stamp_copy(event)
    writer = event.payload.get("writer_id")
    if not isinstance(writer, dict):
        try:
            from src.config.project_identity import load_project_identity

            key = load_project_identity(Path(project_path), store_id=False).key
        except Exception:
            key = str(Path(project_path).resolve())
        writer = {
            "project": key,
            "copy": event.payload["copy"],
            "pid": os.getpid(),
            "revision": stamp_build_revision(),
        }
        event = event.model_copy(
            update={
                "payload": {
                    **event.payload,
                    "writer_id": writer,
                    "build_revision": writer["revision"],
                }
            }
        )
    elif writer.get("project") not in (
        None,
        event.payload.get("project"),
    ) and event.payload.get("project"):
        return None
    if event.kind == "element/changed" and not event.payload.get("foreign"):
        changes = event.payload.get("changes")
        changes = changes if isinstance(changes, list) else [event.payload]
        # A deletion stores its pre-delete text and has no after_hash.
        if (
            event.payload["copy"] != "blue"
            or not changes
            or any(
                not _blob_stored(
                    project_path,
                    change.get("before_hash")
                    if change.get("action") == "deleted"
                    else change.get("after_hash"),
                )
                for change in changes
            )
        ):
            event = event.model_copy(
                update={"payload": {**event.payload, "foreign": True}}
            )
    return event


@implements("MOD-004.guard_journal_owner", storage_level=True)
def _writer_is_owner(project_path: str | Path, event: JournalEvent) -> bool:
    """Whether the writer identity on a spilled record is the live copy of this project.

    A record without identity is this process's own (stamped on append). A green or
    candidate copy, or another project's key, is a non-owner writer.


    """
    writer = event.payload.get("writer_id")
    if not isinstance(writer, dict):
        return True
    copy = str(writer.get("copy") or "blue")
    if copy.startswith(("green", "candidate")):
        return False
    try:
        from src.config.project_identity import load_project_identity

        key = load_project_identity(Path(project_path), store_id=False).key
    except Exception:
        key = str(Path(project_path).resolve())
    return writer.get("project") in (None, key)


@implements("MOD-004.guard_journal_owner", storage_level=True)
def mark_blobless_events(project_path: str | Path) -> int:
    """One-time owner tool: mark existing blob-less ``element/changed`` events ``foreign``.

    Folds skip marked events; nothing is deleted. Returns the number marked.


    """
    if journal_owner_pid(project_path) not in (None, os.getpid()):
        return 0
    conn = connect(project_path, create=False)
    if conn is None:
        return 0
    marked = 0
    try:
        rows = conn.execute(
            "SELECT seq, data FROM journal_events WHERE json_extract(data, '$.kind') = 'element/changed'"
            " AND json_extract(data, '$.payload.foreign') IS NULL"
        ).fetchall()
        for seq, data in rows:
            record = json.loads(data)
            if _blob_stored(project_path, record.get("payload", {}).get("after_hash")):
                continue
            record["payload"]["foreign"] = True
            conn.execute(
                "UPDATE journal_events SET data = ? WHERE seq = ?",
                (json.dumps(record), seq),
            )
            marked += 1
        conn.commit()
    finally:
        conn.close()
    return marked


@implements("COM-844", "COM-1146")
def drain_journal_spill(project_path: str | Path) -> int:
    """Store the spilled events in order; a line leaves the file only after it is stored.

    Drains this process's file and those of processes no longer alive; the
    owner (COM-1148) drains every file. A file is first renamed to
    ``<pid>.<drainer pid>.drain``, so a line its process appends meanwhile
    goes to a fresh file and is never overwritten. Stops at the first
    failure (the rest stays spilled). Returns the number stored.



    """
    root = spill_dir(project_path)
    if getattr(_draining, "active", False) or not root.is_dir():
        return 0
    _draining.active = True
    stored = 0
    me = os.getpid()
    try:
        owner = journal_owner_pid(project_path) == me
        # Twice: a claim that still existed in the first pass frees its newer lines for the second.
        for _ in range(2):
            for path in sorted(root.glob("*.jsonl")):
                pid = int(path.stem) if path.stem.isdigit() else -1
                if pid != me and _pid_alive(pid) and not owner:
                    continue
                claimed = path.with_name(f"{path.stem}.{me}.drain")
                if claimed.exists():
                    continue  # its older lines are still being drained: they go first
                try:
                    path.rename(claimed)
                except OSError:
                    continue  # another drainer took it first
            for path in sorted(root.glob("*.drain")):
                parts = path.name.split(".")
                drainer = (
                    int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else -1
                )
                if drainer != me:
                    if _pid_alive(drainer):
                        continue
                    mine = path.with_name(f"{parts[0]}.{me}.drain")
                    if mine.exists():
                        continue
                    try:
                        path.rename(mine)  # a dead drainer's claim becomes ours
                    except OSError:
                        continue
                    path = mine
                lines = [
                    ln
                    for ln in path.read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ]
                while lines:
                    try:
                        spilled = JournalEvent.model_validate(json.loads(lines[0]))
                        if not _writer_is_owner(project_path, spilled):
                            pass  # a non-owner writer's record is refused (COM-1595)
                        elif not _spill_id_stored(project_path, spilled):
                            append_event(project_path, spilled)
                            stored += 1
                    except sqlite3.Error:
                        return stored
                    except ValueError:
                        pass  # an unreadable line can never be stored: discard it
                    lines.pop(0)
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
                    os.replace(tmp, path)
                path.unlink(missing_ok=True)
    except OSError:
        pass
    finally:
        _draining.active = False
    if stored and _refused_unreplayed[0]:
        from src.journal.models import now_ts

        _refused_unreplayed[0] = 0
        try:  # after a continuity refusal: one journal/spill-replayed {events} (COM-1146)
            append_event(
                project_path,
                JournalEvent(
                    seq=1,
                    ts=now_ts(),
                    kind="journal/spill-replayed",
                    payload={"events": stored},
                ),
            )
        except (sqlite3.Error, ValueError):
            pass
    return stored


def _spill_id_stored(project_path: str | Path, event: JournalEvent) -> bool:
    """Whether an event with this spill id is already in the store (COM-1146)."""
    spill_id = event.payload.get("spill_id")
    if not spill_id or _is_migrated(project_path):
        return False
    conn = connect(project_path, create=False)
    if conn is None:
        return False
    try:
        return (
            conn.execute(
                "SELECT 1 FROM journal_events WHERE json_extract(data, '$.payload.spill_id') = ? LIMIT 1",
                (spill_id,),
            ).fetchone()
            is not None
        )
    finally:
        conn.close()


def _own_spill_pending(project_path: str | Path) -> bool:
    """Whether this process still has spilled lines not yet stored."""
    root = spill_dir(project_path)
    me = os.getpid()
    try:
        return any(
            p.name.split(".")[0] == str(me)
            for p in (*root.glob("*.jsonl"), *root.glob("*.drain"))
        )
    except OSError:
        return False


@implements("COM-308", note=").")
def append_event(project_path: str | Path, event: JournalEvent) -> JournalEvent:
    """Store ``event`` under the next ``seq`` (assigned atomically); return it stamped.

    Every write is tagged with ``payload["copy"]`` from the process role
    (
    """
    append_stored.set(False)
    guarded = guard_journal_owner(project_path, event)
    if guarded is None:
        return event  # another project's writer: refused, never stored here
    event = guarded
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        stored = _native_receiver.append_guarded(project_path, event)
        _notify_event_listeners(project_path, stored, stored=True)
        return stored
    if is_unified_store(project_path):
        reply = _post_system_command(
            project_path, "append_journal", event.model_dump(mode="json")
        )
        if isinstance(reply, dict) and isinstance(reply.get("value"), dict):
            stored = JournalEvent.model_validate(reply["value"])
            append_stored.set(True)
            _notify_event_listeners(project_path, stored, stored=True)
            return stored
    owner = journal_owner_pid(project_path)
    if owner is not None and owner != os.getpid():
        spill_event(
            project_path, event
        )  # a second writer is refused: the owner drains our spill
        return event
    drain_journal_spill(
        project_path
    )  # process start / store available: older spill goes first
    if not getattr(_draining, "active", False) and _own_spill_pending(project_path):
        # The older spill is still not stored: this event must not overtake it (COM-1147).
        raise sqlite3.OperationalError(
            "journal spill not drained: event kept behind it"
        )
    began = time.monotonic()
    _write_started[0] = began
    try:
        stored = _append_event(project_path, event)
        append_stored.set(True)
        _notify_event_listeners(project_path, stored, stored=True)
        return stored
    finally:
        _write_started[0] = 0.0
        _write_samples.append((time.monotonic(), time.monotonic() - began))


def _append_event(project_path: str | Path, event: JournalEvent) -> JournalEvent:
    conn = connect(project_path)
    assert conn is not None
    try:
        _rearm_busy(conn)
        began = time.monotonic()
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            record_lock_wait()  # COM-1063
            raise
        if time.monotonic() - began > LOCK_WAIT_S:
            record_lock_wait()
        try:
            (last,) = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
            ).fetchone()
            stamped = event.model_copy(update={"seq": last + 1})
            conn.execute(
                "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
                (stamped.seq, stamped.ts, _dump(stamped)),
            )
            from src.journal.projections import card_rows

            card_rows.apply_in_transaction(conn, stamped)  # COM-2127
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        _stored_ts.append(time.time())
        return stamped
    finally:
        conn.close()


@implements("COM-463", "COM-464")
def seqs_for_elements(project_path: str | Path, elements: Iterable[str]) -> set[int]:
    """Batch lookup in the journal's own subject index, independent of memory."""
    targets = sorted({element for element in elements if element})
    if not targets:
        return set()
    if is_unified_store(project_path):
        reply = _post_system_command(
            project_path, "subject_sequences", {"elements": targets}
        )
        if reply is not None and isinstance(reply.get("value"), list):
            return {int(seq) for seq in reply["value"]}
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        from spec_editor_core_bridge.tracestorage import request

        return set(request(project_path, "subject_sequences", elements=targets))
    result: set[int] = set()
    conn = connect(project_path, create=False)
    if conn is not None:
        try:
            rows = conn.execute(
                f"SELECT DISTINCT seq FROM journal_event_elements WHERE element_id IN ({','.join('?' for _ in targets)})",
                targets,
            )
            result.update(row[0] for row in rows)
        finally:
            conn.close()
    # Deferred rows receive their final sequence beyond the stored head.
    pending = _pending.get(_pending_key(project_path), ())
    if pending:
        last = last_seq(project_path)
        result.update(
            last + offset
            for offset, event in enumerate(pending, 1)
            if set(targets).intersection(event.elements)
        )
    return result


@implements("COM-3235", "COM-3235.query_remote_journal_events", silent=True)
def query_remote_journal_events(
    project_path: str | Path,
    *,
    min_seq: int | None = None,
    since_ts: str | None = None,
    until_ts: str | None = None,
    kinds: Iterable[str] | None = None,
    seqs: Iterable[int] | None = None,
    tail: int | None = None,
    head: int | None = None,
    run_id: str | None = None,
    agent: str | None = None,
    element: str | None = None,
    as_dicts: bool = False,
    timeout: float = 15.0,
) -> list[JournalEvent] | list[dict[str, Any]] | None:
    """Query journal events from a running ``se-server`` without opening local tracestorage pools.

    Returns ``None`` when no ``se-server`` is reachable for ``project_path`` so the
    caller can fall back to the local reader.
    """
    if not is_unified_store(project_path):
        return None

    import http.client

    from src.config.project_runtime_paths import project_runtime_dir
    from src.runtime_stores import store_root
    from src.storage.remote import RemoteStorageError

    record_path = (
        project_runtime_dir(store_root(project_path).resolve()) / "mcp-http.json"
    )
    if not record_path.is_file():
        return None

    kinds_list = list(kinds) if kinds is not None else None
    seqs_list = list(seqs) if seqs is not None else None
    if (
        (head is not None and head <= 0)
        or (tail is not None and tail <= 0)
        or (kinds_list is not None and not kinds_list)
        or (seqs_list is not None and not seqs_list)
    ):
        return []

    args: dict[str, Any] = {}
    if min_seq is not None:
        args["min_seq"] = min_seq
    if since_ts is not None:
        args["since_ts"] = since_ts
    if until_ts is not None:
        args["until_ts"] = until_ts
    if kinds_list is not None:
        args["kinds"] = kinds_list
    if seqs_list is not None:
        args["seqs"] = seqs_list
    if tail is not None:
        args["tail"] = tail
    if head is not None:
        args["head"] = head
    if run_id is not None:
        args["run_id"] = run_id
    if agent is not None:
        args["agent"] = agent
    if element is not None:
        args["element"] = element

    try:
        reply = _post_system_command(
            project_path, "journal_query", args, timeout=timeout
        )
    except (
        OSError,
        http.client.HTTPException,
        RemoteStorageError,
        RuntimeError,
        ValueError,
        KeyError,
    ):
        return None
    if (
        isinstance(reply, dict)
        and reply.get("status") == "ok"
        and isinstance(reply.get("value"), list)
    ):
        return [
            e if as_dicts else JournalEvent.model_validate(e) for e in reply["value"]
        ]
    return None


@implements("COM-3235", silent=True)
def _query_remote_last_seq(
    project_path: str | Path, *, timeout: float = 5.0
) -> int | None:
    """Query the journal head sequence from a running ``se-server``, or ``None`` if unreachable."""
    if not is_unified_store(project_path):
        return None

    import http.client

    from src.storage.remote import RemoteStorageError

    try:
        reply = _post_system_command(project_path, "journal_head", {}, timeout=timeout)
    except (
        OSError,
        http.client.HTTPException,
        RemoteStorageError,
        RuntimeError,
        ValueError,
        KeyError,
    ):
        return None
    if isinstance(reply, dict) and reply.get("status") == "ok":
        val = reply.get("value")
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return None


@implements(
    "REQ-088",
    "COM-844",
    "COM-1429",
    "COM-2689",
    "COM-897",
    "COM-3235",
    note="both storage paths wait only for our journal writes.",
)
def load_events(
    project_path: str | Path,
    *,
    min_seq: int | None = None,
    since_ts: str | None = None,
    until_ts: str | None = None,
    kinds: Iterable[str] | None = None,
    seqs: Iterable[int] | None = None,
    tail: int | None = None,
    head: int | None = None,
    run_id: str | None = None,
    agent: str | None = None,
    element: str | None = None,
    as_dicts: bool = False,
) -> list[JournalEvent] | list[dict[str, Any]]:
    """Stored events in ``seq`` order, narrowed in SQL so only matching rows are parsed.

    ``tail`` keeps the last N matching events, ``head`` the first N; a
    time-window read walks the ``journal_events_ts`` index and parses only
    those rows (REQ-099). ``as_dicts`` returns plain dicts for model-free
    folds (COM-1409). Deferred events this process
    still holds in the writer queue follow the stored ones, numbered past
    the last stored ``seq`` (COM-844).




    """
    wait_for_own_events(project_path)
    remote_events = query_remote_journal_events(
        project_path,
        min_seq=min_seq,
        since_ts=since_ts,
        until_ts=until_ts,
        kinds=kinds,
        seqs=seqs,
        tail=tail,
        head=head,
        run_id=run_id,
        agent=agent,
        element=element,
        as_dicts=as_dicts,
    )
    if remote_events is not None:
        return remote_events
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        from spec_editor_core_bridge.journal import load_events as read_native

        return read_native(
            project_path,
            min_seq=min_seq,
            since_ts=since_ts,
            until_ts=until_ts,
            kinds=kinds,
            seqs=seqs,
            tail=tail,
            head=head,
            run_id=run_id,
            agent=agent,
            element=element,
            as_dicts=as_dicts,
        )
    kinds = list(kinds) if kinds is not None else None
    seqs = list(seqs) if seqs is not None else None
    pending = list(_pending.get(_pending_key(project_path), ()))
    conn = connect(project_path, create=False)
    if conn is None:
        stored: list[JournalEvent] = []
        last = 0
    else:
        caller_transaction = conn.in_transaction
        try:
            stored = _select_events(
                conn,
                min_seq,
                since_ts,
                until_ts,
                kinds,
                seqs,
                tail,
                head,
                run_id,
                agent,
                as_dicts,
                element,
            )
            (last,) = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
            ).fetchone()
        finally:
            if not caller_transaction:
                conn.close()
    if not pending:
        return stored
    kind_set = set(kinds) if kinds is not None else None
    seq_set = set(seqs) if seqs is not None else None
    for offset, event in enumerate(pending, start=1):
        event = event.model_copy(update={"seq": last + offset})
        if (
            (min_seq is None or event.seq >= min_seq)
            and (since_ts is None or event.ts >= since_ts)
            and (until_ts is None or event.ts <= until_ts)
            and (kind_set is None or event.kind in kind_set)
            and (seq_set is None or event.seq in seq_set)
        ):
            stored.append(event.model_dump(mode="json") if as_dicts else event)  # type: ignore[arg-type]
    return stored[-tail:] if tail is not None else stored


@implements("COM-609", "COM-1402")
def _archive_ready(conn: sqlite3.Connection, schema: str = "main") -> bool:
    """False while the archiver has created the file but not its table yet."""
    return (
        conn.execute(
            f"SELECT 1 FROM {schema}.sqlite_master "
            "WHERE type = 'table' AND name = 'journal_events'"
        ).fetchone()
        is not None
    )


def _month_overlaps_window(
    month: str, since_ts: str | None, until_ts: str | None
) -> bool:
    if since_ts is not None and since_ts >= _next_month(month):
        return False
    if until_ts is not None and until_ts < f"{month}-01":
        return False
    return True


@implements("COM-3112", "COM-3112.read_compressed_archive")
def read_compressed_archive(
    archive_path: str | Path,
    *,
    min_seq: int | None = None,
    since_ts: str | None = None,
    until_ts: str | None = None,
    kinds: Iterable[str] | None = None,
    seqs: Iterable[int] | None = None,
    tail: int | None = None,
    head: int | None = None,
    run_id: str | None = None,
    agent: str | None = None,
    element: str | None = None,
    as_dicts: bool = False,
    before_seq: int | None = None,
) -> list[JournalEvent] | list[dict[str, Any]]:
    """Decompress a monthly zstd SQLite archive on demand and query matching events.

    Accepts either a zstd-compressed ``.db.zst`` archive (decompressed into a
    private temporary directory and removed on exit) or an uncompressed ``.db``
    monthly archive opened read-only. Returns matching rows in ``seq`` order.
    """
    path = Path(archive_path)
    if not path.is_file():
        return []
    if head is not None and head <= 0 or tail is not None and tail <= 0:
        return []
    kinds_list = list(kinds) if kinds is not None else None
    seqs_list = list(seqs) if seqs is not None else None
    if kinds_list is not None and not kinds_list:
        return []
    if seqs_list is not None and not seqs_list:
        return []

    def _query(db_file: Path) -> list[JournalEvent] | list[dict[str, Any]]:
        with closing(
            sqlite3.connect(db_file.resolve().as_uri() + "?mode=ro", uri=True)
        ) as cold:
            if not _archive_ready(cold):
                return []
            return _select_events(
                cold,
                min_seq,
                since_ts,
                until_ts,
                kinds_list,
                seqs_list,
                tail,
                head,
                run_id,
                agent,
                as_dicts,
                element,
                before_seq=before_seq,
                use_element_index=False,
            )

    if path.name.endswith(".zst"):
        with tempfile.TemporaryDirectory(prefix="se-zst-archive-") as tmp_dir:
            tmp_db = Path(tmp_dir) / "archive.db"
            _decompress_zstd(path, tmp_db)
            return _query(tmp_db)
    return _query(path)


@implements(
    "COM-1402",
    "COM-2136",
    "COM-2137",
    "COM-2690",
    "COM-3112",
    note="archive reads do not initialize the live database.",
)
def load_archived_events(
    project_path: str | Path,
    *,
    min_seq: int | None = None,
    since_ts: str | None = None,
    until_ts: str | None = None,
    kinds: Iterable[str] | None = None,
    seqs: Iterable[int] | None = None,
    tail: int | None = None,
    head: int | None = None,
    run_id: str | None = None,
    agent: str | None = None,
    element: str | None = None,
    as_dicts: bool = False,
) -> list[JournalEvent]:
    """Archived events of a range, whenever the archive holds rows in it.

    ``runtime/journal_archive.db`` and any closed monthly zstd archives
    (``runtime/journal_archive-YYYY-MM.db.zst``) are queried read-only on
    demand and their events of the range below the first live ``seq`` are
    returned in ``seq`` order, independent of the live store's MIN(ts); with
    no archive, none.
    """
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        # The normalized native store already includes cold history.
        return []
    if head is not None and head <= 0 or tail is not None and tail <= 0:
        return []
    kinds_list = list(kinds) if kinds is not None else None
    seqs_list = list(seqs) if seqs is not None else None
    if kinds_list is not None and not kinds_list:
        return []
    if seqs_list is not None and not seqs_list:
        return []
    archive = db_path(project_path).with_name("journal_archive.db")
    monthly = [
        (month, path)
        for month, path in list_monthly_archives(project_path, "journal_archive")
        if _month_overlaps_window(month, since_ts, until_ts)
    ]
    if not archive.is_file() and not monthly:
        return []
    conn = connect(project_path, create=False)
    first_seq: int | None = None
    if conn is not None:
        first = conn.execute("SELECT MIN(seq) FROM journal_events").fetchone()
        first_seq = first[0] if first else None
        # The archive is consulted whenever it holds rows of the range, whatever
        # the live store's MIN(ts); only rows already live are dropped below.
        if first_seq is not None and min_seq is not None and min_seq >= first_seq:
            return []
    active_events: list[Any] = []
    if archive.is_file():
        if conn is None:
            with closing(
                sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True)
            ) as cold:
                if _archive_ready(cold):
                    active_events = _select_events(
                        cold,
                        min_seq,
                        since_ts,
                        until_ts,
                        kinds_list,
                        seqs_list,
                        tail,
                        head,
                        run_id,
                        agent,
                        as_dicts,
                        element,
                        use_element_index=False,
                    )
        else:
            caller_transaction = conn.in_transaction
            if not any(
                row[1] == "jread" for row in conn.execute("PRAGMA database_list")
            ):
                conn.execute(
                    "ATTACH DATABASE ? AS jread",
                    [archive.resolve().as_uri() + "?mode=ro"],
                )
            try:
                if _archive_ready(conn, "jread"):
                    active_events = _select_events(
                        conn,
                        min_seq,
                        since_ts,
                        until_ts,
                        kinds_list,
                        seqs_list,
                        tail,
                        head,
                        run_id,
                        agent,
                        as_dicts,
                        element,
                        schema="jread",
                        before_seq=first_seq,
                    )
            finally:
                # An atomic rebuild may read cold rows inside its write transaction.
                # SQLite permits detaching only after that transaction has ended.
                if not caller_transaction:
                    conn.execute("DETACH DATABASE jread")
    if not monthly:
        return active_events
    by_seq: dict[int, Any] = {
        (e["seq"] if as_dicts else e.seq): e for e in active_events
    }
    wanted_seqs = set(seqs_list) if seqs_list is not None else None
    for _month, path in monthly:
        if wanted_seqs is not None and wanted_seqs.issubset(by_seq):
            break
        chunk = read_compressed_archive(
            path,
            min_seq=min_seq,
            since_ts=since_ts,
            until_ts=until_ts,
            kinds=kinds_list,
            seqs=seqs_list,
            tail=tail,
            head=head,
            run_id=run_id,
            agent=agent,
            element=element,
            as_dicts=as_dicts,
            before_seq=first_seq,
        )
        for event in chunk:
            seq = event["seq"] if isinstance(event, dict) else event.seq
            by_seq.setdefault(seq, event)
    events = [by_seq[seq] for seq in sorted(by_seq)]
    if tail is not None:
        return events[-tail:]
    return events[:head] if head is not None else events


@implements("COM-2868")
def load_account_calls(
    project_path: str | Path, account_ids: Iterable[str], *, since_ts: str
) -> list[JournalEvent]:
    """``llm/call-finished`` events of ``account_ids`` since ``since_ts``.

    Live and archived rows in ``seq`` order, narrowed by account in SQL so
    no other account's row is parsed. The live store is read first: a row
    the archive moves meanwhile is then found in the archive. This process's
    own queued events follow the stored ones, as in :func:`load_events`.
    """
    accounts = set(account_ids)
    if not accounts:
        return []
    wait_for_own_events(project_path)
    if is_unified_store(project_path) or (
        _native_receiver is not None and _native_receiver.enabled(project_path)
    ):
        # The native store has no account filter: its rows are narrowed here.
        return [
            event
            for event in load_events(
                project_path, kinds=[_ACCOUNT_CALLS_KIND], since_ts=since_ts
            )
            if isinstance(event, JournalEvent)
            and isinstance(acct := event.payload.get("account_id"), str)
            and acct in accounts
        ]
    pending = list(_pending.get(_pending_key(project_path), ()))
    sql = (
        f"SELECT seq, data FROM journal_events WHERE {_ACCOUNT_CALLS_WHERE} "
        f"AND {_ACCOUNT_ID_SQL} IN ({', '.join('?' * len(accounts))}) AND ts >= ?"
    )
    args = [*sorted(accounts), since_ts]
    rows: dict[int, str] = {}
    last = 0
    conn = connect(project_path, create=False)
    if conn is not None:
        caller_transaction = conn.in_transaction
        try:
            rows.update(conn.execute(sql, args).fetchall())
            (last,) = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
            ).fetchone()
        finally:
            if not caller_transaction:
                conn.close()
    archive = db_path(project_path).with_name("journal_archive.db")
    if archive.is_file():
        with closing(
            sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True)
        ) as cold:
            if _archive_ready(cold):
                rows.update(cold.execute(sql, args).fetchall())
    events = [
        JournalEvent.model_construct(**json.loads(rows[seq])) for seq in sorted(rows)
    ]
    for offset, event in enumerate(pending, start=1):
        if (
            event.kind == _ACCOUNT_CALLS_KIND
            and event.ts >= since_ts
            and event.payload.get("account_id") in accounts
        ):
            events.append(event.model_copy(update={"seq": last + offset}))
    return events


@implements(
    "COM-377",
    "COM-1409",
    note="seq (append order) is the only fold key; ts; a stored row is built without re-validating its",
)
def _select_events(
    conn: sqlite3.Connection,
    min_seq: int | None,
    since_ts: str | None,
    until_ts: str | None,
    kinds: Iterable[str] | None,
    seqs: Iterable[int] | None,
    tail: int | None,
    head: int | None = None,
    run_id: str | None = None,
    agent: str | None = None,
    as_dicts: bool = False,
    element: str | None = None,
    *,
    schema: str = "main",
    before_seq: int | None = None,
    use_element_index: bool = True,
) -> list[Any]:
    where: list[str] = []
    args: list[Any] = []
    if before_seq is not None:
        where.append("seq < ?")
        args.append(before_seq)
    if min_seq is not None:
        where.append("seq >= ?")
        args.append(min_seq)
    if since_ts is not None:
        where.append("ts >= ?")
        args.append(since_ts)
    if until_ts is not None:
        where.append("ts <= ?")
        args.append(until_ts)
    if kinds is not None:
        kind_list = list(kinds)
        where.append(
            f"json_extract(data, '$.kind') IN ({', '.join('?' * len(kind_list))})"
        )
        args.extend(kind_list)
    if seqs is not None:
        seq_list = list(seqs)
        where.append(f"seq IN ({', '.join('?' * len(seq_list))})")
        args.extend(seq_list)
    if run_id is not None:
        where.append("json_extract(data, '$.run_id') = ?")
        args.append(run_id)
    if agent is not None:
        where.append("json_extract(data, '$.agent') = ?")
        args.append(agent)
    if element is not None:
        where.append(
            "seq IN (SELECT seq FROM journal_event_elements WHERE element_id = ?)"
            if schema == "main" and use_element_index
            else "EXISTS (SELECT 1 FROM json_each(data, '$.elements') WHERE value = ?)"
        )
        args.append(element)
    sql = f"SELECT data FROM {schema}.journal_events"
    if where:
        sql += " WHERE " + " AND ".join(where)
    if tail is not None:
        sql += " ORDER BY seq DESC LIMIT ?"
        args.append(tail)
    else:
        # only selects the window and never orders it.
        sql += " ORDER BY seq"
        if head is not None:
            sql += " LIMIT ?"
            args.append(head)
    # Parse row by row off the cursor: the raw JSON of a wide read is never
    # held next to the decoded events (REQ-099).

    # payload: the JSON check ran when it was written.
    events = [
        json.loads(data)
        if as_dicts
        else JournalEvent.model_construct(**json.loads(data))
        for (data,) in conn.execute(sql, args)
    ]
    if tail is not None:
        events.reverse()
    return events


@implements("COM-1402")
def oldest_live_ts(project_path: str | Path) -> str | None:
    """Oldest ``ts`` in the live ``journal_events`` table, or ``None`` if absent/empty."""
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        return None
    conn = connect(project_path, create=False)
    if conn is None:
        return None
    caller_transaction = conn.in_transaction
    try:
        row = conn.execute("SELECT MIN(ts) FROM journal_events").fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        if not caller_transaction:
            conn.close()
    return row[0] if row and row[0] else None


@implements("COM-3235", silent=True)
def last_seq(project_path: str | Path) -> int:
    """Highest stored ``seq`` (0 if empty), without loading any event."""
    remote_last = _query_remote_last_seq(project_path)
    if remote_last is not None:
        return remote_last
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        try:
            return _native_receiver.continuity(project_path)["last_seq"]
        except RuntimeError:
            from spec_editor_core_bridge.journal import store_last_seq

            return store_last_seq(project_path)
    if is_unified_store(project_path):
        db = canonical_store_path(project_path)
        ro_conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            (last,) = ro_conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM events"
            ).fetchone()
            return int(last)
        finally:
            ro_conn.close()
    conn = connect(project_path, create=False)
    if conn is None:
        return 0
    caller_transaction = conn.in_transaction
    try:
        (last,) = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
        ).fetchone()
    finally:
        if not caller_transaction:
            conn.close()
    return last


@implements("COM-1714")
def seq_connection(project_path: str | Path) -> sqlite3.Connection | None:
    """This thread's connection to an existing store, for repeated ``MAX(seq)``
    reads; ``None`` when the native receiver owns the journal or no store exists.


    """
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        return None
    return connect(project_path, create=False)


def export_jsonl(project_path: str | Path) -> list[Path]:
    """Write ``journal/<YYYY-MM-DD>.jsonl`` files from the stored stream; return them."""
    by_month: dict[str, list[str]] = {}
    from src.journal.reader import read_events

    for event in read_events(project_path):
        by_month.setdefault(event.ts[:10], []).append(_dump(event))
    out_dir = Path(project_path) / "journal"
    paths: list[Path] = []
    for month, lines in sorted(by_month.items()):
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{month}.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        paths.append(path)
    return paths


def _dump(event: JournalEvent) -> str:
    return json.dumps(
        event.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")
    )


#: (resolved db path) -> (stat fingerprint of the db and its WAL, enabled flag).
_ENABLED_CACHE: dict[str, tuple[tuple, bool]] = {}


def _db_fingerprint(path: Path) -> tuple:
    parts: list[tuple[int, int] | None] = []
    for candidate in (path, path.with_name(path.name + "-wal")):
        try:
            st = candidate.stat()
            parts.append((st.st_mtime_ns, st.st_size))
        except OSError:
            parts.append(None)
    return tuple(parts)


def is_enabled(project_path: str | Path) -> bool:
    """True once a journaled migration has enabled the store for writes and reads.

    Every journal read asks this, so the answer is memoized per database
    file and re-read only when the database (or its WAL) changes on disk —
    a stat instead of an SQLite open per call.
    """
    path = db_path(project_path)
    if not path.is_file():
        return False
    key = str(path.resolve())
    fingerprint = _db_fingerprint(path)
    cached = _ENABLED_CACHE.get(key)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]
    conn = connect(project_path, create=False)
    if conn is None:
        return False
    try:
        row = conn.execute(
            "SELECT value FROM journal_meta WHERE key = 'store_enabled'"
        ).fetchone()
    finally:
        conn.close()
    enabled = row is not None and row[0] == "1"
    _ENABLED_CACHE[key] = (fingerprint, enabled)
    return enabled


def _migration_key(event: JournalEvent) -> str:
    """Event identity excludes only the storage sequence; JSON object order is immaterial."""
    return json.dumps(event.model_dump(mode="json", exclude={"seq"}), sort_keys=True)


def _migration_rows(conn: sqlite3.Connection) -> list[tuple[int, str, str]]:
    return conn.execute(
        "SELECT seq, ts, data FROM journal_events ORDER BY seq"
    ).fetchall()


def _migration_digest(rows: list[tuple[int, str, str]]) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def _migration_differences(
    conn: sqlite3.Connection, expected: list[JournalEvent]
) -> dict[str, object]:
    source = {e.seq: (e.ts, json.loads(_dump(e))) for e in expected}
    target = {seq: (ts, json.loads(data)) for seq, ts, data in _migration_rows(conn)}
    return {
        "missing": sorted(source.keys() - target.keys()),
        "extra": sorted(target.keys() - source.keys()),
        "differing": sorted(
            seq for seq in source.keys() & target.keys() if source[seq] != target[seq]
        ),
    }


def _engine_state_updates(
    project_path: str | Path,
    old_to_new: dict[int, int],
    previous: dict[str, str] | None = None,
) -> dict[str, str]:
    """Snapshot target contents before changing either the store or engine files."""
    from bisect import bisect_right

    olds = sorted(old_to_new)

    def remap(old: int) -> int:
        pos = bisect_right(olds, old)
        return old_to_new[olds[pos - 1]] if pos else 0

    from src.config.project_runtime_paths import project_runtime_dir

    updates = {}
    runtime = project_runtime_dir(project_path)
    if previous is None:
        previous = {
            name: (runtime / name).read_text(encoding="utf-8")
            for name in ("engine_cursor.json", "engine_fired_keys.json")
            if (runtime / name).is_file()
        }
    cursor = "engine_cursor.json"
    if cursor in previous:
        data = json.loads(previous[cursor])
        if type(data.get("seq")) is int:
            data["seq"] = remap(data["seq"])
        updates[cursor] = json.dumps(data)
    fired = "engine_fired_keys.json"
    if fired in previous:
        data = json.loads(previous[fired])
        updates[fired] = json.dumps(
            {k: remap(v) if type(v) is int else v for k, v in data.items()}
        )
    return updates


def _write_engine_state(project_path: str | Path, updates: dict[str, str]) -> None:
    from src.config.project_runtime_paths import project_runtime_dir
    from src.storage.atomic_write import atomic_write_text

    runtime = project_runtime_dir(project_path)
    for name, contents in updates.items():
        atomic_write_text(runtime / name, contents)


def _migration_event(
    project_path: str | Path,
    seq: int,
    kind: str,
    payload: dict,
    history: list[JournalEvent],
) -> JournalEvent:
    from src.config.project_identity import load_project_identity
    from src.journal.models import now_ts

    # A future-dated source must not put the migration marker before its history.
    ts = max([now_ts(), *(e.ts for e in history)], key=_migration_time)
    return JournalEvent(
        seq=seq,
        ts=ts,
        kind=kind,
        payload={
            **payload,
            "project": load_project_identity(project_path).key,
        },
    )


def _migration_time(ts: str) -> datetime:
    value = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError(f"journal timestamp has no timezone: {ts}")
    return value


def _journal_migration_mismatch(project_path: str | Path, differences: dict) -> None:
    """Explicit migration diagnostics go to JSONL even though normal writes use the store."""
    from src.journal.rotation import migration_files
    from src.journal.writer import JournalWriter

    writer = JournalWriter(project_path)
    with writer._locked():
        source = []
        # Only explicit migration inspects the old source files (COM-2137).
        for path in migration_files(Path(project_path) / "journal"):
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    try:
                        source.append(JournalEvent.model_validate_json(line))
                    except ValueError:
                        pass
            except (OSError, UnicodeError):
                pass
        valid_times = []
        for event in source:
            try:
                _migration_time(event.ts)
                valid_times.append(event)
            except ValueError:
                pass
        event = _migration_event(
            project_path,
            max((e.seq for e in source), default=0) + 1,
            "journal/store_migration_mismatch",
            differences,
            valid_times,
        )
        # Keep diagnostics at the JSONL boundary. A wall-clock timestamp here
        # would put the diagnostic after post-switch rows and make a retry
        # impossible while preserving JSONL seqs and chronological order.
        if valid_times:
            event = event.model_copy(
                update={
                    "ts": max(valid_times, key=lambda e: _migration_time(e.ts)).ts,
                }
            )
        else:
            # With no JSONL yet, place its first diagnostic before the own rows.
            conn = connect(project_path, create=False)
            assert conn is not None
            try:
                times = []
                for _, ts, _ in _migration_rows(conn):
                    try:
                        _migration_time(ts)
                        times.append(ts)
                    except ValueError:
                        pass
                if times:
                    event = event.model_copy(
                        update={"ts": min(times, key=_migration_time)}
                    )
            finally:
                conn.close()
        with writer._month_file_for_ts(event.ts).open("a", encoding="utf-8") as stream:
            stream.write(_dump(event) + "\n")
            stream.flush()
            os.fsync(stream.fileno())


@implements(
    "COM-602",
    "COM-2136",
    "COM-2137",
    "COM-2168",
    note="(import_duplicate_seq): a seq already taken by a",
)
def migrate_journal_store(project_path: str | Path) -> dict[str, object]:
    """Explicitly merge JSONL seqs and timestamp-ordered post-switch store rows.

    Verify inside the write transaction. A durable state-file plan lets an
    interrupted run finish without remapping already rewritten cursors twice.
    Only a verified history with rewritten engine state is marked enabled.





    """
    from src.journal.rotation import migration_files

    if is_enabled(project_path):
        return {"events": len(load_events(project_path)), "enabled": True}
    differences: dict[str, Any] = {}
    source = []
    # Normal readers tolerate damaged/unreadable files. A migration must
    # account for every source record before it can enable the merged store.
    for path in migration_files(Path(project_path) / "journal"):
        try:
            with path.open("r", encoding="utf-8") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    try:
                        source.append(JournalEvent.model_validate_json(line))
                    except ValueError:
                        differences["invalid_jsonl_lines"] = (
                            differences.get("invalid_jsonl_lines", 0) + 1
                        )
        except (OSError, UnicodeError) as exc:
            differences.setdefault("unreadable_jsonl_files", []).append(
                {"file": path.name, "error": str(exc)}
            )
    by_seq: dict[int, JournalEvent] = {}

    # different event is imported under a new seq; the renumbering is reported
    # and does not block the migration.
    taken_later: list[JournalEvent] = []
    for event in source:
        if event.seq in by_seq and by_seq[event.seq] != event:
            taken_later.append(event)
        else:
            by_seq[event.seq] = event
    renumbered: list[dict[str, int]] = []
    next_free = max(by_seq, default=0)
    for event in taken_later:
        if any(_migration_key(e) == _migration_key(event) for e in by_seq.values()):
            continue
        next_free += 1
        renumbered.append({"from": event.seq, "to": next_free})
        by_seq[next_free] = event.model_copy(update={"seq": next_free})
    if renumbered:
        import logging

        logging.getLogger(__name__).warning(
            "journal migration: %d event(s) with an already taken seq imported "
            "under a new seq: %s",
            len(renumbered),
            renumbered,
        )
    source = sorted(by_seq.values(), key=lambda e: e.seq)
    conn = connect(project_path)
    assert conn is not None
    merged = source
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Recheck under the write lock: another migrate may have finished.
        if conn.execute(
            "SELECT value FROM journal_meta WHERE key='store_enabled'"
        ).fetchone() == ("1",):
            conn.execute("ROLLBACK")
            return {"events": len(_migration_rows(conn)), "enabled": True}
        pending = conn.execute(
            "SELECT value FROM journal_meta WHERE key='store_migration_pending'"
        ).fetchone()
        # A pending plan contains complete target file contents in the current
        # store's numbering, even if only one file reached disk before a crash.
        # Re-merge any rows written since then (including CLI startup events).
        previous = json.loads(pending[0])["updates"] if pending else None
        own = [
            JournalEvent.model_validate_json(data).model_copy(update={"seq": seq})
            for seq, _, data in _migration_rows(conn)
        ]
        twins = {_migration_key(e): e.seq for e in source}
        old_to_new = {} if own else {e.seq: e.seq for e in source}
        newer = []
        for event in own:
            twin_seq = twins.get(_migration_key(event))
            if twin_seq is not None:
                old_to_new[event.seq] = twin_seq
            else:
                newer.append(event)
        next_seq = max(by_seq, default=0)
        try:
            for event in sorted(newer, key=lambda e: (_migration_time(e.ts), e.seq)):
                next_seq += 1
                old_to_new[event.seq] = next_seq
                merged.append(event.model_copy(update={"seq": next_seq}))
            ordered = sorted(merged, key=lambda e: (_migration_time(e.ts), e.seq))
            if any(a.seq >= b.seq for a, b in zip(ordered, ordered[1:])):
                differences["timestamp_order"] = [e.seq for e in ordered]
        except ValueError as exc:
            differences["timestamp_error"] = str(exc)
        if not differences:
            updates = _engine_state_updates(project_path, old_to_new, previous)
            conn.execute("DELETE FROM journal_events")
            conn.executemany(
                "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
                [(e.seq, e.ts, _dump(e)) for e in merged],
            )
            differences.update(
                {k: v for k, v in _migration_differences(conn, merged).items() if v}
            )
            plan: dict[str, Any] = {
                "updates": updates,
                "digest": _migration_digest(_migration_rows(conn)),
            }
            if not differences:
                conn.execute(
                    "INSERT OR REPLACE INTO journal_meta (key, value) VALUES ('store_migration_pending', ?)",
                    (json.dumps(plan),),
                )
        if differences:
            conn.execute("ROLLBACK")
        else:
            # Persist target state alongside merged rows before touching files.
            conn.execute("COMMIT")
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT value FROM journal_meta WHERE key='store_enabled'"
            ).fetchone() == ("1",):
                conn.execute("ROLLBACK")
                return {"events": len(_migration_rows(conn)), "enabled": True}
            if _migration_digest(_migration_rows(conn)) != plan["digest"]:
                differences["pending_history_changed"] = True
                conn.execute("ROLLBACK")
            else:
                _write_engine_state(project_path, plan["updates"])
                marker = _migration_event(
                    project_path,
                    max((e.seq for e in merged), default=0) + 1,
                    "journal/store_migrated",
                    {"events": len(merged)},
                    merged,
                )
                conn.execute(
                    "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
                    (marker.seq, marker.ts, _dump(marker)),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO journal_meta (key, value) VALUES ('store_enabled', '1')"
                )
                conn.execute(
                    "DELETE FROM journal_meta WHERE key='store_migration_pending'"
                )
                conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    if differences:
        _journal_migration_mismatch(project_path, differences)
    result: dict[str, object] = {"events": len(merged), "enabled": not differences}
    if renumbered:
        result["renumbered_seqs"] = renumbered
    return result


def _input_events_by_file(
    project_path: str | Path,
) -> list[tuple[Path, list[JournalEvent]]]:
    from src.journal.rotation import migration_files

    out: list[tuple[Path, list[JournalEvent]]] = []
    for path in migration_files(Path(project_path) / "journal"):
        events: list[JournalEvent] = []
        try:
            with path.open("r", encoding="utf-8") as stream:
                for line in stream:
                    if line.strip():
                        try:
                            events.append(JournalEvent.model_validate_json(line))
                        except ValueError:
                            pass
        except (OSError, UnicodeError):
            pass
        out.append((path, events))
    return out


def _stored_history(project_path: str | Path) -> list[JournalEvent]:
    from src.journal.reader import read_events

    return list(read_events(project_path, min_seq=0))


@implements("COM-2172")
def unimported_per_file(project_path: str | Path) -> dict[str, int]:
    """Per input file, how many of its events the store does not hold."""
    stored = {_migration_key(e) for e in _stored_history(project_path)}
    return {
        path.relative_to(Path(project_path) / "journal").as_posix(): sum(
            1 for e in events if _migration_key(e) not in stored
        )
        for path, events in _input_events_by_file(project_path)
    }


@implements("COM-2171", "COM-2168")
def import_missing_events(project_path: str | Path) -> list[dict[str, int]]:
    """Import the input-file events an enabled store lacks; renumber a taken seq.

    Returns the renumbering report (``[{"from": old, "to": new}]``).



    """
    history = _stored_history(project_path)
    known = {_migration_key(e) for e in history}
    taken = {e.seq for e in history}
    missing: list[JournalEvent] = []
    for _, events in _input_events_by_file(project_path):
        for event in events:
            key = _migration_key(event)
            if key not in known:
                known.add(key)
                missing.append(event)
    if not missing:
        return []
    renumbered: list[dict[str, int]] = []
    next_free = max(taken, default=0)
    rows = []
    for event in missing:
        if event.seq in taken:
            next_free += 1
            renumbered.append({"from": event.seq, "to": next_free})
            event = event.model_copy(update={"seq": next_free})
        taken.add(event.seq)
        rows.append((event.seq, event.ts, _dump(event)))
    conn = connect(project_path)
    assert conn is not None
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)", rows
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return renumbered


_native_source_policy(
    append_event,
    "7ba53566744a47b9f0259345855c6274068f16f8e068aebc9903c9eddee5c61a",
    "d7d6d0563b5291dd3eac7dceee4eb1872db5c427c51df4ec28f4e02e6822b115",
)

_native_source_policy(
    append_op_events,
    "ce412f4285ff2cb8ac60d5403803eab94b834dd25396cf0e9ddc1566c0c71aec",
    "a51383400d2afdc126c0bebf187b810fdf4577c19fcc6ad3d9f75e195e945e68",
)

_native_source_policy(
    last_seq,
    "8e26ad9f4337f7b47ef0c2148c1b781813975ec18431f9a83f0841ef697936fd",
    "c6e205fb817b981e04465c54be2016c5dd87005404529749cb969658e88df115",
)

_native_source_policy(
    load_archived_events,
    "91fd76c11430bfea0da969550efd491686858a2ba43b653fabc4d71d7b23b727",
    "c14c2ea9b559de54efdfd66ea48ec1a21c17e872dd070cc6323b1e8f541e1214",
)

_native_source_policy(
    load_events,
    "bd6d0c013a31c7c6e81a8055c02dec139de004bba71146465547bf5734e80295",
    "b0438a9989afe52fca6eb4bbef1c453c4c488adc9b15907c09378996fd0f0560",
)

_native_source_policy(
    migrate_journal_store,
    "aaebbe8ad316fa3cf172e6602c63f47dfcbff327247254dacd95fa417f4ace3c",
    "716b2e0a3efecc255c82df4ab8c1eff7a03387dd60820cd54574946ba8e3726c",
)


@implements("COM-2136", "COM-2138")
def report_store_size(project_path: str | Path) -> dict[str, int]:
    """Bytes of the one journal database (with WAL) and of its full-text index.

    The index size is reported next to the store size; a store without an
    ``*_fts`` table reports 0.



    """
    path = db_path(project_path)
    store_bytes = sum(
        p.stat().st_size
        for db in (path, path.with_name("journal_archive.db"))
        for p in (db, db.with_name(db.name + "-wal"))
        if p.is_file()
    )
    fts_bytes = 0
    conn = connect(project_path, create=False)
    if conn is not None:
        fts_bytes = conn.execute(
            "SELECT COALESCE(SUM(pgsize), 0) FROM dbstat WHERE name GLOB '*_fts*' "
            "OR name IN ('events', 'events_ts', 'element_seq', 'element_seq_seq', 'index_state')"
        ).fetchone()[0]
    return {"store_bytes": store_bytes, "fts_bytes": int(fts_bytes)}


#: SQL twin of the "sweep's own record" test: a ``task/done`` of the
#: delivery-coordinator's ``resume_blocked`` task, or a no-progress ``task/done``.
_NON_NEWS_TASK_DONE_SQL = (
    "json_extract(data, '$.kind') = 'task/done' AND ("
    "(json_extract(data, '$.payload.role') = 'delivery-coordinator' AND "
    "(json_type(data, '$.payload.action') IS NULL OR "
    "json_extract(data, '$.payload.action') = 'resume_blocked')) OR "
    "json_extract(data, '$.payload.status') = 'noop' OR "
    "(json_extract(data, '$.payload.status') = 'ok' AND "
    "COALESCE(json_extract(data, '$.payload.num_turns'), 0) IN (0, '')))"
)


def _is_non_news_task_done(event: Any) -> bool:
    """Python twin of ``_NON_NEWS_TASK_DONE_SQL`` for Tracestorage fallback."""
    if event.kind != "task/done":
        return False
    payload = event.payload or {}
    if payload.get("role") == "delivery-coordinator" and payload.get("action") in (
        None,
        "resume_blocked",
    ):
        return True
    status = payload.get("status")
    if status == "noop":
        return True
    if status == "ok" and payload.get("num_turns") in (None, 0, ""):
        return True
    return False


@implements("COM-2137")
def element_outcome_seqs(
    project_path: str | Path,
    outcome_kinds: Iterable[str],
    sweep_kinds: Iterable[str],
    min_seq: int = 1,
    *,
    elements: Iterable[str] | None = None,
) -> dict[str, tuple[int, int]]:
    """Per element: (newest ``outcome_kinds`` seq, newest seq of an event that is
    neither a ``sweep_kinds`` record nor a no-progress ``task/done``), by SQL aggregate.

    Reads the live store and the attached cold archive from ``min_seq``; the
    newest-seq side runs over the element side table, so only the rows of the
    outcome kinds and the excluded kinds are ever decoded. When legacy SQLite
    access is disabled (native Tracestorage active), falls back to
    :func:`src.journal.reader.read_events`.
    """
    from src.legacy_db import LegacyDatabaseReadError

    outcome, sweep = tuple(outcome_kinds), tuple(sweep_kinds)
    target_elements = (
        sorted({str(e) for e in elements if e}) if elements is not None else None
    )
    try:
        conn = connect(project_path)
    except LegacyDatabaseReadError:
        from src.journal.reader import JournalReader

        outcome_set, sweep_set = set(outcome), set(sweep)
        filter_set = set(target_elements) if target_elements is not None else None
        reader = JournalReader(Path(project_path))
        result: dict[str, tuple[int, int]] = {}
        queries = target_elements if target_elements is not None else [None]
        for el_filter in queries:
            for event in reader.iter_events(element=el_filter, min_seq=min_seq):
                ev_elements = event.elements or ()
                is_outcome = event.kind in outcome_set
                is_news = event.kind not in sweep_set and not _is_non_news_task_done(
                    event
                )
                if not is_outcome and not is_news:
                    continue
                for el in ev_elements:
                    if filter_set is not None and el not in filter_set:
                        continue
                    old_outcome, old_newest = result.get(el, (0, 0))
                    new_outcome = (
                        max(old_outcome, event.seq) if is_outcome else old_outcome
                    )
                    new_newest = max(old_newest, event.seq) if is_news else old_newest
                    result[el] = (new_outcome, new_newest)
        return result
    assert conn is not None
    result = {}

    def merge(rows: Iterable[Any], slot: int) -> None:
        for element, seq in rows:
            pair = list(result.get(element, (0, 0)))
            pair[slot] = max(pair[slot], seq)
            result[element] = (pair[0], pair[1])

    def marks(values: tuple[str, ...]) -> str:
        return ",".join("?" * len(values))

    def fold(schema: str, side_table: bool) -> None:
        events = f"{schema}.journal_events"
        merge(
            conn.execute(
                f"SELECT j.value, MAX(e.seq) FROM {events} e, json_each(e.data, '$.elements') j "
                f"WHERE json_extract(e.data, '$.kind') IN ({marks(outcome)}) "
                "AND e.seq >= ? AND j.type = 'text' GROUP BY j.value",
                [*outcome, min_seq],
            ),
            0,
        )
        excluded = [
            row[0]
            for row in conn.execute(
                f"SELECT seq FROM {events} WHERE seq >= ? AND "
                f"(json_extract(data, '$.kind') IN ({marks(sweep)}) OR "
                f"{_NON_NEWS_TASK_DONE_SQL})",
                [min_seq, *sweep],
            )
        ]
        skip = json.dumps(excluded)
        if side_table:
            rows = conn.execute(
                f"SELECT element_id, MAX(seq) FROM {schema}.journal_event_elements "
                "WHERE seq >= ? AND seq NOT IN (SELECT value FROM json_each(?)) "
                "GROUP BY element_id",
                [min_seq, skip],
            )
        else:
            rows = conn.execute(
                f"SELECT j.value, MAX(e.seq) FROM {events} e, json_each(e.data, '$.elements') j "
                "WHERE e.seq >= ? AND j.type = 'text' "
                "AND e.seq NOT IN (SELECT value FROM json_each(?)) GROUP BY j.value",
                [min_seq, skip],
            )
        merge(rows, 1)

    fold("main", True)
    archive = db_path(project_path).with_name("journal_archive.db")
    if archive.is_file() and not conn.in_transaction:
        conn.execute(
            "ATTACH DATABASE ? AS jread", [archive.resolve().as_uri() + "?mode=ro"]
        )
        try:
            if _archive_ready(conn, "jread"):
                fold("jread", False)
        finally:
            conn.execute("DETACH DATABASE jread")
    return result
