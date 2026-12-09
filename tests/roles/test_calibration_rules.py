""" """

from datetime import UTC, datetime

import yaml

from src.roles import calibration_rules as cr
from src.tracing import implements_module

implements_module("COM-298", "COM-299")


NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _r(i, text, status="active"):
    return {"id": i, "text": text, "status": status}


def test_empty_set_leaves_prompt_unchanged(tmp_path):
    p = tmp_path / "r.yaml"
    assert cr.build_analyst_prompt("BASE", p) == "BASE"


def test_only_active_and_deterministic(tmp_path):
    p = tmp_path / "r.yaml"
    cr.apply_change(
        [_r("b", "B"), _r("a", "A"), _r("c", "C", "revoked")],
        task_class="x",
        divergence="d",
        now=NOW,
        path=p,
    )
    block = cr.build_hints_block(p)
    assert "- A" in block and "- B" in block and "C" not in block
    assert block == cr.build_hints_block(p)


def test_rollback_logged_and_rebuilds_old_version(tmp_path):
    p = tmp_path / "r.yaml"
    v1 = cr.apply_change(
        [_r("a", "A")], task_class="x", divergence="d", now=NOW, path=p
    )
    cr.apply_change([_r("a", "A2")], task_class="x", divergence="d2", now=NOW, path=p)
    v3 = cr.rollback(v1, reason="bad", now=NOW, path=p)
    assert (
        v3 == 3
        and "A2" not in cr.build_hints_block(p)
        and "- A" in cr.build_hints_block(p)
    )
    data = yaml.safe_load(p.read_text())
    assert [e["action"] for e in data["log"]] == ["change", "change", "rollback"]
    assert len(data["versions"]) == 3
