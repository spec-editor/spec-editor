"""run_validate: the six traceability finding kinds (COM-2143)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config.methodology import load_methodology
from src.mcp.validator import ValidationReport, _check_traceability
from src.storage.models import Element, ElementStatus
from src.tracing import verifies

METHODOLOGY = load_methodology(
    Path(__file__).resolve().parent.parent / "data" / "methodologies" / "waterfall.yaml"
)


def _el(**kw) -> Element:
    fields = {
        "aspect": "modules",
        "element_type": "module",
        "title": "T",
        "status": ElementStatus.REVIEWED,
        "derived_from": ["SRC-1"],
    }
    fields.update(kw)
    return Element(**fields)


def _report(*elements: Element, methodology=METHODOLOGY) -> ValidationReport:
    report = ValidationReport()
    _check_traceability(report, methodology, list(elements))
    return report


def _hits(report: ValidationReport, kind: str):
    return [e for e in report.errors + report.warnings if e.message.startswith(kind)]


def test_next_step_between_processes_is_reported_with_element_and_link() -> None:
    a = _el(
        id="STP-1",
        aspect="user_scenarios",
        element_type="step",
        parent="SCN-1",
        relationships={"next_step": [{"role": "next", "target": "STP-2"}]},
    )
    b = _el(id="STP-2", aspect="user_scenarios", element_type="step", parent="SCN-2")
    hits = _hits(_report(a, b), "traceability_cross_process_next_step")
    assert [h.element_id for h in hits] == ["STP-1"]
    assert hits[0].field == "relationships.next_step" and "STP-2" in hits[0].message


def test_relationship_to_deprecated_target_is_reported() -> None:
    a = _el(
        id="MOD-1", relationships={"depends_on": [{"role": "dep", "target": "MOD-2"}]}
    )
    b = _el(id="MOD-2", status=ElementStatus.DEPRECATED)
    hits = _hits(_report(a, b), "traceability_inactive_target")
    assert [h.element_id for h in hits] == ["MOD-1"] and "MOD-2" in hits[0].message


def _optional_methodology():
    methodology = METHODOLOGY.model_copy(deep=True)
    for aspect in methodology.aspects:
        for rt in aspect.relationship_types:
            rt.required = False
    return methodology


def test_element_without_relationship_and_without_derived_from() -> None:
    report = _report(
        _el(id="MOD-1", derived_from=[]), methodology=_optional_methodology()
    )
    assert [h.element_id for h in _hits(report, "traceability_no_relationship")] == [
        "MOD-1"
    ]
    assert [h.element_id for h in _hits(report, "traceability_no_derived_from")] == [
        "MOD-1"
    ]
    assert not report.errors  # derived_from is not a required methodology link


def test_source_needs_no_derived_from() -> None:
    report = _report(
        _el(id="SRC-5", aspect="sources", element_type="source", derived_from=[])
    )
    assert not _hits(report, "traceability_no_derived_from")


def test_scenario_without_interacts_with_and_nfr_without_applies_to() -> None:
    scn = _el(id="SCN-1", aspect="user_scenarios", element_type="high_level_scenario")
    nfr = _el(id="NFR-1", aspect="non_functional", element_type="requirement")
    report = _report(scn, nfr)
    assert [
        h.element_id for h in _hits(report, "traceability_scenario_no_interacts_with")
    ] == ["SCN-1"]
    assert [h.element_id for h in _hits(report, "traceability_nfr_no_applies_to")] == [
        "NFR-1"
    ]
    assert all(h.severity == "warning" for h in report.warnings)


def test_required_link_makes_the_finding_an_error() -> None:
    methodology = METHODOLOGY.model_copy(deep=True)
    for aspect in methodology.aspects:
        for rt in aspect.relationship_types:
            if rt.name == "applies_to":
                rt.required = True
    report = _report(
        _el(id="NFR-1", aspect="non_functional", element_type="requirement"),
        methodology=methodology,
    )
    hits = _hits(report, "traceability_nfr_no_applies_to")
    assert [h.element_id for h in hits] == ["NFR-1"]
    assert hits[0].severity == "error"


@pytest.mark.parametrize("link", ["depends_on", "derived_from"])
def test_incoming_relationship_prevents_isolated_finding(link) -> None:
    target = _el(id="MOD-2", derived_from=[])
    source = _el(
        id="MOD-1",
        **(
            {"derived_from": [target.id]}
            if link == "derived_from"
            else {"relationships": {link: [{"role": "dep", "target": target.id}]}}
        ),
    )
    assert not _hits(_report(source, target), "traceability_no_relationship")


@pytest.mark.parametrize(
    "kind, link, element",
    [
        (
            "traceability_cross_process_next_step",
            "next_step",
            _el(
                id="STP-1",
                aspect="user_scenarios",
                element_type="step",
                parent="SCN-1",
                relationships={"next_step": [{"role": "next", "target": "STP-2"}]},
            ),
        ),
        (
            "traceability_inactive_target",
            "depends_on",
            _el(
                id="MOD-1",
                relationships={"depends_on": [{"role": "dep", "target": "MOD-404"}]},
            ),
        ),
        (
            "traceability_no_relationship",
            "depends_on",
            _el(id="MOD-1", derived_from=[]),
        ),
        (
            "traceability_no_derived_from",
            "derived_from",
            _el(id="MOD-1", derived_from=[]),
        ),
        (
            "traceability_scenario_no_interacts_with",
            "interacts_with",
            _el(
                id="SCN-1",
                aspect="user_scenarios",
                element_type="high_level_scenario",
            ),
        ),
        (
            "traceability_nfr_no_applies_to",
            "applies_to",
            _el(
                id="NFR-1",
                aspect="non_functional",
                element_type="requirement",
            ),
        ),
    ],
)
@verifies("COM-2143", note="every kind changes severity with the methodology.")
def test_each_finding_uses_applicable_required_link(kind, link, element) -> None:
    """"""
    from src.config.methodology import RelationshipTypeDef

    optional = _optional_methodology()
    methodology = optional.model_copy(deep=True)
    # An earlier optional definition must not hide an applicable required one.
    methodology.aspects[-1].relationship_types.append(
        RelationshipTypeDef(
            name=link,
            title=link,
            source_aspects=[element.aspect],
            target_aspects=[element.aspect],
            required=True,
        )
    )
    other = _el(
        id="STP-2", aspect="user_scenarios", element_type="step", parent="SCN-2"
    )
    warnings = _hits(_report(element, other, methodology=optional), kind)
    errors = _hits(_report(element, other, methodology=methodology), kind)
    assert len(warnings) == len(errors) == 1
    assert warnings[0].severity == "warning" and errors[0].severity == "error"


@pytest.mark.parametrize(
    "target_type, target_parent",
    [
        ("step", "SCN-1"),
        ("step", None),
        ("high_level_scenario", "SCN-2"),
    ],
)
def test_next_step_requires_steps_in_different_known_processes(
    target_type, target_parent
) -> None:
    source = _el(
        id="STP-1",
        element_type="step",
        parent="SCN-1",
        relationships={"next_step": [{"role": "next", "target": "STP-2"}]},
    )
    target = _el(id="STP-2", element_type=target_type, parent=target_parent)
    assert not _hits(_report(source, target), "traceability_cross_process_next_step")


def test_deprecated_elements_have_no_traceability_findings() -> None:
    report = _report(
        _el(
            id="NFR-1",
            aspect="non_functional",
            element_type="requirement",
            status=ElementStatus.DEPRECATED,
            derived_from=[],
        )
    )
    assert not report.errors and not report.warnings
