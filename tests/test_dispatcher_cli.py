""""""

import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-1273")


def test_dispatcher_cli_unit_and_status(tmp_path):
    r = CliRunner()
    out = r.invoke(
        cli,
        ["agents", "start", "--installation", "--unit", "systemd", "-p", str(tmp_path)],
    )
    assert out.exit_code == 0 and "Restart=always" in out.output
    out = r.invoke(
        cli,
        ["agents", "start", "--installation", "--unit", "launchd", "-p", str(tmp_path)],
    )
    assert "KeepAlive" in out.output
    assert (
        "stopped"
        in r.invoke(
            cli, ["agents", "status", "--installation", "-p", str(tmp_path)]
        ).output
    )


def test_dispatcher_cli_stop_is_journalled_with_reason(tmp_path):
    from src.dispatcher_journal import read_events

    r = CliRunner().invoke(
        cli,
        ["agents", "stop", "--installation", "-p", str(tmp_path), "--reason", "maint"],
    )
    assert r.exit_code == 0
    assert read_events(tmp_path, "operator/")[0]["payload"]["reason"] == "maint"


@pytest.mark.usefixtures("plugin_agent_commands")
def test_dispatcher_cli_agents_full_stop_journalled(tmp_path, monkeypatch):
    from src.cli import commands_agents
    from src.dispatcher_journal import read_events

    calls = []
    monkeypatch.setattr(
        commands_agents,
        "_call",
        lambda c, p, **a: calls.append((c, a)) or {"status": "ok"},
    )
    runner = CliRunner()
    runner.invoke(cli, ["agents", "stop", "--role", "coder", "-p", str(tmp_path)])
    assert not read_events(tmp_path, "dispatcher/full-stop")
    runner.invoke(cli, ["agents", "stop", "--reason", "deploy", "-p", str(tmp_path)])
    assert (
        read_events(tmp_path, "dispatcher/full-stop")[0]["payload"]["reason"]
        == "deploy"
    )
    assert calls[0][1] == {
        "role": "coder",
        "cut": False,
        "force": False,
        "dry_run": False,
    }


def _lifecycle_dispatchers(keys):
    from src.dispatcher import Dispatcher, ProcessOps

    events, running, stopped = [], {}, []
    out = {}
    for i, k in enumerate(keys):

        def alive(kind, k=k):
            return running.get((k, kind))

        def start(kind, k=k, i=i):
            running[(k, kind)] = 100 * (i + 1) + (kind == "loop")
            return running[(k, kind)]

        def stop(kind, k=k):
            stopped.append((k, kind))
            running.pop((k, kind), None)

        out[k] = Dispatcher(
            ProcessOps(alive, start, stop),
            lambda t, p: events.append((t, p)),
            project=k,
        )
    return out, events, stopped


@verifies("COM-1390")
def test_project_lifecycle_command_start_stop_only_named_project():
    """"""
    from src.dispatcher import project_lifecycle_command

    ds, events, stopped = _lifecycle_dispatchers(["a", "b"])
    project_lifecycle_command("start", {"a": ds["a"]}, {})
    assert ("project/started", {"key": "a"}) in events
    assert ds["b"].ops.alive("engine") is None
    project_lifecycle_command("stop", {"a": ds["a"]}, {})
    assert ("project/stopped", {"key": "a"}) in events
    assert {k for k, _ in stopped} == {"a"}


@verifies("COM-1390")
def test_project_lifecycle_command_status_and_all():
    """"""
    from src.dispatcher import project_lifecycle_command

    ds, events, _ = _lifecycle_dispatchers(["a", "b"])
    project_lifecycle_command("start", ds, {})
    assert [p["key"] for t, p in events if t == "project/started"] == ["a", "b"]
    st = project_lifecycle_command(
        "status", ds, {"a": {"port": 8000, "revision": "r1", "slots": 2}}
    )
    assert st["a"]["engine_pid"] == 100 and st["a"]["loop_pid"] == 101
    assert (
        st["a"]["engine_port"] == 8000
        and st["a"]["revision"] == "r1"
        and st["a"]["slots"] == 2
    )
    assert st["a"]["health"] == "ok"


@verifies("COM-1390")
def test_project_lifecycle_stop_all_and_status_last_seq_and_health(tmp_path):
    """"""
    from src.dispatcher import Dispatcher, journal_emit, project_lifecycle_command

    ds, _, stopped = _lifecycle_dispatchers(["a", "b"])
    emit = journal_emit(tmp_path)
    for k, d in ds.items():
        d.emit = emit
    project_lifecycle_command("start", ds, {}, tmp_path)
    project_lifecycle_command("stop", {"a": ds["a"]}, {}, tmp_path)
    assert {k for k, _ in stopped} == {"a"}
    st = project_lifecycle_command("status", ds, {}, tmp_path)
    assert st["a"]["health"] == "down" and st["a"]["engine_pid"] is None
    assert (
        st["b"]["health"] == "ok"
        and st["b"]["engine_pid"] == 200
        and st["b"]["loop_pid"] == 201
    )
    assert (
        st["a"]["last_seq"] > st["b"]["last_seq"] - 2
        and st["b"]["last_seq"] is not None
    )
    project_lifecycle_command("stop", ds, {}, tmp_path)
    assert {k for k, _ in stopped} == {"a", "b"}
    assert isinstance(ds["a"], Dispatcher)


@verifies("COM-1390")
def test_project_lifecycle_command_status_all_ops_installation_report(tmp_path):
    """"""
    from src.dispatcher import (
        installation_ops_report,
        journal_emit,
        project_lifecycle_command,
    )

    ds, _, _ = _lifecycle_dispatchers(["a", "b"])
    emit = journal_emit(tmp_path)
    for d in ds.values():
        d.emit = emit
    recs = {
        "a": {"port": 8001, "revision": "r1", "slots": 2},
        "b": {"port": 8002, "revision": "r2", "slots": 3},
    }
    project_lifecycle_command("start", ds, recs, tmp_path)
    report = installation_ops_report(tmp_path, recs, lambda k, r: ds[k].ops)
    assert set(report) == {"a", "b"}
    assert report["b"]["engine_pid"] == 200 and report["b"]["loop_pid"] == 201
    assert (
        report["b"]["engine_port"] == 8002
        and report["b"]["revision"] == "r2"
        and report["b"]["slots"] == 3
    )
    assert report["a"]["health"] == "ok" and report["a"]["last_seq"] is not None
    assert report == project_lifecycle_command("status", ds, recs, tmp_path)


@verifies("COM-1390", "COM-2271")
def test_project_status_all_cli_prints_figures(tmp_path, monkeypatch):
    """COM-2271 merged ``project`` into ``agents``: installation-wide status is an option."""
    from src.cli import commands_dispatcher as cd
    from src.config import project_registry

    ds, _, _ = _lifecycle_dispatchers(["a", "b"])
    recs = {
        "a": {"port": 8001, "revision": "r1", "slots": 2},
        "b": {"port": 8002, "revision": "r2", "slots": 3},
    }
    monkeypatch.setattr(project_registry, "select_projects", lambda *a, **k: recs)
    monkeypatch.setattr(cd, "_registered_ops", lambda k, r: ds[k].ops)
    out = CliRunner().invoke(
        cli, ["agents", "status", "--installation", "--all", "-p", str(tmp_path)]
    )
    assert out.exit_code == 0, out.output
    for fig in (
        "a:",
        "b:",
        "8001",
        "8002",
        "r1",
        "r2",
        "engine_pid",
        "loop_pid",
        "slots",
        "last_seq",
        "health",
    ):
        assert fig in out.output
