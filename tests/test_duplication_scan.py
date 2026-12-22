"""Tests for whole-codebase/model duplication scan and post-reengineer hook."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

from src.agents.open_core_analysis import run_open_core_reengineer
from src.agents.tools import system_caller
from src.code_index.duplication import scan_duplications
from src.code_index.duplication_store import (
    load_duplication_findings,
    load_duplication_metrics_history,
)
from src.config.methodology import load_methodology
from src.mcp.server_handler import MCPHandler
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies

implements_module("COM-3066", "COM-3067")

from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

METHODOLOGY = SAMPLE_METHODOLOGY_PATH

_EXACT_BLOCK = """\
def compute_shipping_fee(weight_kg: float, zone: str) -> float:
    base_rate = 5.0
    if zone == "domestic":
        multiplier = 1.0
    elif zone == "regional":
        multiplier = 1.5
    else:
        multiplier = 2.5
    surcharge = max(0.0, weight_kg - 2.0) * 1.25
    total = round((base_rate + surcharge) * multiplier, 2)
    return total
"""

_CONFLICT_BLOCK_A = """\
def apply_loyalty_discount(subtotal: float, tier: str) -> float:
    if subtotal <= 0:
        return 0.0
    if tier == "gold":
        rate = 0.15
    elif tier == "silver":
        rate = 0.10
    else:
        rate = 0.05
    discount = round(subtotal * rate, 2)
    return max(0.0, subtotal - discount)
"""

_CONFLICT_BLOCK_B = """\
def apply_loyalty_discount(subtotal: float, tier: str) -> float:
    if subtotal <= 0:
        return 0.0
    if tier == "gold":
        rate = 0.25
    elif tier == "silver":
        rate = 0.10
    else:
        rate = 0.05
    discount = round(subtotal * rate, 2)
    return max(0.0, subtotal - discount)
