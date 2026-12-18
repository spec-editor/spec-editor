"""MCP module: format and reference integrity validation."""

import os
import re
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from src.code_index.markers import code_file_types, resolve_code_roots
from src.config import get_logger
from src.config.methodology import (
    DefectLevel,
    Methodology,
    RequirementFormDefect,
    RequirementFormRules,
    check_kernel,
    get_aspect,
    get_element_type,
    get_hierarchy,
    get_relationship_type,
    qualified_type,
)
from src.config.translation_parity import translation_drift_warnings
from src.journal.native_streams import answer_snapshot as _native_answer_snapshot
from src.journal.native_streams import selected_read as _native_policy_read
from src.journal.native_streams import source_policy as _native_source_policy
from src.mcp.code_references import extract_code_references
from src.mcp.kpi import lint_kpi_formula
from src.mcp.operation_list import (
    ORIGIN_PLANNED,
    build_operation_list,
    code_operation_addresses,
    operation_names,
)
from src.mcp.view_criteria import (
    MISSING_VIEW_CRITERION,
    has_view_criterion,
    is_view_element,
)
from src.methodology.content_language import (
    check_content_language,
    resolve_content_language,
)
from src.storage.adapter import StorageAdapter
from src.storage.models import Element, ElementStatus, ElementSummary
from src.storage.queries import load_all_elements
from src.tracing import implements

logger = get_logger(__name__)


class ValidationError(BaseModel):
    element_id: str | None = None
    field: str | None = None
    message: str = ""
    severity: str = "error"
    defect: str | None = Field(
        default=None,
        description=(
            "Defect type name for the requirement-form checks "
            "(src.config.methodology.RequirementFormDefect), so a report "
            "entry reads as element id + defect type + level (COM-287). "
            "None for the structural checks, which are not typed."
        ),
    )
    operation: str | None = Field(
        default=None,
        description="`<element>.<operation>` address of a contract_drift remark (COM-576).",
    )
    drift_kind: str | None = Field(
        default=None,
        description="Kind of contract discrepancy: unknown_field, missing_output "
        "or undeclared_error (COM-576).",
    )
    evidence_event: str | None = Field(
        default=None,
        description="Id of the observed event that evidences the drift (COM-576).",
    )


class ValidationReport(BaseModel):
    passed: bool = False
    errors: list[ValidationError] = Field(default_factory=list)
    warnings: list[ValidationError] = Field(default_factory=list)
    fixed: int = 0  # how many broken links fixed
    total_checks: int = 0
    # Two-way code/model divergence (COM-550): both empty on full agreement.
    operations_without_implementation: list[str] = Field(default_factory=list)
    implements_without_operation: list[str] = Field(default_factory=list)

    def add_error(self, eid: str | None, field: str | None, msg: str) -> None:
        self.errors.append(
            ValidationError(element_id=eid, field=field, message=msg, severity="error")
        )

    def add_warning(self, eid: str | None, field: str | None, msg: str) -> None:
        self.warnings.append(
            ValidationError(
                element_id=eid, field=field, message=msg, severity="warning"
            )
        )

    @implements("COM-287")
    def add_defect(
        self,
        eid: str,
        field: str | None,
        defect: RequirementFormDefect,
        level: DefectLevel,
        msg: str,
    ) -> None:
        """Record one requirement-form defect in this same report: element id
        + defect type + level, where the level is whatever the methodology
        declared for that defect type (COM-287).


        """
        entry = ValidationError(
            element_id=eid,
            field=field,
            message=f"{defect}: {msg}",
            severity=str(level),
            defect=str(defect),
        )
        if level == DefectLevel.ERROR:
            self.errors.append(entry)
        else:
            self.warnings.append(entry)

    @implements("COM-287")
    def defects(
        self, defect: RequirementFormDefect | None = None
    ) -> list[ValidationError]:
        """Every requirement-form entry of this report (both levels), optionally
        narrowed to one defect type.


        """
        entries = [e for e in self.errors + self.warnings if e.defect is not None]
        if defect is None:
            return entries
        return [e for e in entries if e.defect == str(defect)]


def _attribute_value_matches_type(value: Any, type_: str) -> bool:
    """True if `value` matches the declared attribute `type_`.

    Mirrors the coercion rules in write_element_tool's attribute validation
    (src/agents/tools.py), but read-only: run_validate never mutates values.
    """
    if type_ == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_ == "boolean":
        return isinstance(value, bool)
    if type_ == "object":
        return isinstance(value, dict)
    if type_ == "list":
        return isinstance(value, list)
    return isinstance(value, str)  # "string" (default)


def _find_parent_cycle(
    element_id: str, parent_id: str | None, elements: list[Element]
) -> str | None:
    """Check if setting element_id.parent = parent_id would create a cycle.

    Walks upward from parent_id through parents. Returns error message
    if element_id is found in ancestor chain (cycle), else None.
    elements: list of all elements (used as lookup by ID).
    """
    if not parent_id:
        return None
    if parent_id == element_id:
        return f"Cannot set parent to self: '{element_id}' → '{parent_id}'"

    # Build ID→Element lookup
    lookup: dict[str, Element] = {e.id: e for e in elements}

    visited = {element_id}
    current: str | None = parent_id
    while current:
        if current in visited:
            chain = " → ".join(visited | {current})
            return f"Parent cycle detected: {chain}"
        visited.add(current)
        parent_el = lookup.get(current)
        if parent_el is None:
            break  # parent not in elements — no cycle possible
        current = parent_el.parent
    return None


# ----------------------------------------------------------------------
# Requirement-form checks (COM-287..COM-291, COM-441)
#
# Deterministic, no LLM, no external dependency, and part of this same
# validator — there is no second validator. Every threshold and every
# defect level comes from the methodology's `requirement_form:` block, so
# changing a threshold there changes the result without a code change.
# ----------------------------------------------------------------------

_LEGACY_TEST_CASE_PREFIX = "TC-"


def _acceptance_criteria(element: Element) -> list[Any]:
    """The acceptance criteria `element` carries, in the order stored.

    Criteria live in the methodology-declared ``acceptance`` attribute as a
    list of records; a single record written directly (not wrapped in a
    list) counts as one criterion.
    """
    raw = (element.attributes or {}).get("acceptance")
    if isinstance(raw, Mapping):
        return [raw]
    if isinstance(raw, list):
        return list(raw)
    return []


def _criterion_label(criterion: Any, index: int) -> str:
    """How to name a criterion in a defect message: its own id when it has
    one, otherwise its position (a criterion with no id still has to be
    findable in the element).
    """
    if isinstance(criterion, Mapping):
        identifier = str(criterion.get("id") or "").strip()
        if identifier:
            return identifier
    return f"#{index + 1}"


@implements("COM-288")
def is_empty_criterion(criterion: Any) -> bool:
    """True for a criterion with no command, no judge prompt and an expected
    result that is empty after whitespace trim.


    """
    if not isinstance(criterion, Mapping):
        return False
    return not any(
        str(criterion.get(key) or "").strip()
        for key in ("command", "judge_prompt", "expected")
    )


@implements("COM-288")
def _check_acceptance_expected_empty(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Report every acceptance criterion with no command, no judge prompt and
    no expected text, on any live element of any aspect, naming both the
    element and the criterion.


    """
    level = rules.level_for(RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY)
    if level is None:
        return
    for index, criterion in enumerate(_acceptance_criteria(element)):
        if not is_empty_criterion(criterion):
            continue
        label = _criterion_label(criterion, index)
        report.add_defect(
            element.id,
            f"attributes.acceptance.{label}",
            RequirementFormDefect.ACCEPTANCE_EXPECTED_EMPTY,
            level,
            f"criterion '{label}' of '{element.id}' has no command, no judge prompt and no expected result",
        )


_PYTEST_RE = re.compile(r"(?:^|[\s;&|])pytest\b")
_PYTEST_K_RE = re.compile(r"(?:^|\s)-k(?:\s|=|\"|')")


def _pytest_k_without_path(command: str) -> bool:
    """True when a pytest command selects with ``-k`` but names no test path."""
    for part in re.split(r"&&|\|\||;|\|", command):
        match = _PYTEST_RE.search(part)
        if not match or not _PYTEST_K_RE.search(part):
            continue
        tail = re.sub(r"""-k\s*(?:"[^"]*"|'[^']*'|\S+)""", " ", part[match.end() :])
        tokens = tail.split()
        skip = False
        has_path = False
        for token in tokens:
            if skip:
                skip = False
            elif token in {"-m", "-p", "-c", "-o", "--tb", "--maxfail", "--rootdir"}:
                skip = True
            elif not token.startswith("-"):
                has_path = True
        if not has_path:
            return True
    return False


