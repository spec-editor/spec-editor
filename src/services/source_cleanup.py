"""cleanup_deprecated_sources: delete closed sources whose knowledge lives in elements.

Operation ``cleanup_deprecated_sources`` of MOD-001 (MCP tool and CLI
``source cleanup``). It selects every source SRC-* of any kind that is
deprecated, has at least one confirmed linked requirement and no linked
element outside confirmed or deprecated. A deprecated source with no
confirmed requirement is reported, never deleted. A source is blocked when an element body only says
``see SRC-x`` instead of stating the definition itself. Dry-run is the
default; deletion needs the owner's approval once per batch and journals one
event per deleted source.



"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from src.storage.adapter import StorageAdapter
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-928", "MOD-001.cleanup_deprecated_sources")


DELETED_EVENT = "source/cleanup-deleted"
NO_REQUIREMENT = "no confirmed requirement"

_SOURCE_REF = re.compile(r"\bSRC-[A-Z0-9-]*\d\b")
_SEE_REF = re.compile(r"\bsee\s+SRC-[A-Z0-9-]*\d\b", re.IGNORECASE)


def _status(element: Any) -> str:
    status = getattr(element, "status", "")
    return str(getattr(status, "value", status) or "")


def _targets(element: Any) -> set[str]:
    return {
        rel.target
        for rels in (getattr(element, "relationships", None) or {}).values()
        for rel in rels
    }


@implements("COM-928")
def is_fixed_defect(element: Any) -> bool:
    """True for a defect source SRC-BUG-* that is fixed.

    Used by ``cleanup_fixed_bugs``: fixed means deprecated by
    ``close_released_source`` with a ``delivered: <record>`` reason, or
    confirmed and released. Any other deprecated defect is not fixed.


    """
    if not element.id.startswith("SRC-BUG-"):
        return False
    attributes = getattr(element, "attributes", None) or {}
    status = _status(element)
    if status == "deprecated":
        return str(attributes.get("closed_reason") or "").startswith("delivered:")
    return status == "confirmed" and attributes.get("phase") == "released"


def _criterion_in_model(
    storage: Any, source: Any, analysis: dict, criterion: str
) -> bool:
    """Whether a point_coverage criterion is carried by a model element.

    ``ELEM#AC-n`` must name an existing acceptance criterion of ``ELEM``; a
    bare index names the analysis document's criterion, which must sit on its
    target element with this source as its origin.
    """
    element_id, _, ac_id = criterion.partition("#")
    if not ac_id:
        document = analysis.get("document") or {}
        acceptance = document.get("acceptance") or []
        changes = document.get("requirement_changes") or []
        try:
            target = str(acceptance[int(criterion)].get("for"))
            element_id = changes[int(target)]["id"] if target.isdigit() else target
        except (ValueError, IndexError, KeyError, TypeError):
            return False
    try:
        element = storage.read_element(element_id)
    except Exception:
        return False
    for ac in (getattr(element, "attributes", None) or {}).get("acceptance") or []:
        if (ac.get("id") == ac_id) if ac_id else (ac.get("source") == source.id):
            return True
    return False


@implements("COM-928")
def uncovered_points(storage: Any, source: Any) -> dict[str, str]:
    """E/A points of ``source`` not covered by the criteria of a model element.

    A point is covered when its ``point_coverage`` entry is ``covered`` and its
    criterion is found on a model element. A source without numbered points
    has nothing uncovered.


    """
    analysis = (getattr(source, "attributes", None) or {}).get("analysis") or {}
    points = {
        pid: text
        for pid, text in (analysis.get("source_points") or {}).items()
        if pid[:1] in ("E", "A")
    }
    covered = {
        entry.get("point")
        for entry in analysis.get("point_coverage") or []
        if entry.get("status") == "covered"
        and _criterion_in_model(
            storage, source, analysis, str(entry.get("criterion") or "")
        )
    }
    return {pid: text for pid, text in points.items() if pid not in covered}


def only_refers_to_source(content: str, source_id: str) -> bool:
    """True when the body says no more than ``see SRC-x`` for ``source_id``."""
    if not _SEE_REF.search(content) or source_id not in content:
        return False
    rest = _SOURCE_REF.sub("", _SEE_REF.sub("", content))
    return not re.search(r"\w", rest)


def cleanup_deprecated_sources(
    storage: StorageAdapter,
    *,
    approved: bool = False,
    project_path: str | Path | None = None,
) -> dict[str, Any]:
    """Report (dry-run) or delete (``approved``) closed sources of any kind."""
    elements = storage.list_all()
    project_path = project_path or getattr(storage, "_project_path", None)

    deletable: list[str] = []
    blocked: list[dict[str, str]] = []
    reported: list[dict[str, str]] = []
    for src in elements:
        if not src.id.startswith("SRC-"):
            continue
        if _status(src) != "deprecated":
            continue
        outgoing = _targets(src)
        linked = [
            e
            for e in elements
            if e.id != src.id
            and (
                src.id in _targets(e)
                or src.id in (getattr(e, "derived_from", None) or [])
                or e.id in outgoing
            )
        ]
        if any(_status(e) not in ("confirmed", "deprecated") for e in linked):
            continue
        if not any(e.aspect != "sources" and _status(e) == "confirmed" for e in linked):
            reported.append({"source": src.id, "reason": NO_REQUIREMENT})
            continue
        blocker = next(
            (
                e.id
                for e in linked
                if only_refers_to_source(
                    getattr(storage.read_element(e.id), "content", "") or "", src.id
                )
            ),
            None,
        )
        if blocker:
            blocked.append({"source": src.id, "blocking_element": blocker})
        else:
            deletable.append(src.id)

    result: dict[str, Any] = {
        "status": "ok",
        "dry_run": not approved,
        "deletable": deletable,
        "blocked": blocked,
        "reported": reported,
        "deleted": [],
    }
    if not approved:
        return result

    batch = uuid.uuid4().hex[:12]
    result["batch"] = batch
    for sid in deletable:
        storage.delete_element(sid)
        emit_op_event(
            DELETED_EVENT,
            "info",
            "cleanup_deprecated_sources",
            {"source": sid, "batch": batch},
            project_path=project_path,
            elements=[sid],
            element_id="COM-928",
            operation="cleanup_deprecated_sources",
            delivery=True,
            outcome="ok",
        )
        result["deleted"].append(sid)
    return result
