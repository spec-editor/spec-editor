"""Methodology change proposal, diff generation, and element impact analysis."""

from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from src.config.methodology import (
    AspectDef,
    ElementTypeDef,
    Methodology,
    RelationshipTypeDef,
    get_aspect,
    get_element_type,
    load_methodology,
)
from src.storage.adapter import StorageAdapter
from src.storage.models import Element, ElementStatus
from src.storage.queries import load_all_elements
from src.tracing import implements, implements_module

implements_module(
    "COM-3090",
    "COM-3090.propose_methodology_change",
    "COM-3090.compute_methodology_impact",
)

SUPPORTED_CHANGE_KINDS = frozenset(
    {
        "add_aspect",
        "remove_aspect",
        "rename_aspect",
        "add_element_type",
        "remove_element_type",
        "rename_element_type",
        "move_element_type",
        "add_relationship_type",
        "add_mandatory_relationship",
        "remove_relationship_type",
        "rename_relationship_type",
    }
)


@implements("COM-3090")
@dataclass
class MethodologyChange:
    """One structured methodology adaptation operation."""

    kind: str
    aspect: str | None = None
    name: str | None = None
    title: str | None = None
    description: str = ""
    parent: str | None = None
    old_name: str | None = None
    new_name: str | None = None
    from_aspect: str | None = None
    to_aspect: str | None = None
    source_aspects: list[str] = field(default_factory=list)
    target_aspects: list[str] = field(default_factory=list)
    cardinality: str = "many-to-many"
    required: bool = False
    accepts_code_binding: bool = False
    element_types: list[dict[str, Any] | ElementTypeDef] = field(default_factory=list)
    relationship_types: list[dict[str, Any] | RelationshipTypeDef] = field(
        default_factory=list
    )

    def __post_init__(self) -> None:
        if self.kind not in SUPPORTED_CHANGE_KINDS:
            raise ValueError(
                f"Unsupported methodology change kind '{self.kind}'. "
                f"Supported: {sorted(SUPPORTED_CHANGE_KINDS)}"
            )
        if self.kind == "add_mandatory_relationship":
            self.required = True


@implements("COM-3090")
@dataclass
class MethodologyDiff:
    """Structured and textual diff between current and proposed methodologies."""

    before_yaml: str
    after_yaml: str
    unified_diff: str
    added_aspects: list[str] = field(default_factory=list)
    removed_aspects: list[str] = field(default_factory=list)
    renamed_aspects: list[dict[str, str]] = field(default_factory=list)
    added_element_types: list[dict[str, str]] = field(default_factory=list)
    removed_element_types: list[dict[str, str]] = field(default_factory=list)
    renamed_element_types: list[dict[str, str]] = field(default_factory=list)
    moved_element_types: list[dict[str, str]] = field(default_factory=list)
    added_relationship_types: list[dict[str, Any]] = field(default_factory=list)
    removed_relationship_types: list[dict[str, str]] = field(default_factory=list)
    renamed_relationship_types: list[dict[str, str]] = field(default_factory=list)
    mandatory_relationships_added: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.unified_diff.strip())


@implements("COM-3090")
@dataclass
class ElementImpact:
    """Impact of a proposed methodology change on a single existing element."""

    element_id: str
    aspect: str
    element_type: str
    kind: str
    reason: str
    target_aspect: str | None = None
    target_element_type: str | None = None
    missing_relationship: str | None = None


@implements("COM-3090")
@dataclass
class MethodologyImpactReport:
    """Aggregated element-level impact of a proposed methodology change."""

    elements_to_move: list[ElementImpact] = field(default_factory=list)
    elements_to_change_type: list[ElementImpact] = field(default_factory=list)
    elements_becoming_invalid: list[ElementImpact] = field(default_factory=list)
    total_elements_scanned: int = 0

    @property
    def affected_element_ids(self) -> set[str]:
        return {
            item.element_id
            for item in (
                *self.elements_to_move,
                *self.elements_to_change_type,
                *self.elements_becoming_invalid,
            )
        }

    @property
    def has_impact(self) -> bool:
        return bool(self.affected_element_ids)

    def summary(self) -> dict[str, int]:
        return {
            "move": len(self.elements_to_move),
            "change_type": len(self.elements_to_change_type),
            "invalid": len(self.elements_becoming_invalid),
            "total_scanned": self.total_elements_scanned,
        }


