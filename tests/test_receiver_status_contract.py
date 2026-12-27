"""Contract of receiver_status for the pause-lift self-check."""

import json
import shutil
import subprocess
import sys
import types
import venv
from pathlib import Path

import pytest

from src.mcp import system_tools
from src.tracing import implements_module, verifies

implements_module("COM-1713")

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "crates/se-core-py/python"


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


@verifies("COM-1713")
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


@verifies("COM-1713")
def test_checkout_paths_runtime_dir_and_resolve_without_native_extension(tmp_path):
    code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import spec_editor_core_bridge.paths as paths
assert "spec_editor_core" not in sys.modules
project = Path(sys.argv[2])
assert paths.runtime_dir(project) == project / ".spec-editor" / "runtime"
assert paths.resolve(project) == str(project.resolve())
(project / "runtime").mkdir()
assert paths.runtime_dir(project) == project / "runtime"
"""
    isolated = tmp_path / "clean_project"
    isolated.mkdir()
    run = subprocess.run(
        [sys.executable, "-I", "-c", code, str(BRIDGE), str(isolated)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr


@verifies("COM-1713")
def test_standalone_receiver_contract_uses_wheel_runtime_dir_or_legacy_fallback(
    tmp_path,
):
    environment = tmp_path / "wheel-env"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    python = environment / "bin/python"
    site = subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            'import sysconfig;print(sysconfig.get_path("purelib"))',
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    package = Path(site) / "spec_editor_core_bridge"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    fixture = BRIDGE / "spec_editor_core_bridge/receiver_contract.py"

    # Older installed wheel: paths.py has no runtime_dir and receiver.py reads runtime/.
    (package / "paths.py").write_text(
        "from pathlib import Path\ndef resolve(v): return str(Path(v).resolve())\n"
    )
    legacy_receiver = (BRIDGE / "spec_editor_core_bridge/receiver.py").read_text()
    legacy_receiver = legacy_receiver.replace(
        '    from .paths import runtime_dir\n\n    return runtime_dir(project) / "tracestorage" / "receiver.json"',
        '    return Path(project) / "runtime" / "tracestorage" / "receiver.json"',
    ).replace(
        '        from .paths import runtime_dir\n\n        migrated = (runtime_dir(project) / "tracestorage" / "events.sqlite").exists()',
        '        migrated = (Path(project) / "runtime" / "tracestorage" / "events.sqlite").exists()',
    )
    (package / "receiver.py").write_text(legacy_receiver)
    legacy_run = subprocess.run(
        [str(python), "-I", str(fixture)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert legacy_run.returncode == 0, legacy_run.stderr
    assert json.loads(legacy_run.stdout) is None

    # Current wheel without compiled native extension: uses paths.runtime_dir (.spec-editor/runtime).
    shutil.copyfile(BRIDGE / "spec_editor_core_bridge/paths.py", package / "paths.py")
    shutil.copyfile(
        BRIDGE / "spec_editor_core_bridge/receiver.py", package / "receiver.py"
    )
    modern_run = subprocess.run(
        [str(python), "-I", str(fixture)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert modern_run.returncode == 0, modern_run.stderr
    assert json.loads(modern_run.stdout) is None
