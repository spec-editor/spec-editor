"""Tests for idempotent duplication findings and metrics history store."""

from __future__ import annotations

import json
from pathlib import Path

from src.code_index.duplication_store import (
    DUPLICATION_METRICS_KIND,
    has_persisted_findings,
    load_duplication_findings,
    load_duplication_metrics_history,
    record_duplication_metrics,
    upsert_duplication_findings,
)
from src.journal.models import KNOWN_KINDS
from src.mcp.journal_tools import journal_query
from src.mcp.server_handler import MCPHandler
from src.tracing import implements_module, verifies

implements_module("COM-3067", "COM-3068")

_METHODOLOGY_YAML = """\
name: Sample Methodology
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
      - name: component
        title: Component
"""


def _init_sample_project(tmp_path: Path) -> Path:
    project = tmp_path / "sample-project"
    (project / "aspects" / "modules").mkdir(parents=True)
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    (project / "aspects" / "modules" / "MOD-001.md").write_text(
        "---\n"
        "id: MOD-001\n"
        "element_type: module\n"
        "title: Sample Billing Module\n"
        "status: reviewed\n"
        "children:\n"
        "  - COM-001\n"
        "  - COM-002\n"
        "---\n\n"
        "Billing module.\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-001.md").write_text(
        "---\n"
        "id: COM-001\n"
        "element_type: component\n"
        "title: Discount rule A\n"
        "status: reviewed\n"
        "parent: MOD-001\n"
        "---\n\n"
        "Apply discount.\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-002.md").write_text(
        "---\n"
        "id: COM-002\n"
        "element_type: component\n"
        "title: Discount rule B\n"
        "status: reviewed\n"
        "parent: MOD-001\n"
        "---\n\n"
        "Apply discount.\n",
        encoding="utf-8",
    )
    return project


@verifies("COM-3067")
def test_duplication_finding_idempotent_upsert(tmp_path: Path) -> None:
    project = _init_sample_project(tmp_path)
    assert has_persisted_findings(project) is False
    assert load_duplication_findings(project) == []

    initial_groups = [
        {
            "group_id": "dup-code-abc123456789",
            "kind": "code_block",
            "title": "compute_discount(subtotal, tier)",
            "conflict": False,
            "elements": ["COM-001"],
            "places": [
                {"file": "src/orders.py", "start_line": 10, "end_line": 22},
                {"file": "src/billing.py", "start_line": 30, "end_line": 42},
            ],
            "line_count": 13,
        },
        {
            "group_id": "dup-rule-def987654321",
            "kind": "model_rule",
            "title": "Order payment retry limit",
            "conflict": True,
            "elements": ["COM-001", "COM-002"],
            "places": [
                {"file": "src/orders.py", "start_line": 1, "end_line": 1},
            ],
        },
    ]

    first = upsert_duplication_findings(project, initial_groups)
    assert has_persisted_findings(project) is True
    assert len(first) == 2

    by_gid_first = {f["group_id"]: f for f in first}
    code_f = by_gid_first["dup-code-abc123456789"]
    rule_f = by_gid_first["dup-rule-def987654321"]
    assert code_f["finding_id"].startswith("DUP-")
    assert code_f["kind"] == "code_block"
    assert code_f["conflict"] is False
    assert code_f["elements"] == ["COM-001"]
    assert code_f["places"] == [
        {"file": "src/billing.py", "start_line": 30, "end_line": 42},
        {"file": "src/orders.py", "start_line": 10, "end_line": 22},
    ]
    assert rule_f["kind"] == "model_rule"
    assert rule_f["conflict"] is True
    assert rule_f["elements"] == ["COM-001", "COM-002"]

    # Repeated run with the same stable group_ids updates elements, places, and
    # conflict flags in place without creating duplicate findings.
    updated_groups = [
        {
            "group_id": "dup-code-abc123456789",
            "kind": "code_block",
            "title": "compute_discount(subtotal, tier)",
            "conflict": True,
            "elements": ["COM-002", "COM-001"],
            "places": [
                {"file": "src/orders.py", "start_line": 12, "end_line": 24},
                {"file": "src/billing.py", "start_line": 30, "end_line": 42},
                {"file": "src/checkout.py", "start_line": 5, "end_line": 17},
            ],
            "line_count": 13,
        },
        {
            "group_id": "dup-rule-def987654321",
            "kind": "model_rule",
            "title": "Order payment retry limit",
            "conflict": False,
            "elements": ["COM-001", "COM-002"],
            "places": [
                {"file": "src/orders.py", "start_line": 1, "end_line": 1},
                {"file": "src/billing.py", "start_line": 1, "end_line": 1},
            ],
        },
    ]

    second = upsert_duplication_findings(project, updated_groups)
    assert len(second) == 2
    persisted = load_duplication_findings(project)
    assert len(persisted) == 2

    by_gid_second = {f["group_id"]: f for f in persisted}
    assert by_gid_second["dup-code-abc123456789"]["finding_id"] == code_f["finding_id"]
    assert by_gid_second["dup-code-abc123456789"]["first_seen"] == code_f["first_seen"]
    assert by_gid_second["dup-code-abc123456789"]["conflict"] is True
    assert by_gid_second["dup-code-abc123456789"]["elements"] == ["COM-001", "COM-002"]
    assert by_gid_second["dup-code-abc123456789"]["places"] == [
        {"file": "src/billing.py", "start_line": 30, "end_line": 42},
        {"file": "src/checkout.py", "start_line": 5, "end_line": 17},
        {"file": "src/orders.py", "start_line": 12, "end_line": 24},
    ]

    assert by_gid_second["dup-rule-def987654321"]["finding_id"] == rule_f["finding_id"]
    assert by_gid_second["dup-rule-def987654321"]["conflict"] is False
    assert len(by_gid_second["dup-rule-def987654321"]["places"]) == 2

    # Persisted findings are exposed through the duplication_report MCP tool.
    handler = MCPHandler(project_path=project, writable=False)
    resp = handler.handle_request(
        "tools/call",
        {"name": "duplication_report", "arguments": {"project_path": str(project)}},
    )
    assert not resp.get("isError"), resp
    report = json.loads(resp["content"][0]["text"])
    assert len(report["findings"]) == 2
    report_by_id = {f["id"]: f for f in report["findings"]}
    assert code_f["finding_id"] in report_by_id
    assert report_by_id[code_f["finding_id"]]["conflict"] is True
    assert report_by_id[code_f["finding_id"]]["elements"] == ["COM-001", "COM-002"]
    assert len(report_by_id[code_f["finding_id"]]["code_places"]) == 3
    assert report_by_id[rule_f["finding_id"]]["conflict"] is False