@implements("COM-3090")
@dataclass
class MethodologyChangeProposal:
    """Structured proposal produced by a methodology-analyst for human review."""

    title: str
    rationale: str
    author_role: str
    changes: list[MethodologyChange]
    current_methodology: Methodology
    proposed_methodology: Methodology
    diff: MethodologyDiff
    impact: MethodologyImpactReport
    requires_human_confirmation: bool = True


def _coerce_change(change: MethodologyChange | Mapping[str, Any]) -> MethodologyChange:
    if isinstance(change, MethodologyChange):
        return change
    return MethodologyChange(**dict(change))


def _coerce_element_type(item: dict[str, Any] | ElementTypeDef) -> ElementTypeDef:
    if isinstance(item, ElementTypeDef):
        return item.model_copy(deep=True)
    return ElementTypeDef.model_validate(item)


def _coerce_relationship_type(
    item: dict[str, Any] | RelationshipTypeDef,
) -> RelationshipTypeDef:
    if isinstance(item, RelationshipTypeDef):
        return item.model_copy(deep=True)
    return RelationshipTypeDef.model_validate(item)


def _serialize_methodology_yaml(methodology: Methodology) -> str:
    data = methodology.model_dump(mode="json", exclude_none=True)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _require_aspect(methodology: Methodology, name: str | None) -> AspectDef:
    if not name:
        raise ValueError("Methodology change requires an aspect name")
    aspect = get_aspect(methodology, name)
    if aspect is None:
        raise ValueError(f"Aspect '{name}' does not exist in methodology")
    return aspect


