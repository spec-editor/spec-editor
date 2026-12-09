"""COM-1710: register_project journals outside-home and temporary-directory projects."""

import tempfile

import pytest

from src.config.project_registry import register_project
from src.journal import store
from src.tracing import implements_module

implements_module("COM-1710.register_project")


@pytest.fixture
def events(monkeypatch):
    captured = []
    monkeypatch.setattr(
        store, "append_event", lambda home, event: captured.append(event) or event
    )
    return captured


def _registered(events):
    return [e for e in events if e.kind == "installation/project-registered"]


def test_project_registered_journal_temp_dir(tmp_path, events, monkeypatch):
    # COM-1710 tests the temporary-directory condition explicitly; pytest's
    # project tree and the isolated tempfile directory are separate roots.
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    home = tmp_path / "home"
    project = tmp_path / "home" / "proj"
    project.mkdir(parents=True)
    register_project(home, "p", project)
    got = _registered(events)
    assert len(got) == 1
    assert got[0].payload["path"] == str(project.resolve())


def test_project_registered_journal_outside_home(tmp_path, events, monkeypatch):
    base = tmp_path.resolve()
    (base / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(base / "tmp"))
    home = base / "home"
    project = base / "elsewhere" / "proj"
    project.mkdir(parents=True)
    register_project(home, "p", project)
    got = _registered(events)
    assert len(got) == 1
    assert got[0].payload["path"] == str(project)


def test_project_registered_journal_inside_home_not_temp(tmp_path, events, monkeypatch):
    base = tmp_path.resolve()
    (base / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(base / "tmp"))
    home = base / "home"
    project = home / "proj"
    project.mkdir(parents=True)
    register_project(home, "p", project)
    assert _registered(events) == []
