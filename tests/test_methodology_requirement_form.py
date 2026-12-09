"""COM-287: the requirement-form check parameters are methodology data.

The deterministic requirement-form checks of ``run_validate`` take their
volume thresholds, the level (error/warning) of every defect type and the
allowed parent types from the methodology's ``requirement_form:`` block —
so a project changes a threshold by editing the methodology, not the
code. These tests pin exactly that: the bundled methodologies declare the
parameters, and what the code reads is whatever the file says.
"""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from src.config._data_path import data_path
from src.config.methodology import (
    DefectLevel,
    Methodology,
    RequirementFormDefect,
    load_methodology,
    qualified_type,
)

_METHODOLOGIES_DIR = data_path("methodologies")
_BUNDLED = ["waterfall", "waterfall-ru"]


def _load_raw(name: str) -> dict:
    with open(_METHODOLOGIES_DIR / f"{name}.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    data["version"] = str(data["version"])
    return data


# ======================================================================
# What the bundled methodologies declare
# ======================================================================


class TestBundledDeclaration:
    @pytest.mark.parametrize("name", _BUNDLED)
    def test_thresholds_are_declared_by_the_methodology(self, name: str) -> None:
        rules = load_methodology(_METHODOLOGIES_DIR / f"{name}.yaml").requirement_form
        assert rules is not None
        assert rules.thresholds.max_acceptance_criteria == 6
        assert rules.thresholds.max_content_length == 1200

    @pytest.mark.parametrize("name", _BUNDLED)
    def test_every_defect_type_has_a_level(self, name: str) -> None:
        rules = load_methodology(_METHODOLOGIES_DIR / f"{name}.yaml").requirement_form
        assert rules is not None
        for defect in RequirementFormDefect:
            level = rules.level_for(defect)
            assert level in (DefectLevel.ERROR, DefectLevel.WARNING), defect

    @pytest.mark.parametrize("name", _BUNDLED)
    def test_requirement_types_exclude_sources_and_implementation(
        self, name: str
    ) -> None:
        rules = load_methodology(_METHODOLOGIES_DIR / f"{name}.yaml").requirement_form
        assert rules is not None
        assert rules.is_requirement_type("modules", "component")
        assert rules.is_requirement_type("non_functional", "requirement")
        # A source document and a code artifact carry no acceptance criteria.
        assert not rules.is_requirement_type("sources", "source")
        assert not rules.is_requirement_type("implementation", "test_case")

    @pytest.mark.parametrize("name", _BUNDLED)
    def test_allowed_parents_cover_the_declared_hierarchy(self, name: str) -> None:
        methodology = load_methodology(_METHODOLOGIES_DIR / f"{name}.yaml")
        rules = methodology.requirement_form
        assert rules is not None
        for aspect in methodology.aspects:
            for et in aspect.element_types:
                assert rules.allowed_parent_types(aspect.name, et.name) is not None, (
                    f"{qualified_type(aspect.name, et.name)} has no declared "
                    "allowed_parents"
                )
        assert rules.allowed_parent_types("modules", "component") == ["modules.module"]
        # A parent may live in another aspect: code artifacts hang under modules.
        assert "modules.module" in (
            rules.allowed_parent_types("implementation", "code_artifact") or []
        )
        # A root type: nothing may be its parent.
        assert rules.allowed_parent_types("sources", "source") == []


# ======================================================================
# The value comes from the file, not from the code
# ======================================================================


class TestValuesComeFromTheFile:
    def test_changing_a_threshold_in_the_methodology_changes_what_is_read(
        self, tmp_path: Path
    ) -> None:
        data = _load_raw("waterfall")
        data["requirement_form"]["thresholds"] = {
            "max_acceptance_criteria": 3,
            "max_content_length": 400,
        }
        path = tmp_path / "waterfall.yaml"
        path.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")

        rules = load_methodology(path).requirement_form
        assert rules is not None
        assert rules.thresholds.max_acceptance_criteria == 3
        assert rules.thresholds.max_content_length == 400

    def test_changing_a_level_in_the_methodology_changes_what_is_read(
        self, tmp_path: Path
    ) -> None:
        data = _load_raw("waterfall")
        data["requirement_form"]["levels"][
            RequirementFormDefect.LEGACY_TEST_CASE_ELEMENT.value
        ] = "error"
        path = tmp_path / "waterfall.yaml"
        path.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")

        rules = load_methodology(path).requirement_form
        assert rules is not None
        assert (
            rules.level_for(RequirementFormDefect.LEGACY_TEST_CASE_ELEMENT)
            == DefectLevel.ERROR
        )

    def test_undeclared_parameters_mean_the_check_is_not_configured(self) -> None:
        """No numbers and no levels are hidden in the code: a methodology
        without the block declares nothing at all.
        """
        methodology = Methodology(name="bare", version="1.0")
        assert methodology.requirement_form is None

        rules = Methodology(
            name="partial", version="1.0", requirement_form={}
        ).requirement_form
        assert rules is not None
        assert rules.thresholds.max_acceptance_criteria is None
        assert rules.thresholds.max_content_length is None
        assert rules.level_for(RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY) is None
        assert rules.allowed_parent_types("modules", "component") is None


# ======================================================================
# A mis-declared block is rejected at load time
# ======================================================================


class TestDeclarationIsChecked:
    def test_unknown_defect_type_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Methodology(
                name="typo",
                version="1.0",
                requirement_form={"levels": {"acceptance_expected_emtpy": "error"}},
            )

    def test_level_other_than_error_or_warning_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Methodology(
                name="bad-level",
                version="1.0",
                requirement_form={
                    "levels": {
                        RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY.value: "info"
                    }
                },
            )

    def test_element_type_not_in_this_methodology_is_rejected(self) -> None:
        aspects = [
            {
                "name": "modules",
                "title": "Modules",
                "element_types": [{"name": "module", "title": "Module"}],
            }
        ]
        with pytest.raises(ValidationError, match="requirement_form"):
            Methodology(
                name="unknown-type",
                version="1.0",
                aspects=aspects,
                requirement_form={"requirement_element_types": ["modules.componnet"]},
            )

        with pytest.raises(ValidationError, match="requirement_form"):
            Methodology(
                name="unknown-parent",
                version="1.0",
                aspects=aspects,
                requirement_form={
                    "allowed_parents": {"modules.module": ["modules.mdl"]}
                },
            )