@verifies("COM-3068")
def test_duplication_metrics_history_over_time(tmp_path: Path) -> None:
    project = _init_sample_project(tmp_path)
    assert DUPLICATION_METRICS_KIND in KNOWN_KINDS
    assert load_duplication_metrics_history(project) == []

    before_consolidation = {
        "code_duplication_share": 0.24,
        "duplicated_rules_count": 4,
        "conflicts_count": 2,
        "by_module": {
            "MOD-001": {
                "code_duplication_share": 0.32,
                "duplicated_rules_count": 3,
                "conflicts_count": 2,
            },
            "MOD-002": {
                "code_duplication_share": 0.08,
                "duplicated_rules_count": 1,
                "conflicts_count": 0,
            },
        },
    }
    after_consolidation = {
        "code_duplication_share": 0.09,
        "duplicated_rules_count": 1,
        "conflicts_count": 0,
        "by_module": {
            "MOD-001": {
                "code_duplication_share": 0.11,
                "duplicated_rules_count": 1,
                "conflicts_count": 0,
            },
            "MOD-002": {
                "code_duplication_share": 0.0,
                "duplicated_rules_count": 0,
                "conflicts_count": 0,
            },
        },
    }

    snap_1 = record_duplication_metrics(project, before_consolidation)
    snap_2 = record_duplication_metrics(project, after_consolidation)

    assert snap_1["ts"].endswith("Z")
    assert snap_2["ts"].endswith("Z")
    assert snap_1["code_duplication_share"] == 0.24
    assert snap_1["duplicated_rules_count"] == 4
    assert snap_1["conflicts_count"] == 2
    assert snap_2["code_duplication_share"] == 0.09
    assert snap_2["duplicated_rules_count"] == 1
    assert snap_2["conflicts_count"] == 0

    history = load_duplication_metrics_history(project)
    assert len(history) == 2
    assert history[0]["code_duplication_share"] > history[1]["code_duplication_share"]
    assert history[0]["duplicated_rules_count"] > history[1]["duplicated_rules_count"]
    assert history[0]["conflicts_count"] > history[1]["conflicts_count"]
    assert history[0]["by_module"]["MOD-001"]["conflicts_count"] == 2
    assert history[1]["by_module"]["MOD-001"]["conflicts_count"] == 0

    # Journaled metric events are also recorded under DUPLICATION_METRICS_KIND.
    journaled = journal_query(project, kinds=[DUPLICATION_METRICS_KIND], order="asc")
    events = journaled.get("events", [])
    assert len(events) == 2
    assert events[0]["payload"]["conflicts_count"] == 2
    assert events[1]["payload"]["conflicts_count"] == 0

    # duplication_report MCP tool returns the time-series history.
    handler = MCPHandler(project_path=project, writable=False)
    resp = handler.handle_request(
        "tools/call",
        {"name": "duplication_report", "arguments": {"project_path": str(project)}},
    )
    assert not resp.get("isError"), resp
    report = json.loads(resp["content"][0]["text"])
    assert len(report["history"]) == 2
    assert report["history"][0]["code_duplication_share"] == 0.24
    assert report["history"][1]["code_duplication_share"] == 0.09
    assert report["history"][0]["duplicated_rules_count"] == 4
    assert report["history"][1]["duplicated_rules_count"] == 1
    assert report["history"][0]["conflicts_count"] == 2
    assert report["history"][1]["conflicts_count"] == 0
