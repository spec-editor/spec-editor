"""Element lineage traversal — data layer behind WID-062.



Builds the full transitive chain of relationships around one element, split
into two directions:

- ``up`` (ancestors — "what justifies this element"): the element's own
  ``parent`` and ``derived_from``, plus any relationship (from the generic
  ``relationships`` dict — see ``src.storage.models.RelationshipEntry``)
  declared by *another* element that targets this one.
- ``down`` (descendants — "what follows from this element"): the element's
  own ``children`` and ``covered_by``, plus any relationship this element
  itself declares in its ``relationships`` dict.

The generic ``relationships`` dict has no per-type notion of direction in
the methodology model (a type like ``consists_of``/``refines``/``builds``
reads naturally as "down", but nothing declares that formally) — so, absent
such a declaration, an entry is classified structurally: the element that
*declares* the entry sits above the element it points at ("down" from the
declaring side, "up" from the target's side). This is deterministic and
never needs to read any element's content beyond the summary cache.

Traversal is transitive to the leaves in each direction, grouped at every
level by relationship type (``parent``, ``derived_from``, ``covered_by``, or
a custom ``relationships`` dict key). A node that would repeat an element
already on the current path is marked ``cycle: True`` and not expanded
further — this is what bounds traversal on a graph with cycles; it never
loops or hangs. The same node reached via two different (non-cyclic)
branches is shown once per branch, since each branch is its own
justification/consequence path.

Suspect-link state (FIE-027 — ``suspect``/``changed_side``/``changed_at``)
is passed through unchanged for edges backed by a ``RelationshipEntry``
(the generic ``relationships`` dict); this module computes no suspect
semantics of its own. Structural edges (``parent``/``children``/
``derived_from``/``covered_by``) carry no ``RelationshipEntry`` and so have
no suspect state (``suspect: None``) — per WID-062, missing suspect data
never blocks building or returning the lineage.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from src.storage.adapter import StorageAdapter
from src.storage.models import ElementSummary, RelationshipEntry
from src.storage.relationships import build_version_map, compute_suspect_state
from src.tracing import implements_module

implements_module("WID-062")


__all__ = ["build_lineage"]


class _Edge(NamedTuple):
    up_id: str
    down_id: str
    rel_type: str
    entry: RelationshipEntry | None


def _build_edge_index(
    summaries: list[ElementSummary],
) -> tuple[dict[str, list[_Edge]], dict[str, list[_Edge]]]:
    """One pass over every element's summary, producing adjacency maps for
    both traversal directions. ``ancestors_of[x]`` holds the edges whose
    ``up_id`` is an ancestor reachable directly from ``x``; ``descendants_of[x]``
    holds the edges whose ``down_id`` is a descendant reachable directly from
    ``x``. Deduplicated by ``(up_id, down_id, rel_type)`` so a structural
    edge declared consistently on both ends (e.g. ``parent``/``children``)
    is not walked twice.
    """
    ancestors_of: dict[str, list[_Edge]] = {}
    descendants_of: dict[str, list[_Edge]] = {}
    seen: set[tuple[str, str, str]] = set()

    def add(
        up_id: str, down_id: str, rel_type: str, entry: RelationshipEntry | None = None
    ) -> None:
        key = (up_id, down_id, rel_type)
        if key in seen:
            return
        seen.add(key)
        edge = _Edge(up_id, down_id, rel_type, entry)
        ancestors_of.setdefault(down_id, []).append(edge)
        descendants_of.setdefault(up_id, []).append(edge)

    for summary in summaries:
        eid = summary.id
        if summary.parent:
            add(summary.parent, eid, "parent")
        for child_id in summary.children:
            add(eid, child_id, "parent")
        for ancestor_id in summary.derived_from:
            add(ancestor_id, eid, "derived_from")
        for descendant_id in summary.covered_by:
            add(eid, descendant_id, "covered_by")
        for rel_type, entries in summary.relationships.items():
            for entry in entries:
                add(eid, entry.target, rel_type, entry)

    return ancestors_of, descendants_of


def _node_view(summary: ElementSummary) -> dict[str, Any]:
    return {
        "id": summary.id,
        "title": summary.title,
        "aspect": summary.aspect,
        "status": summary.status.value,
    }


def _walk(
    node_id: str,
    *,
    direction: str,
    path: frozenset[str],
    adjacency: dict[str, list[_Edge]],
    elements: dict[str, ElementSummary],
    version_map: dict[str, str | None],
    project_path: str | None,
) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for edge in adjacency.get(node_id, []):
        neighbor_id = edge.up_id if direction == "up" else edge.down_id
        neighbor = elements.get(neighbor_id)
        if neighbor is None:
            continue  # dangling reference — nothing to show

        node = _node_view(neighbor)
        if edge.entry is not None:
            node.update(
                compute_suspect_state(
                    edge.entry,
                    source_id=edge.up_id,
                    target_id=edge.down_id,
                    version_map=version_map,
                    project_path=project_path,
                )
            )
        else:
            node["suspect"] = None
            node["changed_side"] = None
            node["changed_at"] = None

        if neighbor_id in path:
            node["cycle"] = True
        else:
            node["cycle"] = False
            sub_groups = _walk(
                neighbor_id,
                direction=direction,
                path=path | {neighbor_id},
                adjacency=adjacency,
                elements=elements,
                version_map=version_map,
                project_path=project_path,
            )
            if sub_groups:
                node["groups"] = sub_groups

        groups.setdefault(edge.rel_type, []).append(node)
    return groups


def build_lineage(
    storage: StorageAdapter,
    element_id: str,
    *,
    project_path: str | None = None,
) -> dict[str, Any]:
    """Full ancestor/descendant lineage of ``element_id`` (WID-062).

    Returns ``{"root": {id, title, aspect, status}, "up": groups, "down": groups}``
    where ``groups`` is ``{relationship_type: [node, ...]}`` and each ``node``
    is ``{id, title, aspect, status, suspect, changed_side, changed_at,
    cycle, "groups": groups}`` (``groups`` omitted once a branch has no
    further nodes in that direction).

    Built entirely from ``storage.list_all()`` (the summary cache), so it
    costs no per-element content reads beyond that one scan, matching
    ``find_related``/``annotate_relationships``. Raises ``KeyError`` if
    ``element_id`` does not exist.
    """
    summaries = storage.list_all()
    elements = {s.id: s for s in summaries}
    if element_id not in elements:
        raise KeyError(element_id)

    ancestors_of, descendants_of = _build_edge_index(summaries)
    version_map = build_version_map(storage)
    path = frozenset({element_id})

    return {
        "root": _node_view(elements[element_id]),
        "up": _walk(
            element_id,
            direction="up",
            path=path,
            adjacency=ancestors_of,
            elements=elements,
            version_map=version_map,
            project_path=project_path,
        ),
        "down": _walk(
            element_id,
            direction="down",
            path=path,
            adjacency=descendants_of,
            elements=elements,
            version_map=version_map,
            project_path=project_path,
        ),
    }
