"""Tests of scripts/m0_measure_engine.py with a stubbed engine."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module("REQ-142")


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "m0_measure_engine.py"


@pytest.fixture
def m0(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "m0_measure_engine_under_test", SCRIPT
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    monkeypatch.setattr(mod.tempfile, "tempdir", str(tmpdir))
    live = tmp_path / "live-state"
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(live))
    monkeypatch.setattr(sys, "argv", ["m0_measure_engine.py"])
    monkeypatch.setattr(mod.signal, "signal", lambda *a: None)
    mod.tmpdir, mod.live = tmpdir, live
    return mod


def _stub(m0, monkeypatch, measure):
    def fake_copytree(src, dst, **kw):
        Path(dst).mkdir(parents=True)
        (Path(dst) / "marker").write_text("x")

    monkeypatch.setattr(m0.shutil, "copytree", fake_copytree)
    monkeypatch.setattr(m0, "_isolate_config", lambda install: None)
    monkeypatch.setattr(m0, "_backup_db", lambda *a: None)
    monkeypatch.setattr(m0.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(m0, "measure", measure)
    monkeypatch.setattr(m0.platform, "platform", lambda: "test-os")
    monkeypatch.setattr(m0, "_hot_events", lambda install: 42)
    monkeypatch.setattr(m0, "_hot_days", lambda: 7)


def test_success_prints_four_figures_and_cleans_up(m0, monkeypatch, capsys):
    results = iter([(1.5, 100.0), (3.5, 300.0)])
    seen = []

    def measure(install, project, state, timeout, log):
        seen.append(state)
        return next(results)

    _stub(m0, monkeypatch, measure)
    assert m0.main() == 0
    out = capsys.readouterr().out
    assert "empty project: memory 100 MB, start 1.5 s" in out
    assert "this project (journal hot window): memory 300 MB, start 3.5 s" in out
    assert "date: " in out and "state directory: " in out
    assert seen[0] == seen[1] != m0.live
    assert str(seen[0]) in out
    assert list(m0.tmpdir.iterdir()) == []


def test_live_state_dir_is_refused(m0, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["m0", "--state-dir", str(m0.live)])
    called = []
    _stub(m0, monkeypatch, lambda *a, **k: called.append(1))
    assert m0.main() != 0
    err = capsys.readouterr().err
    assert "live state directory" in err
    assert not called
    assert list(m0.tmpdir.iterdir()) == []


def test_cleanup_on_error(m0, monkeypatch):
    def measure(*a, **k):
        raise RuntimeError("engine did not start")

    _stub(m0, monkeypatch, measure)
    with pytest.raises(RuntimeError):
        m0.main()
    assert list(m0.tmpdir.iterdir()) == []


def test_cleanup_on_interrupt(m0, monkeypatch):
    def measure(*a, **k):
        m0._raise_on_sigterm(15, None)

    _stub(m0, monkeypatch, measure)
    with pytest.raises(SystemExit) as e:
        m0.main()
    assert e.value.code == 143
    assert list(m0.tmpdir.iterdir()) == []
