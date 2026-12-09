""""""

from pathlib import Path

import src.hooks as hooks
from src.tracing import implements_module

implements_module("COM-772", note="directory plugin discovery defaults and override.")


def _scanned(monkeypatch, tmp_path, env):
    calls: list[Path] = []
    monkeypatch.setattr(
        hooks, "_scan_plugins_dir", lambda d, found, profile, seen: calls.append(d)
    )
    monkeypatch.delenv("SPEC_EDITOR_PLUGINS_PATH", raising=False)
    if env is not None:
        monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", env)
    monkeypatch.setenv("SPEC_EDITOR_PROJECT", str(tmp_path))
    hooks._discover_dev_plugins([], None)
    return calls


def test_discover_dev_plugins_default_project_dir(monkeypatch, tmp_path):
    (tmp_path / "plugins").mkdir()
    pkg_plugins = Path(hooks.__file__).resolve().parent.parent / "plugins"
    calls = _scanned(monkeypatch, tmp_path, None)
    expected = [tmp_path / "plugins"] + ([pkg_plugins] if pkg_plugins.is_dir() else [])
    assert calls == expected


def test_discover_dev_plugins_empty_env(monkeypatch, tmp_path):
    (tmp_path / "plugins").mkdir()
    assert _scanned(monkeypatch, tmp_path, "") == []


def test_discover_dev_plugins_env_override(monkeypatch, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    assert _scanned(monkeypatch, tmp_path, str(other)) == [other]
