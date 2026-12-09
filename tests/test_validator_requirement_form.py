"""COM-287..COM-291: the requirement-form checks of run_validate.

The same validator that checks the graph (``src/mcp/validator.py``, the
``run_validate`` tool) also checks the FORM of requirements, without an
LLM, without a second validator and without an external dependency: every
defect it finds lands in the existing validation report as element id +
defect type + level, and every threshold and level it applies is read from
the methodology's ``requirement_form:`` block — so changing a number there
changes the result with no code change.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from src.agents.tools import run_validate_tool
from src.config.engine import MethodologyEngine
from src.config.methodology import (
    Methodology,
    RequirementFormDefect,
    load_methodology,
)
from src.journal.writer import JournalWriter
from src.mcp.operation_list import build_operation_list, code_operation_addresses
from src.mcp.validator import ValidationError, ValidationReport, validate
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.storage.parser import write_md_file
from src.tracing import verifies
from tests.needs_plugin import plugin_or_skip

# Filesystem writes emit journal events and require a bound test project.
pytestmark = pytest.mark.usefixtures("bound_project")

_METHODOLOGY = """
name: rf-test
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
        attributes:
          - name: acceptance
            type: list
            title: Acceptance criteria
          - name: operations
            type: list
            title: Operations
          - name: operations_reason
            type: string
            title: Reason for no operations
      - name: component
        title: Component
        attributes:
          - name: acceptance
            type: list
            title: Acceptance criteria
          - name: operations
            type: list
            title: Operations
          - name: operations_reason
            type: string
            title: Reason for no operations
  - name: implementation
    title: Implementation
    element_types:
      - name: test_case
        title: Test case
requirement_form:
  thresholds:
    max_acceptance_criteria: 6
    max_content_length: 1200
  levels:
    acceptance_expected_empty: error
    parent_type_not_allowed: error
    requirement_without_acceptance: warning
    acceptance_count_over_threshold: warning
    content_length_over_threshold: warning
    legacy_test_case_element: warning
    operation_reference_unresolved: error
    operation_naming: warning
    operation_coverage_missing: warning
    operation_entry_form: warning
    implements_coverage_mismatch: warning
    planned_operation_without_plan: warning
  requirement_element_types:
    - modules.module
    - modules.component
  allowed_parents:
    modules.module: []
    modules.component: [modules.module]
    implementation.test_case: [modules.component]
