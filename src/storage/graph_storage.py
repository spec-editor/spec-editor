"""GraphStorage: a StorageAdapter on an embedded LadybugDB (COM-2667).

Every operation is answered by the database; no element file is walked. The
database holds one ``Element`` node per element (the full element as encoded
data) and these index structures, each a node table plus a relationship table
so that a lookup is a primary-key hit and a traversal, never a scan:

- id            -- ``Element.id`` primary key
- aspect        -- ``Aspect`` nodes, ``InAspect`` edges
- element type  -- ``EType`` nodes, ``OfType`` edges
- status        -- ``Status`` nodes, ``HasStatus`` edges
- parent        -- ``Ref`` nodes, ``Parent`` edges
- relationships -- ``Link`` edges (type, role) from the element's own ``Ref``
  node to the target ``Ref``: the ``Ref`` outlives node replacement, so a
  write adds and drops only the links that changed (COM-2234)

The model revision is the database's transaction counter: a single ``Meta``
row incremented inside every write transaction.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal, cast

from src.storage.adapter import StorageAdapter
from src.storage.graph_ladybug import (
    DEFAULT_POOL_BYTES,
    REVISION_KEY,
    LadybugGraph,
    decode_element,
)
from src.storage.models import (
    DeprecateWithLiveChildrenError,
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementStatus,
    ElementSummary,
    RelationshipEntry,
    StatusChangeActorMissingError,
    WriteResult,
    element_to_summary,
    merge_provenance,
)
from src.tracing import implements, implements_module

implements_module("COM-2667")

_POOL_BYTES = DEFAULT_POOL_BYTES


class GraphStorage(LadybugGraph, StorageAdapter):
    """StorageAdapter whose whole state lives in an embedded LadybugDB.

    ``db_path`` None puts the database under ``<project>/.graph/model.lbdb``;
    ``":memory:"`` keeps it in memory.
    """

    @implements("COM-2667")
    def __init__(self, project_path: Path | str, db_path: str | None = None) -> None:
        self._project_path = Path(project_path)
        if db_path is None:
            folder = self._project_path / ".graph"
            folder.mkdir(parents=True, exist_ok=True)
            db_path = str(folder / "model.lbdb")
        self._reserved: set[str] = set()
        super().__init__(db_path, buffer_pool_size=_POOL_BYTES)

    def parent_update_lock(self) -> contextlib.AbstractContextManager:
        return self._lock

    def batch_write(self) -> contextlib.AbstractContextManager:
        return self._lock

    # -- revision -----------------------------------------------------------

    @implements("COM-2667")
    def revision_number(self) -> int:
        """The DB's transaction counter: writes since the database was created."""
        return int(
            self._run("MATCH (m:Meta {key: $k}) RETURN m.value", k=REVISION_KEY)[0][0]
        )

    def current_revision(self) -> str:
        return str(self.revision_number())

    @implements("COM-3018", "COM-3018.model_revision")
    def model_revision(self) -> str:
        return self.current_revision()

    # -- reads --------------------------------------------------------------

    def _get(self, element_id: str) -> Element | None:
        rows = self._run("MATCH (e:Element {id: $id}) RETURN e.data", id=element_id)
        return decode_element(rows[0][0]) if rows else None

    def read_element(self, element_id: str) -> Element:
        element = self._get(element_id)
        if element is None:
            raise KeyError(element_id)
        return element

    def exists(self, element_id: str) -> bool:
        return bool(self._run("MATCH (e:Element {id: $id}) RETURN e.id", id=element_id))

    @staticmethod
    def _page(rows: list[list[Any]], offset: int, limit: int) -> list[ElementSummary]:
        summaries = [element_to_summary(decode_element(r[0])) for r in rows]
        if offset:
            summaries = summaries[offset:]
        if limit:
            summaries = summaries[:limit]
        return summaries

    def list_all(self, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
        rows = self._run("MATCH (e:Element) RETURN e.data ORDER BY e.seq")
        return self._page(rows, offset, limit)

    def list_aspect(
        self, aspect_name: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        rows = self._run(
            "MATCH (e:Element)-[:InAspect]->(:Aspect {name: $a}) "
            "RETURN e.data ORDER BY e.seq",
            a=aspect_name,
        )
        return self._page(rows, offset, limit)

    @implements("COM-3018", "COM-3018.list_by_type")
    def list_by_type(self, aspect_name: str, element_type: str) -> list[ElementSummary]:
        rows = self._run(
            "MATCH (:Aspect {name: $a})<-[:InAspect]-(e:Element)-[:OfType]->"
            "(:EType {name: $t}) RETURN e.data ORDER BY e.id",
            a=aspect_name,
            t=element_type,
        )
        return self._page(rows, 0, 0)

    @implements("COM-3018", "COM-3018.subtree_ids")
    def subtree_ids(self, roots: str | Iterable[str]) -> set[str]:
        root_set = {roots} if isinstance(roots, str) else set(roots)
        if not root_set:
            return set()
        found, pending = set(root_set), list(root_set)
        while pending:
            rows = self._run(
                "MATCH (e:Element)-[:Parent]->(:Ref {id: $p}) RETURN e.id",
                p=pending.pop(),
            )
            for (child,) in rows:
                if child not in found:
                    found.add(child)
                    pending.append(child)
        return found

    def list_by_status(self, status: ElementStatus | str) -> list[ElementSummary]:
        rows = self._run(
            "MATCH (e:Element)-[:HasStatus]->(:Status {name: $s}) "
            "RETURN e.data ORDER BY e.seq",
            s=ElementStatus(status).value,
        )
        return self._page(rows, 0, 0)

    def list_children(self, parent_id: str) -> list[ElementSummary]:
        """Elements whose ``parent`` is ``parent_id`` (parent index)."""
        rows = self._run(
            "MATCH (e:Element)-[:Parent]->(:Ref {id: $p}) RETURN e.data ORDER BY e.seq",
            p=parent_id,
        )
        return self._page(rows, 0, 0)

    def count_all(self) -> int:
        return int(self._run("MATCH (e:Element) RETURN count(e)")[0][0])

    def count_aspect(self, aspect_name: str) -> int:
        return int(
            self._run(
                "MATCH (e:Element)-[:InAspect]->(:Aspect {name: $a}) RETURN count(e)",
                a=aspect_name,
            )[0][0]
        )

    def find_related(self, element_id: str) -> list[ElementSummary]:
        """Its parent, children and outgoing links (``operation_ref`` excluded),
        sorted by id -- the FilesystemStorage result, for read parity (COM-2669)."""
        if not self.exists(element_id):
            return []
        ids: set[str] = set()
        for query in (
            "MATCH (:Ref {id: $id})-[l:Link]->(r:Ref) "
            "WHERE l.type <> 'operation_ref' RETURN r.id",
            "MATCH (:Element {id: $id})-[:Parent]->(r:Ref) RETURN r.id",
            "MATCH (s:Element)-[:Parent]->(:Ref {id: $id}) RETURN s.id",
        ):
            ids.update(r[0] for r in self._run(query, id=element_id))
        ids.discard(element_id)
        found = [self._get(i) for i in sorted(ids)]
        return [element_to_summary(e) for e in found if e is not None]

    def search(
        self, query: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        if not query:
            return []
        rows = self._run(
            "MATCH (e:Element) WHERE e.search CONTAINS $q RETURN e.data ORDER BY e.seq",
            q=query.lower(),
        )
        return self._page(rows, offset, limit)

    def get_element_path(self, element_id: str) -> str | None:
        """Elements are not files here."""
        return None

    @implements("COM-3018", "COM-3018.element_location")
    def element_location(self, element_id: str) -> str | None:
        """Elements are not files here."""
        return None

    def get_element_paths(self) -> dict[str, str]:
        return {}

    def refresh_if_changed(self) -> bool:
        return False

    # -- writes -------------------------------------------------------------

    def allocate_id(self, prefix: str) -> str:
        with self._lock:
            ids = {
                r[0]
                for r in self._run(
                    "MATCH (e:Element) WHERE e.id STARTS WITH $p RETURN e.id",
                    p=f"{prefix}-",
                )
            } | self._reserved
            nums = [
                int(i.rsplit("-", 1)[-1])
                for i in ids
                if i.startswith(f"{prefix}-") and i.rsplit("-", 1)[-1].isdigit()
            ]
            new_id = f"{prefix}-{(max(nums) + 1 if nums else 1):03d}"
            self._reserved.add(new_id)
            return new_id

    def _seq_of(self, element_id: str) -> int | None:
        rows = self._run("MATCH (e:Element {id: $id}) RETURN e.seq", id=element_id)
        return int(rows[0][0]) if rows else None

    def _find_by_title(self, element: Element) -> str | None:
        rows = self._run(
            "MATCH (:Aspect {name: $a})<-[:InAspect]-(e:Element)-[:OfType]->"
            "(:EType {name: $t}) WHERE lower(trim(e.title)) = $title "
            "RETURN e.id, e.data ORDER BY e.seq",
            a=element.aspect,
            t=element.element_type,
            title=element.title.strip().lower(),
        )
        for found_id, raw in rows:
            if (decode_element(raw).parent or None) == (element.parent or None):
                return found_id
        return None

    def _set_child(self, parent_id: str, child_id: str, present: bool) -> None:
        parent = self._get(parent_id)
        if parent is None or (child_id in parent.children) == present:
            return
        parent.children = (
            [*parent.children, child_id]
            if present
            else [c for c in parent.children if c != child_id]
        )
        self.sync_element(parent, cast(int, self._seq_of(parent_id)))

    @implements("COM-2667")
    def write_element(
        self,
        element: Element,
        dedupe_by_title: bool = True,
        id_prefix: str | None = None,
        intent: Literal["create", "update"] | None = None,
        actor: str | None = None,
        run_id: str | None = None,
    ) -> WriteResult:
        with self._transaction():
            return self._write(element, dedupe_by_title, id_prefix, intent, actor)

    @implements("COM-2902")
    def _write(
        self,
        element: Element,
        dedupe_by_title: bool,
        id_prefix: str | None,
        intent: str | None,
        actor: str | None,
    ) -> WriteResult:
        if id_prefix:
            element.id = self.allocate_id(id_prefix)
            intent = "create"
        existing = self._get(element.id)
        if intent == "create" and existing is not None:
            raise ElementIdConflictError(element.id)
        if intent == "update" and existing is None:
            raise ElementNotFoundForUpdateError(element.id)

        kept: list[str] = []
        old_parent: str | None = None
        if existing is not None:
            old_parent = existing.parent
            if not element.parent and existing.parent:
                element.parent = existing.parent
                kept.append("parent")
            if not element.content and existing.content:
                element.content = existing.content
                kept.append("content")
            if not element.title and existing.title:
                element.title = existing.title
                kept.append("title")
            element.attributes = {**existing.attributes, **element.attributes}
            if existing.provenance is not None or element.provenance is not None:
                if element.provenance is None and existing.provenance is not None:
                    kept.append("provenance")
                element.provenance = merge_provenance(
                    existing.provenance, element.provenance
                )
            if existing.status != element.status:
                if not actor:
                    raise StatusChangeActorMissingError(
                        element.id, existing.status.value, element.status.value
                    )
                if (
                    element.status == ElementStatus.DEPRECATED
                    and "split_into_children" not in (element.tags or [])
                ):
                    live = [
                        s.id
                        for s in self.list_children(element.id)
                        if s.status != ElementStatus.DEPRECATED
                    ]
                    if live:
                        raise DeprecateWithLiveChildrenError(element.id, live)
        elif dedupe_by_title and element.title:
            twin_id = self._find_by_title(element)
            if twin_id and twin_id != element.id:
                twin = self.read_element(twin_id)
                if len(element.content or "") > len(twin.content or ""):
                    twin.content = element.content
                for rel_type, entries in (element.relationships or {}).items():
                    have = {e.target for e in twin.relationships.get(rel_type, [])}
                    twin.relationships.setdefault(rel_type, []).extend(
                        RelationshipEntry(role=e.role, target=e.target)
                        for e in entries
                        if e.target not in have
                    )
                twin.children = sorted({*twin.children, *element.children})
                twin.derived_from = sorted({*twin.derived_from, *element.derived_from})
                if element.provenance is not None:
                    twin.provenance = merge_provenance(
                        twin.provenance, element.provenance
                    )
                self.sync_element(twin, cast(int, self._seq_of(twin_id)))
                return WriteResult(element_id=twin_id, merged=True)

        element.attributes = {
            k: v for k, v in element.attributes.items() if v is not None
        }
        seq = self._seq_of(element.id) if existing is not None else None
        if seq is None:
            seq = self.revision_number()
        self.sync_element(element, seq)
        if old_parent and old_parent != element.parent:
            self._set_child(old_parent, element.id, False)
        if element.parent:
            self._set_child(element.parent, element.id, True)
        self._reserved.discard(element.id)
        return WriteResult(element_id=element.id, kept_fields=kept)

    @implements("COM-2667")
    def delete_element(self, element_id: str) -> None:
        with self._transaction():
            element = self._get(element_id)
            if element is None:
                return
            sources = [
                r[0]
                for r in self._run(
                    "MATCH (s:Ref)-[:Link]->(:Ref {id: $id}) RETURN DISTINCT s.id",
                    id=element_id,
                )
            ]
            children = [c.id for c in self.list_children(element_id)]
            self._run("MATCH (e:Element {id: $id}) DETACH DELETE e", id=element_id)
            self._run("MATCH (:Ref {id: $id})-[l:Link]->() DELETE l", id=element_id)
            if element.parent:
                self._set_child(element.parent, element_id, False)
            for other_id in {*sources, *children} - {element_id}:
                other = self._get(other_id)
                if other is None:
                    continue
                if other.parent == element_id:
                    other.parent = None
                other.children = [c for c in other.children if c != element_id]
                other.derived_from = [t for t in other.derived_from if t != element_id]
                other.covered_by = [t for t in other.covered_by if t != element_id]
                other.relationships = {
                    k: kept
                    for k, v in other.relationships.items()
                    if (kept := [e for e in v if e.target != element_id])
                }
                self.sync_element(other, cast(int, self._seq_of(other_id)))
