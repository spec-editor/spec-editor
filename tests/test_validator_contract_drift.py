"""Tests for the validator's contract_drift remark (COM-576)."""

from src.mcp.validator import ValidationReport, _check_contract_drift
from src.storage.models import Element, ElementStatus


def _element() -> Element:
    return Element(
        id="COM-900",
        aspect="modules",
        element_type="component",
        title="Op",
        status=ElementStatus.REVIEWED,
        attributes={
            "operations": [
                {
                    "name": "classify",
                    "inputs": [{"name": "message"}],
                    "outputs": [{"name": "verdict"}],
                    "errors": [],
                }
            ]
        },
    )


def test_validator_contract_drift_reports_address_kind_and_evidence():
    element = _element()
    events = {
        f"{element.id}.classify": [
            {"event_id": "ev-7", "outcome": "error:Boom"},
        ]
    }
    report = ValidationReport(passed=True)
    _check_contract_drift(report, [element], events)

    drift = [
        w
        for w in report.warnings
        if w.defect == "contract_drift" and w.drift_kind == "undeclared_error"
    ]
    assert [(d.operation, d.drift_kind, d.evidence_event) for d in drift] == [
        (f"{element.id}.classify", "undeclared_error", "ev-7")
    ]
    assert report.errors == [] and element.status == ElementStatus.REVIEWED


def test_validator_contract_drift_silent_without_observations():
    report = ValidationReport(passed=True)
    _check_contract_drift(report, [_element()], None)
    assert report.warnings == []