def _apply_changes(
    current: Methodology,
    changes: Sequence[MethodologyChange],
) -> tuple[Methodology, MethodologyDiff]:
    proposed = current.model_copy(deep=True)

    added_aspects: list[str] = []
    removed_aspects: list[str] = []
    renamed_aspects: list[dict[str, str]] = []
    added_element_types: list[dict[str, str]] = []
    removed_element_types: list[dict[str, str]] = []
    renamed_element_types: list[dict[str, str]] = []
    moved_element_types: list[dict[str, str]] = []
    added_relationship_types: list[dict[str, Any]] = []
    removed_relationship_types: list[dict[str, str]] = []
    renamed_relationship_types: list[dict[str, str]] = []
    mandatory_relationships_added: list[dict[str, Any]] = []

    for ch in changes:
        if ch.kind == "add_aspect":
            aspect_name = ch.name or ch.aspect
            if not aspect_name:
                raise ValueError("add_aspect requires 'name'")
            if get_aspect(proposed, aspect_name) is not None:
                raise ValueError(f"Aspect '{aspect_name}' already exists")
            new_aspect = AspectDef(
                name=aspect_name,
                title=ch.title or aspect_name.replace("_", " ").title(),
                description=ch.description,
                element_types=[_coerce_element_type(et) for et in ch.element_types],
                relationship_types=[
                    _coerce_relationship_type(rt) for rt in ch.relationship_types
                ],
            )
            proposed.aspects.append(new_aspect)
            added_aspects.append(aspect_name)
            for et in new_aspect.element_types:
                added_element_types.append({"aspect": aspect_name, "name": et.name})
            for rt in new_aspect.relationship_types:
                rt_info = {
                    "aspect": aspect_name,
                    "name": rt.name,
                    "required": rt.required,
                    "source_aspects": list(rt.source_aspects),
                    "target_aspects": list(rt.target_aspects),
                }
                added_relationship_types.append(rt_info)
                if rt.required:
                    mandatory_relationships_added.append(rt_info)

        elif ch.kind == "remove_aspect":
            aspect_name = ch.name or ch.aspect
            aspect = _require_aspect(proposed, aspect_name)
            proposed.aspects = [a for a in proposed.aspects if a.name != aspect.name]
            removed_aspects.append(aspect.name)

        elif ch.kind == "rename_aspect":
            old_name = ch.old_name or ch.aspect
            new_name = ch.new_name or ch.name
            if not old_name or not new_name:
                raise ValueError("rename_aspect requires 'old_name' and 'new_name'")
            aspect = _require_aspect(proposed, old_name)
            if get_aspect(proposed, new_name) is not None:
                raise ValueError(f"Target aspect '{new_name}' already exists")
            aspect.name = new_name
            if ch.title:
                aspect.title = ch.title
            for other in proposed.aspects:
                for rt in other.relationship_types:
                    rt.source_aspects = [
                        new_name if a == old_name else a for a in rt.source_aspects
                    ]
                    rt.target_aspects = [
                        new_name if a == old_name else a for a in rt.target_aspects
                    ]
            renamed_aspects.append({"old": old_name, "new": new_name})

        elif ch.kind == "add_element_type":
            aspect = _require_aspect(proposed, ch.aspect)
            if not ch.name:
                raise ValueError("add_element_type requires 'name'")
            if any(et.name == ch.name for et in aspect.element_types):
                raise ValueError(
                    f"Element type '{ch.name}' already exists in aspect '{aspect.name}'"
                )
            et_kwargs: dict[str, Any] = {
                "name": ch.name,
                "title": ch.title or ch.name.replace("_", " ").title(),
            }
            if ch.parent is not None:
                et_kwargs["parent"] = ch.parent
            aspect.element_types.append(ElementTypeDef(**et_kwargs))
            added_element_types.append({"aspect": aspect.name, "name": ch.name})

        elif ch.kind == "remove_element_type":
            aspect = _require_aspect(proposed, ch.aspect)
            if not ch.name:
                raise ValueError("remove_element_type requires 'name'")
            if not any(et.name == ch.name for et in aspect.element_types):
                raise ValueError(
                    f"Element type '{ch.name}' not found in aspect '{aspect.name}'"
                )
            aspect.element_types = [
                et for et in aspect.element_types if et.name != ch.name
            ]
            removed_element_types.append({"aspect": aspect.name, "name": ch.name})

        elif ch.kind == "rename_element_type":
            aspect = _require_aspect(proposed, ch.aspect)
            old_name = ch.old_name or ch.name
            new_name = ch.new_name
            if not old_name or not new_name:
                raise ValueError(
                    "rename_element_type requires 'old_name' and 'new_name'"
                )
            target_et = next(
                (et for et in aspect.element_types if et.name == old_name), None
            )
            if target_et is None:
                raise ValueError(
                    f"Element type '{old_name}' not found in aspect '{aspect.name}'"
                )
            if any(et.name == new_name for et in aspect.element_types):
                raise ValueError(
                    f"Element type '{new_name}' already exists in aspect '{aspect.name}'"
                )
            target_et.name = new_name
            if ch.title:
                target_et.title = ch.title
            for et in aspect.element_types:
                if et.parent == old_name:
                    et.parent = new_name
            renamed_element_types.append(
                {"aspect": aspect.name, "old": old_name, "new": new_name}
            )

        elif ch.kind == "move_element_type":
            src_aspect = _require_aspect(proposed, ch.from_aspect or ch.aspect)
            dst_aspect = _require_aspect(proposed, ch.to_aspect)
            et_name = ch.name or ch.old_name
            if not et_name:
                raise ValueError("move_element_type requires 'name'")
            moving_et = next(
                (et for et in src_aspect.element_types if et.name == et_name), None
            )
            if moving_et is None:
                raise ValueError(
                    f"Element type '{et_name}' not found in aspect '{src_aspect.name}'"
                )
            target_name = ch.new_name or et_name
            if any(et.name == target_name for et in dst_aspect.element_types):
                raise ValueError(
                    f"Element type '{target_name}' already exists in aspect '{dst_aspect.name}'"
                )
            src_aspect.element_types = [
                et for et in src_aspect.element_types if et.name != et_name
            ]
            moved_copy = moving_et.model_copy(deep=True)
            moved_copy.name = target_name
            if ch.title:
                moved_copy.title = ch.title
            if ch.parent is not None:
                moved_copy.parent = ch.parent
            elif moved_copy.parent is not None and not any(
                et.name == moved_copy.parent for et in dst_aspect.element_types
            ):
                moved_copy.parent = None
            dst_aspect.element_types.append(moved_copy)
            moved_element_types.append(
                {
                    "from_aspect": src_aspect.name,
                    "to_aspect": dst_aspect.name,
                    "name": et_name,
                    "new_name": target_name,
                }
            )
            if target_name != et_name:
                renamed_element_types.append(
                    {
                        "aspect": dst_aspect.name,
                        "old": et_name,
                        "new": target_name,
                    }
                )

        elif ch.kind in ("add_relationship_type", "add_mandatory_relationship"):
            rel_name = ch.name
            if not rel_name:
                raise ValueError(f"{ch.kind} requires 'name'")
            source_aspects = list(ch.source_aspects)
            if not source_aspects and ch.aspect:
                source_aspects = [ch.aspect]
            owner_aspect_name = ch.aspect or (
                source_aspects[0] if source_aspects else None
            )
            aspect = _require_aspect(proposed, owner_aspect_name)
            existing = next(
                (rt for rt in aspect.relationship_types if rt.name == rel_name), None
            )
            if existing is not None:
                if ch.kind == "add_mandatory_relationship" and not existing.required:
                    existing.required = True
                    if ch.source_aspects:
                        existing.source_aspects = list(ch.source_aspects)
                    if ch.target_aspects:
                        existing.target_aspects = list(ch.target_aspects)
                    mandatory_relationships_added.append(
                        {
                            "aspect": aspect.name,
                            "name": existing.name,
                            "source_aspects": list(existing.source_aspects),
                            "target_aspects": list(existing.target_aspects),
                        }
                    )
                else:
                    raise ValueError(
                        f"Relationship type '{rel_name}' already exists in aspect '{aspect.name}'"
                    )
            else:
                if not ch.target_aspects:
                    raise ValueError(f"{ch.kind} requires 'target_aspects'")
                is_required = ch.required or ch.kind == "add_mandatory_relationship"
                new_rt = RelationshipTypeDef(
                    name=rel_name,
                    title=ch.title or rel_name.replace("_", " ").title(),
                    source_aspects=source_aspects or [aspect.name],
                    target_aspects=list(ch.target_aspects),
                    cardinality=ch.cardinality,
                    required=is_required,
                    accepts_code_binding=ch.accepts_code_binding,
                )
                aspect.relationship_types.append(new_rt)
                rt_info = {
                    "aspect": aspect.name,
                    "name": new_rt.name,
                    "required": new_rt.required,
                    "source_aspects": list(new_rt.source_aspects),
                    "target_aspects": list(new_rt.target_aspects),
                }
                added_relationship_types.append(rt_info)
                if new_rt.required:
                    mandatory_relationships_added.append(rt_info)

        elif ch.kind == "remove_relationship_type":
            rel_name = ch.name
            if not rel_name:
                raise ValueError("remove_relationship_type requires 'name'")
            found = False
            candidates = (
                [_require_aspect(proposed, ch.aspect)]
                if ch.aspect
                else proposed.aspects
            )
            for aspect in candidates:
                before_len = len(aspect.relationship_types)
                aspect.relationship_types = [
                    rt for rt in aspect.relationship_types if rt.name != rel_name
                ]
                if len(aspect.relationship_types) < before_len:
                    found = True
                    removed_relationship_types.append(
                        {"aspect": aspect.name, "name": rel_name}
                    )
            if not found:
                raise ValueError(f"Relationship type '{rel_name}' not found")

        elif ch.kind == "rename_relationship_type":
            old_name = ch.old_name or ch.name
            new_name = ch.new_name
            if not old_name or not new_name:
                raise ValueError(
                    "rename_relationship_type requires 'old_name' and 'new_name'"
                )
            found = False
            candidates = (
                [_require_aspect(proposed, ch.aspect)]
                if ch.aspect
                else proposed.aspects
            )
            for aspect in candidates:
                for rt in aspect.relationship_types:
                    if rt.name == old_name:
                        rt.name = new_name
                        if ch.title:
                            rt.title = ch.title
                        found = True
                        renamed_relationship_types.append(
                            {
                                "aspect": aspect.name,
                                "old": old_name,
                                "new": new_name,
                            }
                        )
            if not found:
                raise ValueError(f"Relationship type '{old_name}' not found")

    # Re-validate the proposed methodology against Pydantic invariants.
    validated = Methodology.model_validate(proposed.model_dump(mode="python"))

    before_yaml = _serialize_methodology_yaml(current)
    after_yaml = _serialize_methodology_yaml(validated)
    unified_diff = "".join(
        difflib.unified_diff(
            before_yaml.splitlines(keepends=True),
            after_yaml.splitlines(keepends=True),
            fromfile="methodology.yaml (current)",
            tofile="methodology.yaml (proposed)",
        )
    )

    diff = MethodologyDiff(
        before_yaml=before_yaml,
        after_yaml=after_yaml,
        unified_diff=unified_diff,
        added_aspects=added_aspects,
        removed_aspects=removed_aspects,
        renamed_aspects=renamed_aspects,
        added_element_types=added_element_types,
        removed_element_types=removed_element_types,
        renamed_element_types=renamed_element_types,
        moved_element_types=moved_element_types,
        added_relationship_types=added_relationship_types,
        removed_relationship_types=removed_relationship_types,
        renamed_relationship_types=renamed_relationship_types,
        mandatory_relationships_added=mandatory_relationships_added,
    )
    return validated, diff


