"""Unit tests for the read-only duplication_report MCP tool (CON-215)."""

from __future__ import annotations

import json
from pathlib import Path

from src.mcp.duplication_report import build_duplication_report
from src.mcp.server_constants import _READ_ONLY_TOOLS, _READ_TOOLS
from src.mcp.server_handler import MCPHandler, duplication_report_tool
from src.tracing import verifies

_METHODOLOGY_YAML = """\
name: Sample Methodology
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
        id_prefix: MOD
      - name: component
        title: Component
        id_prefix: COM
"""


def _write_sample_project(tmp_path: Path) -> Path:
    project = tmp_path / "sample-project"
    (project / "aspects" / "modules").mkdir(parents=True)
    (project / "src").mkdir(parents=True)
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")

    (project / "aspects" / "modules" / "MOD-001.md").write_text(
        "---\n"
        "id: MOD-001\n"
        "element_type: module\n"
        "title: Billing Module\n"
        "status: reviewed\n"
        "children:\n"
        "  - COM-001\n"
        "  - COM-002\n"
        "---\n\n"
        "Billing module.\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "MOD-002.md").write_text(
        "---\n"
        "id: MOD-002\n"
        "element_type: module\n"
        "title: Catalog Module\n"
        "status: reviewed\n"
        "children:\n"
        "  - COM-003\n"
        "---\n\n"
        "Catalog module.\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-001.md").write_text(
        "---\n"
        "id: COM-001\n"
        "element_type: component\n"
        "title: Invoice discount rounding rule\n"
        "status: reviewed\n"
        "parent: MOD-001\n"
        "---\n\n"
        "Compute invoice discount rounding to 2 decimal places before tax.\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-002.md").write_text(
        "---\n"
        "id: COM-002\n"
        "element_type: component\n"
        "title: Invoice discount rounding rule\n"
        "status: reviewed\n"
        "parent: MOD-001\n"
        "---\n\n"
        "Never compute invoice discount rounding to 4 decimal places before tax.\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-003.md").write_text(
        "---\n"
        "id: COM-003\n"
        "element_type: component\n"
        "title: Catalog search index refresh\n"
        "status: reviewed\n"
        "parent: MOD-002\n"
        "---\n\n"
        "Refresh catalog search entries incrementally.\n",
        encoding="utf-8",
    )

    shared_block = "\n".join(
        [
            "    subtotal = sum(item['price'] * item['qty'] for item in items)",
            "    discount_rate = min(max(raw_rate, 0.0), 0.5)",
            "    discount_value = round(subtotal * discount_rate, 2)",
            "    taxable = max(subtotal - discount_value, 0.0)",
            "    tax_amount = round(taxable * tax_rate, 2)",
            "    shipping_fee = 0.0 if taxable >= 100.0 else 9.99",
            "    handling_fee = round(len(items) * 0.25, 2)",
            "    net_total = taxable + tax_amount + shipping_fee + handling_fee",
        ]
    )
    (project / "src" / "invoice_a.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-001')\n"
        "def calc_invoice_a(items, raw_rate, tax_rate):\n"
        f"{shared_block}\n"
        "    return round(net_total, 2)\n",
        encoding="utf-8",
    )
    (project / "src" / "invoice_b.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-002')\n"
        "def calc_invoice_b(items, raw_rate, tax_rate):\n"
        f"{shared_block}\n"
        "    return int(net_total)\n",
        encoding="utf-8",
    )
    (project / "src" / "catalog.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-003')\n"
        "def refresh_catalog(entries):\n"
        "    cleaned = [e.strip().lower() for e in entries if e.strip()]\n"
        "    return sorted(set(cleaned))\n",
        encoding="utf-8",
    )
    return project


@verifies("CON-215")
def test_duplication_report_mcp_registration_metrics_groups_and_text(tmp_path: Path):
    project = _write_sample_project(tmp_path)

    assert "duplication_report" in _READ_TOOLS
    assert "duplication_report" in _READ_ONLY_TOOLS

    handler = MCPHandler(project_path=project, writable=False)
    listed = handler.handle_request("tools/list")["tools"]
    schema = next((t for t in listed if t["name"] == "duplication_report"), None)
    assert schema is not None
    assert schema["annotations"]["readOnlyHint"] is True
    assert schema["annotations"]["idempotentHint"] is True
    assert "project_path" in schema["inputSchema"]["properties"]

    call_resp = handler.handle_request(
        "tools/call",
        {
            "name": "duplication_report",
            "arguments": {"project_path": str(project)},
        },
    )
    assert not call_resp.get("isError"), call_resp
    payload = json.loads(call_resp["content"][0]["text"])
    assert payload == build_duplication_report(project)
    assert payload == duplication_report_tool(str(project))

    proj = payload["project"]
    assert proj["copy_share"] > 0
    assert proj["copied_lines"] >= 16
    assert proj["multi_place_rule_count"] >= 1
    assert proj["conflict_count"] >= 1

    modules = {m["module_id"]: m for m in payload["modules"]}
    assert set(modules) == {"MOD-001", "MOD-002"}
    assert modules["MOD-001"]["copy_share"] > 0
    assert modules["MOD-001"]["multi_place_rule_count"] >= 1
    assert modules["MOD-001"]["conflict_count"] >= 1
    assert modules["MOD-002"]["copy_share"] == 0.0
    assert modules["MOD-002"]["multi_place_rule_count"] == 0
    assert modules["MOD-002"]["conflict_count"] == 0

    kinds = {g["kind"] for g in payload["groups"]}
    assert "code_block" in kinds
    assert "model_rule" in kinds
    assert any(
        g["conflict"] and g["conflict_status"] == "conflict" for g in payload["groups"]
    )

    text = payload["text_report"]
    assert "Duplication Report" in text
    assert "Project:" in text
    assert "MOD-001 (Billing Module):" in text
    assert "MOD-002 (Catalog Module):" in text
    assert "kind: code_block" in text
    assert "kind: model_rule" in text
    assert "status: conflict" in text
    assert "src/invoice_a.py:" in text
    assert "src/invoice_b.py:" in text


@verifies("CON-215")
def test_duplication_report_persisted_findings_and_history(tmp_path: Path):
    project = _write_sample_project(tmp_path)
    spec_dir = project / ".spec-editor"
    spec_dir.mkdir(parents=True)
    (spec_dir / "duplication_findings.json").write_text(
        json.dumps(
            [
                {
                    "id": "DUP-persisted-1",
                    "kind": "model_rule",
                    "title": "Persisted billing rounding rule",
                    "conflict": True,
                    "elements": ["COM-001", "COM-002"],
                    "code_places": [
                        {"path": "src/invoice_a.py", "start_line": 4, "end_line": 13},
                        {"path": "src/invoice_b.py", "start_line": 4, "end_line": 13},
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    (spec_dir / "duplication_metrics.json").write_text(
        json.dumps(
            [
                {
                    "ts": "2026-12-16T00:00:00Z",
                    "copy_share": 0.5,
                    "multi_place_rule_count": 1,
                    "conflict_count": 1,
                }
            ]
        ),
        encoding="utf-8",
    )

    payload = duplication_report_tool(str(project))
    assert len(payload["groups"]) == 1
    assert payload["groups"][0]["id"] == "DUP-persisted-1"
    assert payload["project"]["multi_place_rule_count"] == 1
    assert payload["project"]["conflict_count"] == 1
    assert len(payload["history"]) == 1
    assert payload["history"][0]["conflict_count"] == 1
    assert "[DUP-persisted-1] Persisted billing rounding rule" in payload["text_report"]
