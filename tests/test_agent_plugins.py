"""Tests for Antigravity and DeepSeek Harness plugins, sync script, and MCP adapters."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from scripts.sync_agent_plugins import sync_agent_plugins
from src.cli.commands import cli
from src.cli.mcp_clients import CLIENTS

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_agent_plugins_are_in_sync_and_detect_drift(tmp_path: Path):
    assert sync_agent_plugins(REPO_ROOT, check=True).in_sync

    # Copy plugin tree to tmp_path and verify drift detection + auto-repair.
    (tmp_path / "VERSION").write_text("2.1\n", encoding="utf-8")
    shutil.copytree(REPO_ROOT / "plugin-skills", tmp_path / "plugin-skills")
    shutil.copytree(REPO_ROOT / ".claude-plugin", tmp_path / ".claude-plugin")
    shutil.copy(REPO_ROOT / ".mcp.json", tmp_path / ".mcp.json")
    shutil.copytree(
        REPO_ROOT / "packages/claude-plugin",
        tmp_path / "packages/claude-plugin",
    )
    shutil.copytree(
        REPO_ROOT / "packages/claude-directory-plugin",
        tmp_path / "packages/claude-directory-plugin",
    )
    shutil.copytree(
        REPO_ROOT / "packages/antigravity-plugin",
        tmp_path / "packages/antigravity-plugin",
    )
    shutil.copytree(REPO_ROOT / "packages/dsh-plugin", tmp_path / "packages/dsh-plugin")

    drifted = sync_agent_plugins(tmp_path, check=True)
    assert not drifted.in_sync

    repaired = sync_agent_plugins(tmp_path, check=False)
    assert repaired.changed
    assert sync_agent_plugins(tmp_path, check=True).in_sync

    assert (
        json.loads((tmp_path / ".claude-plugin/plugin.json").read_text())["version"]
        == "2.1.0"
    )
    assert (
        json.loads(
            (tmp_path / "packages/claude-plugin/.claude-plugin/plugin.json").read_text()
        )["version"]
        == "2.1.0"
    )
    assert (
        json.loads(
            (
                tmp_path / "packages/claude-directory-plugin/.claude-plugin/plugin.json"
            ).read_text()
        )["version"]
        == "2.1.0"
    )
    assert (
        "spec-editor==2.1"
        in (tmp_path / "packages/claude-plugin/pyproject.toml").read_text()
    )
    assert (
        json.loads((tmp_path / "packages/antigravity-plugin/plugin.json").read_text())[
            "version"
        ]
        == "2.1.0"
    )
    assert (
        json.loads((tmp_path / "packages/dsh-plugin/package.json").read_text())[
            "version"
        ]
        == "2.1.0"
    )
    assert (
        "spec-editor==2.1"
        in (tmp_path / "packages/antigravity-plugin/mcp_config.json").read_text()
    )
    assert (
        "spec-editor==2.1"
        in (tmp_path / "packages/dsh-plugin/cordis.patch.yml").read_text()
    )


def test_antigravity_and_dsh_plugin_manifests():
    agy_manifest = json.loads(
        (REPO_ROOT / "packages/antigravity-plugin/plugin.json").read_text()
    )
    assert agy_manifest["name"] == "spec-editor"
    assert agy_manifest["version"]
    agy_mcp = json.loads(
        (REPO_ROOT / "packages/antigravity-plugin/mcp_config.json").read_text()
    )
    assert "spec-editor" in agy_mcp["mcpServers"]
    assert (REPO_ROOT / "packages/antigravity-plugin/rules/AGENTS.md").is_file()

    claude_dir = REPO_ROOT / "packages/claude-plugin"
    claude_manifest = json.loads(
        (claude_dir / ".claude-plugin/plugin.json").read_text()
    )
    assert claude_manifest["name"] == "spec-editor"
    assert claude_manifest["version"]
    claude_mcp = json.loads((claude_dir / ".mcp.json").read_text())
    assert claude_mcp["mcpServers"]["spec-editor"]["command"] == "uv"
    assert "--frozen" in claude_mcp["mcpServers"]["spec-editor"]["args"]
    for rel in (
        "server.py",
        "uv.lock",
        "pyproject.toml",
        "LICENSE",
        "README.md",
        "assets/icon.png",
    ):
        assert (claude_dir / rel).is_file(), rel

    claude_community = REPO_ROOT / "packages/claude-directory-plugin"
    community_manifest = json.loads(
        (claude_community / ".claude-plugin/plugin.json").read_text()
    )
    assert community_manifest["name"] == "spec-editor"
    assert community_manifest["license"] == "Apache-2.0"
    assert community_manifest["icon"] == "./.claude-plugin/icon.png"
    assert community_manifest["version"]
    for rel in (
        ".claude-plugin/icon.png",
        "LICENSE",
        "README.md",
        "skills/write-source/SKILL.md",
        "skills/check-traceability/SKILL.md",
    ):
        assert (claude_community / rel).is_file(), rel
    for forbidden in (".mcp.json", "server.py", "pyproject.toml", "uv.lock"):
        assert not (claude_community / forbidden).exists(), forbidden
    non_image_bytes = sum(
        p.stat().st_size
        for p in claude_community.rglob("*")
        if p.is_file() and p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico"}
    )
    assert non_image_bytes < 500 * 1024

    dsh_pkg = json.loads((REPO_ROOT / "packages/dsh-plugin/package.json").read_text())
    assert dsh_pkg["name"] == "dsh-plugin-spec-editor"
    assert "dsh-plugin" in dsh_pkg["keywords"]
    assert dsh_pkg["dsh"]["bundle"]["patch"] == "./cordis.patch.yml"

    patch = yaml.safe_load(
        (REPO_ROOT / "packages/dsh-plugin/cordis.patch.yml").read_text()
    )
    rows = [row for item in patch for row in item["insert"]]
    mcp_row = next(r for r in rows if r["id"] == "spec-editor-mcp")
    assert mcp_row["name"] == "@deepseek-ai/dsh-mcp-client"
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,32}", mcp_row["config"]["serverName"])
    assert mcp_row["config"]["transport"] == "stdio"


@pytest.mark.parametrize("client_name", ["antigravity", "deepseek-harness"])
def test_new_clients_support_stdio_and_streamable_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client_name: str
):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home / ".spec-editor"))
    monkeypatch.setenv("DSH_HOME", str(home / ".custom-dsh"))
    monkeypatch.setenv("DSH_PROFILE", "desktop")

    proj = tmp_path / "very-long-project-name-exceeding-32-chars-easily"
    proj.mkdir()

    r = CliRunner().invoke(
        cli, ["mcp", "install", "--client", client_name, "-p", str(proj)]
    )
    assert r.exit_code == 0, r.output

    target_file = CLIENTS[client_name].path(proj)
    assert target_file.is_file()
    sname = CLIENTS[client_name].server_name(proj)
    if client_name == "deepseek-harness":
        assert target_file == home / ".custom-dsh/profiles/desktop/cordis.patch.yml"
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,32}", sname)

    # Simulate running server registry so install switches to Streamable HTTP.
    reg = home / ".spec-editor"
    reg.mkdir(parents=True, exist_ok=True)
    (reg / "projects.json").write_text(
        json.dumps({"p": {"path": str(proj.resolve()), "ports": {"mcp": 8099}}}),
        encoding="utf-8",
    )
    r2 = CliRunner().invoke(
        cli, ["mcp", "install", "--client", client_name, "-p", str(proj)]
    )
    assert r2.exit_code == 0, r2.output
    text = target_file.read_text(encoding="utf-8")
    assert "http://127.0.0.1:8099/mcp" in text
    if client_name == "deepseek-harness":
        assert "transport: streamable-http" in text

    r3 = CliRunner().invoke(
        cli, ["mcp", "install", "--client", client_name, "--remove", "-p", str(proj)]
    )
    assert r3.exit_code == 0, r3.output
    if client_name == "deepseek-harness":
        assert yaml.safe_load(target_file.read_text()) in (None, [])
    else:
        assert json.loads(target_file.read_text())["mcpServers"] == {}