@implements("COM-503")
def _check_pytest_k_has_path(report: ValidationReport, element: Element) -> None:
    """Reject a deterministic criterion whose pytest command uses ``-k``
    without a test file or directory.


    """
    for index, criterion in enumerate(_acceptance_criteria(element)):
        if not isinstance(criterion, Mapping) or criterion.get("kind") == "judge":
            continue
        if not _pytest_k_without_path(str(criterion.get("command") or "")):
            continue
        label = _criterion_label(criterion, index)
        report.add_error(
            element.id,
            f"attributes.acceptance.{label}",
            f"criterion '{label}' of '{element.id}' runs pytest with -k but no test "
            'path; use: pytest -q <path> -k "<expr>"',
        )


@implements("COM-289")
def _check_requirement_without_acceptance(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Report a requirement element that carries no acceptance criterion at all."""
    level = rules.level_for(RequirementFormDefect.REQUIREMENT_WITHOUT_ACCEPTANCE)
    if level is None or _acceptance_criteria(element):
        return
    report.add_defect(
        element.id,
        "attributes.acceptance",
        RequirementFormDefect.REQUIREMENT_WITHOUT_ACCEPTANCE,
        level,
        f"requirement '{element.id}' has no acceptance criteria",
    )


@implements("COM-290")
def _check_volume_thresholds(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Report a requirement whose volume exceeds a methodology threshold —
    number of acceptance criteria, or length of its text — stating both the
    fact and the threshold it passed.


    """
    max_criteria = rules.thresholds.max_acceptance_criteria
    level = rules.level_for(RequirementFormDefect.ACCEPTANCE_COUNT_OVER_THRESHOLD)
    if level is not None and max_criteria is not None:
        count = len(_acceptance_criteria(element))
        if count > max_criteria:
            report.add_defect(
                element.id,
                "attributes.acceptance",
                RequirementFormDefect.ACCEPTANCE_COUNT_OVER_THRESHOLD,
                level,
                f"{count} acceptance criteria, threshold is {max_criteria}",
            )

    max_length = rules.thresholds.max_content_length
    level = rules.level_for(RequirementFormDefect.CONTENT_LENGTH_OVER_THRESHOLD)
    if level is not None and max_length is not None:
        length = len(element.content or "")
        if length > max_length:
            report.add_defect(
                element.id,
                "content",
                RequirementFormDefect.CONTENT_LENGTH_OVER_THRESHOLD,
                level,
                f"{length} characters of text, threshold is {max_length}",
            )


@implements("COM-291", "COM-568")
def _check_parent_type(
    report: ValidationReport,
    rules: RequirementFormRules,
    element: Element,
    lookup: dict[str, Element],
) -> None:
    """Report an element hanging under a parent of a type the methodology does
    not allow for its own type, naming both types.

    An element with no parent — or one whose type the methodology says
    nothing about — is not judged here.

    The parent is the element's own `parent` field.



    """
    level = rules.level_for(RequirementFormDefect.PARENT_TYPE_NOT_ALLOWED)
    if level is None:
        return
    if not element.parent:
        return
    allowed = rules.allowed_parent_types(element.aspect, element.element_type)
    if allowed is None:
        return
    parent = lookup.get(element.parent)
    if parent is None:
        return  # dangling parent — already reported by the reference checks
    own_type = qualified_type(element.aspect, element.element_type)
    parent_type = qualified_type(parent.aspect, parent.element_type)
    if parent_type in allowed:
        return
    report.add_defect(
        element.id,
        "parent",
        RequirementFormDefect.PARENT_TYPE_NOT_ALLOWED,
        level,
        f"parent type '{parent_type}' is not allowed for element type "
        f"'{own_type}' (allowed: {', '.join(allowed) or 'none, this type is a root'})",
    )


@implements("COM-1929.report_parentless_elements")
def _check_parentless_elements(
    report: ValidationReport,
    methodology: Methodology,
    elements: list[Element],
) -> None:
    """Report an empty parent when write_element's hierarchy requires one.

    Read-only; names the element id and required parent type, independently
    of the optional requirement-form rules.


    """
    hierarchies = {
        aspect: get_hierarchy(methodology, aspect)
        for aspect in {element.aspect for element in elements if not element.parent}
    }
    for element in elements:
        if element.parent:
            continue
        required_parent = hierarchies[element.aspect].get(element.element_type)
        if not required_parent:
            continue
        report.add_error(
            element.id,
            "parent",
            f"report_parentless_elements: element '{element.id}' of type "
            f"'{qualified_type(element.aspect, element.element_type)}' has no "
            f"parent (required parent type: "
            f"{qualified_type(element.aspect, required_parent)})",
        )


@implements("COM-1930.report_misplaced_element_files")
def _check_misplaced_element_files(
    report: ValidationReport,
    storage: StorageAdapter,
    elements: list[Element],
) -> None:
    """Report report_misplaced_element_files: an element with a parent whose
    file lies directly in its aspect folder instead of under the parent's
    folder (COM-409). Read-only; a warning naming id, expected and actual.


    """
    for element in elements:
        if not element.parent:
            continue
        actual = storage.get_element_path(element.id)
        if not actual:
            continue
        parts = Path(actual).parts
        if len(parts) != 2:  # aspects/<aspect>/<ID>.md only: the aspect root
            continue
        parent_actual = storage.get_element_path(element.parent)
        parent_path = Path(parent_actual) if parent_actual else None
        parent_dir = parent_path.parent if parent_path else Path(actual).parent
        if parent_path is None or parent_path.stem == element.parent:
            parent_dir = parent_dir / element.parent
        report.add_warning(
            element.id,
            "parent",
            f"report_misplaced_element_files: element '{element.id}' has parent "
            f"'{element.parent}' but its file is in the aspect root; expected folder "
            f"'aspects/{parent_dir}', actual location 'aspects/{actual}'",
        )


@implements("COM-291")
def _check_legacy_test_case(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Report an element left over from the old separate test-case system:
    acceptance criteria live inside the requirement, so no ``TC-*`` element
    should exist any more.


    """
    level = rules.level_for(RequirementFormDefect.LEGACY_TEST_CASE_ELEMENT)
    if level is None or not element.id.startswith(_LEGACY_TEST_CASE_PREFIX):
        return
    report.add_defect(
        element.id,
        "id",
        RequirementFormDefect.LEGACY_TEST_CASE_ELEMENT,
        level,
        f"'{element.id}' is a leftover of the old test-case system; "
        f"acceptance criteria belong inside the requirement",
    )


_CODE_LOCATION_ASPECTS = ("modules", "implementation")


def _no_code_change_required(element: Element) -> bool:
    """True when the element carries an explicit "no code change needed"
    flag (COM-036's ``code_change_required=false``, persisted on the
    element as an attribute) — such an element is not expected to name a
    place in the code.
    """
    return (element.attributes or {}).get("code_change_required") is False


@implements("COM-441", "COM-443", "COM-2492")
def _check_missing_code_reference(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Report a modules/implementation element whose text names no place in
    the code — no file path, no function or class name.

    Elements flagged as needing no code change are skipped.



    """
    level = rules.level_for(RequirementFormDefect.MISSING_CODE_REFERENCE)
    if level is None or element.aspect not in _CODE_LOCATION_ASPECTS:
        return
    if element.element_type == "host" or _no_code_change_required(element):
        return
    if extract_code_references(element.content or ""):
        return
    report.add_defect(
        element.id,
        "content",
        RequirementFormDefect.MISSING_CODE_REFERENCE,
        level,
        f"'{element.id}' names no place in the code (no file path, function "
        f"or class reference)",
    )


# ----------------------------------------------------------------------
# Operation checks (COM-538..COM-540) — the `operations` common attribute
# (COM-537), checked the same deterministic way as the requirement-form
# checks above: no LLM, level and on/off come from the methodology.
# ----------------------------------------------------------------------

# The lookbehind skips file paths such as `aspects/modules/MOD-001.md`.
_OPERATION_REF_RE = re.compile(
    r"(?<!/)\b([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*)\.([a-z_][a-z0-9_]*)\b"
)
# An unknown `<element>` counts only when shaped like an id (not `README.md`).
_NUMBERED_ID_RE = re.compile(r"-\d+$")

_NON_VERB_OPERATION_PREFIXES = ("is_", "has_", "can_", "needs_")
_NON_VERB_OPERATION_NAMES = {
    "status",
    "state",
    "phase",
    "flag",
    "config",
    "settings",
    "limit",
    "result",
    "error",
    "event",
    "name",
    "id",
    "type",
}


def _operations_of(element: Element) -> dict[str, Any]:
    """Operations declared on `element` (COM-537's `operations` attribute),
    keyed by name.
    """
    raw = (element.attributes or {}).get("operations")
    if not isinstance(raw, list):
        return {}
    result: dict[str, Any] = {}
    for op in raw:
        if isinstance(op, Mapping):
            name = str(op.get("name") or "").strip()
            if name:
                result[name] = op
    return result


def _operation_reference_texts(element: Element) -> list[tuple[str, str]]:
    """(field, text) pairs of `element` to scan for `<element>.<operation>`
    references: its own text and its acceptance criteria (COM-538). Links are
    collected by ``_link_targets``.
    """
    texts: list[tuple[str, str]] = [("content", element.content or "")]
    for index, criterion in enumerate(_acceptance_criteria(element)):
        if not isinstance(criterion, Mapping):
            continue
        label = _criterion_label(criterion, index)
        for key, value in criterion.items():
            if isinstance(value, str):
                texts.append((f"attributes.acceptance.{label}.{key}", value))
    return texts


def _link_targets(element: Element) -> list[tuple[str, str]]:
    """(field, target) pairs of every link of `element` (COM-538)."""
    return [("derived_from", target) for target in element.derived_from or []] + [
        (f"relationships.{rel_type}", entry.target)
        for rel_type, entries in (element.relationships or {}).items()
        for entry in entries
    ]


def _operation_resolves(
    reference: str,
    lookup: Mapping[str, Element],
    code_addresses: Iterable[str] | None,
) -> bool:
    """True if `reference` names an existing operation of an existing element."""
    element_id, _, name = reference.partition(".")
    target = lookup.get(element_id)
    return target is not None and name in operation_names(target, code_addresses)


def _looks_like_a_verb(name: str) -> bool:
    """Deterministic naming check (Product/naming-conventions.md, COM-539):
    an operation name is a verb in imperative form + object, snake_case —
    not a predicate (`is_/has_/can_/needs_`) and not a bare noun/state name.
    """
    if name.startswith(_NON_VERB_OPERATION_PREFIXES):
        return False
    first = name.split("_", 1)[0]
    return first not in _NON_VERB_OPERATION_NAMES


@implements("COM-538", "COM-538.check_operation_references", "COM-568")
def _check_operation_references(
    report: ValidationReport,
    rules: RequirementFormRules,
    element: Element,
    links: list[tuple[str, str]],
    lookup: Mapping[str, Element],
    code_addresses: Iterable[str] | None,
) -> None:
    """Report every `<element>.<operation>` reference of `element` — in its
    text, an acceptance criterion or a link — that does not resolve to an
    existing operation of an existing element, once per location.
    """
    level = rules.level_for(RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED)
    if level is None:
        return
    found = [
        (field, match.group(0))
        for field, text in [*_operation_reference_texts(element), *links]
        for match in _OPERATION_REF_RE.finditer(text)
    ]
    for field, ref in dict.fromkeys(found):
        element_id = ref.partition(".")[0]
        if element_id not in lookup and not _NUMBERED_ID_RE.search(element_id):
            continue
        if _operation_resolves(ref, lookup, code_addresses):
            continue
        report.add_defect(
            element.id,
            field,
            RequirementFormDefect.OPERATION_REFERENCE_UNRESOLVED,
            level,
            f"'{element.id}' references operation '{ref}' "
            f"in {field}, which does not resolve to an existing "
            f"operation of an existing element",
        )


@implements("COM-539")
def _check_operation_naming(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Report every operation of `element` whose name is not a verb."""
    level = rules.level_for(RequirementFormDefect.OPERATION_NAMING)
    if level is None:
        return
    for name in _operations_of(element):
        if _looks_like_a_verb(name):
            continue
        report.add_defect(
            element.id,
            "attributes.operations",
            RequirementFormDefect.OPERATION_NAMING,
            level,
            f"operation '{name}' of '{element.id}' is not named as a verb "
            f"(Product/naming-conventions.md)",
        )


@implements("COM-540")
def _check_operation_coverage(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Report a modules/implementation element that names code but declares
    no operation and no explicit `operations: []` with a reason.


    """
    level = rules.level_for(RequirementFormDefect.OPERATION_COVERAGE_MISSING)
    if level is None or element.aspect not in _CODE_LOCATION_ASPECTS:
        return
    if not extract_code_references(element.content or ""):
        return
    raw = (element.attributes or {}).get("operations")
    if isinstance(raw, list) and raw:
        return
    if isinstance(raw, list) and not raw:
        reason = str((element.attributes or {}).get("operations_reason") or "").strip()
        if reason:
            return
    report.add_defect(
        element.id,
        "attributes.operations",
        RequirementFormDefect.OPERATION_COVERAGE_MISSING,
        level,
        f"'{element.id}' names code but declares no operation and no "
        f"explicit empty 'operations: []' with a reason",
    )


_OPERATION_FORBIDDEN_KEYS = (
    "history",
    "work_marks",
    "marks",
    "runs",
    "run_results",
    "results",
)


def _operation_text(entry: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (list, tuple)) and value:
            return "list"
    return ""


@implements("COM-484", "COM-484.validate_operations")
def _check_operation_entry_form(
    report: ValidationReport, rules: RequirementFormRules, element: Element
) -> None:
    """Check every entry of the `operations` attribute of a modules or
    implementation element: name, action description, input description,
    unique name, and no history / work marks / run results.


    """
    level = rules.level_for(RequirementFormDefect.OPERATION_ENTRY_FORM)
    raw = (element.attributes or {}).get("operations")
    if level is None or element.aspect not in _CODE_LOCATION_ASPECTS:
        return
    if not isinstance(raw, list):
        return

    def flag(label: str, problem: str) -> None:
        report.add_defect(
            element.id,
            "attributes.operations",
            RequirementFormDefect.OPERATION_ENTRY_FORM,
            level,
            f"operation {label} of '{element.id}': {problem}",
        )

    seen: set[str] = set()
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, Mapping):
            flag(f"#{index}", "entry is not a mapping")
            continue
        name = str(entry.get("name") or "").strip()
        label = f"'{name}'" if name else f"#{index}"
        if not name:
            flag(label, "name is missing")
        elif name in seen:
            flag(label, "name is repeated within the element")
        seen.add(name)
        if not _operation_text(entry, "description", "does", "action"):
            flag(label, "description of the action is missing")
        if not _operation_text(entry, "inputs", "input", "accepts"):
            flag(label, "description of the inputs is missing")
        for key in _OPERATION_FORBIDDEN_KEYS:
            if entry.get(key):
                flag(
                    label,
                    f"'{key}' (history, work marks or run results) is not allowed",
                )


@implements("COM-2152.declare_invariant")
def _check_invariant_records(report: ValidationReport, element: Element) -> None:
    """Report every invariant record of an operation of `element` that lacks
    a name, a predicate or an expected result (naming element and invariant).


    """
    raw = (element.attributes or {}).get("operations")
    if not isinstance(raw, list):
        return
    for op in raw:
        if not isinstance(op, Mapping):
            continue
        invariants = op.get("invariants")
        if not isinstance(invariants, list):
            continue
        op_name = str(op.get("name") or "").strip() or "?"
        seen: set[str] = set()
        for index, inv in enumerate(invariants, start=1):
            name = (
                str(inv.get("name") or "").strip() if isinstance(inv, Mapping) else ""
            )
            label = f"'{name}'" if name else f"#{index}"
            missing = []
            if not name:
                missing.append("name")
            elif name in seen:
                missing.append("a unique name (repeated)")
            seen.add(name)
            if not isinstance(inv, Mapping):
                missing = ["name", "predicate", "expected result"]
            else:
                if not _operation_text(inv, "predicate"):
                    missing.append("predicate")
                if inv.get("expected") in (None, "", [], {}):
                    missing.append("expected result")
            if missing:
                report.add_error(
                    element.id,
                    "attributes.operations",
                    f"invariant {label} of operation '{op_name}' of "
                    f"'{element.id}' lacks {', '.join(missing)}",
                )


def _code_operation_addresses(project_root: Any) -> set[str] | None:
    """Every `<element>.<operation>` address passed to `@implements(...)` in
    the project's code roots (``resolve_code_roots``), found by a static
    scan (no import). Returns None when the project root is unknown.
    """
    from pathlib import Path

    if not project_root:
        return None
    if not Path(project_root).is_dir():
        return None
    from src.link_drift import scan_implements_markers

    return {
        a
        for a in scan_implements_markers(
            resolve_code_roots(project_root),
            code_file_types(project_root),
            project_root=project_root,
        )
        if "." in a
    }


@implements("COM-550")
def _check_implements_coverage(
    report: ValidationReport,
    rules: RequirementFormRules,
    elements: list[Element],
    project_root: Any,
) -> None:
    """Report the two-way mismatch between model operations and code
    `@implements` addresses: model operations with no registered
    implementation, and `@implements` addresses with no matching operation
    in the model.


    """
    level = rules.level_for(RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH)
    if level is None:
        return
    code_addresses = _code_operation_addresses(project_root)
    if code_addresses is None:
        return

    model_addresses: dict[str, str] = {}
    for element in elements:
        for op_name in _operations_of(element):
            model_addresses[f"{element.id}.{op_name}"] = element.id

    for address, element_id in sorted(model_addresses.items()):
        if address in code_addresses:
            continue
        report.add_defect(
            element_id,
            "attributes.operations",
            RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH,
            level,
            f"operation '{address}' has no @implements registration in the code",
        )

    for address in sorted(code_addresses - set(model_addresses)):
        report.add_defect(
            address.split(".", 1)[0],
            None,
            RequirementFormDefect.IMPLEMENTS_COVERAGE_MISMATCH,
            level,
            f"@implements('{address}') in the code has no matching operation "
            f"in the model",
        )


def _elements_with_open_plan(project_root: Any) -> set[str]:
    """Ids of the elements of every open plan; empty without the delivery plugin."""
    from src.extensions.symbols import plugin_symbol  # noqa: PLC0415

    try:
        load_plans = plugin_symbol("delivery.plans", "load_plans")
        is_dead_plan = plugin_symbol("delivery.skip_dead_plan", "is_dead_plan")
    except ImportError:
        return set()
    return {
        element_id
        for plan in load_plans(project_root).values()
        if not is_dead_plan(plan)
        for element_id in plan.element_ids
    }


@implements("COM-2566", "COM-2566.report_planned_without_plan")
def report_planned_without_plan(
    report: ValidationReport,
    rules: RequirementFormRules,
    elements: list[Element],
    code_addresses: Iterable[str] | None,
    project_root: Any,
) -> None:
    """Report every model-declared operation without code (planned) on an
    element that has no open plan.
    """
    level = rules.level_for(RequirementFormDefect.PLANNED_OPERATION_WITHOUT_PLAN)
    if level is None or code_addresses is None:
        return
    planned = [
        (e, op["name"])
        for e in elements
        for op in build_operation_list(e, code_addresses)
        if op["origin"] == ORIGIN_PLANNED
    ]
    if not planned:
        return
    with_plan = _elements_with_open_plan(project_root)
    for element, name in planned:
        if element.id in with_plan:
            continue
        report.add_defect(
            element.id,
            "attributes.operations",
            RequirementFormDefect.PLANNED_OPERATION_WITHOUT_PLAN,
            level,
            f"planned operation '{element.id}.{name}' has no code and no open "
            f"plan of '{element.id}'",
        )


@implements(
    "COM-287",
    "COM-484.validate_operations",
    "COM-1156.lint_kpi_formula",
    note="(modules/implementation only)",
)
def _check_requirement_form(
    report: ValidationReport,
    methodology: Methodology,
    elements: list[Element],
    links: Mapping[str, list[tuple[str, str]]],
    project_root: Any = None,
) -> None:
    """Run the deterministic requirement-form checks over the WHOLE model —
    every element, accumulated ones included, not only what just changed.

    A methodology with no ``requirement_form:`` block declares no such rules:
    one warning says so and the form checks are skipped.


    """
    rules = methodology.requirement_form
    if rules is None:
        report.add_warning(
            None, "methodology", "requirement_form_rules_missing: no form rules set"
        )
        return

    lookup = {element.id: element for element in elements}
    code_addresses = code_operation_addresses(project_root)
    for element in elements:
        _check_legacy_test_case(report, rules, element)
        _check_parent_type(report, rules, element, lookup)
        _check_missing_code_reference(report, rules, element)
        _check_operation_references(
            report, rules, element, links[element.id], lookup, code_addresses
        )
        _check_operation_naming(report, rules, element)
        _check_operation_coverage(report, rules, element)

        _check_operation_entry_form(report, rules, element)
        _check_invariant_records(report, element)

        for message in lint_kpi_formula(element):
            report.add_error(element.id, "kpi", message)
        _check_pytest_k_has_path(report, element)
        if element.status != ElementStatus.DEPRECATED:
            _check_acceptance_expected_empty(report, rules, element)
        if not rules.is_requirement_type(element.aspect, element.element_type):
            continue
        _check_requirement_without_acceptance(report, rules, element)
        _check_volume_thresholds(report, rules, element)
    _check_implements_coverage(report, rules, elements, project_root)
    report_planned_without_plan(report, rules, elements, code_addresses, project_root)


def _event_matches_error(event: Mapping[str, Any], error: str) -> bool:
    outcome = str(event.get("outcome") or "")
    payload = event.get("payload")
    payload_error = payload.get("error") if isinstance(payload, dict) else None
    return error in (event.get("error"), payload_error) or outcome == f"error:{error}"


@implements("COM-576")
def _check_contract_drift(
    report: ValidationReport,
    elements: list[Element],
    events: Mapping[str, list[dict[str, Any]]] | None,
) -> None:
    """Add a `contract_drift` warning per discrepancy `contract_check` finds
    for each declared operation: element + operation address, kind of drift
    and the evidence event. Warnings only — element status is never touched
    and the model stays valid.


    """
    from src.tracing import contract_check, extract_signature

    for element in elements:
        for name, contract in _operations_of(element).items():
            address = f"{element.id}.{name}"
            op_events = list((events or {}).get(address) or [])
            signature = extract_signature(address)
            if signature["file_path"] is None and not op_events:
                continue
            for drift in contract_check(contract, signature, op_events):
                evidence = next(
                    (
                        ev
                        for ev in op_events
                        if drift["kind"] != "undeclared_error"
                        or _event_matches_error(ev, str(drift["field"]))
                    ),
                    None,
                )
                event_id = evidence.get("event_id") if evidence else None
                report.warnings.append(
                    ValidationError(
                        element_id=element.id,
                        field=f"attributes.operations.{name}",
                        message=(
                            f"contract_drift: {address} {drift['kind']} "
                            f"'{drift['field']}'"
                        ),
                        severity="warning",
                        defect="contract_drift",
                        operation=address,
                        drift_kind=drift["kind"],
                        evidence_event=str(event_id) if event_id else None,
                    )
                )


@implements("COM-550")
def _check_implements_divergence(
    report: ValidationReport, elements: list[Element], project_path: Any
) -> None:
    """Fill both divergence lists: declared operations with no `@implements`
    marker in the code, and markers addressing an operation the model lacks.


    """
    from pathlib import Path

    from src.link_drift import scan_implements_markers

    if project_path is None or not Path(project_path).is_dir():
        return
    markers = set(
        scan_implements_markers(
            resolve_code_roots(project_path),
            code_file_types(project_path),
            project_root=project_path,
        )
    )
    declared = {
        f"{element.id}.{name}"
        for element in elements
        for name in _operations_of(element)
    }
    report.operations_without_implementation = sorted(declared - markers)
    report.implements_without_operation = sorted(
        a for a in markers if "." in a and a not in declared
    )


@implements("COM-550", "COM-1055")
def verify_self_coverage(
    elements: list[Element], project_path: Any
) -> dict[str, list[str]]:
    """Run the operations/@implements comparison for the storage and journal
    core only (the ``src.storage`` and ``src.journal`` packages, where they
    lie under the project's code roots): the elements owning those markers,
    their declared operations without a marker, and core markers addressing
    an operation the model lacks.



    """
    from importlib.util import find_spec
    from pathlib import Path

    from src.link_drift import scan_implements_markers

    result: dict[str, list[str]] = {
        "operations_without_implementation": [],
        "implements_without_operation": [],
    }
    if project_path is None:
        return result
    roots = resolve_code_roots(project_path)
    markers: set[str] = set()
    for package in ("src.storage", "src.journal"):
        spec = find_spec(package)
        for location in (spec.submodule_search_locations or []) if spec else []:
            core_dir = Path(location).resolve()
            if any(core_dir.is_relative_to(root) for root in roots):
                markers.update(a for a in scan_implements_markers(core_dir) if "." in a)
    core_ids = {a.split(".", 1)[0] for a in markers}
    declared = {
        f"{element.id}.{name}"
        for element in elements
        if element.id in core_ids
        for name in _operations_of(element)
    }
    result["operations_without_implementation"] = sorted(declared - markers)
    result["implements_without_operation"] = sorted(markers - declared)
    return result


@implements("COM-462")
def _check_draft_without_analysis(
    report: ValidationReport,
    storage: StorageAdapter,
    elements: list[Element],
    analysis_queued: set[str],
    threshold_minutes: float,
    now: float | None,
) -> None:
    """Warn ``draft_without_analysis`` per draft source with no queued or
    running analysis task for longer than the threshold; the message carries
    the source id and the wait in minutes. A warning only -- the source's
    status is never touched, and it disappears once a task exists or the
    source leaves draft.


    """
    import os
    import time

    now = time.time() if now is None else now
    for element in elements:
        if (
            element.aspect != "sources"
            or element.status != ElementStatus.DRAFT
            or element.id in analysis_queued
        ):
            continue
        rel = getattr(storage, "get_element_path", lambda _i: None)(element.id)
        root = getattr(storage, "_project_path", None)
        if not rel or root is None:
            continue
        try:
            mtime = os.stat(os.path.join(root, "aspects", rel)).st_mtime
            waited = int((now - mtime) // 60)
        except OSError:
            continue
        if waited > threshold_minutes:
            report.add_warning(
                element.id,
                "status",
                f"draft_without_analysis: source {element.id}: "
                f"draft without analysis {waited} minutes",
            )


PLANNER_PROMPT_TOKEN_LIMIT = 100_000


@implements("MOD-005.check_misplaced_settings")
def _check_misplaced_settings(report: ValidationReport, project_path: Any) -> None:
    """

    Machine or personal keys in ``local.yaml`` are reported with their place.
    """
    if project_path is None:
        return
    from src.config.layered_settings import check_misplaced_settings

    for item in check_misplaced_settings(project_path):
        report.add_warning(
            None,
            "local.yaml",
            f"misplaced_settings: '{item['key']}' belongs in {item['belongs']}",
        )


@implements("COM-809")
def _check_planner_prompt_cost(report: ValidationReport, project_path: Any) -> None:
    """Warn ``planner_prompt_cost`` for every journal ``llm/call-finished`` of
    a planner whose prompt exceeds 100k tokens; the message carries the
    run_id, the prompt tokens and the call cost. A call within the limit gives
    no warning.


    """
    if project_path is None:
        return
    from src.journal.reader import JournalReader

    try:
        events = _native_policy_read(
            _check_planner_prompt_cost,
            _selected_read__check_planner_prompt_cost,
            "iter",
            JournalReader(project_path),
            kinds=["llm/call-finished"],
            context=locals(),
        )
        for ev in events:
            payload = ev.payload or {}
            role = str(payload.get("role") or ev.agent or "")
            tokens = int(payload.get("prompt_tokens") or 0)
            if "planner" not in role.lower() or tokens <= PLANNER_PROMPT_TOKEN_LIMIT:
                continue
            report.add_warning(
                None,
                "cost",
                f"planner_prompt_cost: run {ev.run_id}: planner call prompt "
                f"{tokens} tokens exceeds {PLANNER_PROMPT_TOKEN_LIMIT}, "
                f"cost ${float(payload.get('cost_usd') or 0):.2f}",
            )
    except Exception:
        logger.debug("planner prompt cost check skipped", exc_info=True)


def _observation_entries(element: Element) -> list[dict[str, Any]]:
    raw = (element.attributes or {}).get("observation")
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [e for e in raw if isinstance(e, dict)]
    return []


@implements("COM-930")
def _check_observation_entries(
    report: ValidationReport,
    elements: list[Element],
    now: datetime | None = None,
) -> None:
    """Warn on live elements whose observation entry is stale or not English.

    Stale = older than ``SPEC_EDITOR_OBSERVATION_STALE_DAYS`` (default 14);
    not English = the text has non-ASCII letters (REQ-072 product language).


    """
    now = now or datetime.now(UTC)
    days = float(os.environ.get("SPEC_EDITOR_OBSERVATION_STALE_DAYS", "14"))
    for el in elements:
        if el.status == ElementStatus.DEPRECATED:
            continue
        for entry in _observation_entries(el):
            added = str(entry.get("added_at") or "")
            try:
                age = now - datetime.fromisoformat(added.replace("Z", "+00:00"))
                if age.total_seconds() > days * 86400:
                    report.add_warning(
                        el.id,
                        "observation",
                        f"observation_stale: entry from {added} is older than "
                        f"{days:g} days; fold it into the element text",
                    )
            except ValueError:
                pass
            if re.search(r"[^\x00-\x7f]", str(entry.get("text") or "")):
                report.add_warning(
                    el.id,
                    "observation",
                    f"observation_not_english: entry from {added or '?'} is not "
                    "in the product language",
                )


@implements("COM-932")
def _check_duplicate_controls(
    report: ValidationReport, elements: list[Element]
) -> None:
    """Warn when two live non-source elements of one aspect share a title."""
    seen: dict[tuple[str, str], str] = {}
    for el in elements:
        if _is_source_element(el) or el.status == ElementStatus.DEPRECATED:
            continue
        key = (el.aspect, re.sub(r"\W+", " ", el.title.lower()).strip())
        if not key[1]:
            continue
        if key in seen:
            report.add_warning(
                el.id,
                "title",
                f"duplicate_control: {el.id} and {seen[key]} describe the same "
                "control; update the existing element in place",
            )
        else:
            seen[key] = el.id


@implements("COM-860")
def _check_content_language(
    report: ValidationReport,
    elements: list[Element],
    project_path: Path | None = None,
) -> None:
    """Warn when a live non-source element is not in the content language."""
    language = resolve_content_language(project_path=project_path)
    for el in elements:
        if _is_source_element(el) or el.status == ElementStatus.DEPRECATED:
            continue
        for w in check_content_language(el.id, el.title, language=language):
            report.add_warning(el.id, "title", w.message)


@implements("MOD-005", "COM-1339")
def _check_host_placeholder(report: ValidationReport, elements: list[Element]) -> None:
    """Warn for a test host with a placeholder address or no secret_ref."""
    for el in elements:
        if el.element_type != "host" or el.status == ElementStatus.DEPRECATED:
            continue
        attrs = el.attributes or {}
        if attrs.get("kind") != "test":
            continue
        address = str(attrs.get("address") or "").strip()
        if not address:
            continue
        if re.search(r"(^|[@.])example\.com\b", address, re.IGNORECASE):
            attr = "address"
            reason = f"address '{address}' uses example.com"
        elif not str(attrs.get("secret_ref") or "").strip():
            attr = "secret_ref"
            reason = f"address '{address}' is set but secret_ref is empty"
        else:
            continue
        report.add_warning(
            el.id,
            f"attributes.{attr}",
            f"host_placeholder: {el.id} {reason}; configure it before use "
            "as a deploy target",
        )


@implements("REQ-140")
def _check_decision_records(
    report: ValidationReport, elements: list[Element], storage: StorageAdapter
) -> None:
    """Report every element under a decisions aspect or of type decision.

    Neither the id nor the status exempts an element, and a methodology that
    still declares the aspect or the type does not make it valid. A file in a
    ``decisions`` folder sits under the aspect whatever its frontmatter says,
    as ``migrate decision-records`` counts it.
    """
    from src.storage.queries import element_in_folder

    for el in elements:
        if el.aspect == "decisions":
            field = "aspect"
        elif el.element_type.rsplit(".", 1)[-1] == "decision":
            field = "element_type"
        elif element_in_folder(storage, el.id, "decisions"):
            field = "path"
        else:
            continue
        report.add_error(
            el.id,
            field,
            f"REQ-140: decision_record: {el.id} (aspect '{el.aspect}', type "
            f"'{el.element_type}') is a decision record; the model keeps none. "
            "State a decision in force as a rule on the element it governs",
        )


def _is_source_element(element: Element) -> bool:
    return element.aspect == "sources" or element.id.startswith("SRC-")


@implements("COM-780", "COM-783")
def _check_lineage_rings(report: ValidationReport, elements: list[Element]) -> None:
    """Report every ring of ``derived_from`` / ``violates`` links among
    non-source elements: one error-level ``derivation_ring`` defect per ring,
    naming its elements in link order. A source derives from nothing, so it
    never takes part (its ``violates`` links to its own derived requirements
    are no ring); a ring has no root, which leaves plan origins unresolvable.



    """
    nodes = {e.id: e for e in elements if not _is_source_element(e)}
    edges: dict[str, list[str]] = {}
    for eid, element in nodes.items():
        targets = list(element.derived_from or [])
        targets += [r.target for r in (element.relationships or {}).get("violates", [])]
        edges[eid] = [t for t in dict.fromkeys(targets) if t in nodes]

    # Iterative Tarjan: strongly connected components.
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    rings: list[list[str]] = []
    counter = 0
    for start in nodes:
        if start in index:
            continue
        work = [(start, 0)]
        while work:
            node, i = work.pop()
            if i == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            recursed = False
            for j in range(i, len(edges[node])):
                nxt = edges[node][j]
                if nxt not in index:
                    work.append((node, j + 1))
                    work.append((nxt, 0))
                    recursed = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if recursed:
                continue
            if low[node] == index[node]:
                comp = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    comp.append(member)
                    if member == node:
                        break
                if len(comp) > 1 or node in edges[node]:
                    rings.append(_ring_order(set(comp), edges))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])

    for ring in sorted(rings):
        report.add_defect(
            ring[0],
            "relationships",
            RequirementFormDefect.DERIVATION_RING,
            DefectLevel.ERROR,
            "derived_from/violates ring among non-source elements has no "
            f"root: {' -> '.join([*ring, ring[0]])}",
        )


@implements("COM-2860", "COM-2860.report_dependency_cycles")
def report_dependency_cycles(report: ValidationReport, elements: list[Element]) -> None:
    """Report every cycle of ``depends_on`` links among non-source elements:
    one error per cycle, naming its elements in link order from the smallest id.
    """
    nodes = {e.id: e for e in elements if not _is_source_element(e)}
    edges: dict[str, list[str]] = {}
    reverse: dict[str, list[str]] = {eid: [] for eid in nodes}
    for eid, element in nodes.items():
        # A link to `<element>.<operation>` is a link to that element (COM-538).
        targets = [
            entry.target.partition(".")[0]
            for entry in (element.relationships or {}).get("depends_on", [])
        ]
        edges[eid] = [t for t in dict.fromkeys(targets) if t in nodes]
        for target in edges[eid]:
            reverse[target].append(eid)

    # Each cycle is found from its smallest id only, hence exactly once.
    for start in sorted(nodes):
        # Larger ids that lead back to ``start``; the walk never leaves them.
        returning = {start}
        pending = [start]
        while pending:
            for source in reverse[pending.pop()]:
                if source > start and source not in returning:
                    returning.add(source)
                    pending.append(source)
        paths = [[start]]
        while paths:
            path = paths.pop()
            for target in edges[path[-1]]:
                if target == start:
                    report.add_error(
                        start,
                        "relationships.depends_on",
                        "dependency_cycle: depends_on links among non-source "
                        f"elements form a cycle: {' -> '.join([*path, start])}",
                    )
                elif target in returning and target not in path:
                    paths.append([*path, target])


@implements("COM-2143")
def _traceability_level(methodology: Methodology, rel_type: str, aspect: str) -> str:
    """Use the required links applicable to the source aspect."""
    required = any(
        rel.required
        and aspect in rel.source_aspects
        and (rel_type == "relationships" or rel.name == rel_type)
        for definition in methodology.aspects
        for rel in definition.relationship_types
    )
    return "error" if required else "warning"


@implements("COM-2143", "COM-2143.report_traceability_findings", "COM-2492")
def _check_traceability(
    report: ValidationReport, methodology: Methodology, elements: list[Element]
) -> None:
    """Report six traceability finding kinds, each naming the element and the offending link.

    An entry is a warning unless the methodology makes that link required; then it
    is an error. The rules live here only: the hourly validation (COM-2038) and the
    traceability_checker skill read this report.



    """
    by_id = {e.id: e for e in elements}
    active = {e.id for e in elements if e.status != ElementStatus.DEPRECATED}
    # A link to `<element>.<operation>` is a link to that element (COM-538).
    incoming = {
        target.partition(".")[0]
        for element in elements
        if element.id in active
        for target in [
            *element.derived_from,
            *(
                entry.target
                for entries in element.relationships.values()
                for entry in entries
            ),
        ]
    }

    def add(element: Element, rel_type: str, kind: str, text: str) -> None:
        add_entry = (
            report.add_error
            if _traceability_level(methodology, rel_type, element.aspect) == "error"
            else report.add_warning
        )
        field = (
            rel_type
            if rel_type in {"relationships", "derived_from"}
            else f"relationships.{rel_type}"
        )
        add_entry(element.id, field, f"{kind}: {text}")

    for element in elements:
        if element.id not in active:
            continue
        for rel_type, entries in (element.relationships or {}).items():
            for entry in entries:
                target = by_id.get(entry.target)
                if (
                    rel_type == "next_step"
                    and target is not None
                    and (
                        element.element_type.rsplit(".", 1)[-1] == "step"
                        and target.element_type.rsplit(".", 1)[-1] == "step"
                        and element.parent
                        and target.parent
                        and element.parent != target.parent
                    )
                ):
                    add(
                        element,
                        rel_type,
                        "traceability_cross_process_next_step",
                        f"element '{element.id}' (process {element.parent or 'none'}) has "
                        f"next_step link to '{entry.target}' (process {target.parent or 'none'})",
                    )
                if entry.target.partition(".")[0] not in active:
                    add(
                        element,
                        rel_type,
                        "traceability_inactive_target",
                        f"element '{element.id}' has {rel_type} link to '{entry.target}', "
                        "which is not an active element",
                    )
        has_link = any((element.relationships or {}).values())
        if (
            element.element_type not in {"host", "kpi"}
            and not has_link
            and not element.derived_from
            and element.id not in incoming
        ):
            add(
                element,
                "relationships",
                "traceability_no_relationship",
                f"active element '{element.id}' has no relationship at all",
            )
        if (
            element.element_type != "host"
            and not _is_source_element(element)
            and not element.derived_from
        ):
            add(
                element,
                "derived_from",
                "traceability_no_derived_from",
                f"non-source element '{element.id}' has no derived_from link",
            )
        if element.aspect == "user_scenarios" and element.element_type.endswith(
            "scenario"
        ):
            if not (element.relationships or {}).get("interacts_with"):
                add(
                    element,
                    "interacts_with",
                    "traceability_scenario_no_interacts_with",
                    f"active scenario '{element.id}' has no interacts_with link",
                )
        if element.aspect == "non_functional":
            if not (element.relationships or {}).get("applies_to"):
                add(
                    element,
                    "applies_to",
                    "traceability_nfr_no_applies_to",
                    f"non-functional requirement '{element.id}' has no applies_to link",
                )


@implements("COM-2360", "COM-2360.report_unwired_components")
def report_unwired_components(
    report: ValidationReport, elements: Iterable[Element], project_path: str | Path
) -> None:
    """Name each confirmed component whose implementing functions have only test callers."""
    from src.mcp.continuous_validation import report_uncalled_operation

    components = {
        element.id: element
        for element in elements
        if element.element_type.rsplit(".", 1)[-1] == "component"
        and element.status == ElementStatus.CONFIRMED
    }
    functions: dict[str, list[str]] = {}
    for finding in report_uncalled_operation(
        project_path, element_ids=components.keys(), outside_module=False
    ):
        functions.setdefault(finding["element"], []).append(finding["function"])
    for element_id, names in functions.items():
        report.add_warning(
            element_id,
            "code",
            f"report_unwired_components: {element_id} ({components[element_id].title}) "
            f"has no caller outside tests for implementing functions: {', '.join(names)}",
        )


def _ring_order(comp: set[str], edges: dict[str, list[str]]) -> list[str]:
    """Elements of one strongly connected component in link order: the
    shortest cycle back to its smallest id, then any remaining members.
    """
    start = min(comp)
    prev: dict[str, str] = {}
    queue = [start]
    while queue:
        node = queue.pop(0)
        for nxt in edges[node]:
            if nxt not in comp:
                continue
            if nxt == start:
                path = [node]
                while path[-1] != start:
                    path.append(prev[path[-1]])
                ordered = path[::-1]
                return ordered + sorted(comp - set(ordered))
            if nxt not in prev:
                prev[nxt] = node
                queue.append(nxt)
    return sorted(comp)


@implements("COM-1306.check_live_children")
def live_children_of_deprecated(
    elements: Iterable[Element | ElementSummary],
) -> dict[str, list[str]]:
    """Map each deprecated parent id to its non-deprecated children (COM-1306)."""
    elements = list(elements)
    deprecated = {e.id for e in elements if e.status == ElementStatus.DEPRECATED}
    found: dict[str, list[str]] = {}
    for element in elements:
        if element.parent in deprecated and element.status != ElementStatus.DEPRECATED:
            found.setdefault(element.parent, []).append(element.id)
    return found


@implements("COM-1803", "COM-2968")
def _check_stale_code_paths(
    report: ValidationReport,
    storage: StorageAdapter,
    elements: list[Element],
    project_root: str | Path | None,
) -> None:
    """Warn on every element whose code_locations, provenance.source, or symbol anchor is stale."""
    if not project_root:
        return
    from src.storage.code_locations import (
        missing_paths,
        stale_report,
        stale_symbol_anchors,
    )

    root = Path(project_root)
    by_id = {e.id: e for e in elements}
    stale = stale_report(storage, root, elements=elements)
    for element_id, paths in stale["elements"].items():
        el = by_id.get(element_id)
        loc_missing = set(missing_paths(el, root)) if el is not None else set()
        sym_stale = set(stale_symbol_anchors(el, root)) if el is not None else set()
        for missing_path in paths:
            if missing_path in sym_stale:
                report.add_warning(
                    element_id,
                    "provenance.symbol",
                    f"stale_code_path: {element_id} references stale symbol anchor '{missing_path}'",
                )
            else:
                field = (
                    "code_locations"
                    if missing_path in loc_missing
                    else "provenance.source"
                )
                report.add_warning(
                    element_id,
                    field,
                    f"stale_code_path: {element_id} references nonexistent file '{missing_path}'",
                )


@implements(
    "COM-2321.report_translation_drift",
    "COM-1810",
    "COM-1803",
    "REQ-053",
    "COM-448",
    "COM-2143",
    "COM-2360",
    "COM-1306.check_live_children",
    "COM-816",
    "COM-521",
    "REQ-086",
    "COM-559",
    note="bundled catalog and; report drift; validation never removes these links.; report the original offending links before repairs remove them.; part of every run_validate, independent of requirement-form rules.; a confirmed screen/widget needs a view criterion; a parent naming no element is an error; a required attribute (host.kind) that is; validate_attributes: value outside the attribute's",
)
def validate(
    storage: StorageAdapter,
    methodology: Methodology,
    fix: bool = True,
    events: Mapping[str, list[dict[str, Any]]] | None = None,
    analysis_queued: Collection[str] | None = None,
    draft_threshold_minutes: float | None = None,
    now: float | None = None,
) -> ValidationReport:
    """Validate the specification. When fix=True, automatically fixes broken links.

    ``analysis_queued`` -- ids of sources with a queued or running analysis
    task; with it and ``draft_threshold_minutes`` set, a draft source
    without one for longer than the threshold gets a warning (COM-462).
    """

    report = ValidationReport()

    # Kernel check (6.5a) — a methodology missing an invariant kernel item
    # (data/methodologies/_kernel.yaml) is a warning, not a hard error:
    # spec-editor's own code depends on these element/relationship types
    # by name (e.g. deployments, code artifacts, test cases).
    for gap in check_kernel(methodology):
        report.add_warning(None, "methodology", f"kernel_missing: {gap}")

    # the project's own methodology folders; a difference is only a warning.
    project_root = getattr(storage, "_project_path", None)
    user_folders = (
        [Path(project_root), Path(project_root) / "methodologies"]
        if project_root
        else []
    )
    for drift in translation_drift_warnings(*user_folders):
        report.add_warning(None, "methodology", drift)

    all_elements = load_all_elements(storage)
    all_ids: set[str] = {element.id for element in all_elements}

    bugs = [
        e
        for e in all_elements
        if e.element_type.rsplit(".", 1)[-1] == "source"
        and e.relationships.get("violates")
    ]
    project_path = getattr(storage, "_project_path", None)
    if bugs and project_path:
        from src.journal.reader import JournalReader
        from src.storage.violates import (
            RELEASE_EVENT_KINDS,
            check_released_violates,
            released_bug_sources,
        )

        released = released_bug_sources(
            storage, JournalReader(project_path).iter_events(kinds=RELEASE_EVENT_KINDS)
        )
        for link in check_released_violates(
            storage, [bug.id for bug in bugs], released.get
        ):
            bug_id = link.split("->", 1)[0]
            report.add_warning(
                bug_id,
                "relationships.violates",
                f"released_violates: {link} remains after release {released[bug_id]}",
            )

    # An id backed by 2+ files on disk (COM-410) — the summaries/elements
    # this validator otherwise works from show only one of them (the index
    # keeps a single path per id), so this is the only place that sees the
    # duplication at all. Reported with every file's own path, title and
    # creation time so the two (or more) copies can be told apart.

    dup_details: dict[str, list[dict[str, object]]] = getattr(
        storage, "duplicate_id_report", lambda: {}
    )()
    duplicate_ids: set[str] = set(dup_details)
    for dup_id, entries in dup_details.items():
        parts = [
            f"{e['path']} (title={e['title']!r}, created_at={e['created_at']})"
            for e in entries
        ]
        report.add_error(
            dup_id,
            "id",
            f"Duplicate ID '{dup_id}' is backed by {len(entries)} files: "
            + "; ".join(parts),
        )

    # Split every duplicated id (COM-448): the copy already served by the
    # index keeps its id, every other file is re-issued a fresh id through
    # storage's own "max + 1" point (COM-446), preserving its content,
    # parent, relationships, status and acceptance criteria. Left to a
    # future write, a duplicate id can silently overwrite one of the
    # copies (COM-409); fix=True runs the split immediately, as part of
    # this same integrity check, rather than only reporting the defect.

    if fix and duplicate_ids:
        remap: dict[str, dict[str, str]] = getattr(
            storage, "reissue_duplicate_ids", lambda: {}
        )()
        for old_id, id_map in remap.items():
            for stray_path, new_id in id_map.items():
                report.warnings.append(
                    ValidationError(
                        element_id=new_id,
                        field="id",
                        severity="warning",
                        message=(
                            f"Duplicate ID '{old_id}' split: '{stray_path}' "
                            f"re-issued as '{new_id}', content/parent/"
                            "relationships/status/acceptance criteria preserved"
                        ),
                    )
                )
                report.fixed += 1
        if remap:
            duplicate_ids -= set(remap)
            all_elements = load_all_elements(storage)
            all_ids = {element.id for element in all_elements}

    # Taken before the reference fixes below strip dangling targets (COM-538).
    links = {element.id: _link_targets(element) for element in all_elements}
    lookup = {element.id: element for element in all_elements}

    _check_traceability(
        report, methodology, [e for e in all_elements if e.id not in duplicate_ids]
    )
    _check_decision_records(report, all_elements, storage)

    if project_root:
        report_unwired_components(
            report,
            [e for e in all_elements if e.id not in duplicate_ids],
            project_root,
        )

    # Cycle detection: check parent chains
    for element in all_elements:
        if element.id in duplicate_ids:
            continue
        cycle_msg = _find_parent_cycle(element.id, element.parent, all_elements)
        if cycle_msg:
            report.add_error(element.id, "parent", cycle_msg)

    for parent_id, live in live_children_of_deprecated(all_elements).items():
        for child_id in live:
            report.add_error(
                child_id,
                "parent",
                f"live_child_of_deprecated_parent: {child_id} is not deprecated "
                f"but its parent {parent_id} is",
            )

    for element in all_elements:
        if element.id in duplicate_ids:
            continue

        # Required fields
        if not element.aspect:
            report.add_error(element.id, "aspect", "Empty aspect name")
        if not element.element_type:
            report.add_error(element.id, "element_type", "Empty element type")
        if not element.title:
            report.add_error(element.id, "title", "Empty title")

        changed = False

        if element.status == ElementStatus.CONFIRMED and is_view_element(
            element.aspect, element.element_type
        ):
            if not has_view_criterion((element.attributes or {}).get("acceptance")):
                report.add_warning(
                    element.id,
                    "acceptance",
                    f"{element.id} is a confirmed {element.element_type} without a "
                    f"criterion on the rendered view: add {MISSING_VIEW_CRITERION}",
                )

        # parent --
        if element.parent and element.parent not in all_ids:
            if fix:
                element.parent = None
                changed = True
                report.warnings.append(
                    ValidationError(
                        element_id=element.id,
                        field="parent",
                        severity="warning",
                        message=f"Broken parent reference fixed: removed dangling parent '{element.parent}'",
                    )
                )
                report.fixed += 1
            else:
                report.add_error(
                    element.id,
                    "parent",
                    f"Broken parent reference: '{element.parent}' does not exist",
                )

        # children
        old_children = list(element.children)
        element.children = [c for c in element.children if c in all_ids]
        if len(element.children) != len(old_children):
            removed = set(old_children) - set(element.children)
            if fix:
                changed = True
                report.warnings.append(
                    ValidationError(
                        element_id=element.id,
                        field="children",
                        severity="warning",
                        message=f"Fixed broken children references: removed {removed} dangling child ID(s)",
                    )
                )
                report.fixed += len(removed)
            else:
                for c in removed:
                    report.add_warning(
                        element.id,
                        "children",
                        f"Broken children reference: '{c}' does not exist",
                    )

        # relationships
        for rel_type, rel_entries in list(element.relationships.items()):
            old_len = len(rel_entries)
            element.relationships[rel_type] = [
                e
                for e in rel_entries
                if e.target in all_ids
                or (
                    "." in e.target
                    and _operation_resolves(
                        e.target, lookup, code_operation_addresses(project_root)
                    )
                )
            ]
            removed_count = old_len - len(element.relationships[rel_type])
            if not element.relationships[rel_type]:
                del element.relationships[rel_type]
            if removed_count > 0:
                if fix:
                    changed = True
                    report.warnings.append(
                        ValidationError(
                            element_id=element.id,
                            field=f"relationships.{rel_type}",
                            severity="warning",
                            message=f"Fixed broken relationship references: removed {removed_count} dangling target(s)",
                        )
                    )
                    report.fixed += removed_count
                else:
                    report.add_warning(
                        element.id,
                        f"relationships.{rel_type}",
                        f"{removed_count} broken relationship reference(s)",
                    )

        # Save the fixed element
        if changed:
            try:
                storage.write_element(element)
            except Exception as exc:
                report.add_error(
                    element.id, None, f"Failed to save fixed element: {exc}"
                )

        # Element and relationship types (do not auto-fix)
        aspect_def = get_aspect(methodology, element.aspect)
        if aspect_def is None:
            report.add_error(
                element.id,
                "aspect",
                f"Element type '{element.element_type}' is unknown for aspect '{element.aspect}'",
            )
        else:
            et_def = get_element_type(methodology, element.aspect, element.element_type)
            if et_def is None:
                valid = [et.name for et in aspect_def.element_types]
                report.add_error(
                    element.id,
                    "element_type",
                    f"Unknown element type '{element.element_type}' for aspect '{element.aspect}'. Valid types: {', '.join(valid)}",
                )
            valid_rels = {rt.name for rt in aspect_def.relationship_types}
            for rel_type in element.relationships:
                # Skip provenance/traceability pseudo-relationships
                if rel_type in ("derived_from",):
                    continue

                if rel_type not in valid_rels:
                    global_rel = get_relationship_type(methodology, rel_type)
                    if global_rel is None:
                        report.add_error(
                            element.id,
                            f"relationships.{rel_type}",
                            f"Relationship type '{rel_type}' is unknown for aspect",
                        )

            # Attributes (never errors — old files must still validate).
            if et_def is not None:
                # missing or outside its declared values is an error.
                for req in et_def.attributes:
                    if not req.required:
                        continue
                    val = (element.attributes or {}).get(req.name)
                    if val in (None, "") or (req.values and val not in req.values):
                        report.add_error(
                            element.id,
                            f"attributes.{req.name}",
                            f"attribute_required: '{req.name}' of "
                            f"'{element.element_type}' must be one of {req.values}",
                        )
                declared_attrs = {attr.name: attr for attr in et_def.attributes}
                declared_attrs.update(
                    {attr.name: attr for attr in methodology.common_attributes}
                )
                for attr_name, attr_value in (element.attributes or {}).items():
                    if attr_name not in declared_attrs:
                        report.add_warning(
                            element.id,
                            f"attributes.{attr_name}",
                            f"attribute_undeclared: '{attr_name}' is not declared "
                            f"for element type '{element.element_type}'",
                        )
                        continue
                    attr_def = declared_attrs[attr_name]
                    if not _attribute_value_matches_type(attr_value, attr_def.type):
                        report.add_warning(
                            element.id,
                            f"attributes.{attr_name}",
                            f"attribute_type: '{attr_name}' expected "
                            f"{attr_def.type}, got {type(attr_value).__name__}",
                        )
                        continue

                    # declared enum (e.g. risk_level, verification_method).
                    if attr_def.values and attr_value not in attr_def.values:
                        report.add_warning(
                            element.id,
                            f"attributes.{attr_name}",
                            f"attribute_value: element '{element.id}' attribute "
                            f"'{attr_name}' value {attr_value!r} is not one of "
                            f"{attr_def.values}",
                        )

    # Requirement-form checks (COM-287): same validator, same report, over
    # the whole model — run after the reference fixes above so that the
    # parent-type check judges the graph as it now stands.
    _check_requirement_form(
        report,
        methodology,
        [e for e in all_elements if e.id not in duplicate_ids],
        links,
        getattr(storage, "_project_path", None),
    )
    _check_lineage_rings(report, [e for e in all_elements if e.id not in duplicate_ids])
    report_dependency_cycles(
        report, [e for e in all_elements if e.id not in duplicate_ids]
    )
    _check_parentless_elements(
        report, methodology, [e for e in all_elements if e.id not in duplicate_ids]
    )
    _check_misplaced_element_files(
        report, storage, [e for e in all_elements if e.id not in duplicate_ids]
    )
    _check_contract_drift(
        report, [e for e in all_elements if e.id not in duplicate_ids], events
    )
    _check_observation_entries(
        report, [e for e in all_elements if e.id not in duplicate_ids]
    )
    _check_duplicate_controls(
        report, [e for e in all_elements if e.id not in duplicate_ids]
    )
    _check_host_placeholder(
        report, [e for e in all_elements if e.id not in duplicate_ids]
    )
    _check_content_language(
        report,
        [e for e in all_elements if e.id not in duplicate_ids],
        getattr(storage, "_project_path", None),
    )

    _check_implements_divergence(
        report,
        [e for e in all_elements if e.id not in duplicate_ids],
        getattr(storage, "_project_path", None),
    )

    _check_stale_code_paths(
        report,
        storage,
        [e for e in all_elements if e.id not in duplicate_ids],
        getattr(storage, "_project_path", None),
    )

    if analysis_queued is not None and draft_threshold_minutes is not None:
        _check_draft_without_analysis(
            report,
            storage,
            [e for e in all_elements if e.id not in duplicate_ids],
            set(analysis_queued),
            draft_threshold_minutes,
            now,
        )

    _check_planner_prompt_cost(report, getattr(storage, "_project_path", None))
    _check_misplaced_settings(report, getattr(storage, "_project_path", None))

    report.passed = len(report.errors) == 0
    report.total_checks = len(report.errors) + len(report.warnings)
    return report


@implements("COM-3092")
class PostMigrationValidationResult(BaseModel):
    """Structured outcome of post-migration model validation."""

    passed: bool = False
    report: ValidationReport = Field(default_factory=ValidationReport)
    broken_references: list[ValidationError] = Field(default_factory=list)
    schema_violations: list[ValidationError] = Field(default_factory=list)
    missing_elements: list[str] = Field(default_factory=list)


def _is_broken_reference_entry(entry: ValidationError) -> bool:
    msg = entry.message.lower()
    if "broken" not in msg:
        return False
    field = entry.field or ""
    return (
        field in {"parent", "children"}
        or field.startswith("relationships.")
        or "reference" in msg
    )


@implements("COM-3092")
def validate_post_migration(
    storage: StorageAdapter,
    methodology: Methodology,
    *,
    migrated_ids: Collection[str] | None = None,
    expected_relations: Mapping[str, Mapping[str, Collection[str]]] | None = None,
    report: ValidationReport | None = None,
) -> PostMigrationValidationResult:
    """Validate a model after methodology element migration without mutating storage.

    Runs ``validate(..., fix=False)`` (or inspects a pre-computed ``report``),
    separating broken references (including dangling relationship/children
    warnings that ``validate`` does not treat as hard errors) from schema
    violations, and optionally verifying that all migrated elements and their
    expected relationships remain intact.
    """
    validation_report = (
        report
        if report is not None
        else validate(storage, methodology, fix=False)
    )

    broken_references: list[ValidationError] = []
    schema_violations: list[ValidationError] = []

    for err in validation_report.errors:
        if _is_broken_reference_entry(err):
            broken_references.append(err)
        else:
            schema_violations.append(err)

    for warn in validation_report.warnings:
        if _is_broken_reference_entry(warn):
            broken_references.append(
                ValidationError(
                    element_id=warn.element_id,
                    field=warn.field,
                    message=warn.message,
                    severity="error",
                )
            )

    missing_elements: list[str] = []
    tracked_ids: set[str] = set(migrated_ids or ())
    if expected_relations:
        tracked_ids.update(expected_relations.keys())

    if tracked_ids:
        current_by_id = {e.id: e for e in load_all_elements(storage)}
        for eid in sorted(tracked_ids):
            if eid not in current_by_id:
                missing_elements.append(eid)
                broken_references.append(
                    ValidationError(
                        element_id=eid,
                        field="id",
                        severity="error",
                        message=f"Post-migration check: migrated element '{eid}' is missing from storage",
                    )
                )
        for eid, rel_map in sorted((expected_relations or {}).items()):
            element = current_by_id.get(eid)
            if element is None:
                continue
            for rel_type, targets in sorted(rel_map.items()):
                present = {
                    entry.target for entry in element.relationships.get(rel_type, [])
                }
                for target in sorted(targets):
                    if target not in present:
                        broken_references.append(
                            ValidationError(
                                element_id=eid,
                                field=f"relationships.{rel_type}",
                                severity="error",
                                message=(
                                    f"Post-migration check: relationship "
                                    f"'{rel_type}' -> '{target}' was not preserved"
                                ),
                            )
                        )

    passed = (
        validation_report.passed
        and not broken_references
        and not schema_violations
        and not missing_elements
    )
    return PostMigrationValidationResult(
        passed=passed,
        report=validation_report,
        broken_references=broken_references,
        schema_violations=schema_violations,
        missing_elements=missing_elements,
    )


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    _check_planner_prompt_cost,
    "a92a587160033f52f4e12b05e068b79b35065129b2261d596e6aa67a2117f97b",
    "a9d05c19544d1ed3237af6997fcf657ee53e72a1000f098aa559d96e7253f863",
)


