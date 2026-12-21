"""Unit tests for requirements module schema, validation, and loading."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from src.config.methodology import (
    RequirementsModule,
    RequirementsModuleElement,
    RequirementsModuleReferenceCode,
    RequirementsModuleValidationError,
    load_methodology,
    load_requirements_module,
    validate_requirements_module,
)
from src.tracing import verifies


def _write_yaml(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _build_methodology(
    tmp_path: Path, *, name: str = "waterfall", modification: int = 1
):
    path = _write_yaml(
        tmp_path / f"{name}_m{modification}.yaml",
        {
            "name": name,
            "version": "1.0",
            "modification": modification,
            "aspects": [
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [{"name": "component", "title": "Component"}],
                    "relationship_types": [
                        {
                            "name": "depends_on",
                            "title": "Depends On",
                            "source_aspects": ["modules"],
                            "target_aspects": ["modules"],
                        }
                    ],
                },
                {
                    "name": "data",
                    "title": "Data",
                    "element_types": [{"name": "entity", "title": "Entity"}],
                },
            ],
        },
    )
    return load_methodology(path)


@verifies("COM-3079")
def test_methodology_defaults_modification_to_one_and_rejects_invalid(tmp_path: Path):
    """Methodology defaults modification to 1 and rejects non-positive or bool values."""
    default_path = _write_yaml(
        tmp_path / "default.yaml",
        {
            "name": "sample",
            "version": "1.0",
            "aspects": [
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [{"name": "component", "title": "Component"}],
                }
            ],
        },
    )
    loaded = load_methodology(default_path)
    assert loaded.modification == 1

    zero_path = _write_yaml(
        tmp_path / "zero.yaml",
        {"name": "sample", "version": "1.0", "modification": 0, "aspects": []},
    )
    with pytest.raises(ValidationError):
        load_methodology(zero_path)

    bool_path = _write_yaml(
        tmp_path / "bool.yaml",
        {"name": "sample", "version": "1.0", "modification": True, "aspects": []},
    )
    with pytest.raises(ValidationError):
        load_methodology(bool_path)


@verifies("COM-3079")
def test_validate_requirements_module_checks_aspects_types_and_relationships(
    tmp_path: Path,
):
    """Validation rejects unknown aspects, unknown element types, and invalid relationships."""
    target = _build_methodology(tmp_path, name="waterfall", modification=4)

    module = RequirementsModule(
        id="sample-bad-schema",
        name="Bad Schema Module",
        version="1.0.0",
        methodology="waterfall",
        methodology_modification=4,
        elements=[
            RequirementsModuleElement(
                id="EL-1",
                aspect="unknown_aspect",
                element_type="component",
                title="Unknown Aspect Element",
            ),
            RequirementsModuleElement(
                id="EL-2",
                aspect="modules",
                element_type="unknown_type",
                title="Unknown Type Element",
            ),
            RequirementsModuleElement(
                id="EL-3",
                aspect="data",
                element_type="entity",
                title="Wrong Source Aspect Relationship",
                relationships={"depends_on": ["EL-2"], "nonexistent_rel": ["EL-1"]},
            ),
        ],
        reference_code=[
            RequirementsModuleReferenceCode(
                path="src/impl.py",
                language="python",
                content="VALUE = 1\n",
            )
        ],
    )

    result = validate_requirements_module(module, target)
    assert result.valid is False
    assert any("unknown aspect 'unknown_aspect'" in e for e in result.errors)
    assert any("unknown element_type 'unknown_type'" in e for e in result.errors)
    assert any("cannot originate relationship 'depends_on'" in e for e in result.errors)
    assert any(
        "unknown relationship type 'nonexistent_rel'" in e for e in result.errors
    )


@verifies("COM-3079")
def test_load_requirements_module_rejects_traversal_and_missing_reference_file(
    tmp_path: Path,
):
    """Schema rejects path traversal and loader fails when a referenced file is missing."""
    target = _build_methodology(tmp_path, name="waterfall", modification=1)

    traversal_manifest = _write_yaml(
        tmp_path / "traversal" / "module.yaml",
        {
            "id": "bad-path",
            "name": "Bad Path",
            "version": 1.0,
            "methodology": "waterfall",
            "methodology_modification": 1,
            "elements": [
                {
                    "id": "COM-1",
                    "aspect": "modules",
                    "element_type": "component",
                    "title": "Comp",
                }
            ],
            "reference_code": [{"path": "../escape.py", "content": "x = 1"}],
        },
    )
    with pytest.raises(ValidationError):
        load_requirements_module(traversal_manifest, target_methodology=target)

    missing_ref_manifest = _write_yaml(
        tmp_path / "missing_ref" / "module.yaml",
        {
            "id": "missing-ref",
            "name": "Missing Ref",
            "version": "1.0",
            "methodology": "waterfall",
            "methodology_modification": 1,
            "elements": [
                {
                    "id": "COM-1",
                    "aspect": "modules",
                    "element_type": "component",
                    "title": "Comp",
                }
            ],
            "reference_code": [{"path": "src/does_not_exist.py"}],
        },
    )
    with pytest.raises(RequirementsModuleValidationError) as exc_info:
        load_requirements_module(missing_ref_manifest, target_methodology=target)
    assert "does_not_exist.py" in str(exc_info.value)
