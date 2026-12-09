""""""

import importlib.util
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-1682")


_spec = importlib.util.spec_from_file_location(
    "check_public_tree",
    Path(__file__).resolve().parent.parent / "scripts" / "check_public_tree.py",
)
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)

# Built from pieces so this file itself never names the plugin.
PLUGIN = "spec_editor_" + "cycle"


def test_audit_crates_plugin_names_flags_catalogue(tmp_path, monkeypatch):
    bridge = tmp_path / "crates" / "spec_editor_core_bridge"
    bridge.mkdir(parents=True)
    (bridge / "integration-contracts.json").write_text(
        '{\n  "contracts": [\n    {"module": "' + PLUGIN + '.x", "name": "f"}\n  ]\n}\n'
    )
    (bridge / "lib.rs").write_text("fn ok() {}\n")
    (tmp_path / "other.json").write_text(PLUGIN + "\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    files = [
        "crates/spec_editor_core_bridge/integration-contracts.json",
        "crates/spec_editor_core_bridge/lib.rs",
        "other.json",
    ]
    found = audit.audit_crates_plugin_names(files)
    assert [f for f, _ in found] == [
        "crates/spec_editor_core_bridge/integration-contracts.json:3"
    ]
