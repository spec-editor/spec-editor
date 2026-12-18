"""Unit tests for post-migration validation helper in src.mcp.validator."""

from __future__ import annotations

from pathlib import Path

import yaml

from src.config.methodology import Methodology
from src.mcp.validator import validate_post_migration
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import verifies


def _setup_project(
    project: Path,
    methodology: Methodology,
    *elements: Element,
) -> FilesystemStorage:
    project.mkdir(parents=True, exist_ok=True)
    (project / "methodology.yaml").write_text(
        yaml.safe_dump(methodology.model_dump(exclude_unset=True)),
        encoding="utf-8",
    )
    storage = FilesystemStorage(project)
    for element in elements:
        storage.write_element(element)
    return storage


def _sample_methodology() -> Methodology:
    return Methodology(
        name="sample-migration",
        aspects=[
            {
                "name": "requirements",
                "title": "Requirements",
                "element_types": [
                    {"name": "requirement", "title": "Requirement", "id_prefix": "REQ"},
                ],
                "relationship_types": [
                    {
                        "name": "mitigates",
                        "title": "Mitigates",
                        "source_aspects": ["requirements"],
                        "target_aspects": ["hazards"],
                    },
                ],
            },
            {
                "name": "hazards",
                "title": "Hazards",
                "element_types": [
                    {
                        "name": "hazard",
                        "title": "Hazard",
                        "id_prefix": "HAZ",
                        "attributes": [
                            {
                                "name": "severity",
                                "title": "Severity",
                                "type": "string",
                                "required": True,
                                "values": ["low", "high"],
                            }
                        ],
                    },
                ],
                "relationship_types": [
                    {
                        "name": "mitigated_by",
                        "title": "Mitigated by",
                        "source_aspects": ["hazards"],
                        "target_aspects": ["requirements"],
                    },
                ],
            },
        ],
    )


@verifies("COM-3092")
def test_validate_post_migration_passes_when_model_and_relations_intact(
    tmp_path: Path,
) -> None:
    methodology = _sample_methodology()
    storage = _setup_project(
        tmp_path / "project",
        methodology,
        Element(
            id="REQ-001",
            aspect="requirements",
            element_type="requirement",
            title="Control measure",
            status=ElementStatus.REVIEWED,
        ),
        Element(
            id="HAZ-001",
            aspect="hazards",
            element_type="hazard",
            title="Overpressure hazard",
            status=ElementStatus.REVIEWED,
            attributes={"severity": "high"},
            relationships={
                "mitigated_by": [
                    RelationshipEntry(role="mitigated_by", target="REQ-001")
                ]
            },
        ),
    )

    result = validate_post_migration(
        storage,
        methodology,
        migrated_ids=["HAZ-001"],
        expected_relations={"HAZ-001": {"mitigated_by": ["REQ-001"]}},
    )

    assert result.passed is True
    assert result.report.passed is True
    assert result.broken_references == []
    assert result.schema_violations == []
    assert result.missing_elements == []


@verifies("COM-3092")
def test_validate_post_migration_reports_broken_references_without_mutating(
    tmp_path: Path,
) -> None:
    methodology = _sample_methodology()
    project = tmp_path / "project"
    storage = _setup_project(
        project,
        methodology,
        Element(
            id="REQ-001",
            aspect="requirements",
            element_type="requirement",
            title="Removed control",
            status=ElementStatus.REVIEWED,
        ),
        Element(
            id="HAZ-001",
            aspect="hazards",
            element_type="hazard",
            title="Hazard with dangling relation",
            status=ElementStatus.REVIEWED,
            attributes={"severity": "high"},
            relationships={
                "mitigated_by": [
                    RelationshipEntry(role="mitigated_by", target="REQ-001")
                ]
            },
        ),
    )
    # Remove REQ-001 on disk directly so HAZ-001 keeps a dangling reference.
    (project / "aspects" / "requirements" / "REQ-001.md").unlink()
    storage = FilesystemStorage(project)
    haz_file = project / "aspects" / "hazards" / "HAZ-001.md"

    result = validate_post_migration(storage, methodology, migrated_ids=["HAZ-001"])

    assert result.passed is False
    assert result.report.fixed == 0
    assert any(
        e.element_id == "HAZ-001" and e.field == "relationships.mitigated_by"
        for e in result.broken_references
    )
    # Must not strip the broken reference from disk.
    assert "REQ-001" in haz_file.read_text(encoding="utf-8")


@verifies("COM-3092")
def test_validate_post_migration_reports_schema_violations_and_missing_relations(
    tmp_path: Path,
) -> None:
    methodology = _sample_methodology()
    storage = _setup_project(
        tmp_path / "project",
        methodology,
        Element(
            id="REQ-001",
            aspect="requirements",
            element_type="requirement",
            title="Control measure",
            status=ElementStatus.REVIEWED,
        ),
        Element(
            id="HAZ-001",
            aspect="hazards",
            element_type="unknown_type",
            title="Invalid type and dropped relation",
            status=ElementStatus.REVIEWED,
        ),
    )

    result = validate_post_migration(
        storage,
        methodology,
        migrated_ids=["HAZ-001", "HAZ-MISSING"],
        expected_relations={"HAZ-001": {"mitigated_by": ["REQ-001"]}},
    )

    assert result.passed is False
    assert result.missing_elements == ["HAZ-MISSING"]
    assert any(
        e.element_id == "HAZ-001" and e.field == "element_type"
        for e in result.schema_violations
    )
    assert any(
        e.element_id == "HAZ-001"
        and e.field == "relationships.mitigated_by"
        and "REQ-001" in e.message
        for e in result.broken_references
    )
