"""The shipped reengineer SKILL.md is the full role prompt, each rule block once."""

import pytest

from src.config._data_path import data_path
from src.delegation.skill_md import load_skill_md
from src.providers.mcp_access import (
    READ_ONLY_TOOLS,
    REENGINEER_TOOLS,
    is_reengineer_role,
)
from src.tracing import implements_module, verifies

implements_module("COM-1703")


def test_reengineer_prompt_full_skill_has_each_rule_block_once():
    skill = load_skill_md(data_path("skills/reengineer/SKILL.md"))
    assert skill.prompt
    for heading in ("## PRINCIPLES", "## PHASES", "## TOOL USAGE", "## OUTPUT"):
        assert skill.prompt.count(heading) == 1


@pytest.mark.parametrize("role", ["reengineer", "Reengineer-2"])
def test_reengineer_prompt_full_skill_role_has_own_tools(role):
    assert is_reengineer_role(role)
    assert {"write_element", "add_relationship", "read_file"} <= set(REENGINEER_TOOLS)
    assert not {"write_element", "read_file"} & set(READ_ONLY_TOOLS)


@verifies("COM-2295", note="shipped text follows changes to the runtime constants.")
@pytest.mark.parametrize(
    "tested,reviewed", [("tested", "reviewed"), ("checked", "inspected")]
)
def test_reengineer_prompt_states_the_statuses_the_run_writes(
    tmp_path, monkeypatch, tested, reviewed
):
    """"""
    from src.delegation.skill_md import load_skill_metadata
    from src.providers import mcp_access

    monkeypatch.setattr(mcp_access, "REENGINEER_STATUS_TESTED", tested)
    monkeypatch.setattr(mcp_access, "REENGINEER_STATUS_REVIEWED", reviewed)
    (tmp_path / "cart.py").write_text("total = 1\n")
    (tmp_path / "test_cart.py").write_text("def test_cart(): pass\n")
    assert (
        mcp_access.reengineer_evidence_grade("cart.py:1", {"cart.py"}, tmp_path)[0]
        == tested
    )
    assert (
        mcp_access.reengineer_evidence_grade("cart.py:1", set(), tmp_path)[0]
        == reviewed
    )

    path = data_path("skills/reengineer/SKILL.md")
    skill = load_skill_md(path)
    for status in (tested, reviewed):
        assert f"`{status}`" in skill.prompt
        assert f"status={status}" in skill.description
        assert f"status={status}" in load_skill_metadata(path)["description"]
    assert "status=confirmed" not in skill.prompt
    assert "{{REENGINEER_STATUS_" not in skill.prompt + skill.description


@verifies("COM-2314")
def test_reengineer_prompt_links_and_reports_api_endpoints():
    """"""
    prompt = load_skill_md(data_path("skills/reengineer/SKILL.md")).prompt
    assert "Every api_endpoint MUST get a parent or a link" in prompt
    assert "api_endpoint elements left without a parent or a link" in prompt