# Source-owned selected reads; the public reference body above remains authoritative.
def _selected_read__check_planner_prompt_cost(reader, *, kinds, context):
    from types import SimpleNamespace

    field = f = lambda path: {"field": path}
    either = lambda *values: {"or": list(values)}
    text = t = lambda path: {"str": either(field(path), "")}
    equals = eq = lambda left, right: {"eq": [left, right]}
    TASK_ID = text("payload.task_id")
    from types import SimpleNamespace

    view = _native_answer_snapshot(reader._project_path, kinds)
    paths = (
        "payload.role",
        "agent",
        "payload.prompt_tokens",
        "payload.cost_usd",
        "run_id",
    )
    role = {"lower": {"str": {"or": [f("payload.role"), f("agent"), ""]}}}
    tokens = f("payload.prompt_tokens")
    # Preserve Source's conversion/abort order. A non-planner with an integer
    # or falsey token value is provably inert; every other value still reaches
    # Source's int(), including malformed values preceding later warnings.
    candidates = {
        "or": [
            {"contains": [role, "planner"]},
            {"and": [tokens, {"not": {"integer": tokens}}]},
        ]
    }
    rows = view.answer(values=[f(path) for path in paths], filter=candidates)
    return [
        SimpleNamespace(
            agent=r["value"][1],
            run_id=r["value"][4],
            payload={
                "role": r["value"][0],
                "prompt_tokens": r["value"][2],
                "cost_usd": r["value"][3],
            },
        )
        for r in rows
    ]
