""""""

import pytest
import yaml
from click.testing import CliRunner

from src.cli.commands import cli
from src.modules import resolve_module_choice
from src.tracing import implements_module, verifies

implements_module("COM-1022", note="@implements COM-1024 @implements STE-059")


class _Stub:
    def capabilities(self):
        return {"name": "stub", "version": "1.2", "points": {"store": ["a", "b"]}}


@pytest.fixture
def stub_plugins(monkeypatch):
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [_Stub()])


def _local(tmp_path) -> dict:
    return yaml.safe_load((tmp_path / "local.yaml").read_text()) or {}


def test_modules_section_choice(tmp_path):
    (tmp_path / "local.yaml").write_text("modules:\n  memory: file\n  store: b\n")
    assert resolve_module_choice("store", tmp_path) == "b"
    assert resolve_module_choice("memory", tmp_path) == "file"
    assert resolve_module_choice("queue", tmp_path) is None


@verifies("REQ-010")
def test_old_backend_key_is_ignored(tmp_path):
    """"""
    (tmp_path / "local.yaml").write_text("memory:\n  backend: file\n")
    assert resolve_module_choice("memory", tmp_path) is None


def test_unavailable_implementation_fails_start(tmp_path, stub_plugins, monkeypatch):
    (tmp_path / "local.yaml").write_text("modules:\n  store: zzz\n")
    started = []
    monkeypatch.setattr("src.mcp.server.mcp_server", lambda **kw: started.append(kw))
    result = CliRunner().invoke(
        cli, ["mcp", "-p", str(tmp_path), "--transport", "http"]
    )
    assert result.exit_code != 0
    assert "modules.store" in result.output and "a, b" in result.output
    assert started == []


def test_plugins_list(tmp_path, stub_plugins):
    (tmp_path / "local.yaml").write_text("modules:\n  store: b\n")
    result = CliRunner().invoke(cli, ["plugins", "list", "-p", str(tmp_path)])
    assert result.exit_code == 0, result.output
    for text in ("stub", "enabled", "store", "b*", "1.2"):
        assert text in result.output


def test_plugins_set_after_restart(tmp_path, stub_plugins):
    (tmp_path / "local.yaml").write_text("modules:\n  store: a\n")
    result = CliRunner().invoke(
        cli, ["plugins", "set", "store", "b", "-p", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert _local(tmp_path)["modules"]["store"] == "b"
    # A fresh read (as on restart) picks the new choice up.
    assert resolve_module_choice("store", tmp_path) == "b"
    bad = CliRunner().invoke(
        cli, ["plugins", "set", "store", "zzz", "-p", str(tmp_path)]
    )
    assert bad.exit_code != 0 and "a, b" in bad.output


def test_plugins_enable_disable(tmp_path, stub_plugins):
    (tmp_path / "local.yaml").write_text("{}\n")
    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["plugins", "disable", "stub", "-p", str(tmp_path)]
        ).exit_code
        == 0
    )
    assert (
        "disabled"
        in runner.invoke(cli, ["plugins", "list", "-p", str(tmp_path)]).output
    )
    assert (
        runner.invoke(cli, ["plugins", "enable", "stub", "-p", str(tmp_path)]).exit_code
        == 0
    )
    out = runner.invoke(cli, ["plugins", "list", "-p", str(tmp_path)]).output
    assert "enabled" in out and "disabled" not in out


def test_init_writes_modules_section(tmp_path, stub_plugins):
    result = CliRunner().invoke(cli, ["init", "-p", str(tmp_path), "--non-interactive"])
    assert result.exit_code == 0, result.output
    assert _local(tmp_path)["modules"] == {
        "execution": "solo",
        "governance": "basic",
        "placement": "local_only",
        "skills_memory": "static",
        "store": "a",
        "widget_bridge": "local",
    }


def test_init_dry_run_prints_modules_section(tmp_path, stub_plugins):
    result = CliRunner().invoke(cli, ["init", "-p", str(tmp_path), "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "store: a" in result.output
    assert not (tmp_path / "local.yaml").exists()
