"""Tests for attachable bonus programme plugin discovery and optionality."""

from __future__ import annotations

import ast
from pathlib import Path

import click
from click.testing import CliRunner

import src.hooks as hooks
from src.cli.commands import _PluginCommandsGroup, cli
from src.hooks import PluginOrigin, PluginProfile, SpecEditorPlugin
from src.tracing import implements_module, verifies

implements_module("COM-3010")

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BONUS_PLUGIN_PY = _REPO_ROOT / "plugins" / "bonus" / "plugin.py"


def _core_imports_bonus_plugin(src_root: Path) -> list[str]:
    """Return any core modules under ``src/`` that import the bonus plugin directly."""
    offenders: list[str] = []
    for py_file in sorted(src_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in {
                        "plugins.bonus",
                        "plugins.bonus.plugin",
                        "_spec_editor_plugin_bonus",
                    } or alias.name.startswith("plugins.bonus."):
                        offenders.append(
                            f"{py_file.relative_to(_REPO_ROOT)}:{alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod in {
                    "plugins.bonus",
                    "plugins.bonus.plugin",
                    "_spec_editor_plugin_bonus",
                } or mod.startswith("plugins.bonus."):
                    offenders.append(f"{py_file.relative_to(_REPO_ROOT)}:{mod}")
    return offenders


@verifies("COM-3010")
def test_bonus_plugin_attachable_and_optional(tmp_path: Path, monkeypatch) -> None:
    """Bonus plugin loads via standard discovery, uses hooks only, and is optional."""
    assert _BONUS_PLUGIN_PY.is_file(), "plugins/bonus/plugin.py must exist"

    # 1. Standard discovery loads the bonus plugin from plugins/bonus/plugin.py.
    found: list[tuple[PluginOrigin, SpecEditorPlugin]] = []
    bonus_only_profile = PluginProfile(default_enabled=False, overrides={"bonus": True})
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(_REPO_ROOT / "plugins"))
    hooks._discover_dev_plugins(found, bonus_only_profile)

    assert len(found) == 1
    origin, plugin = found[0]
    assert origin.plugin_id == "bonus"
    assert origin.source == "directory"
    assert isinstance(plugin, SpecEditorPlugin)

    caps = plugin.capabilities()
    assert caps["name"] == "bonus"
    assert "bonus" in caps["features"]

    # 2. Extension happens only through SpecEditorPlugin hooks (no custom public API).
    hook_methods = {name for name in dir(SpecEditorPlugin) if not name.startswith("_")}
    plugin_public_attrs = {
        name for name in type(plugin).__dict__ if not name.startswith("_")
    }
    assert plugin_public_attrs.issubset(hook_methods)

    root = _PluginCommandsGroup(name="spec-editor")
    root._plugins_registered = True
    plugin.register_cli_commands(root)
    assert "bonus" in root.commands
    assert isinstance(root.commands["bonus"], click.Group)
    assert {"status", "join", "leave"}.issubset(set(root.commands["bonus"].commands))

    # 3. _discover() finds the bonus plugin when enabled via the active profile.
    monkeypatch.setattr(hooks, "active_profile", lambda: bonus_only_profile)
    discovered = hooks._discover()
    assert any(
        o.plugin_id == "bonus" and o.source == "directory" for o, _ in discovered
    )

    # 4. Core code does not import the bonus plugin module directly.
    assert _core_imports_bonus_plugin(_REPO_ROOT / "src") == []

    # 5. Open core starts and works normally when SPEC_EDITOR_PLUGINS_PATH is empty.
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", "")
    empty_found: list[tuple[PluginOrigin, SpecEditorPlugin]] = []
    hooks._discover_dev_plugins(empty_found, PluginProfile())
    assert empty_found == []

    monkeypatch.setattr(hooks, "active_profile", lambda: PluginProfile())
    discovered_without_dir_plugins = hooks._discover()
    assert all(o.plugin_id != "bonus" for o, _ in discovered_without_dir_plugins)

    runner = CliRunner()
    help_result = runner.invoke(cli, ["--help"])
    assert help_result.exit_code == 0, help_result.output

    # 6. Another plugin loads and works normally when the bonus module is absent.
    plugins_without_bonus = tmp_path / "plugins"
    sample_dir = plugins_without_bonus / "sample"
    sample_dir.mkdir(parents=True)
    (sample_dir / "plugin.py").write_text(
        "from src.hooks import SpecEditorPlugin\n\n"
        "class SamplePlugin(SpecEditorPlugin):\n"
        "    def capabilities(self):\n"
        "        return {'name': 'sample', 'version': '0.1.0', 'features': ['sample']}\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(plugins_without_bonus))
    other_found: list[tuple[PluginOrigin, SpecEditorPlugin]] = []
    hooks._discover_dev_plugins(other_found, PluginProfile())
    assert len(other_found) == 1
    other_origin, other_plugin = other_found[0]
    assert other_origin.plugin_id == "sample"
    assert other_plugin.capabilities()["name"] == "sample"
    assert all(o.plugin_id != "bonus" for o, _ in other_found)
