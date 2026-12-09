"""Embedded LadybugDB graph backend and flat-memory node/edge sync (COM-2234).

Manages the embedded LadybugDB database, prepared query execution, periodic
WAL checkpointing, and in-place element node and index-edge updates
(``sync_element``) so native memory stays proportional to the model rather than
growing with the number of updates.
"""

from __future__ import annotations

import base64
import contextlib
import threading
from collections.abc import Iterator
from typing import Any, cast

import ladybug as lb

from src.storage.models import Element
from src.tracing import implements, implements_module

implements_module("COM-2234")

DEFAULT_POOL_BYTES = 64 * 1024 * 1024
_MAX_DB_BYTES = 1 << 30
_MAX_THREADS = 2
# COM-2234: checkpoint every 1 MB of WAL. The update versions in-place writes
# keep until a checkpoint live in the buffer pool; at the 16 MB default they
# fill it. Checkpointing often keeps native memory proportional to the model.
_CHECKPOINT_BYTES = 1 << 20
# COM-2234: ...and after this many write transactions. Every committed update
# pins its versions (~75 KB of buffer pool for a small element) until a
# checkpoint, while it adds only ~1.5 KB of WAL: by WAL size alone the 64 MB
# pool is full after ~750 small updates, long before the 1 MB threshold.
_CHECKPOINT_WRITES = 100
REVISION_KEY = "revision"

_SCHEMA = (
    "CREATE NODE TABLE IF NOT EXISTS Element(id STRING PRIMARY KEY, seq INT64, "
    "title STRING, search STRING, data STRING)",
    "CREATE NODE TABLE IF NOT EXISTS Aspect(name STRING PRIMARY KEY)",
    "CREATE NODE TABLE IF NOT EXISTS EType(name STRING PRIMARY KEY)",
    "CREATE NODE TABLE IF NOT EXISTS Status(name STRING PRIMARY KEY)",
    "CREATE NODE TABLE IF NOT EXISTS Ref(id STRING PRIMARY KEY)",
    "CREATE NODE TABLE IF NOT EXISTS Meta(key STRING PRIMARY KEY, value INT64)",
    "CREATE REL TABLE IF NOT EXISTS InAspect(FROM Element TO Aspect)",
    "CREATE REL TABLE IF NOT EXISTS OfType(FROM Element TO EType)",
    "CREATE REL TABLE IF NOT EXISTS HasStatus(FROM Element TO Status)",
    "CREATE REL TABLE IF NOT EXISTS Parent(FROM Element TO Ref)",
    "CREATE REL TABLE IF NOT EXISTS Link(FROM Ref TO Ref, type STRING, role STRING)",
)


def encode_element(element: Element) -> str:
    # LadybugDB's string binding rewrites JSON-looking text: store base64.
    return base64.b64encode(element.model_dump_json().encode()).decode()


def decode_element(raw: str) -> Element:
    return Element.model_validate_json(base64.b64decode(raw))


def _link_targets(element: Element) -> list[tuple[str, str, str]]:
    """``(target, type, role)`` of every relationship edge of ``element``."""
    out: list[tuple[str, str, str]] = []
    for rel_type, entries in (element.relationships or {}).items():
        for entry in entries:
            out.append((entry.target, rel_type, entry.role))
    out += [(t, "derived_from", "derived_from") for t in element.derived_from or []]
    out += [(t, "covered_by", "covered_by") for t in element.covered_by or []]
    out += [(t, "child", "child") for t in element.children or []]
    return out