def _find_relationship_types(
    methodology: Methodology,
    name: str,
) -> list[RelationshipTypeDef]:
    return [
        rt
        for aspect in methodology.aspects
        for rt in aspect.relationship_types
        if rt.name == name
    ]


def _all_required_relationships(
    methodology: Methodology,
) -> list[RelationshipTypeDef]:
    required: list[RelationshipTypeDef] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for aspect in methodology.aspects:
        for rt in aspect.relationship_types:
            if not rt.required:
                continue
            key = (rt.name, tuple(sorted(rt.source_aspects)))
            if key not in seen:
                seen.add(key)
                required.append(rt)
    return required


def _element_type_to_aspects(methodology: Methodology) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for aspect in methodology.aspects:
        for et in aspect.element_types:
            mapping.setdefault(et.name, []).append(aspect.name)
    return mapping


def _build_change_maps(
    changes: Sequence[MethodologyChange] | None,
) -> tuple[
    dict[str, str],
    dict[tuple[str, str], str],
    dict[tuple[str, str], tuple[str, str]],
    dict[str, str],
]:
    aspect_renames: dict[str, str] = {}
    type_renames: dict[tuple[str, str], str] = {}
    type_moves: dict[tuple[str, str], tuple[str, str]] = {}
    rel_renames: dict[str, str] = {}

    for ch in changes or ():
        if (
            ch.kind == "rename_aspect"
            and (ch.old_name or ch.aspect)
            and (ch.new_name or ch.name)
        ):
            old_a = ch.old_name or ch.aspect or ""
            new_a = ch.new_name or ch.name or ""
            aspect_renames[old_a] = new_a
        elif (
            ch.kind == "rename_element_type"
            and ch.aspect
            and (ch.old_name or ch.name)
            and ch.new_name
        ):
            old_t = ch.old_name or ch.name or ""
            type_renames[(ch.aspect, old_t)] = ch.new_name
        elif (
            ch.kind == "move_element_type"
            and (ch.from_aspect or ch.aspect)
            and ch.to_aspect
            and (ch.name or ch.old_name)
        ):
            src_a = ch.from_aspect or ch.aspect or ""
            old_t = ch.name or ch.old_name or ""
            new_t = ch.new_name or old_t
            type_moves[(src_a, old_t)] = (ch.to_aspect, new_t)
        elif (
            ch.kind == "rename_relationship_type"
            and (ch.old_name or ch.name)
            and ch.new_name
        ):
            old_r = ch.old_name or ch.name or ""
            rel_renames[old_r] = ch.new_name

    return aspect_renames, type_renames, type_moves, rel_renames


