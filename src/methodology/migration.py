"""Post-confirmation element migration with relation preservation and validation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from src.config.engine import MethodologyEngine
from src.config.methodology import Methodology
from src.mcp.validator import PostMigrationValidationResult, validate_post_migration
from src.storage.adapter import StorageAdapter
from src.tracing import implements, implements_module

implements_module(
    "COM-3092",
    "COM-3092.migrate_methodology_elements",
)


@implements("COM-3092")
@dataclass(frozen=True)
class ElementMigrationMove:
    """Target aspect/type placement for one element during methodology migration."""

    element_id: str
    target_aspect: str | None = None
    target_element_type: str | None = None
    target_parent: str | None = None
    update_parent: bool = False
    relation_renames: dict[str, str] = field(default_factory=dict)


@implements("COM-3092")
@dataclass(frozen=True)
class MethodologyMigrationResult:
    """Outcome of post-confirmation element migration and model validation."""

    completed: bool
    migrated_ids: list[str]
    relocated: list[tuple[str, str, str]]
    validation: PostMigrationValidationResult


@implements("COM-3092", "COM-3092.migrate_methodology_elements")
def migrate_methodology_elements(
    storage: StorageAdapter,
    methodology: Methodology,
    moves: Sequence[ElementMigrationMove],
    *,
    confirmed: bool,
    actor: str = "methodology-migration",
) -> MethodologyMigrationResult:
    """Move affected elements after human confirmation, preserving relations, then validate.

    Refuses to run unless ``confirmed=True``. Moves each affected element to its
    target aspect and/or element type while keeping all relationships intact,
    relocates element files on disk when supported by storage, and validates the
    resulting model via ``MethodologyEngine.validate`` and
    ``validate_post_migration`` before marking the migration complete.
    """
    if not confirmed:
        raise ValueError(
            "Methodology element migration requires human confirmation (confirmed=True)"
        )

    migrated_ids: list[str] = []
    expected_relations: dict[str, dict[str, list[str]]] = {}

    for move in moves:
        element = storage.read_element(move.element_id)

        if move.relation_renames and element.relationships:
            renamed_rels: dict[str, list[Any]] = {}
            for rel_type, entries in element.relationships.items():
                new_rel = move.relation_renames.get(rel_type, rel_type)
                bucket = renamed_rels.setdefault(new_rel, [])
                for entry in entries:
                    if new_rel != rel_type:
                        entry = entry.model_copy(update={"role": new_rel})
                    bucket.append(entry)
            element.relationships = renamed_rels

        expected_relations[element.id] = {
            rel_type: [entry.target for entry in entries]
            for rel_type, entries in element.relationships.items()
        }

        if move.target_aspect is not None:
            element.aspect = move.target_aspect
        if move.target_element_type is not None:
            element.element_type = move.target_element_type
        if move.update_parent:
            element.parent = move.target_parent

        storage.write_element(element, intent="update", actor=actor)
        migrated_ids.append(element.id)

    relocated: list[tuple[str, str, str]] = []
    relocate_fn = getattr(storage, "relocate_misplaced", None)
    if callable(relocate_fn):
        relocated = list(relocate_fn())

    engine = MethodologyEngine(methodology)
    report = engine.validate(storage, fix=False)
    post_check = validate_post_migration(
        storage,
        methodology,
        migrated_ids=migrated_ids,
        expected_relations=expected_relations,
        report=report,
    )
    return MethodologyMigrationResult(
        completed=post_check.passed,
        migrated_ids=migrated_ids,
        relocated=relocated,
        validation=post_check,
    )


__all__ = [
    "ElementMigrationMove",
    "MethodologyMigrationResult",
    "migrate_methodology_elements",
]