class LadybugGraph:
    """Embedded LadybugDB database connection, prepared query runner, and node/edge sync."""

    @implements("COM-1848")
    def __init__(
        self, db_path: str, *, buffer_pool_size: int = DEFAULT_POOL_BYTES
    ) -> None:
        self._db = lb.Database(
            db_path,
            buffer_pool_size=buffer_pool_size,
            max_db_size=_MAX_DB_BYTES,
            max_num_threads=_MAX_THREADS,
            checkpoint_threshold=_CHECKPOINT_BYTES,
        )
        self._conn = lb.Connection(self._db)
        self._lock = threading.RLock()
        self._prepared: dict[str, Any] = {}
        self._writes_since_checkpoint = 0
        for statement in _SCHEMA:
            self._run(statement)
        if not self._run("MATCH (m:Meta {key: $k}) RETURN m.value", k=REVISION_KEY):
            self._run(
                "CREATE (:Meta {key: $k, value: 0})",
                k=REVISION_KEY,
            )

    def close(self) -> None:
        """Release the connection before its owning native database."""
        try:
            self._conn.close()
        finally:
            self._db.close()

    @implements("COM-2234")
    def _run(self, query: str, **params: Any) -> list[list[Any]]:
        # COM-2234: plan each query text once; re-planning per call grows native memory
        prepared = self._prepared.get(query)
        if prepared is None:
            prepared = self._prepared[query] = self._conn.prepare(query)
        result = cast(lb.QueryResult, self._conn.execute(prepared, params))
        try:
            rows: list[list[Any]] = []
            while result.has_next():
                rows.append(cast(list[Any], result.get_next()))
            return rows
        finally:
            result.close()

    @contextlib.contextmanager
    @implements("COM-2234", note="every ``_CHECKPOINT_WRITES`` committed writes a")
    def _transaction(self) -> Iterator[None]:
        """One DB transaction; the revision counter moves with it.

        CHECKPOINT releases the update versions they pinned in the buffer
        pool, so native memory stays flat however many updates the process
        makes. A failed statement has already rolled the transaction back; the
        original error (e.g. a buffer pool exhaustion) is the one raised.
        """
        with self._lock:
            self._run("BEGIN TRANSACTION")
            try:
                self._run(
                    "MATCH (m:Meta {key: $k}) SET m.value = m.value + 1",
                    k=REVISION_KEY,
                )
                yield
            except BaseException:
                with contextlib.suppress(RuntimeError):  # already rolled back
                    self._run("ROLLBACK")
                raise
            self._run("COMMIT")
            self._writes_since_checkpoint += 1
            if self._writes_since_checkpoint >= _CHECKPOINT_WRITES:
                self._run("CHECKPOINT")
                self._writes_since_checkpoint = 0

    def _ensure(self, table: str, key: str, value: str) -> None:
        if not self._run(f"MATCH (n:{table} {{{key}: $v}}) RETURN n.{key}", v=value):
            self._run(f"CREATE (:{table} {{{key}: $v}})", v=value)

    @implements("COM-2234", note="an unchanged element is skipped; an existing node")
    def sync_element(self, element: Element, seq: int) -> None:
        """Update the node and the index edges of ``element`` (in a transaction).

        is updated in place and only the index edges that changed are dropped
        and added. Replacing the node (DETACH DELETE + CREATE) left every old
        row and string in the database, so a checkpoint grew with the number
        of updates until it exhausted the buffer pool.
        """
        data = encode_element(element)
        rows = self._run(
            "MATCH (e:Element {id: $id}) RETURN e.seq, e.data", id=element.id
        )
        if rows and int(rows[0][0]) == seq and rows[0][1] == data:
            return
        old = decode_element(rows[0][1]) if rows else None
        search = f"{element.id}\n{element.title}\n{element.content}".lower()
        self._run(
            "MATCH (e:Element {id: $id}) "
            "SET e.seq = $seq, e.title = $title, e.search = $search, e.data = $data"
            if old is not None
            else "CREATE (:Element {id: $id, seq: $seq, title: $title, "
            "search: $search, data: $data})",
            id=element.id,
            seq=seq,
            title=element.title,
            search=search,
            data=data,
        )
        for table, rel, key, value, before in (
            ("Aspect", "InAspect", "name", element.aspect, old.aspect if old else None),
            (
                "EType",
                "OfType",
                "name",
                element.element_type,
                old.element_type if old else None,
            ),
            (
                "Status",
                "HasStatus",
                "name",
                element.status.value,
                old.status.value if old else None,
            ),
            (
                "Ref",
                "Parent",
                "id",
                element.parent or None,
                (old.parent or None) if old else None,
            ),
        ):
            if old is not None and before == value:
                continue
            if old is not None:
                self._run(
                    f"MATCH (:Element {{id: $id}})-[l:{rel}]->() DELETE l",
                    id=element.id,
                )
            if value:
                self._ensure(table, key, value)
                self._run(
                    f"MATCH (e:Element {{id: $id}}), (n:{table} {{{key}: $v}}) "
                    f"CREATE (e)-[:{rel}]->(n)",
                    id=element.id,
                    v=value,
                )
        self._ensure("Ref", "id", element.id)
        want = set(_link_targets(element))
        have = {
            (r[0], r[1], r[2])
            for r in self._run(
                "MATCH (:Ref {id: $id})-[l:Link]->(r:Ref) RETURN r.id, l.type, l.role",
                id=element.id,
            )
        }
        for target, rel_type, role in sorted(have - want):
            self._run(
                "MATCH (:Ref {id: $id})-[l:Link]->(:Ref {id: $t}) "
                "WHERE l.type = $ty AND l.role = $ro DELETE l",
                id=element.id,
                t=target,
                ty=rel_type,
                ro=role,
            )
        for target, rel_type, role in sorted(want - have):
            self._ensure("Ref", "id", target)
            self._run(
                "MATCH (s:Ref {id: $id}), (r:Ref {id: $t}) "
                "CREATE (s)-[:Link {type: $ty, role: $ro}]->(r)",
                id=element.id,
                t=target,
                ty=rel_type,
                ro=role,
            )