@implements("COM-3090", "COM-3090.compute_methodology_impact")
def compute_methodology_impact(
    current: Methodology,
    proposed: Methodology,
    storage: StorageAdapter,
    *,
    changes: Sequence[MethodologyChange | Mapping[str, Any]] | None = None,
) -> MethodologyImpactReport:
    """Compute which existing elements will move, change type, or become invalid."""
    parsed_changes = [_coerce_change(c) for c in (changes or ())]
    aspect_renames, type_renames, type_moves, rel_renames = _build_change_maps(
        parsed_changes
    )
    reverse_rel_renames = {new: old for old, new in rel_renames.items()}

    elements: list[Element] = [
        el for el in load_all_elements(storage) if el.status != ElementStatus.DEPRECATED
    ]
    proposed_type_aspects = _element_type_to_aspects(proposed)
    required_rels = _all_required_relationships(proposed)

    elements_to_move: list[ElementImpact] = []
    elements_to_change_type: list[ElementImpact] = []
    elements_becoming_invalid: list[ElementImpact] = []

    for el in elements:
        eff_aspect = el.aspect
        eff_type = el.element_type
        moved = False
        changed_type = False

        # 1. Explicit aspect rename -> element moves to renamed aspect.
        if eff_aspect in aspect_renames:
            target_aspect = aspect_renames[eff_aspect]
            elements_to_move.append(
                ElementImpact(
                    element_id=el.id,
                    aspect=el.aspect,
                    element_type=el.element_type,
                    kind="move",
                    reason=f"Aspect '{el.aspect}' renamed to '{target_aspect}'",
                    target_aspect=target_aspect,
                    target_element_type=eff_type,
                )
            )
            eff_aspect = target_aspect
            moved = True

        # 2. Explicit element type move -> element moves (and may change type).
        move_target = type_moves.get((eff_aspect, eff_type)) or type_moves.get(
            (el.aspect, el.element_type)
        )
        if move_target is not None:
            target_aspect, target_type = move_target
            if target_aspect != eff_aspect:
                elements_to_move.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="move",
                        reason=(
                            f"Element type '{el.element_type}' moved from "
                            f"'{el.aspect}' to '{target_aspect}'"
                        ),
                        target_aspect=target_aspect,
                        target_element_type=target_type,
                    )
                )
                eff_aspect = target_aspect
                moved = True
            if target_type != eff_type:
                elements_to_change_type.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="change_type",
                        reason=(
                            f"Element type '{eff_type}' renamed to '{target_type}' "
                            f"during move to '{eff_aspect}'"
                        ),
                        target_aspect=eff_aspect,
                        target_element_type=target_type,
                    )
                )
                eff_type = target_type
                changed_type = True

        # 3. Explicit element type rename -> element changes type.
        renamed_type = type_renames.get((eff_aspect, eff_type)) or type_renames.get(
            (el.aspect, eff_type)
        )
        if renamed_type is not None and not changed_type:
            elements_to_change_type.append(
                ElementImpact(
                    element_id=el.id,
                    aspect=el.aspect,
                    element_type=el.element_type,
                    kind="change_type",
                    reason=(
                        f"Element type '{eff_type}' in aspect '{eff_aspect}' "
                        f"renamed to '{renamed_type}'"
                    ),
                    target_aspect=eff_aspect,
                    target_element_type=renamed_type,
                )
            )
            eff_type = renamed_type
            changed_type = True

        # 4. Schema membership check against the proposed methodology.
        proposed_aspect = get_aspect(proposed, eff_aspect)
        if proposed_aspect is None:
            candidate_aspects = proposed_type_aspects.get(eff_type, [])
            if len(candidate_aspects) == 1 and not moved:
                target_aspect = candidate_aspects[0]
                elements_to_move.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="move",
                        reason=(
                            f"Aspect '{eff_aspect}' removed; type '{eff_type}' "
                            f"now belongs to '{target_aspect}'"
                        ),
                        target_aspect=target_aspect,
                        target_element_type=eff_type,
                    )
                )
                eff_aspect = target_aspect
                moved = True
            else:
                elements_becoming_invalid.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="invalid",
                        reason=f"Aspect '{eff_aspect}' is not defined in proposed methodology",
                    )
                )
                continue
        elif get_element_type(proposed, eff_aspect, eff_type) is None:
            candidate_aspects = [
                a for a in proposed_type_aspects.get(eff_type, []) if a != eff_aspect
            ]
            if len(candidate_aspects) == 1 and not moved:
                target_aspect = candidate_aspects[0]
                elements_to_move.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="move",
                        reason=(
                            f"Element type '{eff_type}' belongs to aspect "
                            f"'{target_aspect}' in proposed methodology"
                        ),
                        target_aspect=target_aspect,
                        target_element_type=eff_type,
                    )
                )
                eff_aspect = target_aspect
                moved = True
            else:
                elements_becoming_invalid.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="invalid",
                        reason=(
                            f"Element type '{eff_type}' is not valid in aspect "
                            f"'{eff_aspect}' under proposed methodology"
                        ),
                    )
                )
                continue

        # 5. Mandatory relationship checks under the proposed methodology.
        for req_rt in required_rels:
            if eff_aspect not in req_rt.source_aspects:
                continue
            entries = list(el.relationships.get(req_rt.name, []))
            if not entries and req_rt.name in reverse_rel_renames:
                entries = list(
                    el.relationships.get(reverse_rel_renames[req_rt.name], [])
                )
            if not entries:
                elements_becoming_invalid.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="invalid",
                        reason=(
                            f"Missing mandatory relationship '{req_rt.name}' "
                            f"to {', '.join(req_rt.target_aspects)}"
                        ),
                        missing_relationship=req_rt.name,
                    )
                )

        # 6. Existing relationships invalidated by removal or narrowed source_aspects.
        for rel_name, entries in el.relationships.items():
            if rel_name == "derived_from" or not entries:
                continue
            eff_rel = rel_renames.get(rel_name, rel_name)
            proposed_rts = _find_relationship_types(proposed, eff_rel)
            if not proposed_rts:
                if _find_relationship_types(current, rel_name):
                    elements_becoming_invalid.append(
                        ElementImpact(
                            element_id=el.id,
                            aspect=el.aspect,
                            element_type=el.element_type,
                            kind="invalid",
                            reason=(
                                f"Relationship type '{rel_name}' removed in "
                                f"proposed methodology"
                            ),
                        )
                    )
            elif not any(
                not rt.source_aspects or eff_aspect in rt.source_aspects
                for rt in proposed_rts
            ):
                elements_becoming_invalid.append(
                    ElementImpact(
                        element_id=el.id,
                        aspect=el.aspect,
                        element_type=el.element_type,
                        kind="invalid",
                        reason=(
                            f"Relationship '{eff_rel}' is not permitted from "
                            f"aspect '{eff_aspect}'"
                        ),
                    )
                )

    return MethodologyImpactReport(
        elements_to_move=elements_to_move,
        elements_to_change_type=elements_to_change_type,
        elements_becoming_invalid=elements_becoming_invalid,
        total_elements_scanned=len(elements),
    )


