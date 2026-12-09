""""""

import pytest

from src.modules import (
    ModuleChoiceError,
    list_modules,
    resolve_module_choice,
    validate_module_choices,
)
from src.tracing import implements_module

implements_module("COM-1022", note="@implements COM-1023")


class _Stub:
    def capabilities(self):
        return {"name": "stub", "version": "1.2", "points": {"store": ["a", "b"]}}


def _proj(tmp_path, text):
    (tmp_path / "local.yaml").write_text(text)
    return tmp_path


def test_stub_plugin_two_alternatives(tmp_path):
    inv = list_modules([_Stub()], _proj(tmp_path, "modules:\n  store: b\n"))
    assert inv["plugins"][0]["version"] == "1.2"
    assert inv["plugins"][0]["points"] == ["store"]
    assert inv["points"]["store"]["available"] == ["a", "b"]
    assert inv["points"]["store"]["active"] == "b"
    assert inv["points"]["store"]["providers"]["b"] == {
        "plugin": "stub",
        "version": "1.2",
    }


def test_old_key_ignored_and_unavailable(tmp_path):
    p = _proj(tmp_path, "memory:\n  backend: file\n")
    assert resolve_module_choice("memory", p) is None
    p = _proj(tmp_path, "modules:\n  store: zzz\n")
    with pytest.raises(ModuleChoiceError, match="store.*a, b"):
        validate_module_choices(p, [_Stub()])


def test_set_choice_and_enable(tmp_path):
    from src.modules import set_module_choice, set_plugin_enabled

    set_module_choice("store", "a", tmp_path, [_Stub()])
    assert list_modules([_Stub()], tmp_path)["points"]["store"]["active"] == "a"
    with pytest.raises(ModuleChoiceError, match="a, b"):
        set_module_choice("store", "zzz", tmp_path, [_Stub()])
    set_plugin_enabled("stub", False, tmp_path, [_Stub()])
    assert list_modules([_Stub()], tmp_path)["plugins"][0]["enabled"] is False
