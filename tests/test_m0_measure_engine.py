""""""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module(
    "REQ-142", note="the M0 measurement script leaves no m0-measure-* directory."
)


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "m0_measure_engine.py"


@pytest.fixture
def m0(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("m0_measure_engine", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(mod.shutil, "copytree", lambda s, d, **k: Path(d).mkdir())
    monkeypatch.setattr(mod, "_isolate_config", lambda install: None)
    monkeypatch.setattr(mod, "_backup_db", lambda *a: None)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(mod.platform, "platform", lambda: "test")
    monkeypatch.setattr(mod, "_hot_events", lambda install: 1)
    monkeypatch.setattr(mod, "_hot_days", lambda: 3)
    monkeypatch.setattr(sys, "argv", ["m0_measure_engine.py"])
    return mod


def _left(tmp_path):
    return list(tmp_path.glob("m0-measure-*"))


def test_m0_measure_removes_tmp_on_exit_success(m0, tmp_path, monkeypatch):
    monkeypatch.setattr(m0, "measure", lambda *a, **k: (1.0, 100.0))
    assert m0.main() == 0
    assert _left(tmp_path) == []


def test_m0_measure_removes_tmp_on_exit_error(m0, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("engine did not start")

    monkeypatch.setattr(m0, "measure", boom)
    with pytest.raises(RuntimeError):
        m0.main()
    assert _left(tmp_path) == []


def test_m0_measure_removes_tmp_on_exit_interrupt(m0, tmp_path, monkeypatch):
    def stop(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(m0, "measure", stop)
    with pytest.raises(KeyboardInterrupt):
        m0.main()
    assert _left(tmp_path) == []


def test_m0_measure_refuses_live_state_dir(m0, tmp_path, monkeypatch, capsys):
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(live))
    monkeypatch.setattr(sys, "argv", ["m0_measure_engine.py", "--state-dir", str(live)])
    assert m0.main() != 0
    assert "live state directory" in capsys.readouterr().err
    assert _left(tmp_path) == []


def test_m0_measure_uses_separate_state_dir_inside_copy(
    m0, tmp_path, monkeypatch, capsys
):
    seen = []

    def fake(install, project, state, *a, **k):
        seen.append((install, state))
        return 1.0, 100.0

    monkeypatch.setattr(m0, "measure", fake)
    assert m0.main() == 0
    out = capsys.readouterr().out
    assert seen and all(
        s != m0._live_state_dir()
        and s.parent == install.parent
        and s.parent.name.startswith("m0-measure-")
        for install, s in seen
    )
    assert "state directory:" in out
    assert "date:" in out
    assert "empty project: memory 100 MB, start 1.0 s" in out
    assert "this project (journal hot window): memory 100 MB, start 1.0 s" in out
    assert _left(tmp_path) == []


@pytest.mark.parametrize("state_name", ["state", "custom/state"])
@pytest.mark.parametrize("outcome", ["success", "error", "interrupt"])
def test_custom_state_is_contained_and_removed(
    m0, tmp_path, monkeypatch, state_name, outcome
):
    seen = []

    def measure(install, project, state, *a, **k):
        assert state == install.parent / state_name
        assert state.is_dir()
        seen.append(state)
        if outcome == "error":
            raise RuntimeError("engine did not start")
        if outcome == "interrupt":
            raise KeyboardInterrupt
        return 1.0, 100.0

    monkeypatch.setattr(sys, "argv", ["m0", "--state-dir", state_name])
    monkeypatch.setattr(m0, "measure", measure)
    if outcome == "success":
        assert m0.main() == 0
    else:
        with pytest.raises(RuntimeError if outcome == "error" else KeyboardInterrupt):
            m0.main()
    assert seen and all(not state.exists() for state in seen)
    assert _left(tmp_path) == []


@pytest.mark.parametrize(
    "state_arg", ["live", "external", "../escape", ".", "install/state"]
)
def test_cli_refuses_state_conflicts_without_touching_directories(tmp_path, state_arg):
    live, external, scratch = (tmp_path / name for name in ("live", "external", "tmp"))
    for directory in (live, external, scratch):
        directory.mkdir()
    sentinel = live / "control-loop.json"
    sentinel.write_text("live state must remain untouched")
    arg = str(tmp_path / state_arg) if state_arg in {"live", "external"} else state_arg
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--state-dir", arg],
        cwd=tmp_path,
        env={
            **os.environ,
            "SPEC_EDITOR_LOOP_STATE_DIR": str(live),
            "TMPDIR": str(scratch),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "refusing to start" in result.stderr
    assert (
        "live state directory" in result.stderr
        if state_arg == "live"
        else "conflict" in result.stderr
    )
    assert sentinel.read_text() == "live state must remain untouched"
    assert list(external.iterdir()) == []
    assert list(scratch.iterdir()) == []
