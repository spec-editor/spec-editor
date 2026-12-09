"""Shared settings model: value + origin, validated writes to local.yaml (COM-2552)."""

import socket

import pytest
import yaml

from src.config.settings_model import (
    SettingRefusedError,
    apply_setting,
    list_settings,
    read_setting_origin,
)
from src.tracing import implements_module

implements_module("COM-2552")


def test_origin_default_local_runtime(tmp_path):
    assert read_setting_origin(tmp_path, "mcp.port", env={})["origin"] == "default"
    apply_setting(tmp_path, "gates.coder_done.mode", "advisory")
    row = read_setting_origin(tmp_path, "gates.coder_done.mode", env={})
    assert row == {
        "path": "gates.coder_done.mode",
        "value": "advisory",
        "origin": "local.yaml",
    }
    row = read_setting_origin(tmp_path, "mcp.port", env={"SPEC_EDITOR_MCP_PORT": "9"})
    assert row["origin"] == "runtime"


def test_apply_writes_yaml_and_names_restart(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    out = apply_setting(tmp_path, "mcp.port", free)
    assert out["restart"] == "mcp" and not out["applied"]
    assert yaml.safe_load((tmp_path / "local.yaml").read_text()) == {
        "mcp": {"port": free}
    }
    assert apply_setting(tmp_path, "delivery.workers.coder.count", 2)["applied"]
    paths = {r["path"] for r in list_settings(tmp_path)}
    assert "delivery.workers.coder.count" in paths


def test_refused_change_leaves_local_yaml_unchanged(tmp_path):
    (tmp_path / "local.yaml").write_text("log_level: INFO\n")
    before = (tmp_path / "local.yaml").read_text()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        busy = s.getsockname()[1]
        with pytest.raises(SettingRefusedError, match="already in use"):
            apply_setting(tmp_path, "server.port", busy)
    for path, bad in (
        ("gates.x.mode", "sometimes"),
        ("roles.coding.llm.effort", "huge"),
        ("mcp.port", 70000),
        ("nope.setting", 1),
    ):
        with pytest.raises(SettingRefusedError):
            apply_setting(tmp_path, path, bad)
    assert (tmp_path / "local.yaml").read_text() == before