"""


@verifies("COM-3066", "COM-3067")
def test_duplication_scan_code_blocks_model_rules_and_conflicts(tmp_path: Path) -> None:
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")

    code = tmp_path / "code"
    (code / "orders").mkdir(parents=True)
    (code / "billing").mkdir(parents=True)
    (code / "tests").mkdir(parents=True)
    (code / "migrations").mkdir(parents=True)

    # Exact copied code block (>= 8 significant lines) between two production files.
    (code / "orders" / "shipping.py").write_text(_EXACT_BLOCK, encoding="utf-8")
    (code / "billing" / "shipping_copy.py").write_text(_EXACT_BLOCK, encoding="utf-8")

    # Conflicting copied code block (different gold discount rate: 0.15 vs 0.25).
    (code / "orders" / "discounts.py").write_text(_CONFLICT_BLOCK_A, encoding="utf-8")
    (code / "billing" / "discounts.py").write_text(_CONFLICT_BLOCK_B, encoding="utf-8")

    # Copies in tests and migrations MUST be excluded from code-block scanning.
    (code / "tests" / "test_shipping.py").write_text(_EXACT_BLOCK, encoding="utf-8")
    (code / "migrations" / "0001_shipping.py").write_text(
        _EXACT_BLOCK, encoding="utf-8"
    )

    storage = FilesystemStorage(tmp_path)
    # Duplicate model rules with distinct titles (not auto-merged by storage) and
    # conflicting thresholds (max 10 vs max 20).
    storage.write_element(
        Element(
            id="REQ-101",
            aspect="requirements",
            element_type="requirement",
            title="Order payment retry limit",
            status=ElementStatus.REVIEWED,
            content="Failed payment retries must allow at most 10 attempts per order.",
            provenance={"source": "orders/shipping.py:1", "confidence": 1.0},
        )
    )
    storage.write_element(
        Element(
            id="REQ-102",
            aspect="requirements",
            element_type="requirement",
            title="Payment retry limit for orders",
            status=ElementStatus.REVIEWED,
            content="Failed payment retries must allow at most 20 attempts per order.",
            provenance={"source": "billing/shipping_copy.py:1", "confidence": 1.0},
        )
    )
    # Deprecated element must not participate in active model rule duplication.
    storage.write_element(
        Element(
            id="REQ-103",
            aspect="requirements",
            element_type="requirement",
            title="Legacy order payment retry limit",
            status=ElementStatus.DEPRECATED,
            content="Failed payment retries must allow at most 5 attempts per order.",
        )
    )

    # 1. On-demand scan_duplications detects code blocks, model rules, and conflicts.
    scan = scan_duplications(tmp_path, storage, code_dir=code)
    groups = scan["groups"]
    summary = scan["summary"]

    code_groups = [g for g in groups if g["kind"] == "code_block"]
    rule_groups = [g for g in groups if g["kind"] == "model_rule"]

    assert len(code_groups) >= 2
    exact_groups = [g for g in code_groups if not g["conflict"]]
    conflict_code_groups = [g for g in code_groups if g["conflict"]]
    assert exact_groups, f"expected exact code_block group, got {code_groups}"
    assert conflict_code_groups, (
        f"expected conflicting code_block group, got {code_groups}"
    )

    # Verify tests and migrations are left out of all detected places.
    all_place_files = {p["file"] for g in code_groups for p in g["places"]}
    assert "orders/shipping.py" in all_place_files
    assert "billing/shipping_copy.py" in all_place_files
    assert "orders/discounts.py" in all_place_files
    assert "billing/discounts.py" in all_place_files
    assert not any(
        f.startswith("tests/") or f.startswith("migrations/") for f in all_place_files
    ), f"tests/migrations leaked into places: {all_place_files}"

    # Verify duplicate model rule group and conflict flag (excluding deprecated REQ-103).
    assert len(rule_groups) == 1
    assert rule_groups[0]["elements"] == ["REQ-101", "REQ-102"]
    assert rule_groups[0]["conflict"] is True

    assert summary["code_duplication_share"] > 0.0
    assert summary["duplicated_rules_count"] == len(groups)
    assert summary["conflicts_count"] >= 2

    # 2. Automatic post-reengineer duplication detection, finding upsert & metrics recording.
    async def analyst(name, context):
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Orders",
                    "content": "Orders shipping and discount calculations",
                    "provenance_sources": [
                        "orders/shipping.py",
                        "orders/discounts.py",
                    ],
                },
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Billing",
                    "content": "Billing shipping and discount calculations",
                    "provenance_sources": [
                        "billing/shipping_copy.py",
                        "billing/discounts.py",
                    ],
                },
            ]
        }

    with system_caller(tmp_path):
        first_run = asyncio.run(
            run_open_core_reengineer(
                FilesystemStorage(tmp_path),
                methodology,
                code,
                analyst,
                str(tmp_path),
                ("structure",),
            )
        )

    assert first_run["status"] in ("ok", "partial"), first_run
    assert "duplication" in first_run
    dup_info = first_run["duplication"]
    assert len(dup_info["groups"]) >= 3
    assert dup_info["summary"]["conflicts_count"] >= 2

    persisted_findings = load_duplication_findings(tmp_path)
    assert len(persisted_findings) == len(dup_info["groups"])
    first_ids = [f["finding_id"] for f in persisted_findings]

    history_after_first = load_duplication_metrics_history(tmp_path)
    assert len(history_after_first) == 1
    assert history_after_first[0]["conflicts_count"] >= 2
    assert history_after_first[0]["code_duplication_share"] > 0.0

    # A repeated reengineer run updates findings in place without duplicating them,
    # and appends a second metrics snapshot.
    with system_caller(tmp_path):
        second_run = asyncio.run(
            run_open_core_reengineer(
                FilesystemStorage(tmp_path),
                methodology,
                code,
                analyst,
                str(tmp_path),
                ("structure",),
            )
        )

    assert second_run["status"] in ("ok", "partial"), second_run
    persisted_after_second = load_duplication_findings(tmp_path)
    assert [f["finding_id"] for f in persisted_after_second] == first_ids
    history_after_second = load_duplication_metrics_history(tmp_path)
    assert len(history_after_second) == 2

    # 3. On-demand MCP tool duplication_scan runs detection, upserts findings
    #    idempotently, and appends a metrics snapshot.
    handler = MCPHandler(project_path=tmp_path, writable=True)
    listed_names = {t["name"] for t in handler.handle_request("tools/list")["tools"]}
    assert "duplication_scan" in listed_names

    mcp_resp = handler.handle_request(
        "tools/call",
        {
            "name": "duplication_scan",
            "arguments": {"project_path": str(tmp_path), "code_dir": str(code)},
        },
    )
    assert not mcp_resp.get("isError"), mcp_resp
    mcp_payload = json.loads(mcp_resp["content"][0]["text"])
    assert len(mcp_payload["groups"]) >= 3
    assert mcp_payload["summary"]["conflicts_count"] >= 2
    assert [f["finding_id"] for f in load_duplication_findings(tmp_path)] == first_ids
    assert len(load_duplication_metrics_history(tmp_path)) == 3