@implements("COM-3090", "COM-3090.propose_methodology_change")
def propose_methodology_change(
    methodology_or_path: Methodology | Path,
    changes: Sequence[MethodologyChange | Mapping[str, Any]],
    storage: StorageAdapter | None = None,
    *,
    title: str = "",
    rationale: str = "",
    author_role: str = "methodology-analyst",
) -> MethodologyChangeProposal:
    """Prepare a methodology change proposal with methodology diff and element impact."""
    current = (
        load_methodology(methodology_or_path)
        if isinstance(methodology_or_path, Path)
        else methodology_or_path
    )
    parsed_changes = [_coerce_change(c) for c in changes]
    if not parsed_changes:
        raise ValueError("At least one methodology change is required for a proposal")

    proposed, diff = _apply_changes(current, parsed_changes)
    impact = (
        compute_methodology_impact(current, proposed, storage, changes=parsed_changes)
        if storage is not None
        else MethodologyImpactReport()
    )

    effective_title = title or f"Methodology adaptation for '{current.name}'"
    return MethodologyChangeProposal(
        title=effective_title,
        rationale=rationale,
        author_role=author_role,
        changes=parsed_changes,
        current_methodology=current,
        proposed_methodology=proposed,
        diff=diff,
        impact=impact,
        requires_human_confirmation=True,
    )


__all__ = [
    "ElementImpact",
    "MethodologyChange",
    "MethodologyChangeProposal",
    "MethodologyDiff",
    "MethodologyImpactReport",
    "SUPPORTED_CHANGE_KINDS",
    "compute_methodology_impact",
    "propose_methodology_change",
]
