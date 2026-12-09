"""Suspect-link state for relationships (ENT-002 extension, backend of WID-063).





A relationship (:class:`~src.storage.models.RelationshipEntry`) stores
``linked_at`` (creation, or last user confirmation) plus a content
fingerprint of both its endpoints as of that moment (``source_version``/
``target_version``, see :func:`~src.storage.models.content_fingerprint`).
The fingerprint covers only an element's substantive fields —
title/status/attributes/content — and deliberately excludes
relationships/parent/children, so that editing the relationship graph
itself (this link, or any other link on the same element) can never trip
suspicion on its own; only a change to the endpoint's own content does.

:func:`compute_suspect_state`/:func:`annotate_relationships` recompute
suspicion by comparing each endpoint's *current* fingerprint against the
entry's stored version snapshot. They take that current fingerprint from a
``version_map`` (:func:`build_version_map`) built once from the storage
adapter's already-loaded summary cache (``storage.list_all()``,
``ElementSummary.content_hash`` — populated when the summary was built,
see ``src/storage/models.py``) rather than re-reading any element's
content, so annotating every relationship in a bulk read/query path (the
element tree, the pedigree dialog, metrics) costs no extra content reads
beyond the one full-summary scan the caller already does.

:func:`refresh_snapshot` is the persistence-layer half of the "confirm
link" action (link creation, and re-confirmation by a user): it resets
``linked_at``/the version snapshots and, when a confirming user is given,
records ``confirmed_by``/``confirmed_at``. Unlike the read path, it always
needs both endpoints' full, current content — there is nothing to join
against yet, since it is what produces the very snapshot the read path
later joins against.

A relationship stored before these fields existed simply has no snapshot
(``linked_at is None``) — :func:`annotate_relationships` reads it with an
explicit ``has_snapshot=False`` marker and never treats it as suspect
(FIE-033), and reading it never mutates storage. Backfilling those
snapshots is a one-off, explicit, journaled data migration — REQ-010's own
named exception — run via ``spec-editor migrate``
(:func:`src.cli.commands_migrate._migrate_relationship_snapshots`), not an
implicit side effect of a read.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.storage.models import (
    Element,
    ElementSummary,
    RelationshipEntry,
    content_fingerprint,
)
from src.tracing import implements, implements_module

implements_module("ENT-002", "FIE-027", "WID-063")


__all__ = [
    "content_fingerprint",
    "snapshot_endpoints",
    "refresh_snapshot",
    "build_version_map",
    "compute_suspect_state",
    "annotate_relationships",
    "element_has_suspect_relationships",
]


def snapshot_endpoints(source: Element, target: Element) -> tuple[str, str]:
    """Fingerprints to store on a new :class:`RelationshipEntry` at link creation."""
    return content_fingerprint(source), content_fingerprint(target)


def refresh_snapshot(
    entry: RelationshipEntry,
    source: Element,
    target: Element,
    *,
    confirmed_by: str | None = None,
) -> None:
    """Reset ``entry``'s ``linked_at``/version snapshots to both endpoints'
    current content fingerprints, as of now — the persistence-layer half of
    the FIE-027/WID-063 "confirm link" action (used both at link creation
    and when a user re-confirms an existing, possibly-suspect link). Clears
    suspicion: a subsequent :func:`compute_suspect_state` call will find
    both sides match again.

    When ``confirmed_by`` is given (a user explicitly confirming the link,
    as opposed to plain creation), also records ``confirmed_by``/
    ``confirmed_at``. Link creation/re-creation should leave it ``None`` —
    a fresh link has not been confirmed by anyone yet.
    """
    entry.linked_at = datetime.now(UTC).isoformat()
    entry.source_version, entry.target_version = snapshot_endpoints(source, target)
    if confirmed_by is not None:
        entry.confirmed_by = confirmed_by
        entry.confirmed_at = entry.linked_at
    else:
        entry.confirmed_by = None
        entry.confirmed_at = None


def _latest_change_ts(project_path: str | Path | None, element_id: str) -> str | None:
    """Best-effort timestamp of ``element_id``'s most recent recorded change,
    from the ``element_versions`` journal projection. ``None`` when no
    ``project_path`` was given, the journal is disabled, or there is no
    recorded history for this element.
    """
    if not project_path:
        return None
    try:
        from src.journal.projections import get_projection

        state = get_projection(project_path, "element_versions")
    except Exception:
        return None
    versions = state.get("elements", {}).get(element_id, {}).get("versions") or []
    return versions[-1]["ts"] if versions else None


def build_version_map(storage: Any) -> dict[str, str | None]:
    """``{element_id: content_hash}`` for every element in ``storage``.

    Sourced entirely from ``storage.list_all()`` — the summary cache the
    caller already has resident in memory — so building this map involves
    no per-element content reads. Build it once per bulk read/query call
    (the element tree, the pedigree dialog, metrics) and pass it to every
    :func:`compute_suspect_state`/:func:`annotate_relationships` call in
    that pass; an id missing from the map (a relationship target that no
    longer exists) simply maps to ``None``, which reads as "not suspect —
    nothing to compare against" below.
    """
    return {summary.id: summary.content_hash for summary in storage.list_all()}


def compute_suspect_state(
    entry: RelationshipEntry,
    *,
    source_id: str,
    target_id: str,
    version_map: dict[str, str | None],
    project_path: str | Path | None = None,
) -> dict[str, Any]:
    """Recompute suspect-link state for one relationship entry.

    Compares ``entry``'s stored snapshot hashes against ``source_id``'s/
    ``target_id``'s current content hash, looked up in ``version_map``
    (:func:`build_version_map`) — no element content is read here. An
    entry with no snapshot recorded (a link created before this field
    existed), or a side missing from ``version_map`` (a deleted element),
    is never suspect on that side — there is nothing to compare against.

    Returns ``{"suspect": bool, "changed_side": "source"|"target"|"both"|None,
    "changed_at": str|None}``. ``changed_at`` is best-effort (``None`` if the
    journal has no history for the changed side).
    """
    source_hash = version_map.get(source_id)
    target_hash = version_map.get(target_id)
    source_changed = bool(
        entry.source_version
        and source_hash is not None
        and source_hash != entry.source_version
    )
    target_changed = bool(
        entry.target_version
        and target_hash is not None
        and target_hash != entry.target_version
    )

    if source_changed and target_changed:
        changed_side = "both"
        changed_at = max(
            filter(
                None,
                [
                    _latest_change_ts(project_path, source_id),
                    _latest_change_ts(project_path, target_id),
                ],
            ),
            default=None,
        )
    elif source_changed:
        changed_side = "source"
        changed_at = _latest_change_ts(project_path, source_id)
    elif target_changed:
        changed_side = "target"
        changed_at = _latest_change_ts(project_path, target_id)
    else:
        changed_side = None
        changed_at = None

    return {
        "suspect": changed_side is not None,
        "changed_side": changed_side,
        "changed_at": changed_at,
    }


@implements("FIE-033")
def annotate_relationships(
    element: Element | ElementSummary,
    *,
    version_map: dict[str, str | None],
    project_path: str | Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Every relationship on ``element``, each paired with its suspect state.

    ``{rel_type: [{"role", "target", "suspect", "changed_side", "changed_at",
    "has_snapshot"}, ...]}``. ``has_snapshot`` is the FIE-033 explicit
    marker for a link whose ``linked_at``/version snapshot has not been
    migrated yet (see ``spec-editor migrate``) — never an error, and never
    itself suspect. Read-only, and — given a pre-built ``version_map`` —
    costs no element content reads at all, per the module docstring.


    """
    from src.storage.filesystem import relationship_record_ids

    record_ids = relationship_record_ids(element)
    result: dict[str, list[dict[str, Any]]] = {}
    for rel_type, entries in element.relationships.items():
        annotated = []
        for entry, record_id in zip(entries, record_ids[rel_type], strict=True):
            state = compute_suspect_state(
                entry,
                source_id=element.id,
                target_id=entry.target,
                version_map=version_map,
                project_path=project_path,
            )
            annotated.append(
                {
                    "id": record_id,
                    "role": entry.role,
                    "target": entry.target,
                    "has_snapshot": entry.linked_at is not None,
                    "resolved_at": entry.resolved_at,
                    **state,
                }
            )
        result[rel_type] = annotated
    return result


@implements("WID-063")
def element_has_suspect_relationships(
    annotated: dict[str, list[dict[str, Any]]],
) -> bool:
    """True if any relationship in ``annotated`` (:func:`annotate_relationships`'s
    return value) is suspect — the per-element "has at least one suspect
    link" badge aggregate (WID-063). Derived from data already computed by
    :func:`annotate_relationships`, so it costs nothing extra to call.


    """
    return any(state["suspect"] for entries in annotated.values() for state in entries)
