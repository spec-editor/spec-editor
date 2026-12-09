"""Contract of receiver_status for the pause-lift self-check."""

import sys
import types

import pytest

from src.mcp import system_tools
from src.tracing import implements_module

implements_module("COM-1713")


def _install(monkeypatch, status):
    bridge = types.ModuleType("spec_editor_core_bridge")
    receiver = types.ModuleType("spec_editor_core_bridge.receiver")
    receiver.receiver_status = lambda project: status
    monkeypatch.setitem(sys.modules, "spec_editor_core_bridge", bridge)
    monkeypatch.setitem(sys.modules, "spec_editor_core_bridge.receiver", receiver)
    monkeypatch.setattr(system_tools, "_journal_not_migrated_once", lambda p: None)


def test_pause_lift_no_store_dir_not_migrated(tmp_path, monkeypatch):
    _install(monkeypatch, {"mode": "inactive", "since": None, "reason": "never set up"})
    assert system_tools._receiver_pause_lift_check(str(tmp_path)) == ("inactive", "")
    assert not (tmp_path / "runtime/tracestorage").exists()


def test_migrated_receiver_lifts(tmp_path, monkeypatch):
    (tmp_path / "runtime/tracestorage").mkdir(parents=True)
    (tmp_path / "runtime/tracestorage/events.sqlite").touch()
    _install(monkeypatch, {"mode": "receiver", "since": "t", "reason": None})
    assert system_tools._receiver_pause_lift_check(str(tmp_path)) == ("receiver", "")


@pytest.mark.parametrize("migrated", [True, False])
def test_direct_fifo_refuses(tmp_path, monkeypatch, migrated):
    if migrated:
        (tmp_path / "runtime/tracestorage").mkdir(parents=True)
        (tmp_path / "runtime/tracestorage/events.sqlite").touch()
    _install(monkeypatch, {"mode": "direct-fifo", "since": "t", "reason": "x"})
    assert system_tools._receiver_pause_lift_check(str(tmp_path))[1]


_KEYS = {
    "mode",
    "since",
    "reason",
    "pid",
    "retry_attempts",
    "last_retry",
    "last_notice",
    "notice_error",
}


def _wheel_descriptor(project, **fields):
    import json

    path = project / "runtime/tracestorage/receiver.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dict(version=1, project=str(project.resolve()), **fields))
    )
    path.chmod(0o600)


def test_wheel_receiver_status_shape_in_three_states(tmp_path):
    """Pins the installed wheel's receiver_status; run by the wheel's drift_check / contracts.check."""
    receiver = pytest.importorskip("spec_editor_core_bridge.receiver")

    not_migrated = receiver.receiver_status(str(tmp_path))
    assert set(not_migrated) == {"mode", "since", "reason"}
    assert not_migrated["mode"] == "inactive" and not_migrated["since"] is None
    assert not (tmp_path / "runtime/tracestorage").exists()

    (tmp_path / "runtime/tracestorage").mkdir(parents=True)
    (tmp_path / "runtime/tracestorage/events.sqlite").touch()
    _wheel_descriptor(
        tmp_path,
        mode="receiver",
        state="ready",
        address="127.0.0.1:4000",
        token="a" * 64,
        since="t",
    )
    with_receiver = receiver.receiver_status(str(tmp_path))
    assert set(with_receiver) == _KEYS and with_receiver["mode"] == "receiver"
    assert "address" not in with_receiver and "token" not in with_receiver

    _wheel_descriptor(tmp_path, mode="direct-fifo", admission="fifo", since="t")
    direct = receiver.receiver_status(str(tmp_path))
    assert set(direct) == _KEYS and direct["mode"] == "direct-fifo"
