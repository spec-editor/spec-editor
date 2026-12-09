"""COM-2152/COM-2153: declared invariants are evaluated without a model; write bound 30 s."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.journal.store import connect_op_store
from src.mcp.invariants import (
    WRITE_LIMIT_MS,
    check_parent_lists_child,
    check_write_over_30s,
    declared_invariants,
    evaluate_invariants,
)
from src.storage.models import Element
from src.tracing import implements_module

implements_module("COM-2152", "COM-2153", "COM-2155", "COM-1296")


NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)


def _el(
    eid: str,
    parent: str | None = None,
    children: list[str] | None = None,
    invariants: list[dict] | None = None,
) -> Element:
    attributes = {}
    if invariants is not None:
        attributes = {"operations": [{"name": "op", "invariants": invariants}]}
    return Element(
        aspect="a",
        element_type="requirement",
        id=eid,
        title=eid,
        parent=parent,
        children=children or [],
        attributes=attributes,
    )


def _inv(name: str, predicate: str, expected: str = "no offending ids") -> dict:
    return {"name": name, "predicate": predicate, "expected": expected}


def _op_event(
    project: Path, element_id: str, operation: str, duration_ms: float, ts: datetime
) -> None:
    conn = connect_op_store(project)
    conn.execute(
        "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
        "duration_ms, host) VALUES (?, ?, ?, 'done', 'info', 'm', ?, 'default')",
        [ts.isoformat(), element_id, operation, duration_ms],
    )
    conn.commit()
    conn.close()


def test_declared_invariants_lists_only_well_formed_operation_lists():
    guarded = _el("REQ-1", invariants=[_inv("a", "p")])
    plain = _el("REQ-2")
    assert declared_invariants([guarded, plain]) == [("REQ-1", "op", _inv("a", "p"))]


def test_parent_lists_child_reports_missing_child_only(tmp_path):
    elements = [
        _el("P", children=["C1"]),
        _el("C1", parent="P"),
        _el("C2", parent="P"),
        _el("Orphan", parent="GONE"),
    ]
    assert check_parent_lists_child(tmp_path, elements, NOW) == ["C2"]


def test_breach_yields_exactly_one_finding_with_all_offending_ids(tmp_path):
    elements = [
        _el(
            "P",
            children=[],
            invariants=[_inv("lists-child", "check_parent_lists_child")],
        ),
        _el("C1", parent="P"),
        _el("C2", parent="P"),
    ]
    result = evaluate_invariants(tmp_path, elements, now=NOW)
    assert result["errors"] == []
    assert len(result["findings"]) == 1
    finding = result["findings"][0]
    assert finding["element"] == "P"
    assert finding["invariant"] == "lists-child"
    assert finding["offending"] == ["C1", "C2"]


def test_satisfied_invariant_yields_no_finding(tmp_path):
    elements = [
        _el("P", children=["C"], invariants=[_inv("ok", "check_parent_lists_child")]),
        _el("C", parent="P"),
    ]
    assert evaluate_invariants(tmp_path, elements, now=NOW) == {
        "findings": [],
        "errors": [],
    }


def test_unevaluable_invariants_are_errors_never_satisfied(tmp_path):
    def boom(project, elements, now):
        raise RuntimeError("nope")

    elements = [
        _el(
            "X",
            invariants=[
                _inv("unknown", "no_such_predicate"),
                _inv("bad-expected", "check_parent_lists_child", expected="at least 3"),
                _inv("raises", "boom"),
            ],
        )
    ]
    result = evaluate_invariants(tmp_path, elements, predicates={"boom": boom}, now=NOW)
    assert result["findings"] == []
    causes = {e["invariant"]: e["cause"] for e in result["errors"]}
    assert set(causes) == {"unknown", "bad-expected", "raises"}
    assert "not known" in causes["unknown"]
    assert "expected result" in causes["bad-expected"]
    assert "RuntimeError" in causes["raises"]


def test_record_without_name_or_predicate_is_an_error(tmp_path):
    elements = [_el("X", invariants=[{"expected": "no offending ids"}])]
    result = evaluate_invariants(tmp_path, elements, now=NOW)
    assert result["findings"] == []
    assert [e["element"] for e in result["errors"]] == ["X"]


def test_write_over_30s_reports_slow_writes_in_window_only(tmp_path):
    _op_event(
        tmp_path,
        "REQ-SLOW",
        "write_element",
        WRITE_LIMIT_MS + 1,
        NOW - timedelta(minutes=5),
    )
    _op_event(
        tmp_path,
        "REQ-SLOW",
        "write_element",
        WRITE_LIMIT_MS + 5,
        NOW - timedelta(minutes=6),
    )
    _op_event(
        tmp_path,
        "REQ-FAST",
        "write_element",
        WRITE_LIMIT_MS,
        NOW - timedelta(minutes=5),
    )
    _op_event(tmp_path, "REQ-OLD", "write_element", 99_000, NOW - timedelta(hours=3))
    _op_event(tmp_path, "REQ-OTHER", "read_element", 99_000, NOW - timedelta(minutes=5))
    assert check_write_over_30s(tmp_path, [], NOW) == ["REQ-SLOW"]


def test_write_over_30s_without_op_store_is_empty(tmp_path):
    assert check_write_over_30s(tmp_path, [], NOW) == []


def test_write_over_30s_invariant_names_offending_element(tmp_path):
    _op_event(tmp_path, "REQ-SLOW", "write_element", 31_000, NOW - timedelta(minutes=1))
    elements = [
        _el("REQ-LAT", invariants=[_inv("write-bound", "check_write_over_30s")])
    ]
    result = evaluate_invariants(tmp_path, elements, now=NOW)
    assert [(f["invariant"], f["offending"]) for f in result["findings"]] == [
        ("write-bound", ["REQ-SLOW"])
    ]
