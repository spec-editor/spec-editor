"""Tests for versioned requirements module package format bound to methodology and modification."""

from pathlib import Path

import pytest
import yaml

from src.config.methodology import (
    RequirementsModule,
    RequirementsModuleValidationError,
    load_methodology,
    load_requirements_module,
    validate_requirements_module,
)
from src.tracing import verifies


def _write_yaml(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _make_methodology_yaml(
    path: Path,
    *,
    name: str = "waterfall",
    modification: int = 2,
) -> Path:
    return _write_yaml(
        path,
        {
            "name": name,
            "version": "1.0",
            "modification": modification,
            "aspects": [
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [
                        {"name": "module", "title": "Module"},
                        {"name": "component", "title": "Component"},
                    ],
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
                    "name": "interface",
                    "title": "Interface",
                    "element_types": [
                        {"name": "widget", "title": "Widget"},
                    ],
                },
                {
                    "name": "data",
                    "title": "Data",
                    "element_types": [
                        {"name": "entity", "title": "Entity"},
                    ],
                },
                {
                    "name": "nfr",
                    "title": "Non-Functional Requirements",
                    "element_types": [
                        {"name": "requirement", "title": "Requirement"},
                    ],
                },
            ],
        },
    )


def _sample_module_payload(
    *,
    methodology: str = "waterfall",
    methodology_modification: int = 2,
) -> dict:
    return {
        "id": "sample-feedback-module",
        "name": "Sample Feedback Module",
        "version": "1.2.0",
        "methodology": methodology,
        "methodology_modification": methodology_modification,
        "description": "Reusable feedback widget requirements and reference code.",
        "author": "sample-author",
        "price_usd": 25.0,
        "elements": [
            {
                "id": "REQ-M01",
                "aspect": "nfr",
                "element_type": "requirement",
                "title": "Feedback submission latency",
                "content": "Feedback submission completes within 500 ms.",
                "acceptance": [
                    {
                        "id": "AC-1",
                        "kind": "deterministic",
                        "command": "pytest -q tests/test_sample.py",
                        "expected": "1 passed",
                    }
                ],
            },
            {
                "id": "COM-M01",
                "aspect": "modules",
                "element_type": "component",
                "title": "Feedback Collector",
                "relationships": {"depends_on": ["COM-M02"]},
            },
            {
                "id": "WID-M01",
                "aspect": "interface",
                "element_type": "widget",
                "title": "Feedback Drawer Widget",
            },
            {
                "id": "ENT-M01",
                "aspect": "data",
                "element_type": "entity",
                "title": "FeedbackEntry",
            },
        ],
        "reference_code": [
            {
                "path": "src/feedback_collector.py",
                "language": "python",
                "description": "Reference collector implementation.",
            },
            {
                "path": "ui/FeedbackDrawer.tsx",
                "language": "typescript",
                "content": "export function FeedbackDrawer() { return null; }\n",
            },
        ],
    }


@verifies("COM-3079")
def test_requirements_module_version_and_methodology_modification(tmp_path: Path):
    """Loads a versioned requirements module for a matching methodology and modification,
    and rejects a mismatched methodology name or modification number."""
    methodology_path = _make_methodology_yaml(
        tmp_path / "project" / "methodology.yaml",
        name="waterfall",
        modification=2,
    )
    target = load_methodology(methodology_path)
    assert target.name == "waterfall"
    assert target.modification == 2

    pkg_dir = tmp_path / "pkg_valid"
    _write_yaml(
        pkg_dir / "module.yaml",
        _sample_module_payload(methodology="waterfall", methodology_modification=2),
    )
    ref_file = pkg_dir / "src" / "feedback_collector.py"
    ref_file.parent.mkdir(parents=True, exist_ok=True)
    ref_file.write_text(
        "def collect_feedback(text: str) -> dict:\n    return {'text': text}\n",
        encoding="utf-8",
    )

    loaded = load_requirements_module(pkg_dir, target_methodology=target)
    assert isinstance(loaded, RequirementsModule)
    assert loaded.id == "sample-feedback-module"
    assert loaded.version == "1.2.0"
    assert loaded.methodology == "waterfall"
    assert loaded.methodology_modification == 2
    assert len(loaded.elements) == 4
    assert {el.element_type for el in loaded.elements} == {
        "requirement",
        "component",
        "widget",
        "entity",
    }
    assert loaded.elements[0].acceptance[0]["id"] == "AC-1"
    assert len(loaded.reference_code) == 2
    assert "def collect_feedback" in (loaded.reference_code[0].content or "")

    validation = validate_requirements_module(loaded, target, package_dir=pkg_dir)
    assert validation.valid is True
    assert validation.errors == []

    # Reject mismatched methodology name
    wrong_methodology_path = _write_yaml(
        tmp_path / "pkg_wrong_method" / "module.yaml",
        _sample_module_payload(methodology="agile", methodology_modification=2),
    )
    (tmp_path / "pkg_wrong_method" / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "pkg_wrong_method" / "src" / "feedback_collector.py").write_text(
        "pass\n", encoding="utf-8"
    )
    with pytest.raises(RequirementsModuleValidationError) as exc_method:
        load_requirements_module(wrong_methodology_path, target_methodology=target)
    assert "agile" in str(exc_method.value)
    assert "waterfall" in str(exc_method.value)

    # Reject mismatched modification number
    wrong_mod_path = _write_yaml(
        tmp_path / "pkg_wrong_mod" / "module.yaml",
        _sample_module_payload(methodology="waterfall", methodology_modification=3),
    )
    (tmp_path / "pkg_wrong_mod" / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "pkg_wrong_mod" / "src" / "feedback_collector.py").write_text(
        "pass\n", encoding="utf-8"
    )
    with pytest.raises(RequirementsModuleValidationError) as exc_mod:
        load_requirements_module(wrong_mod_path, target_methodology=target)
    assert "3" in str(exc_mod.value)
    assert "2" in str(exc_mod.value)

    # validate_requirements_module also reports the mismatch without raising
    raw_wrong_mod = load_requirements_module(wrong_mod_path)
    result = validate_requirements_module(raw_wrong_mod, target)
    assert result.valid is False
    assert any("methodology_modification" in err for err in result.errors)
