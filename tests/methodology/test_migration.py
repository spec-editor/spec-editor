"""Unit tests for post-confirmation element migration in src.methodology.migration."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.config.methodology import (
    AspectDef,
    ElementTypeDef,
    Methodology,
    RelationshipTypeDef,
)
from src.methodology.migration import (
    ElementMigrationMove,
    migrate_methodology_elements,
)
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import verifies


def _target_methodology() -> Methodology:
    return Methodology(
        name="sample-migration",
        version="1.1",
        aspects=[
            AspectDef(
                name="modules",
                title="Modules",
                element_types=[
                    ElementTypeDef(name="module", title="Module", id_prefix="MOD"),
                    ElementTypeDef(name="service", title="Service", id_prefix="COM"),
                ],
                relationship_types=[
                    RelationshipTypeDef(
                        name="uses",
                        title="Uses",
                        source_aspects=["modules"],
                        target_aspects=["modules"],
                    )
                ],
            ),
            AspectDef(
                name="controls",
                title="Controls",
                element_types=[
                    ElementTypeDef(name="control", title="Control", id_prefix="CTL"),
                ],
            ),
            AspectDef(
                name="hazards",
                title="Hazards",
                element_types=[
                    ElementTypeDef(name="hazard", title="Hazard", id_prefix="HAZ"),
                ],
                relationship_types=[
                    RelationshipTypeDef(
                        name="mitigated_by",
                        title="Mitigated By",
                        source_aspects=["hazards"],
                        target_aspects=["controls"],
                        required=True,
                    )
                ],
            ),
        ],
    )


def _setup_project(
    project: Path,
    methodology: Methodology,
    *elements: Element,
) -> FilesystemStorage:
    project.mkdir(parents=True, exist_ok=True)
    (project / "methodology.yaml").write_text(
        yaml.safe_dump(methodology.model_dump(mode="json", exclude_none=True)),
        encoding="utf-8",
    )
    storage = FilesystemStorage(project)
    for element in elements:
        storage.write_element(element)
    return storage


@verifies("COM-3092")
def test_migrate_methodology_elements_requires_confirmation(tmp_path: Path) -> None:
    methodology = _target_methodology()
    storage = _setup_project(
        tmp_path / "project",
        methodology,
        Element(
            id="CTL-001",
            aspect="modules",
            element_type="control",
            title="Cutoff",
            status=ElementStatus.REVIEWED,
        ),
    )

    with pytest.raises(ValueError, match="confirmation"):
        migrate_methodology_elements(
            storage,
            methodology,
            [ElementMigrationMove(element_id="CTL-001", target_aspect="controls")],
            confirmed=False,
        )
    assert (tmp_path / "project" / "aspects" / "modules" / "CTL-001.md").is_file()


@verifies("COM-3092")
def test_migrate_methodology_elements_preserves_and_renames_relations(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    methodology = _target_methodology()
    storage = _setup_project(
        project,
        methodology,
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Core",
            status=ElementStatus.REVIEWED,
        ),
        Element(
            id="COM-001",
            aspect="modules",
            element_type="component",
            title="Worker",
            parent="MOD-001",
            status=ElementStatus.REVIEWED,
            relationships={
                "depends_on": [RelationshipEntry(role="depends_on", target="MOD-001")]
            },
        ),
        Element(
            id="CTL-001",
            aspect="modules",
            element_type="control",
            title="Cutoff",
            status=ElementStatus.REVIEWED,
        ),
        Element(
            id="HAZ-001",
            aspect="hazards",
            element_type="hazard",
            title="Overheat",
            status=ElementStatus.REVIEWED,
            relationships={
                "mitigated_by": [
                    RelationshipEntry(role="mitigated_by", target="CTL-001")
                ]
            },
        ),
    )

    result = migrate_methodology_elements(
        storage,
        methodology,
        [
            ElementMigrationMove(element_id="CTL-001", target_aspect="controls"),
            ElementMigrationMove(
                element_id="COM-001",
                target_element_type="service",
                relation_renames={"depends_on": "uses"},
            ),
        ],
        confirmed=True,
    )

    assert result.completed is True
    assert result.migrated_ids == ["CTL-001", "COM-001"]
    assert result.validation.passed is True
    assert result.validation.broken_references == []
    assert result.validation.schema_violations == []
    assert (project / "aspects" / "controls" / "CTL-001.md").is_file()
    assert not (project / "aspects" / "modules" / "CTL-001.md").exists()

    fresh = FilesystemStorage(project)
    com = fresh.read_element("COM-001")
    haz = fresh.read_element("HAZ-001")
    assert com.element_type == "service"
    assert "depends_on" not in com.relationships
    assert [e.target for e in com.relationships["uses"]] == ["MOD-001"]
    assert com.relationships["uses"][0].role == "uses"
    assert [e.target for e in haz.relationships["mitigated_by"]] == ["CTL-001"]


@verifies("COM-3092")
def test_migrate_methodology_elements_validator_gate_reports_violations_and_broken_refs(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    methodology = _target_methodology()
    storage = _setup_project(
        project,
        methodology,
        Element(
            id="CTL-001",
            aspect="controls",
            element_type="control",
            title="Cutoff",
            status=ElementStatus.REVIEWED,
        ),
        Element(
            id="HAZ-001",
            aspect="hazards",
            element_type="hazard",
            title="Overheat",
            status=ElementStatus.REVIEWED,
            relationships={
                "mitigated_by": [
                    RelationshipEntry(role="mitigated_by", target="CTL-001")
                ]
            },
        ),
    )

    # Schema violation: moving to an unknown element type fails the validator gate.
    invalid_type = migrate_methodology_elements(
        storage,
        methodology,
        [
            ElementMigrationMove(
                element_id="CTL-001", target_element_type="unknown_type"
            )
        ],
        confirmed=True,
    )
    assert invalid_type.completed is False
    assert invalid_type.validation.passed is False
    assert any(
        e.element_id == "CTL-001" and e.field == "element_type"
        for e in invalid_type.validation.schema_violations
    )

    # Broken reference: removing CTL-001 on disk fails without stripping the reference.
    (project / "aspects" / "controls" / "CTL-001.md").unlink()
    dangling_storage = FilesystemStorage(project)
    broken = migrate_methodology_elements(
        dangling_storage,
        methodology,
        [ElementMigrationMove(element_id="HAZ-001")],
        confirmed=True,
    )
    assert broken.completed is False
    assert broken.validation.passed is False
    assert broken.validation.report.fixed == 0
    assert any(
        e.element_id == "HAZ-001" and e.field == "relationships.mitigated_by"
        for e in broken.validation.broken_references
    )
    assert "CTL-001" in (project / "aspects" / "hazards" / "HAZ-001.md").read_text(
        encoding="utf-8"
    )
