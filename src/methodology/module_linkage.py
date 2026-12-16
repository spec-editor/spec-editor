"""REQ-015: cross-aspect and module links are required only where the
methodology prescribes them.

When applying an AnalysisDoc, a module parent or cross-aspect relationship is
required only where the methodology prescribes it via a declared module parent
or ``RelationshipTypeDef.required`` (with ``@implements`` code bindings
accepted where ``RelationshipTypeDef.accepts_code_binding`` is set):

* minimum links are decomposition plus prescribed cross-aspect links; an
  ``@implements`` binding (:func:`src.code_index.bindings.element_bindings`)
  satisfies the link where code is an accepted target;
* creating or changing an element without its required link refuses the
  document whole before any write, naming the element and missing relationship
  type; untouched existing elements are not refused, and deprecated entries
  are exempt;
* ``estimate.modules`` (:mod:`src.methodology.estimate`) checks identifier
  existence only (an empty list and modules created in the same document are
  accepted).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from src.tracing import implements, implements_module

implements_module("REQ-015")


#: Shape of a Modules-aspect identifier (FIE-024). The single definition both
#: REQ-015 and the ``estimate.modules`` check judge a link's target against.
MODULE_ID_RE = re.compile(r"^(?:MOD|COM)-\S+$")

#: Name of the aspect ``estimate.modules`` and the REQ-015 gate point at.
MODULES_ASPECT = "modules"


class RequirementLinkage(NamedTuple):
    """One requirement of an AnalysisDoc and the Modules-aspect elements it
    links to, as the caller resolved them.

    ``label`` is how the requirement is named back to the analyst when the gate
    rejects it — an id for an edit, a title for a create; ``modules`` are the
    links found on the change and on the element it edits (see
    :func:`is_module_link`), empty when there are none.
    """

    label: str
    modules: tuple[str, ...]


def _entry_field(entry: Any, key: str, default: Any = None) -> Any:
    if isinstance(entry, Mapping):
        return entry.get(key, default)
    return getattr(entry, key, default)


def _accepts_code_binding(rt: Any) -> bool:
    if bool(getattr(rt, "accepts_code_binding", False)):
        return True
    fields_set = getattr(rt, "model_fields_set", None) or ()
    if "accepts_code_binding" in fields_set:
        return bool(getattr(rt, "accepts_code_binding", False))
    extra = getattr(rt, "model_extra", None) or {}
    if "accepts_code_binding" in extra and extra["accepts_code_binding"] is not None:
        return bool(extra["accepts_code_binding"])
    return "implementation" in (getattr(rt, "target_aspects", None) or ())


def _declared_module_parent_type(
    methodology: Any, aspect: str, element_type: str | None
) -> str | None:
    from src.config.methodology import get_aspect

    if aspect != MODULES_ASPECT:
        return None
    aspect_def = get_aspect(methodology, aspect)
    if aspect_def is None:
        return None
    module_type_names = {et.name for et in aspect_def.element_types}
    candidates = (
        [et for et in aspect_def.element_types if et.name == element_type]
        if element_type
        else aspect_def.element_types
    )
    for et in candidates:
        if et.has_declared_parent() and et.parent in module_type_names:
            return et.parent
    return None


def _required_cross_aspect_rels(methodology: Any, aspect_name: str) -> list[Any]:
    from src.config.methodology import get_required_cross_aspect_relationships

    seen: set[str] = set()
    result: list[Any] = []
    for rt in get_required_cross_aspect_relationships(methodology, aspect_name):
        if rt.name not in seen:
            seen.add(rt.name)
            result.append(rt)
    for aspect_def in getattr(methodology, "aspects", ()) or ():
        for rt in getattr(aspect_def, "relationship_types", ()) or ():
            if (
                rt.name not in seen
                and getattr(rt, "required", False)
                and aspect_name in (getattr(rt, "source_aspects", None) or ())
                and _accepts_code_binding(rt)
            ):
                seen.add(rt.name)
                result.append(rt)
    return result


def _resolve_ref_aspect(ref: str, entries: list[Any], storage: Any) -> str | None:
    if ref.isdigit():
        idx = int(ref)
        if 0 <= idx < len(entries):
            return _entry_field(entries[idx], "aspect") or None
        return None
    for other in entries:
        other_id = _entry_field(other, "id")
        if other_id is not None and other_id == ref:
            return _entry_field(other, "aspect") or None
    if storage is not None:
        try:
            return storage.read_element(ref).aspect
        except KeyError:
            return None
    return None


def _declared_rel_targets(rc_rels: Any, rel_name: str) -> list[str]:
    if not rc_rels:
        return []
    if isinstance(rc_rels, Mapping):
        return [
            target
            for item in (rc_rels.get(rel_name) or ())
            if (target := _link_target(item))
        ]
    targets: list[str] = []
    for rel in rc_rels:
        rel_type = _entry_field(rel, "type")
        if rel_type != rel_name:
            continue
        target = str(_entry_field(rel, "target", "") or "").strip()
        if target:
            targets.append(target)
    return targets


@implements("REQ-015", "REQ-015.check_required_cross_aspect_links")
def check_required_cross_aspect_links(
    methodology: Any,
    changes: Any,
    *,
    storage: Any = None,
    project_path: str | Path | None = None,
    bindings_index: Mapping[str, list[Any]] | None = None,
    existing_create_ids: Mapping[int, str] | None = None,
) -> list[str]:
    """Verify every created or changed element carries its methodology-required
    module parent and cross-aspect links (or accepted ``@implements`` binding).

    Returns one error string per missing required link naming the offending
    element and the missing relationship (or module parent) type. Untouched
    existing elements are not checked, and entries with ``status="deprecated"``
    are exempt.
    """
    if methodology is None or changes is None:
        return []
    raw_entries = (
        changes.requirement_changes
        if hasattr(changes, "requirement_changes")
        else changes
    )
    entries = list(raw_entries or ())
    if not entries:
        return []

    resolved_project: Path | None = None
    if project_path is not None and str(project_path) != "":
        resolved_project = Path(project_path)
    elif storage is not None:
        candidate = getattr(storage, "project_path", None) or getattr(
            storage, "_project_path", None
        )
        if candidate is not None and str(candidate) != "":
            resolved_project = Path(candidate)

    resolved_index: Mapping[str, list[Any]] | None = bindings_index
    index_refreshed = False
    errors: list[str] = []

    for idx, entry in enumerate(entries):
        rc_status = _entry_field(entry, "status")
        if getattr(rc_status, "value", rc_status) == "deprecated":
            continue

        rc_id = _entry_field(entry, "id")
        rc_title = _entry_field(entry, "title")
        rc_aspect = _entry_field(entry, "aspect") or ""
        rc_type = _entry_field(entry, "element_type")
        rc_parent = _entry_field(entry, "parent")
        rc_rels = _entry_field(entry, "relationships")

        effective_id = rc_id or (
            existing_create_ids.get(idx) if existing_create_ids else None
        )
        existing: Any = None
        if effective_id and storage is not None:
            try:
                existing = storage.read_element(effective_id)
            except KeyError:
                existing = None

        aspect = (
            getattr(existing, "aspect", None) if existing is not None else None
        ) or rc_aspect
        element_type = rc_type or (
            getattr(existing, "element_type", None) if existing is not None else None
        )
        label = f"requirement_changes[{idx}] ({rc_id or rc_title!r})"

        declared_parent_type = _declared_module_parent_type(
            methodology, aspect, element_type
        )
        if declared_parent_type is not None and (
            effective_id is None or existing is not None
        ):
            has_mod_parent = False
            if rc_parent:
                parent_ref = str(rc_parent).strip()
                if (
                    not parent_ref.isdigit() or 0 <= int(parent_ref) < len(entries)
                ) and is_module_link(
                    parent_ref, _resolve_ref_aspect(parent_ref, entries, storage)
                ):
                    has_mod_parent = True
            if (
                not has_mod_parent
                and existing is not None
                and getattr(existing, "parent", None)
            ):
                stored_parent = str(existing.parent).strip()
                if is_module_link(
                    stored_parent, _resolve_ref_aspect(stored_parent, entries, storage)
                ):
                    has_mod_parent = True
            if not has_mod_parent:
                errors.append(
                    f"{label}: missing required module parent of type '{declared_parent_type}'"
                )

        req_rels = _required_cross_aspect_rels(methodology, aspect)
        if not req_rels:
            continue

        for rt in req_rels:
            target_aspects = tuple(getattr(rt, "target_aspects", None) or ())
            satisfied = False
            for target in _declared_rel_targets(rc_rels, rt.name):
                if target.isdigit() and not (0 <= int(target) < len(entries)):
                    continue
                resolved_target_aspect = _resolve_ref_aspect(target, entries, storage)
                if (
                    target_aspects
                    and resolved_target_aspect is not None
                    and resolved_target_aspect not in target_aspects
                ):
                    continue
                satisfied = True
                break
            if satisfied:
                continue

            if existing is not None:
                stored_entries = (getattr(existing, "relationships", None) or {}).get(
                    rt.name
                ) or ()
                if any(_link_target(item) for item in stored_entries):
                    continue

            accepts_binding = _accepts_code_binding(rt)
            if (
                accepts_binding
                and effective_id
                and (existing is not None or storage is None)
            ):
                from src.code_index.bindings import (
                    _SWEEP,
                    element_bindings,
                    held_index,
                    refresh_held_index,
                )

                children = (
                    list(getattr(existing, "children", None) or [])
                    if effective_id.startswith("MOD-")
                    else []
                )
                known = {effective_id, *children}
                if resolved_index is None and resolved_project is not None:
                    resolved_index = held_index(resolved_project)
                if resolved_index is not None:
                    bound = element_bindings(
                        effective_id, resolved_index, known, children=children
                    )
                    if any(
                        row.get("drift") != "dangling"
                        for row in bound.get("bindings", [])
                    ):
                        continue
                    if (
                        bindings_index is None
                        and resolved_project is not None
                        and not index_refreshed
                        and str(resolved_project.resolve()) not in _SWEEP
                    ):
                        index_refreshed = True
                        resolved_index = refresh_held_index(resolved_project)
                        bound = element_bindings(
                            effective_id, resolved_index, known, children=children
                        )
                        if any(
                            row.get("drift") != "dangling"
                            for row in bound.get("bindings", [])
                        ):
                            continue

            targets = ", ".join(target_aspects)
            binding_hint = " or an @implements code binding" if accepts_binding else ""
            errors.append(
                f"{label}: missing required cross-aspect relationship '{rt.name}' "
                f"(target aspects: {targets}){binding_hint}"
            )

    return errors


@implements("REQ-015")
def requires_module_link(
    methodology: Any, aspect: str, element_type: str | None = None
) -> bool:
    """Whether the methodology prescribes a Modules-aspect link for
    ``element_type`` of ``aspect`` (or for any of its element types, when
    ``element_type`` is not given).
    """
    from src.config.methodology import get_aspect

    aspect_def = get_aspect(methodology, aspect)
    if aspect_def is None:
        return False

    if _declared_module_parent_type(methodology, aspect, element_type) is not None:
        return True

    return any(
        rel.required
        and aspect in rel.source_aspects
        and MODULES_ASPECT in rel.target_aspects
        for a in getattr(methodology, "aspects", ()) or ()
        for rel in a.relationship_types
    )


def is_module_link(target: str | None, aspect: str | None = None) -> bool:
    """Whether one ``parent``/relationship target of a change binds the
    requirement to the Modules aspect.

    Two ways to be one, because a document may point at a module that does not
    exist yet: ``aspect`` is the Modules aspect — which is how a module or
    component created by this same document counts, its id still unassigned —
    or the target is an id of that aspect's own shape
    (:data:`~src.methodology.estimate.MODULE_ID_RE`).
    """
    if aspect is not None and aspect == MODULES_ASPECT:
        return True
    return bool(target and MODULE_ID_RE.match(str(target).strip()))


def _link_target(entry: Any) -> str:
    """The target id of one relationship entry, however it is carried: a
    :class:`~src.models.element.RelationshipEntry`, the mapping it dumps to, or
    a bare id.
    """
    if isinstance(entry, Mapping):
        return str(entry.get("target") or "").strip()
    return str(getattr(entry, "target", entry) or "").strip()


@implements("FIE-024", "COM-512")
def module_links(
    relationships: Mapping[str, Any] | None,
    parent: str | None = None,
) -> tuple[str, ...]:
    """The requirement's actual links to the Modules aspect — exactly what
    ``estimate.modules`` has to list, and the same set the REQ-015 gate
    counts (COM-512): any declared relationship to a Modules-aspect element,
    independent of its role (including ``applies_to``), plus the element's
    ``parent`` when it is a module or component.

    A parent inside the requirement's own aspect (a section, a parent
    requirement) is not a link to the Modules aspect and is left out, which
    is why membership is decided on the id shape (:data:`MODULE_ID_RE`)
    rather than on the role alone.

    Pure: it reads the change being applied and nothing else, so the set it
    returns is the same every time for the same element.



    """
    found = [
        _link_target(entry)
        for entries in (relationships or {}).values()
        for entry in entries or ()
    ]
    if parent:
        found.append(str(parent).strip())
    return tuple(dict.fromkeys(i for i in found if is_module_link(i)))


@implements("REQ-015")
def module_linkage_errors(requirements: Iterable[RequirementLinkage]) -> list[str]:
    """One error per requirement with no Modules-aspect link — the whole
    document is rejected when the list is non-empty.


    """
    return [
        f"{req.label}: the requirement has no relation to an element of the "
        f"Modules aspect — either link it to an existing MOD-*/COM-*, or add "
        f"the module/component to the Modules decomposition in this same "
        f"AnalysisDoc and link the requirement to it"
        for req in requirements
        if not req.modules
    ]
