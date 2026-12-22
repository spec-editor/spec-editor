"""Focused upgrade and reengineer guards for older project methodologies."""

import pytest
import yaml
from click.testing import CliRunner

from src.cli.commands import cli
from src.cli.commands_init import _offer_methodology_upgrade
from src.config._data_path import data_path
from src.config.methodology import (
    load_methodology,
    missing_reengineer_types,
    refuse_reengineer_methodology,
    upgrade_project_methodology,
)
from src.delegation.skill_md import load_skill_md
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH


@pytest.fixture
def older_project(tmp_path):
    from src.config.methodology import MethodologyManager

    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack is not installed")
    raw = yaml.safe_load(wf.read_text())
    for aspect in raw["aspects"]:
        aspect["element_types"] = [
            item
            for item in aspect["element_types"]
            if item["name"] not in {"screen", "field"}
        ]
        if aspect["name"] == "user_interface":
            aspect["element_types"].append({"name": "interface", "title": "Interface"})
    (tmp_path / "methodology.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))
    elements = tmp_path / "aspects" / "user_interface"
    elements.mkdir(parents=True)
    (elements / "UI-001.md").write_text(
        "---\nid: UI-001\nelement_type: interface\ntitle: Orders\n---\nOrders UI\n"
    )
    return tmp_path


@verifies("COM-2744", "COM-2780", "REQ-010")
def test_upgrade_adds_types_preserving_existing_declarations_and_elements(
    older_project,
):
    target = older_project / "methodology.yaml"
    before = target.read_bytes()
    raw = yaml.safe_load(before)
    element = older_project / "aspects/user_interface/UI-001.md"
    element_before = element.read_bytes()
    assert set(missing_reengineer_types(older_project)) == {
        ("user_interface", "screen"),
        ("data_entities", "field"),
    }
    merged = upgrade_project_methodology(older_project)
    assert ("user_interface", "element_types", "screen") in merged
    assert ("data_entities", "element_types", "field") in merged
    after = yaml.safe_load(target.read_bytes())
    for old_aspect, new_aspect in zip(raw["aspects"], after["aspects"]):
        types = {item["name"]: item for item in new_aspect["element_types"]}
        for item in old_aspect["element_types"]:
            assert types[item["name"]] == item
    lines = iter(target.read_bytes().splitlines(keepends=True))
    assert all(line in lines for line in before.splitlines(keepends=True))
    assert element.read_bytes() == element_before
    method = load_methodology(target)
    ui = next(a for a in method.aspects if a.name == "user_interface")
    assert {t.name for t in ui.element_types} >= {"screen", "interface"}
    assert missing_reengineer_types(older_project) == []
    assert refuse_reengineer_methodology(older_project) == ""
    upgraded = target.read_bytes()
    assert upgrade_project_methodology(older_project) == []
    assert target.read_bytes() == upgraded


@verifies("COM-2744")
@pytest.mark.parametrize("ask,accept", [(False, False), (True, False), (True, True)])
def test_init_upgrade_offer_explains_preservation(
    older_project, monkeypatch, capsys, ask, accept
):
    target = older_project / "methodology.yaml"
    before = target.read_bytes()
    prompts = []

    def confirm(message, **kwargs):
        prompts.append(message)
        return accept

    monkeypatch.setattr("src.cli.commands_init.click.confirm", confirm)
    _offer_methodology_upgrade(older_project, "en", ask=ask)
    output = " ".join(capsys.readouterr().out.split())
    assert "user_interface.screen" in output
    assert "data_entities.field" in output
    assert "Unchanged:" in output
    assert "types, ids and titles" in output
    assert bool(prompts) == ask
    if ask and accept:
        assert missing_reengineer_types(older_project) == []
    else:
        assert target.read_bytes() == before
    if not ask:
        assert "spec-editor methodology upgrade" in output


@verifies("COM-2744")
@pytest.mark.parametrize(
    "kind,name",
    [
        ("element_types", "screen"),
        ("element_types", "field"),
        ("relationship_types", "navigates_to"),
    ],
)
def test_reengineer_refuses_before_starting_worker(
    tmp_path, monkeypatch, agent_runtime, kind, name
):
    from src.config.methodology import MethodologyManager

    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack is not installed")
    raw = yaml.safe_load(wf.read_text())
    removed = False
    for aspect in raw["aspects"]:
        items = aspect.get(kind, [])
        kept = [item for item in items if item["name"] != name]
        if len(kept) != len(items):
            aspect[kind] = kept
            removed = True
    assert removed
    (tmp_path / "methodology.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))
    calls = []
    monkeypatch.setattr(
        "src.mcp.system_tools.handle_system_command", lambda args: calls.append(args)
    )
    result = CliRunner().invoke(cli, ["reengineer", str(tmp_path), "-p", str(tmp_path)])
    assert result.exit_code == 1, result.output
    assert name in result.output
    assert "spec-editor methodology upgrade" in result.output
    assert calls == []


@verifies("COM-2744", "COM-2780")
def test_reengineer_prompt_uses_specific_types_and_requires_code_reason_for_rename():
    prompt = load_skill_md(data_path("skills/reengineer/SKILL.md")).prompt
    assert "most specific declared type" in prompt
    assert "`screen` for screens and `field`" in prompt
    assert "Keep existing element types and ids" in prompt
    assert "Never rename an existing element only" in prompt
    assert "a rename needs a reason found in the code" in prompt
