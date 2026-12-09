"""``agents`` acts on the project of ``-p`` or ``--all`` (COM-597)."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.config.project_registry import register_project
from src.tracing import verifies


def _registry(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    register_project(home, "a", tmp_path / "a")
    register_project(home, "b", tmp_path / "b")
    import json as _j

    reg = home / "projects.json"
    data = _j.loads(reg.read_text())
    data["a"]["processes"] = {"coding": 111, "server": 112}
    data["b"]["processes"] = {"coding": 211, "server": 212}
    reg.write_text(_j.dumps(data))


@pytest.mark.usefixtures("plugin_agent_commands")
def test_project_scope_cli_agents_stop_all_and_single(tmp_path, monkeypatch):
    _registry(tmp_path, monkeypatch)
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments["project_path"])
        return {"status": "ok"}

    with patch("src.mcp.system_tools.handle_system_command", fake):
        CliRunner().invoke(cli, ["agents", "stop", "--all"])
        assert len(calls) == 2
        calls.clear()
        CliRunner().invoke(cli, ["agents", "stop", "-p", str(tmp_path / "a")])
    assert list(calls) == [str((tmp_path / "a").resolve())]


@verifies("COM-597", note="``agents stop -p A`` reaches only A's workers, never B's.")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_stop_leaves_other_project(tmp_path, monkeypatch):
    """"""
    _registry(tmp_path, monkeypatch)
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments["project_path"])
        return {"status": "ok"}

    with patch("src.mcp.system_tools.handle_system_command", fake):
        CliRunner().invoke(cli, ["agents", "stop", "-p", str(tmp_path / "a")])
    assert str((tmp_path / "b").resolve()) not in calls
    assert calls == [str((tmp_path / "a").resolve())]
