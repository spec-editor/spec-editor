"""init prints the web interface line and existing commands only; no Docker, no use_web_ui."""

import re
from pathlib import Path
from unittest.mock import patch

import click
import yaml
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-1350")


ROOT = Path(__file__).resolve().parent.parent


def _init(tmp_path):
    result = CliRunner().invoke(
        cli, ["init", "--path", str(tmp_path), "--non-interactive"]
    )
    assert result.exit_code == 0, result.output
    return result.output


def test_init_next_steps(tmp_path):
    from src.config.project_registry import project_show, registry_home

    out = _init(tmp_path)
    port = project_show(registry_home(), "t")["ports"]["ui"]
    assert f"Web interface: spec-editor ui → http://127.0.0.1:{port}" in out
    for cmd in (
        "spec-editor ui",
        "spec-editor source add",
        "spec-editor status",
        "spec-editor mcp install",
    ):
        assert cmd in out
    assert "Docker" not in out and "3000" not in out
    local = yaml.safe_load((tmp_path / "local.yaml").read_text()) or {}
    assert "use_web_ui" not in local


def _resolves(words: list[str]) -> bool:
    cmd = cli
    for w in words:
        if not isinstance(cmd, click.Group) or w not in cmd.commands:
            return False
        cmd = cmd.commands[w]
    return True


def test_printed_commands_registered(tmp_path):
    readme = "\n".join(
        re.findall(r"`(spec-editor [^`]*)`", (ROOT / "README.md").read_text())
    )
    from src.cli.commands_core import print_ui_link

    with patch("src.cli.commands_core._ui_running", return_value=False):
        status_out = (
            CliRunner().invoke(click.Command("x", callback=print_ui_link)).output
        )
    texts = [_init(tmp_path), status_out, readme]
    for text in texts:
        for m in re.finditer(r"spec-editor ((?:[a-z][a-z-]*)(?: [a-z][a-z-]*)?)", text):
            words = m.group(1).split()
            assert _resolves(words) or _resolves(words[:1]), m.group(0)


def test_init_dry_run_writes_nothing_to_disk(tmp_path):
    import json

    target = tmp_path / "never-created"
    result = CliRunner().invoke(
        cli,
        [
            "init",
            str(target),
            "--non-interactive",
            "--methodology",
            "waterfall",
            "--dry-run",
            "--json",
        ],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert "Dry run" in payload["output"]
    assert not target.exists(), list(target.rglob("*"))


def _quick_start_line(output: str) -> str:
    lines = output.splitlines()
    for idx, line in enumerate(lines):
        if line.strip() == "Quick start:":
            assert idx + 1 < len(lines), output
            return lines[idx + 1].strip()
    raise AssertionError(f"Quick start block not found in output:\n{output}")


@verifies("COM-1350")
def test_init_quick_start_without_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["init", "--non-interactive"])
    assert result.exit_code == 0, result.output
    assert _quick_start_line(result.output) == "spec-editor ui"
    assert "cd None" not in result.output
    assert re.search(r"\bNone\b", result.output) is None


@verifies("COM-1350")
def test_init_quick_start_with_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["init", "my-project", "--non-interactive"])
    assert result.exit_code == 0, result.output
    assert _quick_start_line(result.output) == "cd my-project && spec-editor ui"
    assert "cd None" not in result.output
    assert re.search(r"\bNone\b", result.output) is None

    result_opt = CliRunner().invoke(
        cli, ["init", "--path", "other-project", "--non-interactive"]
    )
    assert result_opt.exit_code == 0, result_opt.output
    assert _quick_start_line(result_opt.output) == "cd other-project && spec-editor ui"
    assert re.search(r"\bNone\b", result_opt.output) is None