"""


def _methodology(tmp_path: Path, **overrides: Any) -> Methodology:
    """The test methodology, with ``requirement_form:`` keys overridden — the
    checks must read the file, so a changed threshold or level is expressed
    by writing a changed file, never by patching code.
    """
    data = yaml.safe_load(_METHODOLOGY)
    for key, value in overrides.items():
        data["requirement_form"][key] = value
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "methodology.yaml"
    path.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    return load_methodology(path)


def _element(**kwargs: Any) -> Element:
    fields: dict[str, Any] = {
        "aspect": "modules",
        "element_type": "component",
        "title": "Some requirement",
        "status": ElementStatus.REVIEWED,
    }
    fields.update(kwargs)
    return Element(**fields)


def _criterion(identifier: str = "AC-1", expected: str = "It works") -> dict[str, Any]:
    return {"id": identifier, "kind": "deterministic", "expected": expected}


def _run(tmp_path: Path, *elements: Element, **overrides: Any) -> ValidationReport:
    methodology = _methodology(tmp_path, **overrides)
    project_path = tmp_path / "project"
    project_path.mkdir(exist_ok=True)
    # Also placed inside the project dir so FilesystemStorage loads the same
    # rules as a parse schema (classifies e.g. an empty `operations: []` as
    # a declared attribute, not the legacy string-list relationship guess).
    (project_path / "methodology.yaml").write_text(
        (tmp_path / "methodology.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    storage = FilesystemStorage(project_path)
    for element in elements:
        storage.write_element(element)
    return validate(storage, methodology, fix=False)


def _a_valid_module() -> Element:
    """A module that no requirement-form check has anything to say about."""
    return _element(
        id="MOD-001",
        element_type="module",
        title="A module",
        content="Short and sufficient.",
        attributes={"acceptance": [_criterion()]},
    )


# ======================================================================
# COM-287 — the existing report, element + defect type + level
# ======================================================================


class TestRequirementFormReport:
    def test_report_names_element_defect_type_and_level(self, tmp_path: Path) -> None:
        report = _run(
            tmp_path,
            _a_valid_module(),
            _element(
                id="COM-001",
                parent="MOD-001",
                attributes={"acceptance": [_criterion(expected="")]},
            ),
        )

        entries = report.defects(RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-001"
        assert entries[0].defect == "acceptance_expected_empty"
        assert entries[0].severity == "error"
        assert entries[0] in report.errors

    def test_report_covers_the_whole_model_not_only_changed_elements(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _a_valid_module(),
            _element(
                id="COM-001", title="First component", parent="MOD-001", attributes={}
            ),
            _element(
                id="COM-002", title="Second component", parent="MOD-001", attributes={}
            ),
        )

        reported = {
            e.element_id
            for e in report.defects(
                RequirementFormDefect.REQUIREMENT_WITHOUT_ACCEPTANCE
            )
        }
        assert reported == {"COM-001", "COM-002"}

    def test_report_level_of_a_defect_comes_from_the_methodology(
        self, tmp_path: Path
    ) -> None:
        defective = _element(
            id="TC-001",
            element_type="test_case",
            aspect="implementation",
            parent="COM-001",
        )
        parents = (
            _element(id="MOD-001", element_type="module", title="Module"),
            _element(id="COM-001", title="Component", parent="MOD-001"),
        )

        as_warning = _run(tmp_path / "w", *parents, defective)
        assert (
            as_warning.defects(RequirementFormDefect.LEGACY_TEST_CASE_ELEMENT)[0]
            in as_warning.warnings
        )
        assert as_warning.passed is True

        as_error = _run(
            tmp_path / "e",
            *parents,
            defective,
            levels={
                **yaml.safe_load(_METHODOLOGY)["requirement_form"]["levels"],
                "legacy_test_case_element": "error",
            },
        )
        assert (
            as_error.defects(RequirementFormDefect.LEGACY_TEST_CASE_ELEMENT)[0]
            in as_error.errors
        )
        assert as_error.passed is False

    def test_report_has_no_form_defects_when_the_methodology_declares_no_rules(
        self, tmp_path: Path
    ) -> None:
        """No thresholds and no levels hide in the code: a methodology without
        the block switches every requirement-form check off.
        """
        data = yaml.safe_load(_METHODOLOGY)
        del data["requirement_form"]
        path = tmp_path / "bare.yaml"
        path.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")

        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(_element(id="COM-001", attributes={}))
        storage.write_element(
            _element(id="TC-001", element_type="test_case", aspect="implementation")
        )

        report = validate(storage, load_methodology(path), fix=False)
        assert report.defects() == []
        missing = [
            w for w in report.warnings if "requirement_form_rules_missing" in w.message
        ]
        assert len(missing) == 1

    async def test_report_of_the_run_validate_tool_carries_the_defects(
        self, tmp_path: Path
    ) -> None:
        """The ``run_validate`` tool is handed a MethodologyEngine, not a bare
        Methodology — the checks must read the rules through it too.
        """
        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(_element(id="COM-001", attributes={}))
        engine = MethodologyEngine(_methodology(tmp_path))

        payload = await run_validate_tool(storage, engine)

        assert [
            (w["element_id"], w["defect"], w["severity"])
            for w in payload["warnings"]
            if w["defect"]
        ] == [("COM-001", "requirement_without_acceptance", "warning")]


# ======================================================================
# COM-288 — a criterion with an empty expected result
# ======================================================================


class TestAcceptanceExpectedEmpty:
    @pytest.mark.parametrize("expected", ["", "   ", None])
    def test_acceptance_criterion_with_empty_expected_lands_in_report(
        self, tmp_path: Path, expected: str | None
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="ENT-001",
                attributes={
                    "acceptance": [
                        _criterion("AC-1", "fine"),
                        {"id": "AC-2", "expected": expected},
                    ]
                },
            ),
        )

        entries = report.defects(RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY)
        assert len(entries) == 1
        assert entries[0].element_id == "ENT-001"
        assert "AC-2" in entries[0].message

    def test_acceptance_criterion_without_empty_expected_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(id="ENT-001", attributes={"acceptance": [_criterion()]}),
        )
        assert report.defects(RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY) == []


class TestEmptyCriterion:
    def test_empty_criterion_reported_on_any_aspect(self, tmp_path: Path) -> None:
        report = _run(
            tmp_path,
            _element(
                id="TC-001",
                aspect="implementation",
                element_type="test_case",
                attributes={
                    "acceptance": [
                        {"id": "AC-1", "command": "pytest -q t.py"},
                        {"id": "AC-2", "expected": " "},
                    ]
                },
            ),
        )
        entries = report.defects(RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY)
        assert [e.element_id for e in entries] == ["TC-001"]
        assert "AC-2" in entries[0].message

    def test_purge_empty_criteria_is_idempotent(self, tmp_path: Path) -> None:
        from src.services.criteria_purge import purge_empty_criteria

        project = tmp_path / "project"
        project.mkdir()
        storage = FilesystemStorage(project)
        storage.write_element(
            _element(
                id="COM-001",
                attributes={
                    "acceptance": [
                        {"id": "AC-1", "judge_prompt": "is it fine"},
                        {"id": "AC-2"},
                    ]
                },
            )
        )
        assert purge_empty_criteria(storage)["removed"] == ["COM-001#AC-2"]
        assert purge_empty_criteria(storage)["removed"] == []
        kept = storage.read_element("COM-001").attributes["acceptance"]
        assert [c["id"] for c in kept] == ["AC-1"]


# ======================================================================
# COM-289 — a requirement with no acceptance criteria
# ======================================================================


class TestRequirementWithoutAcceptance:
    def test_requirement_with_no_acceptance_is_reported_at_methodology_level(
        self, tmp_path: Path
    ) -> None:
        report = _run(tmp_path, _element(id="COM-001", attributes={}))

        entries = report.defects(RequirementFormDefect.REQUIREMENT_WITHOUT_ACCEPTANCE)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-001"
        assert entries[0].severity == "warning"

    def test_requirement_with_one_criterion_has_no_acceptance_defect(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(id="COM-001", attributes={"acceptance": [_criterion()]}),
        )
        assert (
            report.defects(RequirementFormDefect.REQUIREMENT_WITHOUT_ACCEPTANCE) == []
        )

    def test_a_non_requirement_type_is_never_asked_for_no_acceptance(
        self, tmp_path: Path
    ) -> None:
        """``implementation.test_case`` is not a requirement type here, so it
        owes no criteria — asking would be a false defect.
        """
        report = _run(
            tmp_path,
            _element(id="CA-001", aspect="implementation", element_type="test_case"),
        )
        assert (
            report.defects(RequirementFormDefect.REQUIREMENT_WITHOUT_ACCEPTANCE) == []
        )


# ======================================================================
# COM-290 — volume thresholds, from the methodology
# ======================================================================


class TestVolumeThresholds:
    def test_acceptance_count_over_threshold_from_methodology_is_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                attributes={"acceptance": [_criterion(f"AC-{i}") for i in range(1, 8)]},
            ),
        )

        entries = report.defects(RequirementFormDefect.ACCEPTANCE_COUNT_OVER_THRESHOLD)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-001"
        assert "7" in entries[0].message and "6" in entries[0].message

    def test_content_length_over_threshold_from_methodology_is_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                content="x" * 1201,
                attributes={"acceptance": [_criterion()]},
            ),
        )

        entries = report.defects(RequirementFormDefect.CONTENT_LENGTH_OVER_THRESHOLD)
        assert len(entries) == 1
        assert "1201" in entries[0].message and "1200" in entries[0].message

    def test_acceptance_count_threshold_from_methodology_changes_the_result(
        self, tmp_path: Path
    ) -> None:
        element = _element(
            id="COM-001",
            attributes={"acceptance": [_criterion(f"AC-{i}") for i in range(1, 5)]},
        )
        thresholds = yaml.safe_load(_METHODOLOGY)["requirement_form"]["thresholds"]

        at_six = _run(tmp_path / "six", element)
        assert (
            at_six.defects(RequirementFormDefect.ACCEPTANCE_COUNT_OVER_THRESHOLD) == []
        )

        at_three = _run(
            tmp_path / "three",
            element,
            thresholds={**thresholds, "max_acceptance_criteria": 3},
        )
        entries = at_three.defects(
            RequirementFormDefect.ACCEPTANCE_COUNT_OVER_THRESHOLD
        )
        assert len(entries) == 1
        assert "3" in entries[0].message

    def test_content_length_threshold_from_methodology_changes_the_result(
        self, tmp_path: Path
    ) -> None:
        element = _element(
            id="COM-001",
            content="x" * 500,
            attributes={"acceptance": [_criterion()]},
        )
        thresholds = yaml.safe_load(_METHODOLOGY)["requirement_form"]["thresholds"]

        at_1200 = _run(tmp_path / "long", element)
        assert (
            at_1200.defects(RequirementFormDefect.CONTENT_LENGTH_OVER_THRESHOLD) == []
        )

        at_400 = _run(
            tmp_path / "short",
            element,
            thresholds={**thresholds, "max_content_length": 400},
        )
        entries = at_400.defects(RequirementFormDefect.CONTENT_LENGTH_OVER_THRESHOLD)
        assert len(entries) == 1
        assert "400" in entries[0].message

    def test_an_undeclared_threshold_switches_its_check_off(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                content="x" * 5000,
                attributes={
                    "acceptance": [_criterion(f"AC-{i}") for i in range(1, 20)]
                },
            ),
            thresholds={},
        )
        assert (
            report.defects(RequirementFormDefect.ACCEPTANCE_COUNT_OVER_THRESHOLD) == []
        )
        assert report.defects(RequirementFormDefect.CONTENT_LENGTH_OVER_THRESHOLD) == []


# ======================================================================
# COM-291 — parent type, and leftovers of the old test-case system
# ======================================================================


class TestParentTypeAndLegacyTestCases:
    def test_parent_type_not_allowed_reports_both_types(self, tmp_path: Path) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                title="A component with no parent",
                attributes={"acceptance": [_criterion()]},
            ),
            _element(
                id="COM-002",
                title="A component under a component",
                parent="COM-001",
                attributes={"acceptance": [_criterion()]},
            ),
        )

        entries = report.defects(RequirementFormDefect.PARENT_TYPE_NOT_ALLOWED)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-002"
        assert entries[0].severity == "error"
        assert "modules.component" in entries[0].message  # both the parent's
        assert "modules.module" in entries[0].message  # and the allowed type

    def test_parent_type_allowed_by_the_methodology_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _a_valid_module(),
            _element(
                id="COM-001",
                parent="MOD-001",
                attributes={"acceptance": [_criterion()]},
            ),
        )
        assert report.defects(RequirementFormDefect.PARENT_TYPE_NOT_ALLOWED) == []

    def test_a_root_type_with_a_parent_is_reported(self, tmp_path: Path) -> None:
        """``modules.module`` declares an empty list of allowed parents: it is
        a root and may hang under nothing.
        """
        report = _run(
            tmp_path,
            _a_valid_module(),
            _element(
                id="MOD-002",
                element_type="module",
                parent="MOD-001",
                attributes={"acceptance": [_criterion()]},
            ),
        )

        entries = report.defects(RequirementFormDefect.PARENT_TYPE_NOT_ALLOWED)
        assert [e.element_id for e in entries] == ["MOD-002"]

    def test_legacy_tc_element_is_reported(self, tmp_path: Path) -> None:
        report = _run(
            tmp_path,
            _element(
                id="TC-001",
                aspect="implementation",
                element_type="test_case",
                title="Old test case",
            ),
        )

        entries = report.defects(RequirementFormDefect.LEGACY_TEST_CASE_ELEMENT)
        assert len(entries) == 1
        assert entries[0].element_id == "TC-001"
        assert entries[0].severity == "warning"

    def test_a_correct_model_without_legacy_tc_gives_an_empty_defect_list(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _a_valid_module(),
            _element(
                id="COM-001",
                parent="MOD-001",
                content="Short, with a criterion and a legal parent.",
                attributes={"acceptance": [_criterion()]},
            ),
            _element(
                id="CA-001",
                aspect="implementation",
                element_type="test_case",
                title="A test case with a modern id",
                parent="COM-001",
            ),
        )

        assert report.defects() == []
        assert report.passed is True


# ======================================================================
# COM-441 — a modules/implementation element must reference code
# ======================================================================


class TestMissingCodeReference:
    def _with_code_reference_level(self, tmp_path: Path, **overrides: Any) -> Any:
        levels = yaml.safe_load(_METHODOLOGY)["requirement_form"]["levels"]
        return _methodology(
            tmp_path,
            levels={**levels, "missing_code_reference": "warning"},
            **overrides,
        )

    def test_modules_element_without_a_code_reference_is_reported(
        self, tmp_path: Path
    ) -> None:
        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(
            _element(
                id="COM-001",
                content="\u041e\u0431\u043e\u0431\u0449\u0451\u043d\u043d\u0430\u044f \u0444\u043e\u0440\u043c\u0443\u043b\u0438\u0440\u043e\u0432\u043a\u0430 \u043f\u0440\u043e\u0431\u043b\u0435\u043c\u044b \u0431\u0435\u0437 \u0443\u043f\u043e\u043c\u0438\u043d\u0430\u043d\u0438\u044f \u043a\u043e\u0434\u0430.",
                attributes={"acceptance": [_criterion()]},
            )
        )
        report = validate(storage, self._with_code_reference_level(tmp_path), fix=False)

        entries = report.defects(RequirementFormDefect.MISSING_CODE_REFERENCE)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-001"
        assert entries[0].severity == "warning"

    def test_element_with_a_file_path_reference_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(
            _element(
                id="COM-001",
                content="\u0422\u0435\u043a\u0443\u0449\u0430\u044f \u043b\u043e\u0433\u0438\u043a\u0430 \u0432 src/mcp/validator.py \u0434\u0435\u043b\u0430\u0435\u0442 X.",
                attributes={"acceptance": [_criterion()]},
            )
        )
        report = validate(storage, self._with_code_reference_level(tmp_path), fix=False)

        assert report.defects(RequirementFormDefect.MISSING_CODE_REFERENCE) == []

    def test_element_with_a_function_reference_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(
            _element(
                id="COM-001",
                content="\u0426\u0435\u043b\u0435\u0432\u0430\u044f \u043b\u043e\u0433\u0438\u043a\u0430: \u0438\u0437\u043c\u0435\u043d\u0438\u0442\u044c `_check_requirement_form`.",
                attributes={"acceptance": [_criterion()]},
            )
        )
        report = validate(storage, self._with_code_reference_level(tmp_path), fix=False)

        assert report.defects(RequirementFormDefect.MISSING_CODE_REFERENCE) == []

    def test_no_code_change_required_element_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(
            _element(
                id="COM-001",
                content="\u041e\u0431\u043e\u0431\u0449\u0451\u043d\u043d\u0430\u044f \u0444\u043e\u0440\u043c\u0443\u043b\u0438\u0440\u043e\u0432\u043a\u0430 \u0431\u0435\u0437 \u0443\u043f\u043e\u043c\u0438\u043d\u0430\u043d\u0438\u044f \u043a\u043e\u0434\u0430.",
                attributes={
                    "acceptance": [_criterion()],
                    "code_change_required": False,
                },
            )
        )
        report = validate(storage, self._with_code_reference_level(tmp_path), fix=False)

        assert report.defects(RequirementFormDefect.MISSING_CODE_REFERENCE) == []

    def test_an_implementation_element_without_a_reference_is_reported_too(
        self, tmp_path: Path
    ) -> None:
        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(
            _element(
                id="CA-001",
                aspect="implementation",
                element_type="test_case",
                title="A test case",
                content="No code mentioned here at all.",
            )
        )
        report = validate(storage, self._with_code_reference_level(tmp_path), fix=False)

        entries = report.defects(RequirementFormDefect.MISSING_CODE_REFERENCE)
        assert len(entries) == 1
        assert entries[0].element_id == "CA-001"

    def test_check_is_off_when_the_methodology_declares_no_level(
        self, tmp_path: Path
    ) -> None:
        storage = FilesystemStorage(tmp_path / "project")
        storage.write_element(
            _element(id="COM-001", content="No code mentioned here at all.")
        )
        report = validate(storage, _methodology(tmp_path), fix=False)

        assert report.defects(RequirementFormDefect.MISSING_CODE_REFERENCE) == []


# ======================================================================
# COM-538 — `<element>.<operation>` references resolve to a real operation
# ======================================================================


def _op(name: str = "classify_limit") -> dict[str, Any]:
    return {"name": name, "inputs": [], "outputs": [], "errors": [], "trace": False}


@verifies("COM-538")
class TestOperationReferenceUnresolved:
    """"""

    def test_operation_reference_to_an_existing_operation_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                title="Target",
                attributes={"acceptance": [_criterion()], "operations": [_op()]},
            ),
            _element(
                id="COM-002",
                title="Referrer",
                content="Uses COM-001.classify_limit to decide.",
                attributes={"acceptance": [_criterion()]},
            ),
        )
        assert (
            report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED) == []
        )

    def test_operation_reference_to_a_missing_operation_is_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                title="Target",
                attributes={"acceptance": [_criterion()], "operations": [_op()]},
            ),
            _element(
                id="COM-002",
                title="Referrer",
                content="Uses COM-001.assign_id, which does not exist.",
                attributes={"acceptance": [_criterion()]},
            ),
        )
        entries = report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-002"
        assert entries[0].severity == "error"
        assert "COM-001.assign_id" in entries[0].message
        assert entries[0].field == "content"

    def test_operation_reference_to_a_missing_element_is_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-002",
                title="Referrer",
                content="Uses COM-999.classify_limit, which does not exist.",
                attributes={"acceptance": [_criterion()]},
            ),
        )
        entries = report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-002"

    def test_operation_reference_in_an_acceptance_criterion_is_checked_too(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                title="Target",
                attributes={"acceptance": [_criterion()], "operations": [_op()]},
            ),
            _element(
                id="COM-002",
                title="Referrer",
                attributes={
                    "acceptance": [
                        _criterion(
                            "AC-1", expected="Calls COM-001.assign_id and fails."
                        )
                    ]
                },
            ),
        )
        entries = report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-002"
        assert entries[0].field == "attributes.acceptance.AC-1.expected"

    def test_check_is_off_when_the_methodology_declares_no_level(
        self, tmp_path: Path
    ) -> None:
        levels = yaml.safe_load(_METHODOLOGY)["requirement_form"]["levels"]
        del levels["operation_reference_unresolved"]
        report = _run(
            tmp_path,
            _element(
                id="COM-002",
                content="Uses COM-999.assign_id, which does not exist.",
                attributes={"acceptance": [_criterion()]},
            ),
            levels=levels,
        )
        assert (
            report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED) == []
        )


# ======================================================================
# COM-539 — an operation named not-a-verb gives a `naming` remark
# ======================================================================


@verifies("COM-539")
class TestOperationNaming:
    """"""

    def test_operation_naming_a_verb_named_operation_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                attributes={
                    "acceptance": [_criterion()],
                    "operations": [_op("classify_limit")],
                },
            ),
        )
        assert report.defects(RequirementFormDefect.OPERATION_NAMING) == []

    def test_operation_naming_a_non_verb_named_operation_is_reported_as_a_warning(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(
                id="COM-001",
                attributes={
                    "acceptance": [_criterion()],
                    "operations": [_op("is_valid")],
                },
            ),
        )
        entries = report.defects(RequirementFormDefect.OPERATION_NAMING)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-001"
        assert entries[0].severity == "warning"
        assert "is_valid" in entries[0].message

    def test_operation_naming_defect_does_not_make_the_model_invalid(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _element(id="MOD-001", element_type="module", title="Module"),
            _element(
                id="COM-001",
                parent="MOD-001",
                attributes={
                    "acceptance": [_criterion()],
                    "operations": [_op("status")],
                },
            ),
        )
        assert report.defects(RequirementFormDefect.OPERATION_NAMING) != []
        assert report.passed is True


# ======================================================================
# COM-540 — a coded element without operations, and no explicit empty
# list with a reason, is a coverage defect
# ======================================================================


class TestOperationCoverage:
    def _coded_element(self, **kwargs: Any) -> Element:
        fields: dict[str, Any] = {
            "id": "COM-001",
            "aspect": "modules",
            "element_type": "component",
            "content": "The logic lives in src/mcp/validator.py.",
            "attributes": {"acceptance": [_criterion()]},
        }
        fields.update(kwargs)
        return _element(**fields)

    @verifies("COM-540")
    def test_operation_coverage_rejects_element_without_operations_or_reference(
        self, tmp_path: Path
    ) -> None:
        """COM-540: a coded element with no `operations` and no operation
        reference is rejected, naming the requirement that failed.


        """
        report = _run(tmp_path, self._coded_element())

        entries = report.defects(RequirementFormDefect.OPERATION_COVERAGE_MISSING)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-001"
        assert entries[0].severity == "warning"

    @verifies("COM-540")
    def test_operation_coverage_accepts_element_with_operations(
        self, tmp_path: Path
    ) -> None:
        """COM-540: a coded element that declares an operation is accepted."""
        report = _run(
            tmp_path,
            self._coded_element(
                attributes={
                    "acceptance": [_criterion()],
                    "operations": [_op()],
                }
            ),
        )
        assert report.defects(RequirementFormDefect.OPERATION_COVERAGE_MISSING) == []

    def test_coded_element_with_empty_operations_and_a_reason_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            self._coded_element(
                attributes={
                    "acceptance": [_criterion()],
                    "operations": [],
                    "operations_reason": "Pure data holder, no behaviour.",
                }
            ),
        )
        assert report.defects(RequirementFormDefect.OPERATION_COVERAGE_MISSING) == []

    def test_coded_element_with_empty_operations_and_no_reason_is_reported(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            self._coded_element(
                attributes={"acceptance": [_criterion()], "operations": []}
            ),
        )
        entries = report.defects(RequirementFormDefect.OPERATION_COVERAGE_MISSING)
        assert len(entries) == 1
        assert entries[0].element_id == "COM-001"

    def test_element_without_a_code_reference_is_not_judged(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            self._coded_element(
                content="A general statement, no code named here.",
            ),
        )
        assert report.defects(RequirementFormDefect.OPERATION_COVERAGE_MISSING) == []


# ======================================================================
# COM-550 — implements coverage, both ways: model operations without a
# code @implements, and code @implements without a model operation.
# ======================================================================


class TestImplementsCoverageBothWays:
    def _run_with_code(
        self, tmp_path: Path, *elements: Element, code: str
    ) -> ValidationReport:
        """Like module-level `_run`, but also writes `code` under the
        project's `src/` tree, so `_check_implements_coverage` (COM-550)
        has something to scan.
        """
        methodology = _methodology(tmp_path)
        project_path = tmp_path / "project"
        project_path.mkdir(exist_ok=True)
        (project_path / "methodology.yaml").write_text(
            (tmp_path / "methodology.yaml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        src_dir = project_path / "src"
        src_dir.mkdir(exist_ok=True)
        (src_dir / "handlers.py").write_text(code, encoding="utf-8")
        storage = FilesystemStorage(project_path)
        for element in elements:
            storage.write_element(element)
        return validate(storage, methodology, fix=False)

    def _coded_element_with_op(self, **kwargs: Any) -> Element:
        fields: dict[str, Any] = {
            "id": "COM-001",
            "aspect": "modules",
            "element_type": "component",
            "content": "The logic lives in src/handlers.py.",
            "attributes": {
                "acceptance": [_criterion()],
                "operations": [_op("classify_limit")],
            },
        }
        fields.update(kwargs)
        return _element(**fields)

    @verifies("COM-550")
    def test_model_operation_with_no_implements_is_reported(
        self, tmp_path: Path
    ) -> None:
        """"""
        report = self._run_with_code(
            tmp_path, self._coded_element_with_op(), code="def unrelated(): pass\n"
        )
        entries = report.defects(RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH)
        messages = [e.message for e in entries]
        assert any("COM-001.classify_limit" in m for m in messages)

    @verifies("COM-550")
    def test_implements_with_no_model_operation_is_reported(
        self, tmp_path: Path
    ) -> None:
        """"""
        report = self._run_with_code(
            tmp_path,
            self._coded_element_with_op(),
            code=(
                "from src.tracing import implements\n\n\n"
                '@implements("COM-001.classify_limit")\n'
                "def classify_limit():\n"
                "    pass\n\n\n"
                '@implements("COM-999.ghost_operation")\n'
                "def ghost():\n"
                "    pass\n"
            ),
        )
        entries = report.defects(RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH)
        messages = [e.message for e in entries]
        assert any("COM-999.ghost_operation" in m for m in messages)
        assert not any("COM-001.classify_limit" in m for m in messages)

    @verifies("COM-550")
    def test_full_match_reports_nothing(self, tmp_path: Path) -> None:
        """"""
        report = self._run_with_code(
            tmp_path,
            self._coded_element_with_op(),
            code=(
                "from src.tracing import implements\n\n\n"
                '@implements("COM-001.classify_limit")\n'
                "def classify_limit():\n"
                "    pass\n"
            ),
        )
        assert report.defects(RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH) == []

    @verifies("COM-550")
    def test_implements_coverage_both_ways(self, tmp_path: Path) -> None:
        """The coverage report lists both directions of the mismatch, and
        both lists are empty on a full match.
        """
        mismatched = self._run_with_code(
            tmp_path,
            self._coded_element_with_op(),
            code=(
                "from src.tracing import implements\n\n\n"
                '@implements("COM-999.ghost_operation")\n'
                "def ghost():\n"
                "    pass\n"
            ),
        )
        messages = [
            e.message
            for e in mismatched.defects(
                RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH
            )
        ]
        assert any("COM-001.classify_limit" in m for m in messages)
        assert any("COM-999.ghost_operation" in m for m in messages)

        matched = self._run_with_code(
            tmp_path,
            self._coded_element_with_op(),
            code=(
                "from src.tracing import implements\n\n\n"
                '@implements("COM-001.classify_limit")\n'
                "def classify_limit():\n"
                "    pass\n"
            ),
        )
        assert matched.defects(RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH) == []


# ======================================================================
# COM-484 — form of the entries of the `operations` attribute
# ======================================================================


def _entry(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "load_file",
        "description": "Loads the file",
        "inputs": "a path",
    }
    base.update(kw)
    return {k: v for k, v in base.items() if v is not None}


def _entry_defects(tmp_path: Path, *entries: dict[str, Any]) -> list[Any]:
    report = _run(
        tmp_path,
        _element(
            id="COM-001",
            attributes={"acceptance": [_criterion()], "operations": list(entries)},
        ),
    )
    return report.defects(RequirementFormDefect.OPERATION_ENTRY_FORM)


def _invariant_errors(tmp_path: Path, *invariants: Any) -> list[Any]:
    report = _run(
        tmp_path,
        _element(
            id="COM-001",
            attributes={
                "acceptance": [_criterion()],
                "operations": [_entry(invariants=list(invariants))],
            },
        ),
    )
    return [e for e in report.errors if "invariant" in e.message]


@verifies("COM-2152.declare_invariant")
class TestInvariantRecords:
    """"""

    def test_declare_invariant_complete_record_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        full = {"name": "child_listed", "predicate": "p", "expected": "empty"}
        assert _invariant_errors(tmp_path, full) == []

    def test_declare_invariant_without_predicate_and_expected_is_reported(
        self, tmp_path: Path
    ) -> None:
        found = _invariant_errors(tmp_path, {"name": "child_listed"})
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "child_listed" in found[0].message
        assert "predicate" in found[0].message
        assert "expected result" in found[0].message

    def test_declare_invariant_without_name_is_reported(self, tmp_path: Path) -> None:
        found = _invariant_errors(tmp_path, {"predicate": "p", "expected": "x"})
        assert len(found) == 1
        assert "name" in found[0].message


@verifies("COM-484.validate_operations")
class TestOperationEntryForm:
    """"""

    def test_operation_entry_form_valid_entry_is_not_reported(
        self, tmp_path: Path
    ) -> None:
        assert _entry_defects(tmp_path, _entry()) == []

    def test_operation_entry_form_missing_name_is_reported(
        self, tmp_path: Path
    ) -> None:
        found = _entry_defects(tmp_path, _entry(name=None))
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "#1" in found[0].message

    def test_operation_entry_form_missing_description_is_reported(
        self, tmp_path: Path
    ) -> None:
        found = _entry_defects(tmp_path, _entry(description=None))
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "load_file" in found[0].message

    def test_operation_entry_form_missing_inputs_is_reported(
        self, tmp_path: Path
    ) -> None:
        found = _entry_defects(tmp_path, _entry(inputs=None))
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "load_file" in found[0].message

    def test_operation_entry_form_repeated_name_is_reported(
        self, tmp_path: Path
    ) -> None:
        found = _entry_defects(tmp_path, _entry(), _entry())
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "load_file" in found[0].message

    def test_operation_entry_form_run_history_is_reported(self, tmp_path: Path) -> None:
        found = _entry_defects(tmp_path, _entry(history=["ran ok"]))
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "load_file" in found[0].message

    def test_operation_entry_form_work_marks_are_reported(self, tmp_path: Path) -> None:
        found = _entry_defects(tmp_path, _entry(work_marks=["TODO: wire up"]))
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "load_file" in found[0].message

    def test_operation_entry_form_run_results_are_reported(
        self, tmp_path: Path
    ) -> None:
        found = _entry_defects(tmp_path, _entry(run_results=[{"passed": True}]))
        assert len(found) == 1
        assert found[0].element_id == "COM-001"
        assert "load_file" in found[0].message


# ======================================================================
# COM-783 — a derived_from/violates ring among non-source elements
# ======================================================================


def _violates(*targets: str) -> dict[str, list[RelationshipEntry]]:
    return {"violates": [RelationshipEntry(role="violates", target=t) for t in targets]}


class TestDerivationRing:
    def test_derivation_ring_among_non_sources_is_one_error_naming_the_ring(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _a_valid_module(),
            _element(
                id="COM-001",
                title="Ring member one: exports reports",
                parent="MOD-001",
                derived_from=["COM-002"],
                attributes={"acceptance": [_criterion()]},
            ),
            _element(
                id="COM-002",
                title="Ring member two: imports invoices",
                parent="MOD-001",
                relationships=_violates("COM-003"),
                attributes={"acceptance": [_criterion()]},
            ),
            _element(
                id="COM-003",
                title="Ring member three: sends emails",
                parent="MOD-001",
                derived_from=["COM-001"],
                attributes={"acceptance": [_criterion()]},
            ),
        )

        entries = report.defects(RequirementFormDefect.DERIVATION_RING)
        assert len(entries) == 1
        assert entries[0].severity == "error"
        assert entries[0] in report.errors
        assert "COM-001 -> COM-002 -> COM-003 -> COM-001" in entries[0].message

    def test_derivation_ring_not_reported_for_a_source_violating_its_derived_requirements(
        self, tmp_path: Path
    ) -> None:
        report = _run(
            tmp_path,
            _a_valid_module(),
            _element(
                id="SRC-BUG-001",
                aspect="sources",
                element_type="source",
                title="A bug",
                relationships=_violates("COM-001"),
            ),
            _element(
                id="COM-001",
                parent="MOD-001",
                derived_from=["SRC-BUG-001"],
                attributes={"acceptance": [_criterion()]},
            ),
        )

        assert report.defects(RequirementFormDefect.DERIVATION_RING) == []


@verifies("REQ-376")
def _language_warnings(report: ValidationReport) -> list:
    """The report's warnings minus COM-2143 traceability findings, which a
    lone module always draws (no relationship, no derived_from).


    """
    return [w for w in report.warnings if not w.message.startswith("traceability_")]


@verifies("COM-860", note="MOD-005.check_content_language: warning, not error.")
def test_cyrillic_title_under_default_setting_gives_one_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """"""
    monkeypatch.chdir(tmp_path)  # Settings must not read the checkout's .env.
    monkeypatch.delenv("SPEC_EDITOR__CONTENT_LANGUAGE", raising=False)
    element = _a_valid_module()
    element.title = "\u041f\u0440\u043e\u043c\u043f\u0442 \u0430\u043d\u0430\u043b\u0438\u0442\u0438\u043a\u0430"

    report = _run(tmp_path, element)

    warnings = _language_warnings(report)
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning.element_id == element.id
    assert warning.field == "title"
    assert warning.severity == "warning"
    assert "content language 'en'" in warning.message
    assert report.errors == []
    assert report.passed is True


@verifies("COM-860", note="MOD-005.check_content_language: Cyrillic setting.")
def test_cyrillic_title_under_russian_setting_gives_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPEC_EDITOR__CONTENT_LANGUAGE", "ru")
    element = _a_valid_module()
    element.title = "\u041f\u0440\u043e\u043c\u043f\u0442 \u0430\u043d\u0430\u043b\u0438\u0442\u0438\u043a\u0430"

    report = _run(tmp_path, element)

    assert _language_warnings(report) == []
    assert report.errors == []
    assert report.passed is True


@verifies("COM-860", note="MOD-005.check_content_language: English is clean.")
def test_english_title_under_default_setting_gives_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPEC_EDITOR__CONTENT_LANGUAGE", raising=False)
    element = _a_valid_module()
    element.title = "Analyst prompt"

    report = _run(tmp_path, element)

    assert _language_warnings(report) == []
    assert report.errors == []
    assert report.passed is True


@verifies("COM-2059.walk_model_tree")
def test_walk_model_tree_skips_build_output_and_vanished_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """"""
    from src import link_drift

    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "keep.py").write_text("x = 1\n", encoding="utf-8")
    (root / "src" / "gone.py").write_text("y = 2\n", encoding="utf-8")
    for build in (
        ".next-deploy",
        "packages/frontend/.next-deploy",
        "dist",
        "node_modules",
    ):
        (root / build).mkdir(parents=True)
        (root / build / "bundle.py").write_text("z = 3\n", encoding="utf-8")

    listed = link_drift._walk_pruned(root, root)
    assert [p.name for p in listed] == ["gone.py", "keep.py"]

    original = Path.read_text
    opened: list[Path] = []

    def vanishing(self: Path, *args: Any, **kwargs: Any) -> str:
        opened.append(self)
        if self.name == "gone.py":
            raise FileNotFoundError(str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", vanishing)
    result = link_drift.scan_implements_markers(
        [root], frozenset({".py"}), project_root=root
    )
    assert result == {}
    assert {p.name for p in opened} == {"gone.py", "keep.py"}


@verifies("COM-521", note="a parent id naming no element is a validation error.")
def test_validate_missing_parent_error():
    """"""
    report = _run(
        Path(__import__("tempfile").mkdtemp()),
        _element(
            id="MOD-002",
            element_type="module",
            title="Orphan",
            content="Short and sufficient.",
            parent="MOD-999",
            attributes={"acceptance": [_criterion()]},
        ),
    )
    errors = [
        e for e in report.errors if e.element_id == "MOD-002" and e.field == "parent"
    ]
    assert errors and "MOD-999" in errors[0].message
    assert not report.passed


_HANDLER_CODE = (
    "from src.tracing import implements\n\n\n"
    '@implements("COM-001.classify_limit")\n'
    "def classify_limit():\n"
    "    pass\n"
)


@verifies("COM-2566", "COM-2566.report_planned_without_plan")
def test_planned_operation_without_plan(tmp_path: Path) -> None:
    """A model-only operation is reported while its element has no open plan."""
    helper = TestImplementsCoverageBothWays()
    element = helper._coded_element_with_op(
        attributes={
            "acceptance": [_criterion()],
            "operations": [_op("classify_limit"), _op("assign_id")],
        }
    )

    def messages() -> list[str]:
        report = helper._run_with_code(tmp_path, element, code=_HANDLER_CODE)
        defect = RequirementFormDefect.PLANNED_OPERATION_WITHOUT_PLAN
        return [e.message for e in report.defects(defect)]

    without_plan = messages()
    assert len(without_plan) == 1
    assert "planned operation 'COM-001.assign_id'" in without_plan[0]
    assert "no open plan of 'COM-001'" in without_plan[0]

    # Plans are read by the plugin; with none, no plan is ever open.
    plugin_or_skip("delivery.plans", "load_plans")
    (tmp_path / "project" / "project.yaml").write_text("key: t\n", encoding="utf-8")
    JournalWriter(tmp_path / "project").append(
        "plan/applied",
        {
            "plan_id": "PLAN-1",
            "element_ids": ["COM-001"],
            "tasks": [
                {
                    "id": "PLAN-1::1",
                    "goal": "write assign_id",
                    "ac_ref": "COM-001#AC-1",
                    "path": "src/handlers.py",
                }
            ],
        },
        agent="delivery-coordinator",
    )
    assert messages() == []


@verifies(
    "COM-2565",
    "COM-538",
    "COM-538.check_operation_references",
    note="#AC-2 -- a code-only operation resolves against the one",
)
def test_operation_reference_code_only(tmp_path: Path) -> None:
    """
    list; a reference to a missing operation is a defect naming the element,
    the reference and the location."""
    helper = TestImplementsCoverageBothWays()
    target = helper._coded_element_with_op(attributes={"acceptance": [_criterion()]})
    referrer = _element(
        id="COM-002",
        title="Referrer",
        content="Uses COM-001.classify_limit to decide.",
        attributes={"acceptance": [_criterion()]},
    )
    broken = _element(
        id="COM-003",
        title="Broken referrer",
        content="Uses COM-001.assign_id, which neither model nor code has.",
        attributes={"acceptance": [_criterion()]},
    )
    report = helper._run_with_code(
        tmp_path, target, referrer, broken, code=_HANDLER_CODE
    )
    entries = report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED)
    assert [(e.element_id, e.field) for e in entries] == [("COM-003", "content")]
    assert "COM-001.assign_id" in entries[0].message
    assert "content" in entries[0].message
    assert "COM-001.classify_limit" not in entries[0].message


@verifies("COM-2566", "COM-2566.report_planned_without_plan")
def test_planned_operation_code_origin_not_reported(tmp_path: Path) -> None:
    """A declared operation that code also binds has origin code and is not reported."""
    helper = TestImplementsCoverageBothWays()
    element = helper._coded_element_with_op()

    report = helper._run_with_code(tmp_path, element, code=_HANDLER_CODE)

    addresses = code_operation_addresses(tmp_path / "project")
    origins = [op["origin"] for op in build_operation_list(element, addresses)]
    assert origins == ["code"]
    assert report.defects(RequirementFormDefect.PLANNED_OPERATION_WITHOUT_PLAN) == []


@verifies(
    "COM-538",
    "COM-538.check_operation_references",
    note="references in text, criteria and links resolve.",
)
def test_operation_reference_resolves(tmp_path: Path) -> None:
    """"""
    report = _run(
        tmp_path,
        _element(
            id="COM-001",
            title="Target",
            attributes={"acceptance": [_criterion()], "operations": [_op()]},
        ),
        _element(
            id="COM-002",
            title="Referrer",
            content=(
                "Uses COM-001.classify_limit; see README.md and "
                "aspects/modules/COM-001.md."
            ),
            attributes={
                "acceptance": [_criterion(expected="Calls COM-001.classify_limit.")]
            },
            relationships={
                "depends_on": [
                    RelationshipEntry(role="uses", target="COM-001.classify_limit")
                ]
            },
        ),
    )
    assert report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED) == []
    broken = [
        e.message
        for e in report.errors + report.warnings
        if "broken relationship" in e.message
        or "traceability_inactive_target" in e.message
    ]
    assert broken == []


@verifies(
    "COM-538",
    "COM-538.check_operation_references",
    note="each defect names element, reference and location.",
)
def test_operation_reference_missing(tmp_path: Path) -> None:
    """"""
    report = _run(
        tmp_path,
        _element(
            id="COM-001",
            title="Target",
            attributes={"acceptance": [_criterion()], "operations": [_op()]},
        ),
        _element(
            id="COM-002",
            title="Referrer",
            content="Uses COM-001.assign_id.",
            attributes={
                "acceptance": [_criterion(expected="Calls COM-001.assign_id.")]
            },
            relationships={
                "depends_on": [
                    RelationshipEntry(role="uses", target="COM-999.classify_limit")
                ]
            },
        ),
    )
    entries = report.defects(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED)
    assert {e.element_id for e in entries} == {"COM-002"}
    assert sorted(e.field for e in entries) == [
        "attributes.acceptance.AC-1.expected",
        "content",
        "relationships.depends_on",
    ]
    for entry in entries:
        ref = (
            "COM-999.classify_limit"
            if entry.field.startswith("relationships.")
            else "COM-001.assign_id"
        )
        assert ref in entry.message
        assert entry.field in entry.message


@verifies("COM-2860", "COM-2860.report_dependency_cycles")
def test_depends_on_cycle_reported_once(tmp_path: Path) -> None:
    def run_existing_model(path: Path, *elements: Element) -> ValidationReport:
        methodology = _methodology(path)
        project_path = path / "project"
        project_path.mkdir()
        (project_path / "methodology.yaml").write_text(
            (path / "methodology.yaml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        # Existing invalid models must be readable even though storage refuses
        # new writes that would close a dependency cycle.
        for element in elements:
            write_md_file(
                project_path / "aspects" / element.aspect / f"{element.id}.md",
                element,
            )
        return validate(FilesystemStorage(project_path), methodology, fix=False)

    def linked(eid: str, *targets: str, **fields: Any) -> Element:
        links = [RelationshipEntry(role="uses", target=t) for t in targets]
        return _element(
            id=eid, title=eid, relationships={"depends_on": links}, **fields
        )

    def source(eid: str, target: str) -> Element:
        return linked(eid, target, aspect="sources", element_type="source")

    def findings(report: ValidationReport) -> list[ValidationError]:
        return [
            e
            for e in report.errors + report.warnings
            if e.message.startswith("dependency_cycle:")
        ]

    acyclic = run_existing_model(
        tmp_path / "acyclic",
        linked("COM-001", "COM-002", "COM-003"),
        linked("COM-002", "COM-003"),
        linked("COM-003"),
        source("SRC-001", "SRC-002"),
        source("SRC-002", "SRC-001"),
    )
    assert findings(acyclic) == []

    cyclic = run_existing_model(
        tmp_path / "cyclic",
        linked("COM-001", "COM-003"),
        linked("COM-002", "COM-001"),
        linked("COM-003", "COM-002"),
        linked("COM-004", "COM-001"),
    )
    [finding] = findings(cyclic)
    assert finding.element_id == "COM-001"
    assert finding.message.endswith("COM-001 -> COM-003 -> COM-002 -> COM-001")

    # Two cycles sharing an element are two findings, each in link order.
    shared = run_existing_model(
        tmp_path / "shared",
        linked("COM-001", "COM-002", "COM-003"),
        linked("COM-002", "COM-001"),
        linked("COM-003", "COM-001"),
    )
    assert sorted(e.message.rpartition(": ")[2] for e in findings(shared)) == [
        "COM-001 -> COM-002 -> COM-001",
        "COM-001 -> COM-003 -> COM-001",
    ]
