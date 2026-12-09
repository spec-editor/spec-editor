""""""

import importlib.util
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-997.lint_plugin_references")


_SPEC = importlib.util.spec_from_file_location(
    "lint_plugin_references",
    Path(__file__).resolve().parents[2] / "scripts" / "lint_plugin_references.py",
)
lint_mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(lint_mod)


def _tree(tmp_path, config_text, plugins=()):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(config_text)
    for name in plugins:
        (tmp_path / "plugins" / name).mkdir(parents=True)
    return tmp_path


def test_lint_plugin_references_rejects_missing_plugin(tmp_path, capsys):
    root = _tree(tmp_path, "registry_plugin: nonexistent.plugin\n")
    assert lint_mod.main(root) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    assert "config/llm.models.yaml" in out[0]
    assert "registry_plugin" in out[0]
    assert "nonexistent.plugin" in out[0]


def test_lint_plugin_references_accepts_present_plugin(tmp_path, capsys):
    root = _tree(tmp_path, "registry_plugin: mine\n", plugins=["mine"])
    assert lint_mod.main(root) == 0
    assert capsys.readouterr().out == ""
