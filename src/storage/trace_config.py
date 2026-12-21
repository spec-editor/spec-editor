"""Host trace-level configuration for elements, stored in tracestorage.

Complements ``src/mcp/runtime_tools.py`` (COM-553, COM-555, COM-857): that
module reads operation events; this one records, per element and host, the
trace level and flag an operator has asked for, in the same tracestorage
database (``<project>/runtime/events.db``). The element's own file is never
rewritten — its ``trace:`` attribute (COM-537) stays the methodology default.

``set_trace``/``get_trace`` (MOD-004) are the raw per-(element, host)
record accessors; ``resolve_trace_level`` (MOD-005.get_trace, COM-537)
resolves the level an element actually uses on a host, walking ancestors
for both the host override and the file-default fallback.


"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.tracing import implements, implements_module

implements_module("COM-569", "COM-3117", "COM-3117.unify_trace_event_store")


if TYPE_CHECKING:
    from src.storage.adapter import StorageAdapter

_LEVELS = ("error", "warn", "info", "debug", "trace")
_INFO_INDEX = _LEVELS.index("info")


class TraceStorageUnavailableError(RuntimeError):
    """tracestorage cannot be opened or read; distinct from "no record"."""


def _db_path(project_path: str | Path) -> Path:
    from src.config.project_runtime_paths import project_runtime_dir

    path = project_runtime_dir(project_path) / "events.db"
    from src.legacy_db import check

    check(path, __name__)
    return path


def _connect_and_ensure_table(project_path: str | Path) -> sqlite3.Connection:
    db_path = _db_path(project_path)
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS host_trace_config ("
            "element_address TEXT NOT NULL,"
            "host TEXT NOT NULL,"
            "level TEXT NOT NULL,"
            "flag INTEGER NOT NULL,"
            "ttl_expires_ms INTEGER,"
            "PRIMARY KEY (element_address, host))"
        )
    except (OSError, sqlite3.Error) as exc:
        raise TraceStorageUnavailableError(f"tracestorage unavailable: {exc}") from exc
    return conn


@implements("COM-569")
def set_trace(
    project_path: str | Path,
    *,
    element: str,
    host: str,
    level: str,
    flag: bool = True,
    ttl: float | None = None,
) -> dict[str, Any]:
    """Write the trace level and flag for ``element`` on ``host`` to tracestorage.

    A ``level`` below "info" (i.e. "debug" or "trace") is only accepted
    together with ``ttl`` (seconds); without it the call is rejected and no
    record is written or replaced. A repeat call for the same
    (element, host) replaces the record, including its ``ttl``.


    """
    if level not in _LEVELS:
        return {"error": f"unknown trace level: {level}"}
    if ttl is not None and ttl <= 0:
        return {"error": "ttl must be positive"}
    if _LEVELS.index(level) > _INFO_INDEX and not ttl:
        return {"error": "ttl is required for trace levels below info"}

    expires_ms = int(time.time() * 1000 + ttl * 1000) if ttl else None
    from src.journal.store import canonical_store_path, is_unified_store

    if is_unified_store(project_path):
        db_path = canonical_store_path(project_path)
        try:
            conn = sqlite3.connect(db_path)
        except sqlite3.Error as exc:
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO elements (name) VALUES (?)", (element,)
                )
                elem_id = conn.execute(
                    "SELECT id FROM elements WHERE name = ?", (element,)
                ).fetchone()[0]
                conn.execute("INSERT OR IGNORE INTO hosts (name) VALUES (?)", (host,))
                host_id = conn.execute(
                    "SELECT id FROM hosts WHERE name = ?", (host,)
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO observation_config "
                    "(element, host, level, flag, expires_ms) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(element, host) DO UPDATE SET "
                    "level = excluded.level, flag = excluded.flag, "
                    "expires_ms = excluded.expires_ms",
                    (
                        elem_id,
                        host_id,
                        _LEVELS.index(level),
                        int(bool(flag)),
                        expires_ms,
                    ),
                )
        except sqlite3.Error as exc:
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        finally:
            conn.close()
    else:
        conn = _connect_and_ensure_table(project_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO host_trace_config "
                    "(element_address, host, level, flag, ttl_expires_ms) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(element_address, host) DO UPDATE SET "
                    "level = excluded.level, flag = excluded.flag, "
                    "ttl_expires_ms = excluded.ttl_expires_ms",
                    (element, host, level, int(bool(flag)), expires_ms),
                )
        except sqlite3.Error as exc:
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        finally:
            conn.close()
    from src.tracing import invalidate_op_event_trace, note_trace_override

    invalidate_op_event_trace(element)  # COM-2589: only the covered elements' entries
    note_trace_override(project_path, element, host, expires_ms)  # COM-2596
    return {
        "element": element,
        "host": host,
        "level": level,
        "flag": bool(flag),
        "ttl": ttl,
    }


@implements("COM-569")
def get_trace(project_path: str | Path, *, element: str, host: str) -> dict[str, Any]:
    """Return the current host trace config for ``element``, or an unset record.

    Drops (and does not return) a record whose ``ttl`` has expired, so the
    effective level falls back to the element's default without a separate
    call. Raises :class:`TraceStorageUnavailableError` when the store cannot
    be read, so callers can tell it from "no record". Does not walk ancestors.


    """
    empty = {"element": element, "host": host, "level": None, "flag": None}
    from src.journal.store import canonical_store_path, is_unified_store

    if is_unified_store(project_path):
        db_path = canonical_store_path(project_path)
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0)
        except sqlite3.Error as exc:
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        try:
            row = conn.execute(
                "SELECT c.level, c.flag, c.expires_ms "
                "FROM observation_config c "
                "JOIN elements e ON e.id = c.element "
                "JOIN hosts h ON h.id = c.host "
                "WHERE e.name = ? AND h.name = ? "
                "AND (c.expires_ms IS NULL OR c.expires_ms > ?)",
                (element, host, int(time.time() * 1000)),
            ).fetchone()
            if row is None:
                return empty
            level_idx, flag, expires_ms = row
            found = {
                "element": element,
                "host": host,
                "level": _LEVELS[int(level_idx)],
                "flag": bool(flag),
            }
            if expires_ms is not None:
                found["ttl_expires_ms"] = expires_ms
            return found
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return empty
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        except sqlite3.Error as exc:
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        finally:
            conn.close()

    db_path = _db_path(project_path)
    if not db_path.is_file():
        return empty

    try:
        # timeout=0: a locked store fails at once, never waits (COM-900).
        conn = sqlite3.connect(db_path, timeout=0)
    except sqlite3.Error as exc:
        raise TraceStorageUnavailableError(f"tracestorage unavailable: {exc}") from exc
    try:
        row = conn.execute(
            "SELECT level, flag, ttl_expires_ms FROM host_trace_config "
            "WHERE element_address = ? AND host = ?",
            (element, host),
        ).fetchone()
        if row is None:
            return empty
        level, flag, expires_ms = row
        if expires_ms is not None and expires_ms <= int(time.time() * 1000):
            with conn:
                conn.execute(
                    "DELETE FROM host_trace_config WHERE element_address = ? AND host = ?",
                    (element, host),
                )
            return empty
        found = {"element": element, "host": host, "level": level, "flag": bool(flag)}
        if expires_ms is not None:
            found["ttl_expires_ms"] = expires_ms
        return found
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return empty
        raise TraceStorageUnavailableError(f"tracestorage unavailable: {exc}") from exc
    except sqlite3.Error as exc:
        raise TraceStorageUnavailableError(f"tracestorage unavailable: {exc}") from exc
    finally:
        conn.close()


@implements("COM-1327")
def list_trace(
    project_path: str | Path, host: str | None = None
) -> list[dict[str, Any]]:
    """Return every active host trace record, optionally only those of ``host``.

    Omits records whose ``ttl`` has expired (without deleting them). Returns
    only stored records, no inheritance. An empty list when the table does not
    exist; raises :class:`TraceStorageUnavailableError` when the store cannot
    be read, like :func:`get_trace`.


    """
    from src.journal.store import canonical_store_path, is_unified_store

    if is_unified_store(project_path):
        db_path = canonical_store_path(project_path)
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0)
        except sqlite3.Error as exc:
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        try:
            query = (
                "SELECT e.name, h.name, c.level, c.flag, c.expires_ms "
                "FROM observation_config c "
                "JOIN elements e ON e.id = c.element "
                "JOIN hosts h ON h.id = c.host "
                "WHERE (c.expires_ms IS NULL OR c.expires_ms > ?)"
            )
            params: list[Any] = [int(time.time() * 1000)]
            if host is not None:
                query += " AND h.name = ?"
                params.append(host)
            rows = conn.execute(query + " ORDER BY e.name, h.name", params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return []
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        except sqlite3.Error as exc:
            raise TraceStorageUnavailableError(
                f"tracestorage unavailable: {exc}"
            ) from exc
        finally:
            conn.close()
        return [
            {
                "element": elem,
                "host": row_host,
                "level": _LEVELS[int(level_idx)],
                "flag": bool(flag),
                "ttl_expires_ms": expires_ms,
            }
            for elem, row_host, level_idx, flag, expires_ms in rows
        ]

    db_path = _db_path(project_path)
    if not db_path.is_file():
        return []

    try:
        conn = sqlite3.connect(db_path, timeout=0)
    except sqlite3.Error as exc:
        raise TraceStorageUnavailableError(f"tracestorage unavailable: {exc}") from exc
    try:
        query = (
            "SELECT element_address, host, level, flag, ttl_expires_ms "
            "FROM host_trace_config WHERE (ttl_expires_ms IS NULL OR ttl_expires_ms > ?)"
        )
        params = [int(time.time() * 1000)]
        if host is not None:
            query += " AND host = ?"
            params.append(host)
        rows = conn.execute(
            query + " ORDER BY element_address, host", params
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return []
        raise TraceStorageUnavailableError(f"tracestorage unavailable: {exc}") from exc
    except sqlite3.Error as exc:
        raise TraceStorageUnavailableError(f"tracestorage unavailable: {exc}") from exc
    finally:
        conn.close()
    return [
        {
            "element": element,
            "host": row_host,
            "level": level,
            "flag": bool(flag),
            "ttl_expires_ms": expires_ms,
        }
        for element, row_host, level, flag, expires_ms in rows
    ]


def _ancestor_chain(storage: StorageAdapter, element_id: str) -> list[Any]:
    """``element_id`` followed by its parent, grandparent, etc., each as the
    ``Element`` read from ``storage``. Stops at the first element with no
    parent, a missing element, or a cycle (defensively, so a corrupt parent
    chain cannot loop forever).
    """
    chain = []
    seen: set[str] = set()
    current: str | None = element_id
    while current and current not in seen:
        seen.add(current)
        try:
            element = storage.read_element(current)
        except Exception:
            break
        chain.append(element)
        current = element.parent
    return chain


@implements("COM-537", "COM-537.resolve_trace_level")
def resolve_trace_level(
    project_path: str | Path,
    storage: StorageAdapter,
    *,
    element: str,
    host: str,
) -> dict[str, Any]:
    """Effective trace level of ``element`` on ``host`` (COM-537).

    Walks ``element`` and its ancestors (parent, grandparent, ...): the
    first one with a host trace-config record (COM-569's :func:`get_trace`)
    wins. With no record anywhere on the chain, the nearest `trace` default
    from the element files supplies the level, else ``warn``. When
    tracestorage is unavailable, the file default is returned and the answer
    is marked ``configless`` (computed without the host configuration).



    """
    chain = _ancestor_chain(storage, element)

    configless = False
    try:
        for ancestor in chain:
            record = get_trace(project_path, element=ancestor.id, host=host)
            if record["level"] is not None:
                return {
                    "element": element,
                    "host": host,
                    "level": record["level"],
                    "source": "host",
                    "from_element": ancestor.id,
                    "configless": False,
                }
    except TraceStorageUnavailableError:
        configless = True

    for ancestor in chain:
        default_level = ancestor.attributes.get("trace")
        if default_level:
            return {
                "element": element,
                "host": host,
                "level": default_level,
                "source": "default",
                "from_element": ancestor.id,
                "configless": configless,
            }

    return {
        "element": element,
        "host": host,
        "level": "warn",
        "source": "default",
        "from_element": None,
        "configless": configless,
    }
