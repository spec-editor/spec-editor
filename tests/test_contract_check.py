"""Tests for MOD-005.contract_check (COM-575)."""

from src.mcp.validator import ValidationReport, _check_contract_drift
from src.storage.models import Element, ElementStatus
from src.tracing import contract_check


def _contract(**overrides):
    contract = {
        "name": "classify_limit",
        "inputs": [{"name": "message"}, {"name": "account"}],
        "outputs": [{"name": "verdict"}],
        "errors": ["ProviderUnreachable"],
    }
    contract.update(overrides)
    return contract


def _signature(**overrides):
    signature = {
        "parameters": [
            {"name": "message", "type": "str"},
            {"name": "account", "type": "str"},
        ],
        "return_type": "Verdict",
        "errors": ["ProviderUnreachable"],
    }
    signature.update(overrides)
    return signature


def test_contract_check_no_discrepancies_when_everything_agrees():
    events = [{"outcome": "ok"}, {"outcome": "error:ProviderUnreachable"}]
    assert contract_check(_contract(), _signature(), events) == []


def test_contract_check_finds_unknown_field():
    signature = _signature(
        parameters=[
            {"name": "message", "type": "str"},
            {"name": "account", "type": "str"},
            {"name": "extra_flag", "type": "bool"},
        ]
    )
    result = contract_check(_contract(), signature, [])

    assert {"kind": "unknown_field", "field": "extra_flag"} in result


def test_contract_check_finds_missing_output():
    signature = _signature(return_type=None)
    result = contract_check(_contract(), signature, [])

    assert result == [{"kind": "missing_output", "field": "verdict"}]


def test_contract_check_finds_undeclared_error():
    events = [{"outcome": "error:UnexpectedTimeout"}]
    result = contract_check(_contract(), _signature(errors=[]), events)

    assert {"kind": "undeclared_error", "field": "UnexpectedTimeout"} in result


def test_contract_check_undeclared_error_from_signature_alone():
    signature = _signature(errors=["ProviderUnreachable", "ValueError"])
    result = contract_check(_contract(), signature, [])

    assert result == [{"kind": "undeclared_error", "field": "ValueError"}]


# COM-576: validator contract_drift remark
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
