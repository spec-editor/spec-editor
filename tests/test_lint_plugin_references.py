""""""

import sys
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-997.lint_plugin_references")


sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import lint_plugin_references as lpr  # noqa: E402


def _tree(tmp_path: Path, cfg: str) -> Path:
    (tmp_path / "plugins" / "present").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "a.yaml").write_text(cfg)
    return tmp_path


def test_lint_plugin_references_rejects_missing(tmp_path):
    root = _tree(tmp_path, "registry_plugin: ghost\n")
    assert lpr.lint(root) == [
        "config/a.yaml: registry_plugin: plugin 'ghost' is not under plugins/"
    ]


def test_lint_plugin_references_passes_present(tmp_path):
    root = _tree(tmp_path, "registry_plugin: present\n")
    assert lpr.lint(root) == []
