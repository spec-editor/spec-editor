"""Atlas plugin loads by directory discovery without the Cycle plugin."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.hooks import PluginProfile, _discover_dev_plugins

ATLAS = Path(__file__).resolve().parent.parent


def test_load_atlas_plugin_without_cycle(monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(ATLAS.parent))
    found: list = []
    profile = PluginProfile(name="t", default_enabled=True, overrides={"cycle": False})
    _discover_dev_plugins(found, profile)
    ids = [o.plugin_id for o, _ in found]
    assert "atlas" in ids
    assert "cycle" not in ids
    atlas_plugins = [p for o, p in found if o.plugin_id == "atlas"]
    assert len(atlas_plugins) == 1
    assert atlas_plugins[0].capabilities()["name"] == "atlas"


def test_atlas_built_frontend_manifest():
    """@implements REQ-501 -- discovery itself needs no frontend build."""
    from plugins.atlas.plugin import AtlasPlugin

    for name in ("atlas.js", "manifest.json"):
        output = ATLAS / "dist-plugin" / name
        if not output.is_file():
            pytest.skip(f"missing {output}; run npm run build:plugin in plugins/atlas")
    plugin = AtlasPlugin()
    assert plugin.frontend_static_dir().name == "dist-plugin"
    assert plugin.frontend_manifest()["entry"] == "atlas.js"
