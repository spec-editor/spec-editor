"""CLI regrouping: every moved command works with --json, old names are gone."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

import src.tracing as tracing
from src.cli.commands import cli
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies

implements_module("COM-599")


OLD_NAMES = [
    ["deprecate"],
    ["restore"],
    ["decisions"],
    ["methodologies"],
    ["validate-links"],
    ["license", "cloud-balance"],
    ["adaptation", "gate-log"],
]


@pytest.mark.parametrize("args", OLD_NAMES)
def test_cli_command_groups_old_names_removed(args):
    result = CliRunner().invoke(cli, args)
    assert result.exit_code != 0
    assert "No such command" in result.output


def test_cli_command_groups_new_commands_json(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_QUIET", "1")
    runner = CliRunner()
    p = str(tmp_path)
    for args in (
        ["questions", "list"],
        ["methodology", "list"],
        ["element", "restore", "X-1"],
    ):
        result = runner.invoke(cli, [*args, "-p", p, "--json"])
        assert result.exit_code == 0, (args, result.output)
        json.loads(result.output)


def test_cli_command_groups_validate_scope():
    opt = {o.name: o for o in cli.commands["validate"].params}["scope"]
    assert set(opt.type.choices) == {"model", "links", "all"}


@verifies("DSC-011")
def test_element_deprecate_restore_current_folder(tmp_path, monkeypatch):
    """"""
    monkeypatch.setenv("SPEC_EDITOR_QUIET", "1")
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    monkeypatch.chdir(tmp_path)
    (tmp_path / "aspects").mkdir()
    storage = FilesystemStorage(tmp_path)
    for el_id, status in (
        ("MOD-001", ElementStatus.CONFIRMED),
        ("MOD-002", ElementStatus.DEPRECATED),
    ):
        storage.write_element(
            Element(
                id=el_id,
                aspect="modules",
                element_type="module",
                title=el_id,
                status=status,
            )
        )

    def files():
        return {p: p.read_bytes() for p in (tmp_path / "aspects").rglob("*.md")}

    before = files()
    runner = CliRunner()
    deprecate = ["element", "deprecate", "-t", "drop it", "--json"]

    with patch("src.llm.gateway.agent_provider") as build:
        dry = runner.invoke(cli, [*deprecate, "--dry-run"])
        restore = runner.invoke(
            cli, ["element", "restore", "MOD-002", "--dry-run", "--json"]
        )
        text = runner.invoke(cli, ["element", "deprecate", "-t", "x", "--dry-run"])
    build.assert_not_called()
    assert dry.exit_code == 0, dry.output
    assert [c["id"] for c in json.loads(dry.output)["candidates"]] == ["MOD-001"]
    assert restore.exit_code == 0, restore.output
    assert json.loads(restore.output)["restored"] == []
    assert text.exit_code == 0, text.output
    assert "MOD-001" in text.output
    assert "Matching needs a real run" in text.output
    assert files() == before

    async def complete(*args, **kwargs):
        return SimpleNamespace(content='["MOD-001"]')

    monkeypatch.setattr("src.llm.gateway.gateway_complete", complete)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda path: None
    )
    with patch("src.llm.gateway.agent_provider") as build:
        real = runner.invoke(cli, deprecate)
    build.assert_called_once()
    assert real.exit_code == 0, real.output
    assert [d["id"] for d in json.loads(real.output)["deprecated"]] == ["MOD-001"]
    fresh = FilesystemStorage(tmp_path)
    assert fresh.read_element("MOD-001").status == ElementStatus.DEPRECATED
