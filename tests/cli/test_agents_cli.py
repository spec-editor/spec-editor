"""CliRunner tests for ``spec-editor agents`` (COM-591, COM-592, COM-593)."""

from __future__ import annotations

import ast
import json
import re
import shlex
from pathlib import Path
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.needs_plugin import NEEDS_PLUGIN, plugin_or_skip

STATUS = {
    "status": "ok",
    "roles": {
        "coding": {
            "state": "running",
            "slots": {"busy": 1, "total": 2},
            "in_progress": 1,
            "queued": 3,
        }
    },
}


_REAL_POOL_CHECK = {
    "test_empty_pool_ends_at_once",
    "test_empty_pool_ends_at_once_analyse_now",
    "test_reengineer_pool_login_undeclared",
    "test_reengineer_pool_login_undeclared_usable_record_continues",
    "test_pool_rejection_allows_one_usable_record",
    "test_pool_rejection_check_failure_is_not_ignored",
}


_REAL_MCP_WAIT = {
    "test_reengineer_mcp_refusal_names_stop_without_processes",
    "test_reengineer_mcp_never_answers",
    "test_reengineer_waits_for_mcp_server",
}


_REAL_RUNTIME_CHECK = {
    "test_init_next_step_core_only",
    "test_init_next_step_reengineer",
}


@pytest.fixture(autouse=True)
def _runtime_check(request):
    if request.node.originalname not in _REAL_RUNTIME_CHECK:
        request.getfixturevalue("agent_runtime")


@pytest.fixture(autouse=True)
def _mcp_wait(request):
    if request.node.originalname not in _REAL_MCP_WAIT:
        request.getfixturevalue("answering_mcp")


@pytest.fixture(autouse=True)
@implements("COM-2816")
def _pool_preflight(request):
    if request.node.originalname not in _REAL_POOL_CHECK:
        request.getfixturevalue("usable_model_pool")
    elif (
        request.node.originalname != "test_pool_rejection_check_failure_is_not_ignored"
    ):
        # These tests exercise the plugin's real pool; the failure test mocks it.
        plugin_or_skip("provider_pipeline.model_pool", "ModelPool")
        plugin_or_skip("provider_pipeline.model_registry", "load_model_registry")


def _run(args, result):
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments)
        return result

    with patch("src.mcp.system_tools.handle_system_command", fake):
        out = CliRunner().invoke(cli, ["agents", *args], env={"SPEC_EDITOR_QUIET": "1"})
    return out, calls


@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_status_json_wraps_status_read():
    out, calls = _run(["status", "--json"], STATUS)
    assert out.exit_code == 0
    assert json.loads(out.output) == STATUS
    assert [c["command"] for c in calls] == ["agents_status_read"]


@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_status_table():
    out, _ = _run(["status"], STATUS)
    assert out.exit_code == 0 and "coding" in out.output and "1/2" in out.output


@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_start_idempotent_repeat_exits_zero(bound_project):
    with patch(
        "src.mcp.control_contour.ensure_control_contour", return_value="running"
    ) as ensure_control:
        for _ in range(2):
            out, calls = _run(["start"], {"status": "ok"})
            assert out.exit_code == 0, out.output
            assert calls[0]["command"] == "worker_start"
            ensure_control.assert_called_with(bound_project.resolve())
        assert ensure_control.call_count == 2


@pytest.mark.usefixtures("plugin_agent_commands")
def test_start_stop_pass_role():
    for sub, cmd in (
        ("start", "worker_start"),
        ("stop", "worker_stop"),
    ):
        out, calls = _run([sub, "--role", "coding"], {"status": "ok"})
        assert out.exit_code == 0
        assert calls[0]["command"] == cmd and calls[0]["role"] == "coding"


@pytest.mark.usefixtures("plugin_agent_commands")
def test_stop_cut_force_dry_run_pass_through():
    _, calls = _run(["stop", "--cut", "--force", "--dry-run"], {"status": "ok"})
    assert calls[0]["command"] == "worker_stop"
    assert calls[0]["cut"] and calls[0]["force"] and calls[0]["dry_run"]


def test_cli_agents_slots_set_writes_config():
    out, calls = _run(["slots", "set", "coding=3"], {"status": "ok"})
    assert out.exit_code == 0
    assert calls[0]["command"] == "worker_set_slots"
    assert calls[0]["slots"] == {"coding": 3} and calls[0]["persist"] is True


def test_slots_set_bad_value():
    out, _ = _run(["slots", "set", "coding"], {"status": "ok"})
    assert out.exit_code != 0


@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_stop_all_roles_and_role():
    out, calls = _run(["stop"], {"status": "ok"})
    assert out.exit_code == 0
    assert calls[0]["command"] == "worker_stop" and "role" not in calls[0]
    out, calls = _run(["stop", "--role", "coding"], {"status": "ok"})
    assert out.exit_code == 0 and calls[0]["role"] == "coding"


@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_slots_zero_and_show():
    out, calls = _run(["slots", "set", "coding=0"], {"status": "ok"})
    assert out.exit_code == 0 and calls[0]["slots"] == {"coding": 0}
    assert calls[0]["persist"] is True
    out, calls = _run(["slots"], STATUS)
    assert out.exit_code == 0 and "coding: 1/2" in out.output
    assert calls[0]["command"] == "worker_slots_read"


@verifies("COM-595")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_slots_permit_pool():
    """"""
    status = {**STATUS, "permit_pool": {"held": 1, "total": 4}}
    out, _ = _run(["slots"], status)
    assert out.exit_code == 0
    assert "coding: 1/2" in out.output and "permit pool: 1/4" in out.output
    out, _ = _run(["slots", "--json"], status)
    assert json.loads(out.output)["permit_pool"] == "1/4"


@pytest.mark.usefixtures("plugin_agent_commands")
def test_error_result_exits_nonzero():
    out, _ = _run(["stop"], {"status": "error", "message": "Unknown command"})
    assert out.exit_code == 1


def _run_by_command(args, results):
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments)
        return results.get(arguments["command"], {"status": "ok"})

    with patch("src.mcp.system_tools.handle_system_command", fake):
        out = CliRunner().invoke(cli, ["agents", *args], env={"SPEC_EDITOR_QUIET": "1"})
    return out, calls


@verifies("COM-595")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_slots_shows_persisted_value():
    """"""
    results = {"worker_slots_read": {**STATUS, "local_yaml": {"coding": 5}}}
    out, _ = _run_by_command(["slots"], results)
    assert out.exit_code == 0 and "coding: 1/2 (persisted: 5)" in out.output
    out, _ = _run_by_command(["slots", "--json"], results)
    assert json.loads(out.output)["persisted"] == {"coding": 5}


@verifies("COM-595")
def test_cli_agents_slots_set_role_space_value_form():
    """"""
    out, calls = _run(["slots", "set", "tester", "4"], {"status": "ok"})
    assert out.exit_code == 0
    assert calls[0]["slots"] == {"tester": 4} and calls[0]["persist"] is True


@verifies("COM-595")
def test_cli_agents_slots_set_refusal_exits_nonzero():
    """"""
    err = {"status": "error", "message": "unknown role 'nope'"}
    out, calls = _run(["slots", "set", "nope=1"], err)
    assert out.exit_code == 1
    assert calls[0]["command"] == "worker_set_slots"


def _reengineer(
    statuses, tmp_path, start_result=None, extra=(), code_dir=None, argv=None
):
    """Run ``reengineer``; list_tasks answers one status per poll."""
    calls = []
    polls = iter(statuses)
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")

    def fake(arguments, storage=None):
        calls.append(arguments)
        if arguments["command"] == "worker_start":
            return start_result or {"status": "ok"}
        if arguments["command"] == "enqueue_task":
            return {"status": "ok", "task_id": "T1"}
        return {"items": [next(polls)]}

    with (
        patch("src.mcp.system_tools.handle_system_command", fake),
        patch("src.cli.commands_agents.time.sleep"),
    ):
        out = CliRunner().invoke(
            cli,
            (
                argv
                if argv is not None
                else [
                    "reengineer",
                    str(code_dir or tmp_path),
                    "-p",
                    str(tmp_path),
                    *extra,
                ]
            ),
            env={"SPEC_EDITOR_QUIET": "1"},
        )
    return out, calls


@verifies("COM-1704")
def test_reengineer_queues_code_dir_depth_and_phases(tmp_path):
    """"""
    done = {"id": "T1", "status": "done"}
    out, calls = _reengineer(
        [done], tmp_path, extra=("--deep", "--phases", "structure, api")
    )
    assert out.exit_code == 0, out.output
    queued = next(c for c in calls if c["command"] == "enqueue_task")
    assert queued["role"] == "reengineer"
    assert queued["payload"] == {
        "code_dir": str(tmp_path.resolve()),
        "deep": True,
        "phases": ["structure", "api", "behaviour"],  # --deep adds behaviour
        "ci_threshold": 0.7,
    }


@verifies("COM-1704")
def test_reengineer_waits_and_exit_code(tmp_path):
    """"""
    running = {"id": "T1", "status": "in_progress"}
    out, calls = _reengineer(
        [running, running, {"id": "T1", "status": "done"}], tmp_path
    )
    assert out.exit_code == 0, out.output
    assert [c["command"] for c in calls].count("list_tasks") == 3  # waited until done

    failed = {"id": "T1", "status": "failed", "reason": "no writes"}
    out, _ = _reengineer([running, failed], tmp_path)
    assert out.exit_code != 0
    assert "no writes" in out.output

    # provider_failure ends the wait at once: the later polls are never read
    provider = {"id": "T1", "status": "provider_failure", "reason": "quota exhausted"}
    out, calls = _reengineer(
        [running, provider, running, {"id": "T1", "status": "done"}], tmp_path
    )
    assert out.exit_code != 0
    assert "quota exhausted" in out.output
    assert [c["command"] for c in calls].count("list_tasks") == 2


@verifies("COM-1704")
def test_reengineer_waits_provider_failure(tmp_path):
    """"""
    running = {"id": "T1", "status": "in_progress"}
    blocked = {"id": "T1", "status": "blocked", "failure_reason": "provider down"}
    out, calls = _reengineer([running, blocked], tmp_path)
    assert out.exit_code != 0
    assert "provider down" in out.output
    assert [c["command"] for c in calls].count("list_tasks") == 2


@verifies("COM-1704")
def test_reengineer_starts_execution_contour(tmp_path):
    """"""
    done = {"id": "T1", "status": "done"}
    out, calls = _reengineer([done], tmp_path)
    assert out.exit_code == 0, out.output
    names = [c["command"] for c in calls]
    assert names.index("worker_start") < names.index("enqueue_task")
    assert (
        "role" not in calls[names.index("worker_start")]
    )  # the whole system, as agents start


@verifies("COM-1704")
def test_reengineer_refusal_exits_at_once(tmp_path):
    """"""
    refused = {"status": "error", "message": "execution loop cannot start"}
    out, calls = _reengineer([], tmp_path, start_result=refused)
    assert out.exit_code == 1
    assert "execution loop cannot start" in out.output
    assert [c["command"] for c in calls] == ["worker_start"]  # nothing queued, no wait


@verifies("COM-2310")
def test_reengineer_ok_partial_failed(tmp_path):
    """"""
    out, _ = _reengineer([{"id": "T1", "status": "done"}], tmp_path)
    assert out.exit_code == 0, out.output

    partial = {
        "id": "T1",
        "status": "partial",
        "reason": "budget spent",
        "passes": 3,
        "written": 12,
        "coverage": {"found": {"api": 10}, "modelled": {"api": 4}},
    }
    out, _ = _reengineer([partial], tmp_path)
    assert out.exit_code == 2, out.output
    for text in ("partial", "budget spent", "passes: 3", "written: 12", "api 4/10"):
        assert text in out.output

    out, _ = _reengineer(
        [{"id": "T1", "status": "failed", "reason": "no writes"}], tmp_path
    )
    assert out.exit_code == 1
    assert "no writes" in out.output
    # The scope line names the folder, and pytest's folder holds this test's name.
    report = [
        line
        for line in out.output.splitlines()
        if not line.startswith("Reading project folder ")
    ]
    assert "partial" not in "\n".join(report)


@verifies("COM-2311")
def test_reengineer_reports_started_processes(tmp_path):
    """"""
    done = {"id": "T1", "status": "done"}
    started = {
        "status": "ok",
        "control_loop": "started",
        "control_port": 8764,
        "execution_loop": "started",
        "web_interface": "started",
    }
    with patch("src.config.project_registry.project_ports", return_value={"ui": 8765}):
        out, _ = _reengineer([done], tmp_path, start_result=started)
    assert out.exit_code == 0, out.output
    text = " ".join(out.output.split())
    assert "still running: mcp (port 8764), loop, ui (port 8765)" in text
    assert "agents stop --services" in text

    found = {
        "status": "ok",
        "control_loop": "running",
        "control_port": 8764,
        "execution_loop": "running",
        "web_interface": "running",
    }
    out, _ = _reengineer([done], tmp_path, start_result=found)
    assert out.exit_code == 0, out.output
    assert "still running" not in out.output


@verifies("COM-595", note="@implements COM-591 -- slots asks only worker_slots_read.")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_slots_fast_read():
    """"""
    status = {
        **STATUS,
        "permit_pool": {"held": 1, "total": 4},
        "local_yaml": {"coding": 5},
    }
    out, calls = _run(["slots", "--json"], status)
    assert out.exit_code == 0, out.output
    assert [c["command"] for c in calls] == ["worker_slots_read"]
    assert json.loads(out.output) == {
        "coding": "1/2",
        "permit_pool": "1/4",
        "persisted": {"coding": 5},
    }


@verifies("COM-2394", note="@implements COM-595 -- on a large journal with a live")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_slots_fast_read_large_journal(bound_project, monkeypatch):
    """
    writer the CLI side of agents slots answers within 1 s, asks only the
    slots fast read (no delivery status) and writes nothing. The server side
    is covered next to the command handler in the plugin's own tests."""
    import threading
    import time

    from src.journal.writer import JournalWriter

    writer = JournalWriter(bound_project)
    for i in range(3000):
        writer.append("gate/requested", {"request_id": f"G-{i}"})

    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments["command"])
        return {**STATUS, "permit_pool": {"held": 0, "total": 4}}

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", fake)

    stop = threading.Event()

    def live():
        while not stop.is_set():
            writer.append("loop/heartbeat", {"pid": 1})
            time.sleep(0.01)

    thread = threading.Thread(target=live)
    thread.start()
    try:
        files = lambda: {  # noqa: E731 -- everything but the journal and runtime store the live writer owns
            str(p): p.stat().st_mtime_ns
            for p in bound_project.rglob("*")
            if p.is_file() and not {"journal", "runtime", ".spec-editor"} & set(p.parts)
        }
        before = files()
        started = time.monotonic()
        out = CliRunner().invoke(
            cli,
            ["agents", "slots", "--json", "-p", str(bound_project)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        elapsed = time.monotonic() - started
        after = files()
    finally:
        stop.set()
        thread.join()
    assert out.exit_code == 0, out.output
    assert elapsed < 1.0, f"agents slots took {elapsed:.2f}s"
    assert calls == ["worker_slots_read"]
    assert "permit_pool" in json.loads(out.output)
    assert before == after


@verifies("COM-591", note="the table and --json carry the same role fields.")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_status_table_and_json_fields():
    """"""
    out, _ = _run(["status"], STATUS)
    for text in ("coding", "running", "1/2", "3"):
        assert text in out.output
    out, _ = _run(["status", "--json"], STATUS)
    role = json.loads(out.output)["roles"]["coding"]
    assert {"state", "slots", "in_progress", "queued"} <= set(role)


@verifies("COM-591", note="status asks the fast read only and journals nothing.")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_status_read_only():
    """"""
    with patch("src.cli.commands_agents._journal_intervention") as journalled:
        out, calls = _run(["status", "--json"], STATUS)
    assert out.exit_code == 0 and not journalled.called
    assert [c["command"] for c in calls] == ["agents_status_read"]


@verifies("COM-591", note="right after a restart a role with a fresh claim is running.")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_status_restart_role_running():
    """"""
    status = {
        "agents": {
            "roles": [
                {
                    "role": "coding",
                    "state": "running",
                    "slots": {"busy": 1, "total": 2},
                    "in_progress": ["T-1"],
                    "queued": [],
                }
            ]
        }
    }
    out, _ = _run(["status"], status)
    assert (
        out.exit_code == 0 and "running" in out.output and "stopped" not in out.output
    )


@verifies("COM-591", note="a live loop with a fresh heartbeat is shown available.")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_status_live_loop_available():
    """"""
    status = {
        "agents": {
            "execution_loop": {
                "pid": 42,
                "parent_pid": 1,
                "revision": "r",
                "heartbeat_age_seconds": 3.0,
            },
            "loops": {"execution": [{"role": None, "available": True, "pid": 42}]},
            "roles": [],
        }
    }
    out, _ = _run(["status"], status)
    assert out.exit_code == 0
    assert "execution loop: pid=42" in out.output and "execution: True" in out.output
    assert "unavailable" not in out.output


@verifies("COM-591", note="the web interface line; an unavailable part does not fail.")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_status_shows_web_and_unavailable_part():
    """"""
    status = {
        "agents": {
            "loops": {
                "control": {"available": False, "error": "control server not running"},
                "web": {"available": True, "pid": 7},
            },
            "roles": [],
        }
    }
    out, _ = _run(["status"], status)
    assert out.exit_code == 0
    assert "web: True" in out.output and "control: unavailable" in out.output


@pytest.mark.parametrize("binding", ["role", "role_ref"])
def test_reengineer_top_level_defaults(tmp_path, monkeypatch, binding):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_top_level_defaults"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    (tmp_path / "agents.yaml").write_text(
        json.dumps(
            {
                "version": 2,
                "agents": {
                    "modeler": {binding: "reengineer", "skills": ["reengineer"]}
                },
            }
        ),
        encoding="utf-8",
    )
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments)
        if arguments["command"] == "enqueue_task":
            return {"status": "ok", "task_id": "T1"}
        if arguments["command"] == "list_tasks":
            return {"items": [{"id": "T1", "status": "done"}]}
        return {"status": "ok"}

    with patch("src.mcp.system_tools.handle_system_command", fake):
        out = CliRunner().invoke(cli, ["reengineer"], env={"SPEC_EDITOR_QUIET": "1"})
    assert out.exit_code == 0, out.output
    queued = next(c for c in calls if c["command"] == "enqueue_task")
    assert queued["payload"]["code_dir"] == str(tmp_path.resolve())
    assert queued["project_path"] == str(tmp_path.resolve())
    assert "behaviour" in queued["payload"]["phases"]
    assert len(queued["payload"]["phases"]) == 5


@verifies("COM-1704")
def test_reengineer_without_project_hint(tmp_path):
    """"""
    folder = tmp_path / "plain"
    folder.mkdir()
    with patch("src.mcp.system_tools.handle_system_command") as handle:
        out = CliRunner().invoke(
            cli,
            ["reengineer", str(folder), "-p", str(folder)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
    assert out.exit_code != 0
    assert out.output.strip().count("\n") == 0 and "spec-editor init" in out.output
    assert not handle.called
    assert list(folder.iterdir()) == []


def test_reengineer_progress_no_timeout_summary(tmp_path):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_progress_no_timeout_summary

    COM-1704: starts the execution contour, shows each phase once, has no fixed
    timeout and prints elements per aspect, coverage, cost and the UI address.
    """
    # the run's own write events are what the summary counts per aspect
    _emit_writes(tmp_path, ["modules"] * 3 + ["user_scenarios"] * 2)
    steps = [{"id": "T1", "status": "in_progress", "phase": "api"}] * 40
    done = {
        "id": "T1",
        "status": "done",
        "coverage": {"found": {"api": 4}, "modelled": {"api": 4}},
        "cost": 1.25,
    }
    with patch("src.cli.commands_agents._port_listening", return_value=True):
        out, calls = _reengineer([*steps, done], tmp_path)
    assert out.exit_code == 0, out.output
    names = [c["command"] for c in calls]
    # the execution contour is started for the whole system, as agents start does
    assert "worker_start" in names
    assert names.index("worker_start") < names.index("enqueue_task")
    assert "role" not in calls[names.index("worker_start")]
    # 41 polls without a timeout; the phase start and end lines are each printed once
    assert names.count("list_tasks") == 41
    assert out.output.count("phase: api started (5 elements written)") == 1
    assert out.output.count("phase: api ended (5 elements written)") == 1
    for text in (
        "elements written per aspect: modules 3, user_scenarios 2",
        "coverage (modelled/found):",
        "api 4/4",
        "cost: 1.25",
        "project UI: http://127.0.0.1:",
    ):
        assert text in out.output, out.output
    assert "--timeout" not in CliRunner().invoke(cli, ["reengineer", "--help"]).output

    blocked = {"id": "T1", "status": "provider_failure", "reason": "quota"}
    out, calls = _reengineer([blocked], tmp_path)
    assert out.exit_code != 0 and "quota" in out.output
    assert [c["command"] for c in calls].count("list_tasks") == 1


def test_reengineer_single_spelling(tmp_path):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_single_spelling"""
    out = CliRunner().invoke(cli, ["agents", "reengineer", str(tmp_path)])
    assert out.exit_code != 0 and "No such command" in out.output
    assert CliRunner().invoke(cli, ["reengineer", "--help"]).exit_code == 0


def _installed_plugins(monkeypatch, *commands):
    """Leave one stub plugin registering ``commands`` as the installed plugins."""
    from src.hooks import SpecEditorPlugin

    class StubPlugin(SpecEditorPlugin):
        def register_system_commands(self):
            return {name: lambda arguments: {"status": "ok"} for name in commands}

    plugins = [StubPlugin()] if commands else []
    monkeypatch.setattr("src.hooks.get_plugins", lambda: plugins)


def _paths(folder):
    out = CliRunner().invoke(cli, ["init", "--path", str(folder), "--non-interactive"])
    assert out.exit_code == 0, out.output
    return out.output[out.output.index("Available paths") :]


@verifies("COM-2652")
def test_init_next_step_core_only(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k init_next_step_core_only"""
    _installed_plugins(monkeypatch)
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: False)
    (tmp_path / "app.py").write_text("x = 1\n")
    hint = _paths(tmp_path)
    reengineer = hint.index("spec-editor reengineer")
    for command in ("ui", "source add", "status", "mcp install"):
        assert reengineer < hint.index(f"spec-editor {command}"), hint
    assert "plugin" not in hint, hint


def _path_rows(hint):
    """The commands of the Available paths table, in row order."""
    return re.findall(r"spec-editor [a-z]+(?: [a-z]+)?", hint)


@verifies("COM-2652")
def test_init_next_step_reengineer(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k init_next_step_reengineer

    A code folder gets reengineer as the first row, with no plugin remark,
    whether or not a plugin provides the agent runtime; an empty folder's
    table has no reengineer row in either case.
    """
    from src.cli.commands_agents import agent_runtime_present

    others = {
        "spec-editor ui",
        "spec-editor source add",
        "spec-editor status",
        "spec-editor mcp install",
    }
    for plugin in ((), ("worker_start",)):
        _installed_plugins(monkeypatch, *plugin)
        assert agent_runtime_present() is bool(plugin)
        state = tmp_path / ("stub" if plugin else "core")

        for name, source in (("py", "app.py"), ("ts", "src/app.ts")):
            code = state / name
            (code / source).parent.mkdir(parents=True)
            (code / source).write_text("x = 1\n")
            hint = _paths(code)
            rows = _path_rows(hint)
            assert rows[0] == "spec-editor reengineer", (plugin, hint)
            assert rows.count("spec-editor reengineer") == 1, (plugin, hint)
            assert others <= set(rows[1:]), (plugin, hint)
            assert "plugin" not in hint, (plugin, hint)

        empty = state / "empty"
        empty.mkdir(parents=True)
        hint = _paths(empty)
        assert "spec-editor reengineer" not in hint, (plugin, hint)
        assert others <= set(_path_rows(hint)), (plugin, hint)


def _emit_writes(tmp_path, aspects):
    from src.tracing import emit_op_event

    for i, aspect in enumerate(aspects):
        emit_op_event(
            "reengineer/write_element",
            "info",
            "reengineer/write_element",
            {"task_id": "T1", "ok": True, "element_id": f"E-{i}", "aspect": aspect},
            element_id="COM-1702",
            delivery=True,
            operation="reengineer/write_element",
            project_path=str(tmp_path),
        )


def test_reengineer_summary_counts_write_events(tmp_path):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_summary_counts_write_events"""
    _emit_writes(tmp_path, ["modules", "modules", "api"])
    done = {"id": "T1", "status": "done", "cost": 0.5}
    out, _ = _reengineer([done], tmp_path)
    assert out.exit_code == 0, out.output
    assert "elements written per aspect: modules 2, api 1" in out.output


def test_reengineer_summary_cost_subscription(tmp_path):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_summary_cost_subscription"""
    done = {
        "id": "T1",
        "status": "done",
        "subscription": True,
        "tokens": 1200,
        "window_share": 7,
    }
    out, _ = _reengineer([done], tmp_path)
    assert out.exit_code == 0, out.output
    assert "cost: 1200 tokens, 7% of the window" in out.output
    assert "cost: n/a" not in out.output


def _reengineer_refused(tmp_path, cancel_result, start_result=None):
    """Run ``reengineer`` while the server refuses the project's agents.yaml at start."""
    from src.config.release_config_check import (
        ConfigRefusedError,
        refuse_unloadable_config,
    )
    from src.tracing import drain_op_events

    # Each project needs its own identity for the refusal journal, including
    # the nested project used to exercise a failed cancellation.
    manifest = tmp_path / "project.yaml"
    if not manifest.exists():
        manifest.write_text("key: refused\n", encoding="utf-8")
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    (tmp_path / "agents.yaml").write_text("version: 1\nagents: []\n", encoding="utf-8")
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments)
        command = arguments["command"]
        if command == "enqueue_task":
            return {"status": "ok", "task_id": "T1"}
        if command == "cancel_task":
            return cancel_result
        if command == "worker_start" and start_result:
            return start_result() if callable(start_result) else start_result
        if command == "list_tasks":
            try:  # the server's own start check journals config/start-refused
                refuse_unloadable_config(tmp_path, process="server")
            except ConfigRefusedError:
                pass
            drain_op_events()
            return {"items": [{"id": "T1", "status": "pending"}]}
        return {"status": "ok"}

    import time

    began = time.monotonic()
    with (
        patch("src.mcp.system_tools.handle_system_command", fake),
        patch("src.cli.commands_agents.time.sleep"),
    ):
        out = CliRunner().invoke(
            cli,
            ["reengineer", str(tmp_path), "-p", str(tmp_path)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
    return out, calls, time.monotonic() - began


@verifies(
    "COM-2789.guard_live_registry_write",
    "COM-2789",
    note="a refused CLI start cannot leave a process-only record.",
)
def test_reengineer_refused_live_registry_unchanged(tmp_path, monkeypatch):
    """"""
    import os
    import pwd
    from types import SimpleNamespace

    from src.cli.commands_updown import _record_process
    from src.journal.reader import read_events

    user = tmp_path / "account"
    registry = user / ".spec-editor" / "projects.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b'{"existing": {"path": "/kept"}}\n')
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(user)))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(registry.parent))
    before = registry.read_bytes()

    def start_refused():
        try:
            _record_process(tmp_path, "loop", 123)
        except PermissionError as exc:
            return {"status": "error", "message": str(exc)}
        pytest.fail("live registry process write was allowed")

    out, calls, _ = _reengineer_refused(tmp_path, {"status": "ok"}, start_refused)
    assert out.exit_code == 1, out.output
    assert "no worker can start" in out.output
    assert "test process refused write" in " ".join(out.output.split())
    assert [call["command"] for call in calls] == ["worker_start"]
    assert registry.read_bytes() == before
    events = read_events(
        registry.parent,
        kinds=["installation/live-registry-write-refused"],
        as_dicts=True,
    )
    assert len(events) == 1
    assert events[0]["payload"]["key"] == "t"
    assert events[0]["payload"]["path"] == str(registry.resolve())
    assert events[0]["payload"]["pid"] == os.getpid()


def test_reengineer_start_refused_exits(tmp_path):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_start_refused_exits

    COM-1704: on config/start-refused the command stops waiting within the
    bound, prints the refusal text and the file named, says whether the queued
    task was removed or kept, and exits non-zero.
    """
    from src.cli.commands_agents import _START_BOUND_SECONDS

    out, calls, elapsed = _reengineer_refused(tmp_path, {"status": "ok"})
    assert out.exit_code != 0, out.output
    assert elapsed < _START_BOUND_SECONDS
    text = " ".join(out.output.split())  # the console wraps long lines
    assert "start refused" in text
    assert "Unsupported agents.yaml schema" in text  # the refusal text
    assert "agents.yaml:" in text  # the file named
    assert "task removed from the queue" in text
    names = [c["command"] for c in calls]
    assert names.count("list_tasks") == 1  # stopped waiting at the first refusal
    assert next(c for c in calls if c["command"] == "cancel_task")["task_id"] == "T1"

    kept_dir = tmp_path / "kept"
    kept_dir.mkdir()
    kept = {"status": "error", "message": "already claimed"}
    out, _, _ = _reengineer_refused(kept_dir, kept)
    assert out.exit_code != 0, out.output
    text = " ".join(out.output.split())
    assert "agents.yaml:" in text and "task kept in the queue" in text


def test_reengineer_waiting_progress(tmp_path):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_waiting_progress

    COM-1704: while waiting the command prints contour starting, task claimed
    and each phase once, in that order.
    """
    pending = {"id": "T1", "status": "pending"}
    structure = {"id": "T1", "status": "in_progress", "phase": "structure"}
    api = {"id": "T1", "status": "in_progress", "phase": "api"}
    done = {"id": "T1", "status": "done"}
    out, _ = _reengineer([pending, structure, structure, api, done], tmp_path)
    assert out.exit_code == 0, out.output
    lines = out.output.splitlines()
    for text in (
        "contour starting",
        "task claimed: T1",
        "phase: structure started (0 elements written)",
        "phase: structure ended (0 elements written)",
        "phase: api started (0 elements written)",
        "phase: api ended (0 elements written)",
    ):
        assert lines.count(text) == 1, out.output
    order = [
        lines.index(t)
        for t in (
            "contour starting",
            "task claimed: T1",
            "phase: structure started (0 elements written)",
            "phase: structure ended (0 elements written)",
            "phase: api started (0 elements written)",
            "phase: api ended (0 elements written)",
        )
    ]
    assert order == sorted(order)


@verifies("COM-2658", note="an Expo + Node app with three user flows yields three")
def test_reengineer_fixture_expo_node_scenarios(tmp_path):
    """
    user scenarios; its screens and routes are counted as found and modelled, and the
    default run hands the flows to the behaviour phase."""
    from pathlib import Path

    from src.cli.commands_agents import model_user_scenarios

    app = Path(__file__).parent.parent / "fixtures" / "reengineer_expo_node"
    result = model_user_scenarios(app)
    scenarios = {s["name"]: s for s in result["scenarios"]}
    assert sorted(scenarios) == ["Login", "Posts", "Settings"]
    assert scenarios["Login"]["screens"] == ["app/login.tsx"]
    assert scenarios["Login"]["operations"] == ["POST /api/login"]
    assert scenarios["Posts"]["screens"] == [
        "app/posts/[id].tsx",
        "app/posts/index.tsx",
    ]
    assert scenarios["Posts"]["operations"] == ["GET /api/posts/:id", "GET /api/posts"]
    assert [s["screen"] for s in scenarios["Posts"]["steps"]] == scenarios["Posts"][
        "screens"
    ]
    assert scenarios["Settings"]["operations"] == ["PUT /api/settings"]
    # _layout and settings.test.tsx are no screens; every screen and route is used
    assert result["found"] == {"screens": 4, "routes": 4}
    assert result["modelled"] == result["found"]

    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments)
        if arguments["command"] == "enqueue_task":
            return {"status": "ok", "task_id": "T1"}
        if arguments["command"] == "list_tasks":
            return {"items": [{"id": "T1", "status": "done"}]}
        return {"status": "ok"}

    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    with (
        patch("src.mcp.system_tools.handle_system_command", fake),
        patch("src.cli.commands_agents.time.sleep"),
    ):
        out = CliRunner().invoke(
            cli,
            ["reengineer", str(app), "-p", str(tmp_path)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
    assert out.exit_code == 0, out.output
    queued = next(c for c in calls if c["command"] == "enqueue_task")
    assert "behaviour" in queued["payload"]["phases"]
    assert [f["name"] for f in queued["payload"]["user_flows"]] == [
        "Login",
        "Posts",
        "Settings",
    ]


@pytest.mark.parametrize("setup_mode", ["options", "prompts", "json", "relative"])
def test_setup_account_login_pool_accepts(setup_mode):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k setup_account_login_pool_accepts

    `account setup` with --login/--config-dir writes an llm.models record with
    credentials.config_dir and login that the pool's identity check accepts.
    """
    import os
    import tempfile
    from pathlib import Path

    import yaml

    from src.extensions.symbols import plugin_symbol

    try:
        ModelPool = plugin_symbol("provider_pipeline.model_pool", "ModelPool")
        verify_account_identity = plugin_symbol(
            "provider_pipeline.model_pool", "verify_account_identity"
        )
        load_model_registry = plugin_symbol(
            "provider_pipeline.model_registry", "load_model_registry"
        )
    except ImportError:
        pytest.skip(NEEDS_PLUGIN)

    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "proj"
        cdir = Path(tmp) / "claude-x"
        project.mkdir()
        cdir.mkdir()
        (cdir / ".credentials.json").write_text("{}", encoding="utf-8")
        (cdir / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"emailAddress": "x@example.com"}}),
            encoding="utf-8",
        )
        with (
            patch(
                "src.providers.provider_setup.probe_account_mcp",
                return_value={"status": "passed", "reason": ""},
            ),
            patch(
                "src.providers.provider_setup.accounts_path",
                return_value=Path(tmp) / "accounts.yaml",
            ),
        ):
            args = [
                "account",
                "setup",
                "x",
                "--provider",
                "claude-code",
                "-p",
                str(project),
            ]
            if setup_mode != "prompts":
                config_value = (
                    os.path.relpath(cdir) if setup_mode == "relative" else str(cdir)
                )
                args += ["--login", "x@example.com", "--config-dir", config_value]
            if setup_mode == "json":
                args += ["--json"]
            out = CliRunner().invoke(
                cli,
                args,
                input=f"x@example.com\n{cdir}\n" if setup_mode == "prompts" else None,
                env={"SPEC_EDITOR_QUIET": "1"},
            )
        assert out.exit_code == 0, out.output
        if setup_mode == "json":
            assert json.loads(out.output)["ok"] is True
        models = yaml.safe_load((project / "local.yaml").read_text())["llm"]["models"]
        assert models[0]["login"] == "x@example.com"
        assert models[0]["credentials"]["config_dir"] == str(cdir)
        entry = load_model_registry(project)[0]
        assert verify_account_identity(entry, "x@example.com") is None
        assert ModelPool([entry]).unusable() == ()


def _write_pool_project(tmp, pool):
    """A project whose ``llm.models`` is empty, rejected for login or usable."""
    import yaml

    project = tmp / "proj"
    cdir = tmp / "claude-x"
    project.mkdir()
    cdir.mkdir()
    (project / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    (cdir / ".credentials.json").write_text("{}", encoding="utf-8")
    (cdir / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "x@example.com"}}),
        encoding="utf-8",
    )
    record = {
        "account_id": "x",
        "provider": "claude-code",
        "model": "opus",
        "credentials": {"config_dir": str(cdir)},
    }
    if pool == "usable":
        record["login"] = "x@example.com"
    models = [] if pool == "empty" else [record]
    (project / "local.yaml").write_text(
        yaml.safe_dump({"llm": {"models": models}}), encoding="utf-8"
    )
    return project


@pytest.mark.parametrize("pool", ["login_undeclared", "empty"])
@pytest.mark.parametrize(
    "command",
    [
        ["reengineer"],
        ["agents", "start"],
        ["agents", "start", "--role", "reengineer"],
        ["agents", "start", "--services"],
        ["agents", "restart"],
        ["provider-consumer"],
    ],
)
def test_reengineer_pool_login_undeclared(command, pool):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_pool_login_undeclared

    @verifies COM-2730
    @verifies COM-2730.fail_on_pool_rejection

    COM-2730: with no usable pool record -- llm.models empty, or its only record
    logging in without a declared login -- reengineer and every other command
    that needs a model end at once, non-zero, saying that no model account is
    set up and naming spec-editor account setup. A rejected record also prints
    login_undeclared and the line to add. The contour is neither awaited nor
    started nor blamed, no unchosen provider is named and no traceback printed.
    """
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        project = _write_pool_project(Path(tmp), pool)
        calls = []

        def fake(arguments, storage=None):
            calls.append(arguments["command"])
            return {"status": "ok"}

        target = cli
        args = [*command, "-p", str(project)]
        if command == ["reengineer"]:
            args.insert(1, str(project))
        elif command == ["provider-consumer"]:
            from src.config.settings import AgentConfig, create_provider

            target = click.Command(
                "provider-consumer",
                callback=lambda: create_provider(
                    AgentConfig(provider="litellm", model="test"), project_path=project
                ),
            )
            args = []
        with (
            patch("src.mcp.system_tools.handle_system_command", fake),
            # Not time.sleep: that patch is process-wide and sees background threads.
            patch("src.cli.commands_agents._wait_for_task") as wait,
            patch("src.mcp.control_contour.ensure_control_contour") as start_control,
            patch("src.cli.commands_updown.start_services") as start_services,
            patch("src.providers.clients.build_litellm_provider") as build_provider,
        ):
            out = CliRunner().invoke(
                target,
                args,
                env={"SPEC_EDITOR_QUIET": "1"},
            )
        wait.assert_not_called()
        start_control.assert_not_called()
        start_services.assert_not_called()
        build_provider.assert_not_called()
    text = " ".join(out.output.split())
    assert out.exit_code != 0, out.output
    assert isinstance(out.exception, SystemExit), out.exception
    assert "No model account is set up" in text
    assert "spec-editor account setup" in text
    if pool == "login_undeclared":
        assert "login_undeclared" in text
        assert "login: x@example.com" in text
    else:
        assert "llm.models holds no record" in text
    assert "not up" not in text
    assert "contour" not in text.lower()
    assert "Traceback" not in text
    assert "ProviderNotConfiguredError" not in text
    assert "openai" not in text.lower()
    assert calls == []


def test_reengineer_pool_login_undeclared_usable_record_continues(tmp_path):
    """@verifies COM-2730.fail_on_pool_rejection

    COM-2730: once the record declares its login the pool accepts it and
    reengineer goes on past the preflight to start a worker.
    """
    project = _write_pool_project(tmp_path, "usable")
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments["command"])
        return {"status": "error", "message": "stop after the preflight"}

    with (
        patch("src.mcp.system_tools.handle_system_command", fake),
        patch("src.cli.commands_agents._wait_for_task") as wait,
    ):
        out = CliRunner().invoke(
            cli,
            ["reengineer", str(project), "-p", str(project)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
    wait.assert_not_called()
    text = " ".join(out.output.split())
    assert "No model account is set up" not in text
    assert "login_undeclared" not in text
    assert calls and calls[0] == "worker_start", (calls, out.output)


def test_pool_rejection_allows_one_usable_record(tmp_path):
    """@verifies COM-2730: a rejected record cannot block the usable account."""
    import yaml

    from src.cli.commands_agents import require_usable_model_pool

    cdir = tmp_path / "claude"
    cdir.mkdir()
    (cdir / ".credentials.json").write_text("{}", encoding="utf-8")
    (cdir / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "x@example.com"}}),
        encoding="utf-8",
    )
    (tmp_path / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "llm": {
                    "models": [
                        {
                            "account_id": "bad",
                            "provider": "claude-code",
                            "model": "opus",
                            "credentials": {"config_dir": str(tmp_path / "missing")},
                        },
                        {
                            "account_id": "good",
                            "provider": "claude-code",
                            "model": "opus",
                            "credentials": {"config_dir": str(cdir)},
                            "login": "x@example.com",
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    out = CliRunner().invoke(
        click.Command(
            "model-consumer", callback=lambda: require_usable_model_pool(str(tmp_path))
        )
    )
    assert out.exit_code == 0, out.output
    assert "rejects every record" not in out.output


def test_pool_rejection_check_failure_is_not_ignored(tmp_path):
    """@verifies COM-2730: a failed preflight cannot start a model command."""
    from src.cli.commands_agents import require_usable_model_pool

    def broken_pool(entries):
        raise ValueError("pool check failed")

    def symbol(module, name):
        return broken_pool if name == "ModelPool" else (lambda project: [object()])

    with patch("src.extensions.symbols.plugin_symbol", side_effect=symbol):
        out = CliRunner().invoke(
            click.Command(
                "model-consumer",
                callback=lambda: require_usable_model_pool(str(tmp_path)),
            )
        )
    assert out.exit_code != 0
    assert "pool check failed" in out.output


def test_reengineer_unstarted_task_removed(tmp_path):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_unstarted_task_removed

    COM-2731: a reengineer that does not start removes its queued task.
    """
    out, calls, _ = _reengineer_refused(tmp_path, {"status": "ok"})
    assert out.exit_code != 0, out.output
    assert "task removed from the queue" in " ".join(out.output.split())
    assert [c["task_id"] for c in calls if c["command"] == "cancel_task"] == ["T1"]


def test_reengineer_unstarted_task_removal_command(tmp_path, monkeypatch):
    """@verifies COM-2731: failed removal names a working CLI repair."""
    import shlex

    monkeypatch.setenv("COLUMNS", "300")
    out, _, _ = _reengineer_refused(tmp_path, {"status": "error", "message": "busy"})
    assert out.exit_code != 0, out.output
    text = " ".join(out.output.split())
    assert "task kept in the queue" in text
    repair = text.split("remove with: ", 1)[1]
    # Rich wraps long paths inside the printed command; re-join only broken tokens.
    repair = repair.replace(" -p ", " -p ").replace("\n", "")
    calls = []

    def fake(arguments, storage=None):
        calls.append(arguments)
        return {"status": "ok"}

    with patch("src.mcp.system_tools.handle_system_command", fake):
        tokens = shlex.split(repair)[1:]
        # Fix line-wrap split inside a path arg if Click wrapped at ~80 cols.
        if "-p" in tokens:
            pi = tokens.index("-p")
            if pi + 1 < len(tokens) and not Path(tokens[pi + 1]).exists():
                tokens = [*tokens[: pi + 1], str(tmp_path)]
        repaired = CliRunner().invoke(
            cli, tokens, env={"SPEC_EDITOR_QUIET": "1"}
        )
    assert repaired.exit_code == 0, repaired.output
    assert calls == [
        {
            "command": "cancel_task",
            "project_path": str(tmp_path.resolve()),
            "task_id": "T1",
        }
    ]


def _refused_start(tmp_path, refusal, started, alive, exit_after_start=()):
    """Run a reengineer whose start is refused while ``started`` says the contour runs.

    ``refusal`` is how the start is refused: ``"worker"`` -- ``worker_start``
    refuses, answering ``started`` with status error, and nothing is queued;
    ``"config"`` -- ``worker_start`` answers ``started``, then the server's own
    start check refuses the project's agents.yaml (``config/start-refused``)
    while the queued task is unclaimed, and the task is abandoned. ``alive``
    maps a contour kind to its liveness; the kinds in ``exit_after_start`` exit
    as ``worker_start`` answers, so its result still says they run. Returns the
    flattened output, the liveness checks made (kind, port and the commands
    handled before each) and every command the run handled.
    """
    from src.config.release_config_check import (
        ConfigRefusedError,
        refuse_unloadable_config,
    )
    from src.tracing import drain_op_events

    (tmp_path / "project.yaml").write_text("key: refused\n", encoding="utf-8")
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    (tmp_path / "agents.yaml").write_text("version: 1\nagents: []\n", encoding="utf-8")
    handled, checks = [], []

    def fake(arguments, storage=None):
        command = arguments["command"]
        handled.append(command)
        if command == "worker_start":
            for kind in exit_after_start:
                alive[kind] = False
            if refusal == "worker":
                return {
                    **started,
                    "status": "error",
                    "message": "execution loop cannot start",
                }
            return {**started, "status": "ok"}
        if command == "enqueue_task":
            return {"status": "ok", "task_id": "T1"}
        if command == "list_tasks":
            try:  # the server's own start check journals config/start-refused
                refuse_unloadable_config(tmp_path, process="server")
            except ConfigRefusedError:
                pass
            drain_op_events()
            return {"items": [{"id": "T1", "status": "pending"}]}
        return {"status": "ok"}

    def process_alive(path, kind, port):
        checks.append((kind, port, list(handled)))
        return alive.get(kind, False)

    with (
        patch("src.mcp.system_tools.handle_system_command", fake),
        patch("src.cli.commands_agents._process_alive", process_alive),
        patch("src.cli.commands_agents._ui_port", lambda _path: 8766),
        patch("src.cli.commands_agents.time.sleep"),
    ):
        out = CliRunner().invoke(
            cli,
            ["reengineer", str(tmp_path), "-p", str(tmp_path)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
    assert out.exit_code == 1, out.output
    text = " ".join(out.output.split())
    if refusal == "worker":
        assert "no worker can start: execution loop cannot start" in text
        assert handled == ["worker_start"]  # refused at once, nothing queued
    else:
        assert "start refused" in text and "Unsupported agents.yaml schema" in text
        assert handled[-1] == "cancel_task"  # the refused task was abandoned
    return text, checks, handled


def _still_running(text):
    """The processes a ``still running:`` line lists, or None without that line."""
    if "still running:" not in text:
        return None
    return text.split("still running:", 1)[1].split(";", 1)[0].strip()


@pytest.mark.parametrize("refusal", ["worker", "config"])
@verifies("COM-2784")
def test_failed_command_names_stop(tmp_path, refusal):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py::test_failed_command_names_stop

    COM-2732, COM-2784: after a refused start -- ``worker_start`` refuses, or
    the server refuses the project's config while the task waits -- a process
    the start result says it started is listed, with the stop command, only
    when it is alive as the notice is printed. Liveness is checked then, after
    the start answered and after every command the run handled, and is not
    taken from the start result: a started process that has exited is not
    listed, and with none alive there is no notice and no stop hint.
    """
    started = {"control_loop": "started", "control_port": 8765}

    text, checks, handled = _refused_start(tmp_path, refusal, started, {"mcp": True})
    assert _still_running(text) == "mcp (port 8765)"
    assert "spec-editor agents stop --services" in text
    assert [(kind, port) for kind, port, _ in checks] == [("mcp", 8765)]
    assert all(before == handled for _, _, before in checks)  # checked at print time

    text, checks, _ = _refused_start(
        tmp_path, refusal, started, {"mcp": True}, exit_after_start=("mcp",)
    )
    assert [kind for kind, _, _ in checks] == ["mcp"]
    assert "still running" not in text
    assert "agents stop --services" not in text


@pytest.mark.parametrize("refusal", ["worker", "config"])
@verifies("COM-2784")
def test_failed_command_found_contour_names_stop(tmp_path, refusal):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py::test_failed_command_found_contour_names_stop

    COM-2732, COM-2784: after a refused start whose result says the whole
    contour was found running, only the processes alive when the notice is
    printed are listed, with the stop command; those that exited since the
    start answered are not, and with none alive there is no still running line
    and no stop hint.
    """
    started = {
        "control_loop": "running",
        "control_port": 8765,
        "execution_loop": "running",
        "web_interface": "running",
    }
    every = {"mcp": True, "loop": True, "ui": True}

    text, checks, handled = _refused_start(tmp_path, refusal, started, dict(every))
    assert _still_running(text) == "mcp (port 8765), loop, ui (port 8766)"
    assert "spec-editor agents stop --services" in text
    assert sorted((kind, port) for kind, port, _ in checks) == [
        ("loop", None),
        ("mcp", 8765),
        ("ui", 8766),
    ]
    assert all(before == handled for _, _, before in checks)  # checked at print time

    text, _, _ = _refused_start(
        tmp_path, refusal, started, dict(every), exit_after_start=("loop", "ui")
    )
    assert _still_running(text) == "mcp (port 8765)"
    assert "spec-editor agents stop --services" in text

    text, checks, _ = _refused_start(
        tmp_path, refusal, started, dict(every), exit_after_start=("mcp", "loop", "ui")
    )
    assert len(checks) == 3  # each exited process was checked, none listed
    assert "still running" not in text
    assert "agents stop --services" not in text


@pytest.mark.parametrize(
    "agents",
    [
        {},
        {"analyst": {"role": "analyst", "skills": ["spec_editor"]}},
        {"analyst": {"role": "analyst", "skills": ["reengineer"]}},
        {"reengineer": {"role": "reengineer", "skills": []}},
        {"reengineer": {"role": "reengineer", "skills": "reengineer"}},
    ],
    ids=["empty", "missing", "wrong-role", "missing-skill", "invalid-skills"],
)
@verifies("COM-1704")
def test_reengineer_missing_agent_preflight(tmp_path, monkeypatch, agents):
    """Without an agent of the reengineer skill it exits 1 before queueing."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    (tmp_path / "agents.yaml").write_text(
        json.dumps({"version": 2, "agents": agents}),
        encoding="utf-8",
    )
    with patch("src.mcp.system_tools.handle_system_command") as handle:
        out = CliRunner().invoke(cli, ["reengineer"], env={"SPEC_EDITOR_QUIET": "1"})
    assert out.exit_code == 1
    assert "agents.yaml" in out.output and "spec-editor init" in out.output
    assert "reengineer" in out.output
    assert not handle.called


def _skill_parent_listing(project, allowed_parents=None):
    """The reengineer skill text built for ``project`` on the waterfall
    methodology, and its ``{qualified type: allowed parents}`` listing."""
    import yaml

    from src.config._data_path import data_path
    from src.config.methodology import MethodologyManager
    from src.delegation.skill_catalog_service import load_skill_prompts

    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack is not installed")
    raw = yaml.safe_load(wf.read_text(encoding="utf-8"))
    raw["requirement_form"]["allowed_parents"].update(allowed_parents or {})
    (project / "methodology.yaml").write_text(
        yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    prompt = load_skill_prompts(project, names=["reengineer"])["reengineer"]
    listing = dict(
        line[2:].split(": parent types ", 1)
        for line in prompt.splitlines()
        if line.startswith("- ") and ": parent types " in line
    )
    return prompt, listing


@verifies("COM-2746", note="api_endpoint lists exactly the methodology's parent types.")
def test_skill_parent_types_from_methodology(tmp_path):
    """"""
    prompt, listing = _skill_parent_listing(tmp_path)

    assert listing["implementation.api_endpoint"] == "implementation.code_artifact"
    assert "{{" not in prompt
    instruction = " ".join(prompt.split())
    assert (
        "Every api_endpoint MUST get a parent or a link: set its parent to one "
        "of its allowed parent types (listed below), or link it to the module "
        "via `implements`" in instruction
    )


@verifies(
    "COM-2746",
    note="every written type names its parents, as the methodology has them.",
)
def test_skill_parent_types_every_written_type(tmp_path):
    """"""
    _, listing = _skill_parent_listing(tmp_path)

    written = {
        "modules.module": "modules.module",
        "modules.component": "modules.module",
        "data_entities.entity": "none (set no parent)",
        "data_entities.field": "data_entities.entity",
        "implementation.build_artifact": "none (set no parent)",
        "implementation.code_artifact": "modules.module, modules.component",
        "implementation.api_endpoint": "implementation.code_artifact",
        "user_interface.screen": "user_interface.section",
        "user_scenarios.detailed_scenario": "user_scenarios.high_level_scenario",
        "user_scenarios.step": "user_scenarios.detailed_scenario",
    }
    assert {name: listing.get(name) for name in written} == written

    _, changed = _skill_parent_listing(
        tmp_path,
        {
            "implementation.api_endpoint": ["modules.module", "modules.component"],
            "data_entities.field": [],
            "user_interface.screen": ["user_interface.screen"],
        },
    )
    assert changed == {
        **listing,
        "implementation.api_endpoint": "modules.module, modules.component",
        "data_entities.field": "none (set no parent)",
        "user_interface.screen": "user_interface.screen",
    }


#: The endpoints of the fixture code, and the model above them: (id, aspect,
#: element type, parent).
_ENDPOINT_IDS = ("API-001", "API-002")
_ENDPOINT_OWNERS = (
    ("MOD-901", "modules", "module", ""),
    ("ART-901", "implementation", "code_artifact", "MOD-901"),
)


def _reengineer_run(project, monkeypatch, one_pass):
    """Run the reengineer over a fixture with two API endpoints.

    ``one_pass(number, write)`` stands for the model's pass: ``write`` is the
    worker's own ``write_element`` tool, as a function-calling model calls it.
    Returns the task result and the task message each pass received.
    """
    import asyncio
    import shutil

    from src.config._data_path import data_path
    from src.extensions.symbols import PluginUnavailableError, plugin_symbol
    from src.providers.fake_provider import FakeEchoProvider

    try:
        worker_class = plugin_symbol("persistent_agent", "AgentWorker")
        task_class = plugin_symbol("task_queue", "Task")
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)

    shutil.copy(SAMPLE_METHODOLOGY_PATH, project / "methodology.yaml")
    (project / "local.yaml").write_text(
        "llm:\n  provider: fake\n  model: echo\ncode:\n  snapshot_runs: false\n",
        encoding="utf-8",
    )
    code = project / "code"
    code.mkdir()
    (code / "routes.py").write_text(
        '@app.get("/a")\ndef a(): ...\n\n\n@app.post("/b")\ndef b(): ...\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        worker_class,
        "_make_reasoning_provider",
        staticmethod(lambda **kwargs: FakeEchoProvider()),
    )
    worker = worker_class("reengineer", project)
    worker._memory = None
    messages: list[str] = []

    async def write(element_id, aspect, element_type, parent):
        answer = await worker._tool_write_element(
            id=element_id,
            aspect=aspect,
            element_type=element_type,
            title=f"Element {element_id}",
            content=f"{element_type} {element_id} of routes.py",
            parent=parent,
            provenance_source="routes.py:1",
        )
        assert answer.get("ok"), answer

    async def ask(message, **kwargs):
        messages.append(message)
        await one_pass(len(messages), write)
        return "done"

    worker.ask = ask
    task = task_class(
        task_id="re-1", role="reengineer", payload={"code_dir": str(code)}
    )
    return asyncio.run(worker._handle_reengineer(task)), messages


async def _write_endpoints(write, parent):
    for element_id in _ENDPOINT_IDS:
        await write(element_id, "implementation", "api_endpoint", parent)


def _strict_findings(project):
    """Every error and warning of strict validation over the whole project."""
    from src.config.methodology import load_methodology
    from src.mcp.validator import validate
    from src.storage.filesystem import shared_storage

    report = validate(
        shared_storage(project),
        load_methodology(project / "methodology.yaml"),
        fix=False,
    )
    return [*report.errors, *report.warnings]


def _parent_type_errors(project):
    return sorted(
        f.element_id
        for f in _strict_findings(project)
        if "parent_type_not_allowed" in f.message
    )


@verifies("COM-2747", note="a run over API endpoints ends without a disallowed parent.")
def test_reengineer_no_parent_type_error(tmp_path, monkeypatch):
    """"""
    seen: list[list[str]] = []

    async def one_pass(number, write):
        if number == 1:
            for owner in _ENDPOINT_OWNERS:
                await write(*owner)
            await _write_endpoints(write, "MOD-901")  # a parent not allowed
        else:
            seen.append(_parent_type_errors(tmp_path))
            await _write_endpoints(write, "ART-901")

    result, messages = _reengineer_run(tmp_path, monkeypatch, one_pass)

    # Strict validation did report both endpoints after the first pass.
    assert seen == [list(_ENDPOINT_IDS)]
    for element_id in _ENDPOINT_IDS:
        assert f"{element_id}: parent_type_not_allowed" in messages[1]
    assert _parent_type_errors(tmp_path) == []
    from src.agents.reengineer_coverage import (
        validate_reengineer_pass as validate_pass,
    )
    from src.config.methodology import load_methodology
    from src.storage.filesystem import shared_storage

    errors = validate_pass(
        shared_storage(tmp_path),
        load_methodology(tmp_path / "methodology.yaml"),
        {*_ENDPOINT_IDS, "MOD-901", "ART-901"},
    )
    assert [e for e in errors if "parent_type_not_allowed" in e] == []
    assert result.status == "ok", (result.payload, errors)


@pytest.mark.parametrize("scenario", ["clean", "fixed", "never_fixed", "cut_pass"])
@verifies(
    "COM-2747", note="errors are the next pass's task; complete only without them."
)
def test_reengineer_validation_errors_next_pass(tmp_path, monkeypatch, scenario):
    """"""

    async def one_pass(number, write):
        if number == 1:
            for owner in _ENDPOINT_OWNERS:
                await write(*owner)
            await _write_endpoints(
                write, "ART-901" if scenario == "clean" else "MOD-901"
            )
        elif scenario == "cut_pass" and number == 2:
            raise TimeoutError("CLI timed out after 1800s")
        elif scenario != "never_fixed":
            await _write_endpoints(write, "ART-901")

    result, messages = _reengineer_run(tmp_path, monkeypatch, one_pass)

    header = "Strict validation of the elements this run wrote reports"
    if scenario == "clean":
        assert result.status == "ok", result.payload
        assert len(messages) == 1
        assert "validation_errors" not in result.payload
        return
    # Every pass that follows a failed validation receives its errors.
    for message in messages[1:]:
        assert header in message
        assert "API-001: parent_type_not_allowed" in message
        assert "API-002: parent_type_not_allowed" in message
    if scenario == "never_fixed":
        assert len(messages) > 1
        assert result.status == "partial", result.payload
        assert result.payload["validation_errors"] >= len(_ENDPOINT_IDS)
        assert _parent_type_errors(tmp_path) == list(_ENDPOINT_IDS)
    else:
        assert len(messages) == (3 if scenario == "cut_pass" else 2)
        assert result.status == "ok", result.payload
        assert "validation_errors" not in result.payload
        assert _parent_type_errors(tmp_path) == []


@verifies("COM-2781")
def test_reengineer_help_names_scope():
    """COM-2781.describe_reengineer_scope: help describes the existing disk scope."""
    out = CliRunner().invoke(cli, ["reengineer", "--help"])
    assert out.exit_code == 0, out.output
    help_text = " ".join(out.output.split())
    assert "project folder CODE_DIR on disk (default: the current folder)" in help_text
    assert "including files not tracked by git" in help_text
    assert "Skipped folders:" in help_text
    for folder in (
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "__pycache__",
        "node_modules",
        "venv",
    ):
        assert folder in help_text


@verifies("COM-2781")
@pytest.mark.parametrize("as_json", [False, True])
def test_reengineer_start_line_untracked(tmp_path, as_json):
    """COM-2781.describe_reengineer_scope: count only files in the unchanged scope."""
    import subprocess

    from src.ui.adapters.standalone import StandaloneAdapter

    code = tmp_path / "code with spaces"
    code.mkdir()
    (code / "tracked.py").write_text("pass\n", encoding="utf-8")
    (code / ".github" / "workflows").mkdir(parents=True)
    (code / ".github" / "workflows" / "ci.yml").write_text(
        "jobs: {}\n", encoding="utf-8"
    )
    (code / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
    subprocess.run(["git", "init", str(code)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(code), "add", "tracked.py", ".github", ".gitignore"],
        check=True,
        capture_output=True,
    )
    # Git-ignored files are still on disk and are not tracked by git.
    (code / "ignored.py").write_text("pass\n", encoding="utf-8")
    (code / "src").mkdir()
    (code / "src" / "draft\nfile.py").write_text("pass\n", encoding="utf-8")
    for folder in (
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "__pycache__",
        "node_modules",
        "venv",
    ):
        skipped = code / "src" / folder
        skipped.mkdir()
        (skipped / "excluded.py").write_text("pass\n", encoding="utf-8")
    expected = {
        "tracked.py",
        ".github/workflows/ci.yml",
        "ignored.py",
        "src/draft\nfile.py",
    }
    assert {str(file) for file in StandaloneAdapter().walk_directory(code)} == expected

    out, calls = _reengineer(
        [{"id": "T1", "status": "done"}],
        tmp_path,
        extra=("--json",) if as_json else (),
        code_dir=code,
    )
    assert out.exit_code == 0, out.output
    line = f"Reading project folder {code.resolve()}: 4 files, 2 untracked."
    stream = out.stderr if as_json else out.stdout
    assert stream.splitlines()[0] == line
    assert out.output.count(line) == 1
    queued = next(call for call in calls if call["command"] == "enqueue_task")
    assert queued["payload"]["code_dir"] == str(code.resolve())
    assert {str(file) for file in StandaloneAdapter().walk_directory(code)} == expected
    if as_json:
        assert json.loads(out.stdout)["status"] == "ok"


#: The end reason of a run that stopped on connectivity, and its threshold.
_CONNECTIVITY_END = (
    "connectivity: no progress, connectivity index 0.3333 below threshold 0.9"
)


def _partial_hint(tmp_path, deep, connectivity=False, in_folder=False):
    """Run a partial reengineer; return the hinted argv and the code dir.

    ``connectivity`` ends the run on connectivity at threshold 0.9;
    ``in_folder`` models the project folder itself.
    """
    code = tmp_path if in_folder else tmp_path / "code dir"
    code.mkdir(exist_ok=True)
    item = {"id": "T1", "status": "partial", "reason": "short"}
    if connectivity:
        item = {"id": "T1", "status": "partial", "end_reason": _CONNECTIVITY_END}
    out, _ = _reengineer(
        [item],
        tmp_path,
        extra=(
            *(("--deep",) if deep else ()),
            *(("--ci", "0.9") if connectivity else ()),
            "--json",
        ),
        code_dir=code,
    )
    assert out.exit_code == 2, out.output
    outcome = json.loads(out.stdout)
    assert outcome["message"].endswith(f"; next: {outcome['next']}")
    return shlex.split(outcome["next"]), code


def _core_hint(tmp_path, deep, connectivity, in_folder):
    """As ``_partial_hint``, on the core route: coverage or connectivity falls short."""
    import shutil

    from src.config._data_path import data_path

    code = tmp_path if in_folder else tmp_path / "code dir"
    # the scripted model credits GET /a only: GET /b leaves coverage short
    for name in ("a",) if connectivity else ("a", "b"):
        (code / "src/billing").mkdir(parents=True, exist_ok=True)
        (code / f"src/billing/{name}.py").write_text(
            f"@router.get('/{name}')\ndef {name}():\n    pass\n", encoding="utf-8"
        )
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    seed_ci_fixture(tmp_path, code)
    # --deep adds the behaviour phase, which the fixture has nothing for
    flags = ("--phases", "api", "--ci", "0.9", *(("--deep",) if deep else ()))
    out, result, _ = core_ci_reengineer(tmp_path, code, flags)
    assert out.exit_code == 2, out.output
    ended = result["end_reason"].startswith("connectivity:")
    assert ended is connectivity, result
    return shlex.split(result["next"]), code


@pytest.mark.parametrize("in_folder", [True, False])
@pytest.mark.parametrize("connectivity", [False, True])
@pytest.mark.parametrize("deep", [False, True])
@pytest.mark.parametrize("hint", [_partial_hint, _core_hint])
@verifies("COM-2294", note="every hint names a command and options the CLI has.")
def test_reengineer_hint_valid_command(
    tmp_path, monkeypatch, hint, deep, connectivity, in_folder
):
    """Both routes, deep and not, ended short or on connectivity, short and long form."""
    monkeypatch.chdir(tmp_path)
    argv, code = hint(tmp_path, deep, connectivity, in_folder)
    assert argv[:2] == ["spec-editor", "reengineer"]
    target = [str(code), "-p", str(tmp_path)]
    if connectivity:
        assert argv[2:] == ["--ci", "0.9", *([] if in_folder else target)]
    else:
        assert argv[2:] == [
            *([] if deep else ["--deep"]),
            *([] if in_folder else target),
        ]
    command = cli.commands["reengineer"]
    with command.make_context("reengineer", argv[2:]) as ctx:
        assert Path(ctx.params["code_dir"]).resolve() == code.resolve()
        assert Path(ctx.params["path"]).resolve() == tmp_path.resolve()
        assert ctx.params["deep"] is (not deep and not connectivity)
        assert ctx.params["ci"] == (0.9 if connectivity else None)


@pytest.mark.parametrize(
    ("connectivity", "in_folder"), [(False, False), (True, True), (True, False)]
)
@verifies("COM-2294", note="running the hinted command queues the next pass.")
def test_reengineer_hint_starts_next_pass(
    tmp_path, monkeypatch, connectivity, in_folder
):
    """Deep after a short run; to the threshold of the run after a connectivity end."""
    monkeypatch.chdir(tmp_path)
    argv, code = _partial_hint(tmp_path, False, connectivity, in_folder)
    assert ("--deep" in argv) is (not connectivity)
    out, calls = _reengineer([{"id": "T1", "status": "done"}], tmp_path, argv=argv[1:])
    assert out.exit_code == 0, out.output
    queued = next(c for c in calls if c["command"] == "enqueue_task")
    assert queued["project_path"] == str(tmp_path.resolve())
    assert queued["payload"]["deep"] is (not connectivity)
    assert queued["payload"]["code_dir"] == str(code.resolve())
    if connectivity:
        assert queued["payload"]["ci_threshold"] == 0.9


@verifies("COM-2784")
def test_refused_start_lists_only_live_processes(tmp_path, monkeypatch):
    """

    The start result says every process runs. The refusal output lists only
    those alive when the notice is printed, checked on real ports and the real
    loop registry; with none alive there is no notice and no stop hint.
    """
    import socket
    import subprocess
    import sys

    from src.extensions.symbols import PluginUnavailableError, plugin_symbol

    try:
        register = plugin_symbol("delivery.loop_topology", "register_execution_loop")
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "loop-state"))

    def listener():
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        return server

    mcp, ui = listener(), listener()
    mcp_port, ui_port = mcp.getsockname()[1], ui.getsockname()[1]
    monkeypatch.setattr("src.cli.commands_agents._ui_port", lambda _path: ui_port)
    started = {
        "status": "ok",
        "control_loop": "running",
        "control_port": mcp_port,
        "execution_loop": "running",
        "web_interface": "running",
    }
    loop = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    def refused():
        out, _, _ = _reengineer_refused(tmp_path, {"status": "ok"}, started)
        assert out.exit_code == 1, out.output
        text = " ".join(out.output.split())
        assert "start refused" in text
        return text

    try:
        register(tmp_path, pid=loop.pid)
        assert (
            f"still running: mcp (port {mcp_port}), loop, ui (port {ui_port});"
            in refused()
        )

        ui.close()
        text = refused()
        assert f"still running: mcp (port {mcp_port}), loop;" in text
        assert "agents stop --services" in text

        loop.kill()  # not waited for: an exited, unreaped process is not alive
        assert f"still running: mcp (port {mcp_port});" in refused()

        mcp.close()
        text = refused()
        assert "still running" not in text
        assert "agents stop --services" not in text
    finally:
        mcp.close()
        ui.close()
        loop.kill()
        loop.wait()


@verifies(
    "COM-2784", note="a process that exits while the result prints is not listed."
)
def test_refused_start_lists_only_live_processes_at_print_time(tmp_path):
    """"""
    alive = {"mcp": True}
    started = {"status": "ok", "control_loop": "running", "control_port": 8765}

    def summary(path, task):
        alive["mcp"] = False
        return []

    with (
        patch("src.cli.commands_agents._summary_lines", summary),
        patch(
            "src.cli.commands_agents._process_alive",
            lambda path, kind, port: alive[kind],
        ),
    ):
        out, _ = _reengineer(
            [{"id": "T1", "status": "partial", "reason": "short"}],
            tmp_path,
            start_result=started,
        )
    assert out.exit_code == 2, out.output
    assert "still running" not in out.output


#: Words that follow "spec-editor" in running text without naming a command.
_PROSE_WORDS = frozenset(
    [
        "CLI",
        "Generated",
        "Implementation",
        "MCP",
        "agent",
        "at",
        "binary",
        "cannot",
        "change",
        "coder",
        "events",
        "extension",
        "identity",
        "interface",
        "is",
        "lifecycle",
        "on",
        "preserved-base",
        "project",
        "projects",
        "release",
        "runner",
        "server",
        "snapshot",
        "tool",
        "version",
        "in",
    ]
)
#: One sample value per placeholder an f-string or a hint leaves open.
_SAMPLE = "sample"
_SUGGESTION = re.compile(r"(?<![\w./~-])spec-editor[ \t]+(?=[A-Za-z{\[<-])")
#: Where the command ends and the sentence goes on.
_COMMAND_END = re.compile(
    r"""[`;,()→—]|'(?=[.\s]|$)|(?<=[\w\]}>])\.(?=\s|$)| \[(?!/|-)|\[/"""
    r"| (?:first|to|for|then|once|and|was|lists|shows|completed|stopped"
    r"|started|in progress|exited|answered)\b(?!-)"
)


def _python_strings(source):
    """The string literals of a module (docstrings excluded), f-string fields sampled."""
    tree = ast.parse(source)
    skipped = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skipped.add(id(node.value))
        if isinstance(node, ast.JoinedStr):
            skipped.update(id(part) for part in node.values)
        # "... --account " + account_id: the appended value is a placeholder too.
        if (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Add)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, str)
        ):
            skipped.add(id(node.left))
            yield node.left.value + "{value}"
    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.JoinedStr):
            yield "".join(
                part.value
                if isinstance(part, ast.Constant)
                # an optional flag such as {flag} is sampled with the flag set
                else " --deep"
                if ast.unparse(part.value) == "flag"
                else "{value}"
                for part in node.values
            )


def _script_strings(source):
    """The strings of a TypeScript or Rust module, comments and tests excluded."""
    for line in source.split("#[cfg(test)]")[0].splitlines():
        if not line.lstrip().startswith(("//", "*", "/*")):
            yield from re.findall(r"""["'`]([^"'`]*spec-editor [^"'`]*)""", line)


def _suggestions(text):
    """Each command suggested in ``text``, cut where the command ends."""
    for found in _SUGGESTION.finditer(text):
        rest = text[found.end() :].split("\n")[0]
        words = _COMMAND_END.split(rest)[0].split()
        # a placeholder in the command's own place suggests no particular command
        # a capitalised word is prose (a product or section name): commands are lower case
        if (
            words
            and not words[0].startswith("{")
            and not words[0][:1].isupper()
            and words[0].rstrip(":") not in _PROSE_WORDS
        ):
            command = " ".join(words)
            if command.count("]") > command.count("["):
                command = command.rstrip("]")  # the bracket around a menu hint
            yield "spec-editor " + command


def _parse_command(argv):
    """Parse ``argv`` through the CLI tree without running any command."""
    command, name, context = cli, "spec-editor", None
    while True:
        try:
            context = command.make_context(name, list(argv), parent=context)
        except click.exceptions.NoArgsIsHelpError:
            return  # a group named on its own answers with its help
        if not isinstance(command, click.Group):
            return
        argv = [*getattr(context, "_protected_args", []), *context.args]
        if not argv:
            return
        name, command, argv = command.resolve_command(context, argv)


@verifies(
    "COM-2783",
    note="check_suggested_commands: every suggested command parses as written.",
)
def test_every_suggested_command_parses(tmp_path, monkeypatch):
    """

    Every ``spec-editor ...`` suggestion in the strings of the product modules
    (core, plugins, extensions) is accepted by the CLI as written, with sample
    values for its placeholders: no unknown command, option or argument.
    """
    import src.tracing as tracing

    root = Path(__file__).resolve().parents[2]
    skipped = {"tests", "test", "node_modules", "build", "dist", "out", "target", "e2e"}
    found = {}
    for pattern in (
        "src/**/*",
        "plugins/*/src/**/*",
        "plugins/*/crates/**/*",
        "packages/*/src/**/*",
    ):
        for module in root.glob(pattern):
            relative = module.relative_to(root)
            if skipped & set(relative.parts) or ".test." in module.name:
                continue
            if module.suffix == ".py":
                strings = _python_strings
            elif module.suffix in (".ts", ".tsx", ".rs"):
                strings = _script_strings
            else:
                continue
            for text in strings(module.read_text(encoding="utf-8")):
                for suggestion in _suggestions(text):
                    found.setdefault(suggestion, str(relative))
    for expected in ("agents cancel ", "agents stop --services", "reengineer --deep "):
        assert any(c.startswith(f"spec-editor {expected}") for c in found), found

    # Sample paths exist, so options that require an existing path accept them.
    monkeypatch.chdir(tmp_path)
    (tmp_path / _SAMPLE).mkdir()
    refused = []
    for suggestion, module in sorted(found.items()):
        # "[--client NAME | --all]" offers alternatives: parse the first.
        sampled = re.sub(r"\[(-[^\]|]*)(?:\|[^\]]*)?\]", r"\1", suggestion)
        # --ci takes a number, written as N or as a formatted value
        sampled = re.sub(r"(--ci )(?:N\b|\{[^{}]*\})", r"\g<1>0.5", sampled)
        sampled = re.sub(r"^(spec-editor ops )\{[^{}]*\}", r"\g<1>stats", sampled)
        sampled = re.sub(r"\{[^{}]*\}|<[^<>]*>", _SAMPLE, sampled)
        sampled = re.sub(r"\b(?:ALIAS|RUN_ID|PID)\b", "1", sampled)
        sampled = re.sub(r"\bNAME\b", "codex", sampled)  # an agent client name
        sampled = re.sub(r"\bFILE\b", _SAMPLE, sampled).rstrip(":.")
        # -p binds the process to its project once: each command starts unbound
        monkeypatch.setattr(tracing, "_process_project", None)
        try:
            _parse_command(shlex.split(sampled)[1:])
        except click.exceptions.Exit:
            continue  # "--help" parsed and answered
        except (click.ClickException, ValueError) as exc:
            refused.append(f"{module}: {suggestion!r}: {exc}")
    assert not refused, "\n".join(refused)


@pytest.mark.parametrize(
    "command",
    [
        ["reengineer"],
        ["agents", "start"],
        ["agents", "restart"],
        ["element", "deprecate", "--text", "x"],
        ["methodology", "generate", "--domain", "x"],
    ],
)
@verifies("COM-2730")
def test_empty_pool_ends_at_once(command, tmp_path):
    """

    With no llm.models record every command that needs a model fails at once,
    names spec-editor account setup and prints no traceback.
    """
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    args = [*command, "-p", str(tmp_path)]
    if command == ["reengineer"]:
        args.insert(1, str(tmp_path))
    with (
        patch("src.mcp.system_tools.handle_system_command") as system,
        patch("src.cli.commands_agents._wait_for_task") as wait,
        patch("src.mcp.control_contour.ensure_control_contour") as start_control,
        patch("src.config.settings.create_provider") as build,
        patch("src.llm.gateway.role_provider") as route,
        patch("src.llm.gateway.agent_provider") as agent,
    ):
        out = CliRunner().invoke(cli, args, env={"SPEC_EDITOR_QUIET": "1"})
    for untouched in (system, wait, start_control, build, route, agent):
        untouched.assert_not_called()
    assert out.exit_code == 1, out.output
    assert isinstance(out.exception, SystemExit), out.exception
    text = " ".join(out.output.split())
    assert "No model account is set up" in text
    assert "spec-editor account setup" in text
    assert "Traceback" not in text and "not up" not in text
    assert not (tmp_path / "aspects" / "sources").exists()


@verifies("COM-2730", "COM-2873")
def test_empty_pool_ends_at_once_analyse_now(tmp_path):
    """Analysis now needs a model: the source is added, the analysis refused."""
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    args = ["source", "add", "-t", "x", "--analyse-now", "-p", str(tmp_path)]
    with patch("src.llm.gateway.role_provider") as route:
        out = CliRunner().invoke(cli, args, env={"SPEC_EDITOR_QUIET": "1"})
    route.assert_not_called()
    assert out.exit_code == 1, out.output
    assert "No model account is set up" in " ".join(out.output.split())
    assert list((tmp_path / "aspects" / "sources").rglob("*.md"))


@verifies("COM-2784")
def test_reengineer_mcp_refusal_names_stop_without_processes(tmp_path, monkeypatch):
    """

    The start result says every process runs, but none is alive: the wait
    refused because the MCP server did not answer prints no still running line,
    and its reason still names the stop command.
    """
    import socket

    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]  # nothing listens once it is closed
    monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", str(port))
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "loop-state"))
    monkeypatch.setattr("src.cli.commands_agents._START_BOUND_SECONDS", -1.0)
    monkeypatch.setattr("src.cli.commands_agents._ui_port", lambda _path: port)
    started = {
        "status": "ok",
        "control_loop": "started",
        "control_port": port,
        "execution_loop": "started",
        "web_interface": "started",
    }

    out, _ = _reengineer(
        [{"id": "T1", "status": "pending"}],
        tmp_path,
        start_result=started,
        extra=("--json",),
    )

    assert out.exit_code == 1, out.output
    outcome = json.loads(out.stdout.strip().splitlines()[-1])
    stop = f"spec-editor agents stop --services -p {shlex.quote(str(tmp_path))}"
    assert (
        f"the project's MCP server did not answer on http://127.0.0.1:{port}/mcp; "
        f"stop with: {stop}"
    ) in outcome["message"]
    assert "notice" not in outcome and "started" not in outcome
    assert "still running" not in out.output


@verifies("COM-2809")
def test_reengineer_mcp_never_answers(tmp_path, monkeypatch):
    """

    A server that does not answer within the start bound: nothing is queued,
    the command fails, and the output names the URL and the stop command.
    """
    import socket

    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]  # nothing listens once it is closed
    monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", str(port))
    monkeypatch.setattr("src.cli.commands_agents._START_BOUND_SECONDS", 0.2)

    out, calls = _reengineer([], tmp_path, extra=("--json",))

    assert out.exit_code == 1, out.output
    assert [c["command"] for c in calls] == ["worker_start"]  # nothing queued
    outcome = json.loads(out.stdout.strip().splitlines()[-1])
    assert outcome["status"] == "error"
    stop = f"spec-editor agents stop --services -p {shlex.quote(str(tmp_path))}"
    assert outcome["message"] == (
        f"the project's MCP server did not answer on http://127.0.0.1:{port}/mcp; "
        f"stop with: {stop}"
    )


@verifies("COM-2809.wait_for_project_mcp", "COM-2809")
def test_reengineer_waits_for_mcp_server(bound_project, monkeypatch):
    """

    The server starts listening 10 s after ``worker_start`` returns: the task is
    queued only after it answers, and the agent's first tool call succeeds.
    """
    from tests.cli.test_reengineer_mcp_wait import run_with_late_server

    run_with_late_server(bound_project, monkeypatch)


def _start_outside_project(tmp_path, monkeypatch):
    """Start the run outside the project folder: the continue command stays long."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)


@verifies("COM-2821")
def test_reengineer_closing_order(tmp_path, monkeypatch):
    """@implements python -m pytest -q tests/cli/test_agents_cli.py -k reengineer_closing_order"""
    from src.mcp.metrics import MetricsReport

    _installed_plugins(monkeypatch, "worker_start")  # the runtime only
    _start_outside_project(tmp_path, monkeypatch)
    report = MetricsReport(
        total_elements=12,
        total_relationships=9,
        cross_aspect_relationships=6,
        connectivity_index=0.5,
        orphan_elements=3,
    )
    monkeypatch.setattr("src.mcp.metrics.compute_metrics", lambda storage: report)
    done = {"id": "T1", "status": "done"}
    started = {"status": "ok", "control_loop": "started", "control_port": 8764}
    out, _ = _reengineer([done], tmp_path, start_result=started)
    assert out.exit_code == 0, out.output

    ordered = (
        "project UI:",
        "still running:",
        "elements: 12",
        "links: 9",
        "links to other aspects: 6",
        "connectivity index: 0.50 (threshold 0.7, not reached)",
        "elements without any link: 3",
        "A repeated run can improve these measures",
        "continue to the threshold: spec-editor reengineer --ci 0.7 ",
        "run again: spec-editor reengineer ",
        "spec-editor reengineer --deep ",
        "spec-editor reengineer --phases ",
        "https://spec-editor.com",
    )
    # the result JSON printed first repeats the notice: search the lines after it
    tail = out.output[out.output.index("project UI:") :]
    positions = [tail.index(text) for text in ordered]
    assert positions == sorted(positions), out.output
    last = out.output.rstrip().splitlines()[-1]
    assert last == "Commercial coding: https://spec-editor.com"
    closing = out.output[out.output.index("model measures:") :]
    assert closing.count("https://spec-editor.com") == 1
    assert not any(price in closing for price in ("$", "€", "price", "/month"))

    for status, extra in (("done", ("--json",)), ("partial", ()), ("failed", ())):
        out, _ = _reengineer([{"id": "T1", "status": status}], tmp_path, extra=extra)
        assert "https://spec-editor.com" not in out.output, out.output


@verifies("COM-2821.print_reengineer_closing", "COM-2821")
def test_reengineer_closing_threshold(tmp_path, monkeypatch):
    """The index against the threshold, --ci first in the offer, the continue command below it, and the closing of a run short of it (E4)."""
    from src.mcp.metrics import MetricsReport

    _installed_plugins(monkeypatch, "worker_start")
    _start_outside_project(tmp_path, monkeypatch)
    report = MetricsReport(
        total_elements=10, cross_aspect_relationships=5, connectivity_index=0.5
    )
    monkeypatch.setattr("src.mcp.metrics.compute_metrics", lambda storage: report)
    target = f"{shlex.quote(str(tmp_path.resolve()))} -p {shlex.quote(str(tmp_path))}"

    def closing(item, *flags):
        out, calls = _reengineer([item], tmp_path, extra=flags)
        queued = next(c for c in calls if c["command"] == "enqueue_task")
        return out, out.output[out.output.index("model measures:") :], queued

    # reached, no orphan: --ci first, offered above the threshold; no continue command
    out, text, queued = closing({"id": "T1", "status": "done"}, "--ci", "0.4")
    assert out.exit_code == 0, out.output
    assert queued["payload"]["ci_threshold"] == 0.4
    assert "connectivity index: 0.50 (threshold 0.4, reached)" in text
    assert "elements without any link: 0" in text
    offer = text[text.index("A repeated run") :].splitlines()
    assert offer[1] == (
        f"  raise connectivity: spec-editor reengineer --ci N {target} (N above 0.4)"
    )
    assert "continue to the threshold" not in text
    assert [line.split(":")[0] for line in offer[2:]] == [
        "  run again",
        "  scan deeper",
        "  redo a weak part",
        "Commercial coding",
    ]

    # a run that ended short of the threshold closes too, with the continue command
    ended = "connectivity: no progress, connectivity index 0.5 below threshold 0.9"
    out, text, _ = closing(
        {"id": "T1", "status": "partial", "end_reason": ended, "reason": ended},
        "--min-connectivity",
        "0.9",
    )
    assert out.exit_code == 2, out.output
    assert "connectivity index: 0.50 (threshold 0.9, not reached)" in text
    offer = text[text.index("A repeated run") :].splitlines()
    assert offer[1] == (
        f"  continue to the threshold: spec-editor reengineer --ci 0.9 {target}"
    )
    assert (
        text.rstrip().splitlines()[-1] == "Commercial coding: https://spec-editor.com"
    )


def _connectivity_run(tmp_path, make_analyst, threshold, max_passes=10):
    """One core-only reengineer run of a one-route fixture under ``threshold``;
    ``make_analyst(storage)`` gives the scripted analyst."""
    import asyncio
    import shutil

    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.storage.filesystem import FilesystemStorage

    repo = Path(__file__).resolve().parents[2]
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        tmp_path / "methodology.yaml",
    )
    code = tmp_path / "code"
    code.mkdir()
    (code / "api.py").write_text(
        '@app.get("/buy")\ndef buy():\n    return 1\n', encoding="utf-8"
    )
    storage = FilesystemStorage(tmp_path)
    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage,
                load_methodology(tmp_path / "methodology.yaml"),
                code,
                make_analyst(storage),
                str(tmp_path),
                max_passes=max_passes,
                ci_threshold=threshold,
            )
        )
    return storage, result


def _phase_of(context) -> str:
    return context["source_text"].split("Model this code. Phase ")[1].split(":")[0]


async def _model_shop(name, context):
    """Pass 1 models the module and its endpoint, unlinked; later passes add nothing."""
    if _phase_of(context) == "connectivity":
        return {"elements": []}
    return {
        "elements": [
            {
                "aspect": "modules",
                "element_type": "module",
                "title": "Shop",
                "content": "Shop",
            },
            {
                "aspect": "implementation",
                "element_type": "api_endpoint",
                "title": "/buy",
                "content": "GET /buy",
                "provenance_source": "api.py:1",
            },
        ]
    }


@verifies("COM-2656", note="A1, A3 and E2 of the connectivity stop rule.")
def test_reengineer_connectivity_stop(tmp_path):
    """"""
    from src.agents.reengineer_coverage import connectivity_gap, end_reason

    # coverage met, index below the threshold: another pass, the gap names connectivity
    assert end_reason({}, 1, 10, connectivity=(0.4, 0), threshold=0.7) == ""
    assert (
        connectivity_gap((0.4, 0), 0.7) == "connectivity index 0.4 below threshold 0.7"
    )
    # at the threshold with no orphan element: complete (A1)
    assert (
        end_reason(
            {},
            2,
            10,
            connectivity=(0.7, 0),
            threshold=0.7,
            previous_connectivity=(0.4, 0),
        )
        == "coverage and connectivity met"
    )
    # an orphan alone gives another pass, and fewer orphans is progress (E2)
    assert end_reason({}, 1, 10, connectivity=(0.9, 2), threshold=0.7) == ""
    assert (
        end_reason(
            {},
            2,
            10,
            connectivity=(0.9, 1),
            threshold=0.7,
            previous_connectivity=(0.9, 2),
        )
        == ""
    )
    assert (
        end_reason(
            {},
            2,
            10,
            connectivity=(0.5, 0),
            threshold=0.7,
            previous_connectivity=(0.4, 0),
        )
        == ""
    )
    # a pass that changes nothing ends with a reason naming connectivity (A3)
    assert end_reason(
        {}, 2, 10, connectivity=(0.4, 0), threshold=0.7, previous_connectivity=(0.4, 0)
    ) == ("connectivity: no progress, connectivity index 0.4 below threshold 0.7")
    # raising an index already above the threshold is no progress on the orphans
    assert end_reason(
        {}, 2, 10, connectivity=(0.95, 2), threshold=0.7, previous_connectivity=(0.9, 2)
    ) == ("connectivity: no progress, 2 orphan elements")
    assert end_reason(
        {}, 3, 3, connectivity=(0.5, 1), threshold=0.7, previous_connectivity=(0.4, 1)
    ) == (
        "connectivity: pass budget of 3 spent, "
        "connectivity index 0.5 below threshold 0.7; 1 orphan elements"
    )
    # coverage still short: the coverage rule decides, without a threshold as before
    assert end_reason({"routes": 1}, 1, 10, connectivity=(0.0, 3), threshold=0.7) == ""
    assert end_reason({}, 1, 10) == "coverage met"

    # the core run: coverage met after pass 1, a connectivity pass that changes
    # nothing ends it partial with the reason naming connectivity
    _, result = _connectivity_run(tmp_path, lambda _: _model_shop, threshold=0.9)
    assert result["passes"] == 2, result
    assert result["end_reason"].startswith("connectivity: no progress"), result
    assert "below threshold 0.9" in result["end_reason"]
    assert "2 orphan elements" in result["end_reason"]
    assert result["status"] == "partial", result
    assert result["end_reason"] in result["message"]
    assert result["connectivity"] == {"index": 0.0, "orphans": 2, "threshold": 0.9}


@verifies(
    "COM-2824.build_connectivity_pass_task",
    "COM-2824",
    note="the connectivity pass names the gaps and deletes nothing (E3).",
)
def test_reengineer_connectivity_pass_task(tmp_path):
    """"""
    tasks: list[str] = []
    before: dict = {}

    def make_analyst(storage):
        async def analyst(name, context):
            if _phase_of(context) != "connectivity":
                return await _model_shop(name, context)
            tasks.append(context["source_text"])
            if len(tasks) == 1:
                before.update(
                    {s.id: storage.read_element(s.id) for s in storage.list_all()}
                )
                ids = {s.title: s.id for s in storage.list_all()}
                await context["call_tool"](
                    "add_relationship",
                    {
                        "source_id": ids["/buy"],
                        "rel_type": "implements",
                        "target_id": ids["Shop"],
                    },
                )
            return {"elements": []}

        return analyst

    storage, result = _connectivity_run(tmp_path, make_analyst, threshold=5)

    ids = {s.title: s.id for s in storage.list_all()}
    first = tasks[0]
    assert "Connectivity pass" in first
    assert ids["Shop"] in first and ids["/buy"] in first  # the orphans by id
    assert "implementation/api_endpoint: 0.00 over 1 elements" in first
    assert "modules/module: 0.00 over 1 elements" in first
    assert "Delete nothing" in first
    # the second pass sees the link it added: the endpoint is no orphan any more
    # (the report counts an element with only incoming links as one)
    orphan_line = next(
        line for line in tasks[1].splitlines() if line.startswith("Orphan elements")
    )
    assert ids["Shop"] in orphan_line and ids["/buy"] not in orphan_line
    assert "1 elements are orphans" in tasks[1]
    assert result["passes"] == 3, result
    assert result["end_reason"].startswith("connectivity: no progress"), result
    # every element and relationship from before the pass still exists
    after = {s.id: storage.read_element(s.id) for s in storage.list_all()}
    assert set(before) <= set(after)
    for eid, element in before.items():
        for rel_type, entries in element.relationships.items():
            kept = {e.target for e in after[eid].relationships.get(rel_type, [])}
            assert {e.target for e in entries} <= kept
        assert element.parent == after[eid].parent
    assert ids["Shop"] in {
        e.target for e in after[ids["/buy"]].relationships.get("implements", [])
    }


#: A model at connectivity index 0.4 (2 links to other aspects over 5 elements)
#: with no orphan element; the code holds the one route GET /a of src/billing.
CI_FIXTURE = (
    ("MOD-001", "modules", "module", "Billing", "relates_to", "MOD-002"),
    ("MOD-002", "modules", "module", "Ledger", "relates_to", "MOD-001"),
    ("MOD-003", "modules", "module", "Audit", "relates_to", "API-001"),
    ("MOD-004", "modules", "module", "Reports", "relates_to", "MOD-002"),
    ("API-001", "implementation", "api_endpoint", "GET /a", "implements", "MOD-001"),
)


def seed_ci_fixture(project: Path, code: Path) -> None:
    """Write ``CI_FIXTURE`` into ``project`` and its one route into ``code``."""
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    if not code.exists():
        (code / "src/billing").mkdir(parents=True)
        (code / "src/billing/a.py").write_text(
            "@router.get('/a')\ndef a():\n    pass\n", encoding="utf-8"
        )
    storage = shared_storage(project)
    for eid, aspect, etype, title, rel, target in CI_FIXTURE:
        storage.write_element(
            Element(
                id=eid,
                aspect=aspect,
                element_type=etype,
                title=title,
                status=ElementStatus.DRAFT,
                content=title,
                relationships={rel: [RelationshipEntry(role=rel, target=target)]},
            )
        )


def core_ci_reengineer(project: Path, code: Path, flags, as_json=True) -> tuple:
    """``spec-editor reengineer`` (``--json`` unless ``as_json`` is false) with the
    core alone; the scripted model merges GET /a on the first call and adds
    nothing after it."""
    from src.providers.base import LLMResponse
    from src.providers.fake_provider import FakeEchoProvider

    asked: list[str] = []
    answer = json.dumps(
        {
            "elements": [
                {
                    "aspect": "implementation",
                    "element_type": "api_endpoint",
                    "title": "GET /a",
                    "content": "GET /a",
                    "provenance_source": "src/billing/a.py:1",
                }
            ]
        }
    )

    class Provider(FakeEchoProvider):
        def supports_tools(self):
            return False

        async def complete(self, messages, *args, **kwargs):
            asked.append(messages[-1].content)
            return LLMResponse(content=answer if len(asked) == 1 else "{}")

    with (
        patch("src.cli.commands_agents.agent_runtime_present", lambda: False),
        patch(
            "src.cli.commands_agents.require_usable_model_pool", lambda *a, **k: None
        ),
        patch("src.agents.tools._get_provider_for_project", lambda path: Provider()),
        patch("src.mcp.system_tools.handle_system_command") as system,
    ):
        out = CliRunner().invoke(
            cli,
            [
                "reengineer",
                str(code),
                "-p",
                str(project),
                *(("--json",) if as_json else ()),
                *flags,
            ],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
    system.assert_not_called()
    lines = [x for x in out.output.splitlines() if x.startswith("{")]
    return out, json.loads(lines[-1]) if lines else {}, asked


@verifies("COM-2823.resolve_connectivity_threshold", "COM-2823")
def test_reengineer_ci_option(tmp_path, monkeypatch):
    """--ci and its long form set the threshold of the run; without them it is the core setting, first 0.7 (A2, E1)."""
    import shutil

    from src.cli.commands_agents import resolve_connectivity_threshold
    from src.config.layered_settings import DEFAULTS

    repo = Path(__file__).resolve().parents[2]
    code = tmp_path / "code"

    def project(name):
        root = tmp_path / name
        root.mkdir()
        shutil.copy(
            SAMPLE_METHODOLOGY_PATH,
            root / "methodology.yaml",
        )
        seed_ci_fixture(root, code)
        return root

    runs = {}
    for case, flags in (
        ("low", ("--ci", "0.3")),
        ("high", ("--ci", "0.9")),
        ("long", ("--min-connectivity", "0.9")),
    ):
        out, result, asked = core_ci_reengineer(
            project(case), code, ("--phases", "api", *flags)
        )
        runs[case] = (out.exit_code, result, asked)
    # index 0.3333 (2 cross-aspect links over 5 fixture elements + run source),
    # no orphan: --ci 0.3 meets connectivity (then stops on E1 quality check on seeded model)
    exit_code, result, asked = runs["low"]
    assert exit_code == 0, result
    assert result["passes"] == 2, result
    assert result["end_reason"].startswith("quality metrics: no progress,"), result
    assert result["connectivity"] == {"index": 0.3333, "orphans": 0, "threshold": 0.3}
    # --ci 0.9 continues with a connectivity pass; the long option does the same
    for case in ("high", "long"):
        exit_code, result, asked = runs[case]
        assert exit_code == 2, result
        assert result["passes"] == 2, result
        assert result["end_reason"] == (
            "connectivity: no progress, connectivity index 0.3333 below threshold 0.9"
        )
        assert "Connectivity pass" in asked[-1]
        assert result["connectivity"]["threshold"] == 0.9

    # without the option: the setting, first 0.7, and a changed setting is followed
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.delenv("SPEC_EDITOR__REENGINEER_CI_THRESHOLD", raising=False)
    assert DEFAULTS["reengineer_ci_threshold"] == 0.7
    assert resolve_connectivity_threshold(None, str(plain)) == 0.7
    assert resolve_connectivity_threshold(0.3, str(plain)) == 0.3
    (plain / "local.yaml").write_text(
        "reengineer_ci_threshold: 0.85\n", encoding="utf-8"
    )
    assert resolve_connectivity_threshold(None, str(plain)) == 0.85
    monkeypatch.setenv("SPEC_EDITOR__REENGINEER_CI_THRESHOLD", "0.6")
    assert resolve_connectivity_threshold(None, str(plain)) == 0.6


@verifies("COM-2294", note="after a connectivity end the hint names --ci, no --deep.")
def test_reengineer_connectivity_next_hint(tmp_path, monkeypatch):
    """Core and stubbed plugin route; short only in the project folder (E1)."""
    import shutil

    repo = Path(__file__).resolve().parents[2]
    ended = _CONNECTIVITY_END
    flags = ("--phases", "api", "--ci", "0.9")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    def check(hint, project, code, short):
        argv = shlex.split(hint)
        assert argv[:4] == ["spec-editor", "reengineer", "--ci", "0.9"], hint
        assert "--deep" not in argv
        target = [] if short else [str(code), "-p", str(project)]
        assert argv[4:] == target, hint
        command = cli.commands["reengineer"]
        with command.make_context("reengineer", argv[2:]) as ctx:
            assert ctx.params["ci"] == 0.9
            assert Path(ctx.params["code_dir"]).resolve() == code.resolve()
            assert Path(ctx.params["path"]).resolve() == project.resolve()

    def folders(name, own_code, started_in):
        project = tmp_path / f"{name}-{own_code}-{started_in}"
        project.mkdir()
        code = project if own_code else tmp_path / f"{name} {started_in} code"
        monkeypatch.chdir(project if started_in == "project" else elsewhere)
        return project, code

    # own_code: the project folder itself is modelled. Only with it, started in
    # the project folder, is the hint short; the two starts elsewhere need -p.
    for own_code, started_in in (
        (True, "project"),
        (False, "project"),
        (True, "elsewhere"),
        (False, "elsewhere"),
    ):
        short = own_code and started_in == "project"
        # core route: the returned JSON result and the printed text
        for as_json in (True, False):
            project, code = folders(f"core-{as_json}", own_code, started_in)
            shutil.copy(
                SAMPLE_METHODOLOGY_PATH,
                project / "methodology.yaml",
            )
            if own_code:
                (code / "src/billing").mkdir(parents=True)
                (code / "src/billing/a.py").write_text(
                    "@router.get('/a')\ndef a():\n    pass\n", encoding="utf-8"
                )
            seed_ci_fixture(project, code)
            out, result, _ = core_ci_reengineer(project, code, flags, as_json)
            assert out.exit_code == 2, out.output
            if as_json:
                assert result["end_reason"] == ended
                check(result["next"], project, code, short)
            else:
                assert f"end: {ended}" in out.output
                (hint,) = [
                    line.removeprefix("next: ")
                    for line in out.output.splitlines()
                    if line.startswith("next: ")
                ]
                check(hint, project, code, short)

        # stubbed plugin route: the returned outcome and its printed message
        project, code = folders("plugin", own_code, started_in)
        code.mkdir(exist_ok=True)
        item = {"id": "T1", "status": "partial", "end_reason": ended}
        out, _ = _reengineer(
            [item], project, extra=("--ci", "0.9", "--json"), code_dir=code
        )
        assert out.exit_code == 2, out.output
        outcome = json.loads(out.stdout)
        check(outcome["next"], project, code, short)
        assert outcome["message"].endswith(f"; next: {outcome['next']}")


@verifies("COM-2821.print_reengineer_closing", "COM-2821")
def test_reengineer_closing_short_form(tmp_path, monkeypatch):
    """Started in the project folder with no path arguments, all closing hints and next commands use the short form (E1)."""
    from src.cli.commands_agents import reengineer_next_command
    from src.mcp.metrics import MetricsReport

    _installed_plugins(monkeypatch, "worker_start")
    monkeypatch.chdir(tmp_path)

    # Completed run reaching threshold with no orphans: raise-connectivity offer and all hints are short
    reached_report = MetricsReport(
        total_elements=10,
        total_relationships=12,
        cross_aspect_relationships=8,
        connectivity_index=0.8,
        orphan_elements=0,
    )
    monkeypatch.setattr(
        "src.mcp.metrics.compute_metrics", lambda storage: reached_report
    )
    out, _ = _reengineer(
        [{"id": "T1", "status": "done"}], tmp_path, argv=["reengineer"]
    )
    assert out.exit_code == 0, out.output
    closing = out.output[out.output.index("model measures:") :]
    assert str(tmp_path) not in closing
    assert str(tmp_path.resolve()) not in closing
    assert " -p " not in closing
    offer = closing[closing.index("A repeated run") :].splitlines()
    assert offer == [
        "A repeated run can improve these measures; it adds to the model:",
        "  raise connectivity: spec-editor reengineer --ci N (N above 0.7)",
        "  run again: spec-editor reengineer",
        "  scan deeper: spec-editor reengineer --deep",
        "  redo a weak part: spec-editor reengineer --phases api",
        "Commercial coding: https://spec-editor.com",
    ]

    # Connectivity-ended run below threshold with orphans: continue command and all hints are short
    below_report = MetricsReport(
        total_elements=10,
        total_relationships=6,
        cross_aspect_relationships=5,
        connectivity_index=0.5,
        orphan_elements=2,
    )
    monkeypatch.setattr("src.mcp.metrics.compute_metrics", lambda storage: below_report)
    out, _ = _reengineer(
        [{"id": "T1", "status": "partial", "end_reason": _CONNECTIVITY_END}],
        tmp_path,
        argv=["reengineer", "--ci", "0.9"],
    )
    assert out.exit_code == 2, out.output
    closing = out.output[out.output.index("model measures:") :]
    assert str(tmp_path) not in closing
    assert str(tmp_path.resolve()) not in closing
    assert " -p " not in closing
    offer = closing[closing.index("A repeated run") :].splitlines()
    assert offer == [
        "A repeated run can improve these measures; it adds to the model:",
        "  continue to the threshold: spec-editor reengineer --ci 0.9",
        "  run again: spec-editor reengineer",
        "  scan deeper: spec-editor reengineer --deep",
        "  redo a weak part: spec-editor reengineer --phases api",
        "Commercial coding: https://spec-editor.com",
    ]

    # Direct checks on reengineer_next_command in the project folder
    assert (
        reengineer_next_command(str(tmp_path), str(tmp_path), deep=False)
        == "spec-editor reengineer --deep"
    )
    assert (
        reengineer_next_command(str(tmp_path), str(tmp_path), deep=True)
        == "spec-editor reengineer"
    )
    assert (
        reengineer_next_command(
            str(tmp_path),
            str(tmp_path),
            deep=False,
            end=_CONNECTIVITY_END,
            threshold=0.9,
        )
        == "spec-editor reengineer --ci 0.9"
    )


@verifies("COM-2821.print_reengineer_closing", "COM-2821")
def test_reengineer_closing_unnamed_source_files(tmp_path, monkeypatch):
    """print_reengineer_closing reports the share of unnamed non-test source files and lists the largest first."""
    from src.mcp.metrics import MetricsReport
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, Provenance

    _installed_plugins(monkeypatch, "worker_start")
    monkeypatch.chdir(tmp_path)

    # Create 4 non-test source files and 2 test files (test files must be excluded).
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "named_primary.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src" / "named_extra.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / "src" / "small_unnamed.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "src" / "large_unnamed.py").write_text(
        "b = " + ("1" * 400) + "\n", encoding="utf-8"
    )
    (tmp_path / "src" / "ignored.test.ts").write_text(
        "test('x', () => {})\n" * 50, encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ignored.py").write_text(
        "def test_ok(): pass\n" * 50, encoding="utf-8"
    )

    # Persist one element naming two of the four non-test source files via multi-file provenance.
    store = FilesystemStorage(tmp_path)
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Named Module",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="src/named_primary.py:1",
                sources=["src/named_primary.py:1", "src/named_extra.py"],
            ),
            content="Covers primary and extra source files.",
        )
    )

    report = MetricsReport(
        total_elements=1,
        total_relationships=0,
        cross_aspect_relationships=0,
        connectivity_index=0.0,
        orphan_elements=1,
    )
    monkeypatch.setattr("src.mcp.metrics.compute_metrics", lambda storage: report)

    out, _ = _reengineer(
        [{"id": "T1", "status": "done"}], tmp_path, argv=["reengineer"]
    )
    assert out.exit_code == 0, out.output
    closing = out.output[out.output.index("model measures:") :]

    ordered = (
        "elements without any link: 1",
        "unnamed source files: 2 of 4 (50%)",
        "largest unnamed source files: src/large_unnamed.py, src/small_unnamed.py",
        "A repeated run can improve these measures",
    )
    positions = [closing.index(item) for item in ordered]
    assert positions == sorted(positions), closing
    assert "named_primary.py" not in closing
    assert "named_extra.py" not in closing
    assert "ignored.test.ts" not in closing
    assert "test_ignored.py" not in closing

    # Once every non-test source file is named, share drops to 0% and no largest list is shown.
    store.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Remaining Module",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="src/large_unnamed.py",
                sources=["src/large_unnamed.py", "src/small_unnamed.py"],
            ),
            content="Covers the remaining two source files.",
        )
    )
    out2, _ = _reengineer(
        [{"id": "T1", "status": "done"}], tmp_path, argv=["reengineer"]
    )
    assert out2.exit_code == 0, out2.output
    closing2 = out2.output[out2.output.index("model measures:") :]
    assert "unnamed source files: 0 of 4 (0%)" in closing2
    assert "largest unnamed source files:" not in closing2


@verifies(
    "COM-2992.compute_reengineer_quality",
    "COM-2992",
    "COM-2821.print_reengineer_closing",
)
def test_reengineer_closing_quality_metrics_and_journal(tmp_path, monkeypatch):
    """A completed CLI reengineer run prints every E1 quality metric and records one journal event."""
    import subprocess

    from src.agents.reengineer_coverage import REENGINEER_QUALITY_KIND
    from src.journal.reader import JournalReader
    from src.mcp.metrics import MetricsReport
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, Provenance, RelationshipEntry

    _installed_plugins(monkeypatch, "worker_start")
    monkeypatch.chdir(tmp_path)

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "orders.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    (tmp_path / "src" / "api.py").write_text("r = 1\n", encoding="utf-8")
    (tmp_path / "src" / "extra.py").write_text("e = 1\n", encoding="utf-8")

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test User")
    _git("add", "src/orders.py", "src/api.py")
    _git("commit", "-m", "modelled code")
    _git("add", "src/extra.py")
    _git("commit", "-m", "unmodelled code")

    store = FilesystemStorage(tmp_path)
    for el in (
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/orders.py:1"),
            relationships={
                "operates_on": [
                    RelationshipEntry(target="ENT-001", role="operates on orders")
                ]
            },
            content="Orders module",
        ),
        Element(
            id="ENT-001",
            aspect="data_entities",
            element_type="entity",
            title="Order",
            status=ElementStatus.REVIEWED,
            children=["FIE-001"],
            provenance=Provenance(source="src/orders.py:2"),
            content="Order entity",
        ),
        Element(
            id="FIE-001",
            aspect="data_entities",
            element_type="field",
            title="Amount",
            status=ElementStatus.REVIEWED,
            parent="ENT-001",
            provenance=Provenance(source="src/orders.py:2"),
            content="Order amount",
        ),
        Element(
            id="END-001",
            aspect="implementation",
            element_type="api_endpoint",
            title="POST /orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:1"),
            relationships={
                "implements": [
                    RelationshipEntry(target="MOD-001", role="implemented by orders")
                ],
                "operates_on": [
                    RelationshipEntry(target="ENT-001", role="creates order")
                ],
            },
            content="Create order endpoint",
        ),
        Element(
            id="SCR-001",
            aspect="user_interface",
            element_type="screen",
            title="Orders Screen",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:1"),
            relationships={
                "uses": [RelationshipEntry(target="END-001", role="calls create order")]
            },
            content="Orders screen",
        ),
        Element(
            id="STP-001",
            aspect="user_scenarios",
            element_type="step",
            title="Place order",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/orders.py:99"),
            relationships={
                "interacts_with": [
                    RelationshipEntry(target="SCR-001", role="uses orders screen")
                ]
            },
            content="Step with out-of-range line ref",
        ),
    ):
        store.write_element(el)

    report = MetricsReport(
        total_elements=6,
        total_relationships=5,
        cross_aspect_relationships=5,
        connectivity_index=0.83,
        orphan_elements=0,
    )
    monkeypatch.setattr("src.mcp.metrics.compute_metrics", lambda storage: report)

    out, _ = _reengineer(
        [{"id": "T1", "status": "done"}], tmp_path, argv=["reengineer"]
    )
    assert out.exit_code == 0, out.output
    closing = out.output[out.output.index("model measures:") :]
    for expected in (
        "elements without any link: 0",
        "graph components: 1 (largest: 100%, 6 of 6)",
        "non-field elements linked to another aspect: 5 of 5 (100%)",
        "steps linked to screen or endpoint: 1 of 1 (100%)",
        "screens linked to endpoint: 1 of 1 (100%)",
        "endpoints linked to module: 1 of 1 (100%)",
        "endpoints linked to entity: 1 of 1 (100%)",
        "modules linked to entity: 1 of 1 (100%)",
        "valid code references: 5 of 6 (83%)",
        "source files named by model: 2 of 3 (67%)",
        "recent code commits named by model: 1 of 2 (50%)",
    ):
        assert expected in closing, f"missing {expected!r} in:\n{closing}"

    events = list(JournalReader(tmp_path).iter_events(kinds=[REENGINEER_QUALITY_KIND]))
    assert len(events) == 1
    payload = events[0].payload
    assert payload["elements_without_any_link"] == 0
    assert payload["graph_components"] == 1
    assert payload["largest_component_share"] == 1.0
    assert payload["non_field_cross_aspect"] == {"linked": 5, "total": 5, "share": 1.0}
    assert payload["steps_to_screen_or_endpoint"] == {
        "linked": 1,
        "total": 1,
        "share": 1.0,
    }
    assert payload["screens_to_endpoint"] == {"linked": 1, "total": 1, "share": 1.0}
    assert payload["endpoints_to_module"] == {"linked": 1, "total": 1, "share": 1.0}
    assert payload["endpoints_to_entity"] == {"linked": 1, "total": 1, "share": 1.0}
    assert payload["modules_to_entity"] == {"linked": 1, "total": 1, "share": 1.0}
    assert payload["valid_code_refs"] == {
        "valid": 5,
        "total": 6,
        "share": pytest.approx(5 / 6),
    }
    assert payload["source_files_named"] == {
        "named": 2,
        "total": 3,
        "unnamed": 1,
        "share": pytest.approx(2 / 3),
    }
    assert payload["recent_commits_named"] == {"named": 1, "total": 2, "share": 0.5}


@verifies("COM-600")
def test_agents_start_dry_run_no_new_process(tmp_path, monkeypatch):
    """agents start --dry-run starts no process and writes no file across all option combinations."""
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    spec_home = home / ".spec-editor"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(spec_home))
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    monkeypatch.delenv("SPEC_EDITOR_PROFILE", raising=False)

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "methodology.yaml").write_text("name: waterfall\n", encoding="utf-8")
    (proj / "project.yaml").write_text("key: proj\nname: Proj\n", encoding="utf-8")
    (proj / "agents.yaml").write_text(
        json.dumps({"version": 2, "agents": {"coding": {"role": "coding"}}}),
        encoding="utf-8",
    )

    other = tmp_path / "other"
    other.mkdir()
    (other / "methodology.yaml").write_text("name: waterfall\n", encoding="utf-8")
    (other / "project.yaml").write_text("key: other\nname: Other\n", encoding="utf-8")

    def snapshot(root: Path) -> dict[str, bytes]:
        return {
            p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    before_proj = snapshot(proj)
    before_other = snapshot(other)

    _installed_plugins(
        monkeypatch,
        "worker_start",
        "worker_stop",
        "worker_restart",
        "agents_status_read",
        "enqueue_task",
    )

    runner = CliRunner()

    with (
        patch(
            "src.mcp.control_contour.ensure_control_contour",
            side_effect=AssertionError("ensure_control_contour must not be called"),
        ),
        patch(
            "src.mcp.system_tools.handle_system_command",
            side_effect=AssertionError("handle_system_command must not be called"),
        ),
        patch.object(
            subprocess,
            "Popen",
            side_effect=AssertionError("subprocess.Popen must not be called"),
        ),
        patch(
            "src.cli.commands_updown._spawn",
            side_effect=AssertionError("_spawn must not be called"),
        ),
    ):
        # 1. Default plugin mode: agents start --dry-run
        res = runner.invoke(
            cli,
            ["agents", "start", "--dry-run", "-p", str(proj)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res.exit_code == 0, res.output
        assert "control contour: would start" in res.output
        assert "workers: would start" in res.output
        assert "coding" in res.output
        assert "Dry run" in res.output
        assert snapshot(proj) == before_proj

        # 2. Single role: agents start --dry-run --role coding
        res_role = runner.invoke(
            cli,
            ["agents", "start", "--dry-run", "--role", "coding", "-p", str(proj)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_role.exit_code == 0, res_role.output
        assert "workers: would start (role: coding)" in res_role.output
        assert snapshot(proj) == before_proj

        # 3. All projects: agents start --dry-run --all
        with patch(
            "src.config.project_registry.scope_records",
            return_value={
                "proj": {"path": str(proj)},
                "other": {"path": str(other)},
            },
        ):
            res_all = runner.invoke(
                cli,
                ["agents", "start", "--dry-run", "--all", "-p", str(proj)],
                env={"SPEC_EDITOR_QUIET": "1"},
            )
        assert res_all.exit_code == 0, res_all.output
        assert str(proj.resolve()) in res_all.output
        assert str(other.resolve()) in res_all.output
        assert snapshot(proj) == before_proj
        assert snapshot(other) == before_other

        # 4. JSON output: agents start --dry-run --json
        res_json = runner.invoke(
            cli,
            ["agents", "start", "--dry-run", "--json", "-p", str(proj)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_json.exit_code == 0, res_json.output
        payload = json.loads(res_json.output)
        assert payload["ok"] is True
        assert payload["dry_run"] is True
        assert payload["projects"][0]["control_contour"] == "would start"
        assert snapshot(proj) == before_proj

        # 5. Services: agents start --dry-run --services
        res_services = runner.invoke(
            cli,
            ["agents", "start", "--dry-run", "--services", "-p", str(proj)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_services.exit_code == 0, res_services.output
        assert "would start" in res_services.output
        assert snapshot(proj) == before_proj
        assert not (spec_home / "projects.json").exists()

        # 6. Installation dispatcher: agents start --dry-run --installation [--unit systemd]
        res_inst = runner.invoke(
            cli,
            ["agents", "start", "--dry-run", "--installation", "-p", str(proj)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_inst.exit_code == 0, res_inst.output
        assert "dispatcher: would start" in res_inst.output
        assert snapshot(proj) == before_proj

        res_unit = runner.invoke(
            cli,
            [
                "agents",
                "start",
                "--dry-run",
                "--installation",
                "--unit",
                "systemd",
                "-p",
                str(proj),
            ],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_unit.exit_code == 0, res_unit.output
        assert "Restart=always" in res_unit.output
        assert snapshot(proj) == before_proj

        # 7. Unsupported option combinations are refused with a message and no writes
        for bad_args in (
            ["--dry-run", "--unit", "systemd"],
            ["--dry-run", "--installation", "--services"],
            ["--dry-run", "--installation", "--role", "coding"],
            ["--dry-run", "--installation", "--all"],
            ["--dry-run", "--services", "--role", "coding"],
            ["--dry-run", "--services", "--all"],
        ):
            res_bad = runner.invoke(
                cli,
                ["agents", "start", *bad_args, "-p", str(proj)],
                env={"SPEC_EDITOR_QUIET": "1"},
            )
            assert res_bad.exit_code != 0, (bad_args, res_bad.output)
            assert res_bad.output.strip(), bad_args
            assert snapshot(proj) == before_proj

        # 8. Open-core mode: agents start --dry-run writes no open_core_roles.json
        _installed_plugins(monkeypatch)
        monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
        res_oss = runner.invoke(
            cli,
            ["agents", "start", "--dry-run", "-p", str(proj)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_oss.exit_code == 0, res_oss.output
        assert "Dry run" in res_oss.output
        assert snapshot(proj) == before_proj


@pytest.mark.usefixtures("plugin_agent_commands")
def test_cli_agents_start_waits_for_mcp_ready_and_starts_workers(bound_project):
    with (
        patch(
            "src.mcp.control_contour.ensure_control_contour", return_value="started"
        ) as ensure_control,
        patch(
            "src.mcp.control_contour.wait_for_control_contour",
            return_value=(True, "ready"),
        ) as wait_control,
    ):
        out, calls = _run(["start"], {"status": "ok"})
    assert out.exit_code == 0, out.output
    ensure_control.assert_called_once_with(bound_project.resolve())
    wait_control.assert_called_once_with(bound_project.resolve())
    assert calls and calls[0]["command"] == "worker_start"


@pytest.mark.usefixtures("plugin_agent_commands")
@pytest.mark.parametrize(
    ("control_state", "wait_result", "expected_text"),
    [
        ("port_busy", None, "held by another project"),
        ("started", (False, "MCP control contour exited"), "failed to become ready"),
    ],
)
def test_cli_agents_start_refuses_workers_when_mcp_unready(
    bound_project, control_state, wait_result, expected_text
):
    with (
        patch(
            "src.mcp.control_contour.ensure_control_contour",
            return_value=control_state,
        ),
        patch("src.mcp.control_contour.control_port", return_value=8088),
        patch(
            "src.mcp.control_contour.wait_for_control_contour",
            return_value=wait_result or (False, ""),
        ),
    ):
        out, calls = _run(["start"], {"status": "ok"})
    assert out.exit_code == 1
    assert calls == []
    assert expected_text in out.output


@verifies("COM-2982")
def test_cli_normal_command_no_debug_lines(bound_project, monkeypatch):
    import logging

    import structlog

    from src.cli.registry import COMMANDS
    from src.storage.filesystem import FilesystemStorage

    (bound_project / "aspects").mkdir(exist_ok=True)

    for var in (
        "SPEC_EDITOR_QUIET",
        "SPEC_EDITOR_LOG_LEVEL",
        "SPEC_EDITOR__LOG_LEVEL",
        "SPEC_EDITOR_DEBUG",
    ):
        monkeypatch.delenv(var, raising=False)

    saved_structlog = structlog.get_config()
    saved_handlers = logging.root.handlers[:]
    saved_level = logging.root.level

    @click.command("_probe_normal_cli")
    def _probe_normal_cli():
        FilesystemStorage(bound_project)._rebuild_index()
        click.echo("probe-ok")

    cli.add_command(_probe_normal_cli, name="_probe_normal_cli")
    try:
        # Cold CLI state: structlog unconfigured (PrintLoggerFactory default).
        structlog.reset_defaults()
        out = CliRunner().invoke(cli, ["_probe_normal_cli"])
        assert out.exit_code == 0, out.output
        assert "probe-ok" in out.stdout
        assert "index_rebuilt" not in out.stdout
        assert "index_rebuilt" not in out.stderr
        assert "[debug" not in out.stdout
        assert "[debug" not in out.stderr

        # Explicit debug diagnostics request emits debug lines to stderr only.
        structlog.reset_defaults()
        monkeypatch.setenv("SPEC_EDITOR_LOG_LEVEL", "DEBUG")
        debug_out = CliRunner().invoke(cli, ["_probe_normal_cli"])
        assert debug_out.exit_code == 0, debug_out.output
        assert "probe-ok" in debug_out.stdout
        assert "index_rebuilt" not in debug_out.stdout
        assert "index_rebuilt" in debug_out.stderr
    finally:
        cli.commands.pop("_probe_normal_cli", None)
        COMMANDS.pop("_probe_normal_cli", None)
        for handler in logging.root.handlers[:]:
            logging.root.removeHandler(handler)
        for handler in saved_handlers:
            logging.root.addHandler(handler)
        logging.root.setLevel(saved_level)
        structlog.configure(**saved_structlog)


@verifies("COM-2981", "COM-2981.report_reengineer_phase_progress")
def test_reengineer_phase_start_end_progress(tmp_path):
    """Both the CLI wait loop (contour route) and the open-core reengineer loop
    print a start line and an end line for each phase with the written element count.
    """
    import asyncio
    import shutil

    from src.agents.open_core_analysis import (
        report_reengineer_phase_progress,
        run_open_core_reengineer,
    )
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.storage.filesystem import FilesystemStorage
    from src.tracing import emit_op_event

    # 1. Direct helper contract
    emitted: list[str] = []
    assert (
        report_reengineer_phase_progress("structure", "started", 0, emitted.append)
        == "phase: structure started (0 elements written)"
    )
    assert (
        report_reengineer_phase_progress("structure", "ended", 3, emitted.append)
        == "phase: structure ended (3 elements written)"
    )
    assert emitted == [
        "phase: structure started (0 elements written)",
        "phase: structure ended (3 elements written)",
    ]

    # 2. CLI wait loop via task-item phase transitions with increasing written counts
    poll_dir = tmp_path / "poll_route"
    poll_dir.mkdir()
    statuses = [
        {"id": "T1", "status": "pending"},
        {
            "id": "T1",
            "status": "in_progress",
            "phase": "structure",
            "elements_written": 0,
        },
        {
            "id": "T1",
            "status": "in_progress",
            "phase": "structure",
            "elements_written": 1,
        },
        {"id": "T1", "status": "in_progress", "phase": "api", "elements_written": 2},
        {"id": "T1", "status": "done", "elements_written": 5},
    ]
    out, _ = _reengineer(statuses, poll_dir)
    assert out.exit_code == 0, out.output
    phase_lines = [x for x in out.output.splitlines() if x.startswith("phase: ")]
    assert phase_lines == [
        "phase: structure started (0 elements written)",
        "phase: structure ended (2 elements written)",
        "phase: api started (2 elements written)",
        "phase: api ended (5 elements written)",
    ], out.output

    # 3. CLI wait loop via reengineer/phase journal events (plugin worker route,
    # where list_tasks items carry no phase field — regression from F1)
    for phase, state, count in (
        ("structure, api", "started", 0),
        ("structure, api", "ended", 4),
        ("connectivity", "started", 4),
        ("connectivity", "ended", 6),
    ):
        emit_op_event(
            "reengineer/phase",
            "info",
            "reengineer_phase",
            {
                "task_id": "T1",
                "phase": phase,
                "state": state,
                "elements_written": count,
            },
            element_id="COM-2981",
            delivery=True,
            operation="report_reengineer_phase_progress",
            project_path=str(tmp_path),
        )
    out_j, _ = _reengineer(
        [
            {"id": "T1", "status": "in_progress"},
            {"id": "T1", "status": "done", "elements_written": 6},
        ],
        tmp_path,
    )
    assert out_j.exit_code == 0, out_j.output
    journal_phase_lines = [
        x for x in out_j.output.splitlines() if x.startswith("phase: ")
    ]
    assert journal_phase_lines == [
        "phase: structure, api started (0 elements written)",
        "phase: structure, api ended (4 elements written)",
        "phase: connectivity started (4 elements written)",
        "phase: connectivity ended (6 elements written)",
    ], out_j.output

    # 4. Open-core reengineer loop over a fixture
    core_dir = tmp_path / "core_route"
    core_dir.mkdir()
    repo_root = Path(__file__).resolve().parents[2]
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        core_dir / "methodology.yaml",
    )
    code_dir = core_dir / "code"
    code_dir.mkdir()
    (code_dir / "app.py").write_text(
        '@app.get("/health")\ndef health():\n    return "ok"\n', encoding="utf-8"
    )

    async def fake_analyst(name, context):
        text = context["source_text"]
        phase = text.split("Model this code. Phase ")[1].split(":")[0]
        if phase == "structure":
            return {
                "elements": [
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "HealthModule",
                        "content": "Health checks.",
                        "provenance_source": "app.py:1",
                    }
                ]
            }
        return {
            "elements": [
                {
                    "aspect": "implementation",
                    "element_type": "api_endpoint",
                    "title": "/health",
                    "content": "Health endpoint.",
                    "provenance_source": "app.py:1",
                }
            ]
        }

    reported: list[str] = []
    storage = FilesystemStorage(core_dir)
    with system_caller(core_dir):
        asyncio.run(
            run_open_core_reengineer(
                storage,
                load_methodology(core_dir / "methodology.yaml"),
                code_dir,
                fake_analyst,
                str(core_dir),
                phases=("structure", "api"),
                report=reported.append,
                max_passes=1,
            )
        )
    core_phase_lines = [x for x in reported if x.startswith("phase: ")]
    assert core_phase_lines == [
        "phase: structure started (0 elements written)",
        "phase: structure ended (1 elements written)",
        "phase: api started (1 elements written)",
        "phase: api ended (2 elements written)",
    ], reported


@verifies("COM-591")
@pytest.mark.usefixtures("plugin_agent_commands")
def test_reengineer_and_status_stopped_ui_not_available(tmp_path, monkeypatch):
    """Stopped UI is reported as not available in reengineer summary and agents status; live UI prints its address."""
    import os
    import socket

    from src.config.project_identity import load_project_identity
    from src.config.project_registry import registry_home
    from src.mcp import system_tools

    monkeypatch.delenv("SPEC_EDITOR_UI_PORT", raising=False)
    key = load_project_identity(tmp_path).key
    reg_file = registry_home() / "projects.json"

    def set_ui_port(port: int, web_pid: int | None = None) -> None:
        data = json.loads(reg_file.read_text(encoding="utf-8"))
        rec = data.setdefault(key, {"path": str(tmp_path.resolve())})
        rec["ports"] = {**(rec.get("ports") or {"mcp": 1}), "ui": port}
        if web_pid is not None:
            rec["processes"] = {"web": web_pid}
        else:
            rec.pop("processes", None)
        reg_file.write_text(json.dumps(data), encoding="utf-8")

    def invoke_status(*extra: str):
        real_handle = system_tools.handle_system_command
        seen: list[str] = []
        with patch(
            "src.mcp.system_tools.handle_system_command",
            side_effect=lambda args, storage=None: (
                seen.append(args["command"]),
                real_handle(args, storage),
            )[1],
        ):
            res = CliRunner().invoke(
                cli,
                ["agents", "status", "-p", str(tmp_path), *extra],
                env={"SPEC_EDITOR_QUIET": "1"},
            )
        assert seen == ["agents_status_read"]
        return res

    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]

    set_ui_port(closed_port, web_pid=os.getpid())
    done = {"id": "T1", "status": "done"}
    out, _ = _reengineer([done], tmp_path)
    assert out.exit_code == 0, out.output
    assert "project UI: n/a" in out.output
    assert f"http://127.0.0.1:{closed_port}" not in out.output

    out_text = invoke_status()
    assert out_text.exit_code == 0, out_text.output
    assert "web: unavailable" in out_text.output
    assert "http://127.0.0.1:" not in out_text.output

    out_json = invoke_status("--json")
    assert out_json.exit_code == 0, out_json.output
    web_json = json.loads(out_json.output)["agents"]["loops"]["web"]
    assert web_json == {
        "available": False,
        "error": "web interface not running",
        "log_path": str(tmp_path.resolve() / "logs" / "ui.log"),
    }
    assert "url" not in web_json

    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(16)
        live_port = srv.getsockname()[1]
        set_ui_port(live_port, web_pid=None)

        out_live, _ = _reengineer([done], tmp_path)
        assert out_live.exit_code == 0, out_live.output
        assert f"project UI: http://127.0.0.1:{live_port}" in out_live.output

        out_live_text = invoke_status()
        assert out_live_text.exit_code == 0, out_live_text.output
        assert f"web: True (http://127.0.0.1:{live_port})" in out_live_text.output

        out_live_json = invoke_status("--json")
        assert out_live_json.exit_code == 0, out_live_json.output
        live_web_json = json.loads(out_live_json.output)["agents"]["loops"]["web"]
        assert live_web_json == {
            "available": True,
            "url": f"http://127.0.0.1:{live_port}",
        }


@verifies("COM-2654")
def test_reengineer_summary_four_aspects_and_run_log_cost(tmp_path):
    """Summary counts single and batch writes across four real aspects and prints run-log cost."""
    from src.mcp.server import MCPHandler
    from src.tracing import drain_op_events

    (tmp_path / "methodology.yaml").write_text(
        "name: t\nversion: '1'\naspects: []\n", encoding="utf-8"
    )
    handler = MCPHandler(project_path=tmp_path, writable=True)
    # Batch write across three aspects: two with record['aspect'], one resolved from batch item args.
    batch_params = {
        "name": "write_elements",
        "arguments": {
            "elements": [
                {"id": "MOD-001", "aspect": "modules"},
                {"id": "MOD-002", "aspect": "modules"},
                {"id": "SCN-001", "aspect": "user_scenarios"},
                {"id": "SCN-002", "aspect": "user_scenarios"},
                {"id": "SCN-003", "aspect": "user_scenarios"},
                {"id": "ENT-001", "aspect": "data_entities"},
                {"id": "ENT-002", "aspect": "data_entities"},
                {"id": "ENT-003", "aspect": "data_entities"},
                {"id": "ENT-004", "aspect": "data_entities"},
            ]
        },
    }
    batch_body = {
        "status": "ok",
        "results": [
            {"status": "ok", "element_id": "MOD-001", "aspect": "modules"},
            {"status": "ok", "element_id": "MOD-002", "aspect": "modules"},
            {"status": "ok", "element_id": "SCN-001", "aspect": "user_scenarios"},
            {"status": "ok", "element_id": "SCN-002", "aspect": "user_scenarios"},
            {"status": "ok", "element_id": "SCN-003", "aspect": "user_scenarios"},
            {"status": "ok", "element_id": "ENT-001"},
            {"status": "ok", "element_id": "ENT-002"},
            {"status": "ok", "element_id": "ENT-003"},
            {"status": "ok", "element_id": "ENT-004"},
        ],
    }
    handler._record_reengineer_step(
        batch_params,
        {"content": [{"type": "text", "text": json.dumps(batch_body)}]},
        {"task_id": "T1"},
    )
    # Single write in the fourth aspect.
    handler._record_reengineer_step(
        {
            "name": "write_element",
            "arguments": {"id": "UI-001", "aspect": "user_interface"},
        },
        {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "ok",
                            "element_id": "UI-001",
                            "aspect": "user_interface",
                        }
                    ),
                }
            ]
        },
        {"task_id": "T1"},
    )
    drain_op_events()

    # Subscription run with a dollar equivalent in run_log: marked as subscription equivalent.
    done_sub = {
        "id": "T1",
        "status": "done",
        "run_log": {
            "total_cost_usd": 17.11,
            "subscription": True,
            "usage": {"input_tokens": 18819502, "output_tokens": 224410},
            "num_turns": 4,
        },
    }
    out, _ = _reengineer([done_sub], tmp_path)
    assert out.exit_code == 0, out.output
    aspect_line = next(
        line
        for line in out.output.splitlines()
        if line.startswith("elements written per aspect:")
    )
    assert "unknown" not in aspect_line
    assert "modules 2" in aspect_line
    assert "user_scenarios 3" in aspect_line
    assert "data_entities 4" in aspect_line
    assert "user_interface 1" in aspect_line
    assert "cost: 17.11 (subscription equivalent)" in out.output
    assert "cost: 0" not in out.output

    # Paid metered run: prints the run-log cost without subscription marking.
    done_paid = {
        "id": "T1",
        "status": "done",
        "run_log": {
            "total_cost_usd": 4.25,
            "usage": {"input_tokens": 1000, "output_tokens": 200},
            "num_turns": 2,
        },
    }
    out_paid, _ = _reengineer([done_paid], tmp_path)
    assert out_paid.exit_code == 0, out_paid.output
    assert "cost: 4.25" in out_paid.output
    assert "subscription equivalent" not in out_paid.output

    # Subscription run without a dollar equivalent: shows tokens and window share.
    done_tokens = {
        "id": "T1",
        "status": "done",
        "run_log": {
            "total_cost_usd": 0.0,
            "subscription": True,
            "usage": {"input_tokens": 3000, "output_tokens": 500},
            "window_share": 12,
        },
    }
    out_tokens, _ = _reengineer([done_tokens], tmp_path)
    assert out_tokens.exit_code == 0, out_tokens.output
    assert "cost: 3500 tokens, 12% of the window" in out_tokens.output
    assert "cost: 0" not in out_tokens.output
    assert "cost: n/a" not in out_tokens.output


@verifies("COM-2781")
def test_reengineer_excludes_spec_editor_files(tmp_path):
    """COM-2781: reengineer excludes spec-editor's own/runtime folders and files."""
    from src.agents.open_core_analysis import _scope_files
    from src.agents.reengineer_coverage import found_items
    from src.cli.reengineer_scope import describe_reengineer_scope
    from src.code_index.reading_tools import _file_tree

    code = tmp_path / "customer_app"
    (code / "src").mkdir(parents=True)
    (code / "src" / "orders.py").write_text(
        "class Order(Base):\n    pass\n", encoding="utf-8"
    )
    (code / "src" / "billing.py").write_text(
        "def charge():\n    return 1\n", encoding="utf-8"
    )

    # Spec-editor's own and runtime folders and files that must be excluded.
    for folder, filename, body in (
        ("journal", "events.jsonl", '{"seq": 1}\n'),
        ("journal", "noise.py", "class JournalNoise(Base):\n    pass\n"),
        ("aspects/modules", "COM-001.md", "# COM-001\n"),
        ("aspects", "noise.py", "class AspectNoise(Base):\n    pass\n"),
        ("runtime", "state.json", "{}\n"),
        ("runtime", "noise.py", "class RuntimeNoise(Base):\n    pass\n"),
        (".spec-editor", "cache.json", "{}\n"),
        (".spec-editor", "noise.py", "class SpecEditorNoise(Base):\n    pass\n"),
        ("logs", "server.log", "started\n"),
        ("delivery", "plans.json", "{}\n"),
        ("delivery", "noise.py", "class DeliveryNoise(Base):\n    pass\n"),
        ("tasks", "T1.json", "{}\n"),
        ("skills", "analyst.md", "# skill\n"),
        ("sources_raw", "req.md", "# req\n"),
        (".blue-revisions", "rev1.py", "class BlueNoise(Base):\n    pass\n"),
        ("questions.premigration", "old.py", "class OldQ(Base):\n    pass\n"),
    ):
        target = code / folder
        target.mkdir(parents=True, exist_ok=True)
        (target / filename).write_text(body, encoding="utf-8")

    for own_file in (
        "project.yaml",
        "methodology.yaml",
        "agents.yaml",
        "agents.composed.yaml",
        "local.yaml",
        "questions.jsonl",
        "questions.sqlite-wal",
        "duty_classes.json",
        "provider_outages.json",
        "standing_decisions.jsonl",
    ):
        (code / own_file).write_text("{}\n", encoding="utf-8")

    expected_line = f"Reading project folder {code.resolve()}: 2 files, 2 untracked."
    assert describe_reengineer_scope(code) == expected_line

    out, _ = _reengineer([{"id": "T1", "status": "done"}], tmp_path, code_dir=code)
    assert out.exit_code == 0, out.output
    assert out.stdout.splitlines()[0] == expected_line

    scope = _scope_files(code)
    assert set(scope) == {"src/billing.py", "src/orders.py"}

    items = found_items(code)
    assert items["entities"] == ["src/orders.py"]
    for paths in items.values():
        assert all(
            not p.startswith(
                (
                    "journal/",
                    "aspects/",
                    "runtime/",
                    ".spec-editor/",
                    "delivery/",
                    "tasks/",
                    "skills/",
                )
            )
            for p in paths
        )

    tree = _file_tree(code, ".")
    for tool_dir in (
        "journal/",
        "aspects/",
        "runtime/",
        ".spec-editor/",
        "logs/",
        "sources_raw/",
        ".blue-revisions/",
        "questions.premigration/",
    ):
        assert not any(f.startswith(tool_dir) for f in tree["files"])

    help_out = CliRunner().invoke(cli, ["reengineer", "--help"])
    assert help_out.exit_code == 0, help_out.output
    help_text = " ".join(help_out.output.split())
    for folder in ("aspects", "journal", "runtime", ".spec-editor"):
        assert folder in help_text


@verifies("COM-2936")
def test_cli_status_no_bridge_warning_when_absent(tmp_path):
    import os
    import subprocess
    import sys

    proj = tmp_path / "proj"
    init_res = CliRunner().invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
    assert init_res.exit_code == 0, init_res.output

    env = os.environ.copy()
    env["SPEC_EDITOR_HOME"] = str(tmp_path / "spec_home")
    env.pop("SPEC_EDITOR_PROJECT", None)
    env.pop("SPEC_EDITOR_PROFILE", None)

    script = (
        "import sys; "
        "sys.modules['spec_editor_core_bridge'] = None; "
        "from src.cli.commands import cli; "
        "cli.main(args=sys.argv[1:], prog_name='spec-editor', standalone_mode=False)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, "status", "-p", str(proj)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    for stream_name, text in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        # Rich wraps long paths across lines; collapse whitespace so tmp_path.name matches.
        cleaned = "".join(text.split()).replace(tmp_path.name, "<tmp>")
        lowered = cleaned.lower()
        assert "bridge capability missing" not in lowered, (
            f"unexpected bridge warning on {stream_name}:\n{text}"
        )
        assert "spec_editor_core_bridge" not in cleaned, (
            f"unexpected bridge reference on {stream_name}:\n{text}"
        )
        assert "bridge" not in lowered, (
            f"unexpected bridge line on {stream_name}:\n{text}"
        )


@verifies("COM-2658", note="rule variants and automatic behaviours in a scenario")
def test_reengineer_scenario_rule_variants(tmp_path):
    """COM-2658 AC-2 (A1, E1): one screen whose test checks a main path and two
    rule variants yields a scenario whose alternative flows name both variants
    and whose automatic behaviours capture system-started actions."""
    from src.cli.commands_agents import model_user_scenarios

    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"expo": "51.0.0"}}), encoding="utf-8"
    )
    app_dir = tmp_path / "app"
    server_dir = tmp_path / "server"
    app_dir.mkdir()
    server_dir.mkdir()
    (server_dir / "index.js").write_text(
        'app.post("/api/checkout", () => {});\n'
        'app.get("/api/checkout/summary", () => {});\n',
        encoding="utf-8",
    )
    (app_dir / "checkout.tsx").write_text(
        "import { useEffect } from 'react';\n"
        "export default function CheckoutScreen() {\n"
        "  useEffect(() => { fetch('/api/checkout/summary'); }, []);\n"
        "  const submit = (total: number) => {\n"
        "    if (total <= 0) { setError('Cart total must be positive'); return; }\n"
        "    return fetch('/api/checkout', { method: 'POST' });\n"
        "  };\n"
        "  return null;\n"
        "}\n",
        encoding="utf-8",
    )
    (app_dir / "checkout.test.tsx").write_text(
        "import CheckoutScreen from './checkout';\n"
        "test('main path: submits checkout order', () => {\n"
        "  expect(CheckoutScreen).toBeDefined();\n"
        "});\n"
        "test('rejects order when coupon is expired', () => {\n"
        "  expect(CheckoutScreen).toBeDefined();\n"
        "});\n"
        "test('applies VIP discount over 100', () => {\n"
        "  expect(CheckoutScreen).toBeDefined();\n"
        "});\n",
        encoding="utf-8",
    )

    result = model_user_scenarios(tmp_path)
    scenarios = {s["name"]: s for s in result["scenarios"]}
    assert "Checkout" in scenarios
    checkout = scenarios["Checkout"]
    alt_names = [a["name"] for a in checkout["alternative_flows"]]
    assert "rejects order when coupon is expired" in alt_names
    assert "applies VIP discount over 100" in alt_names
    assert "Cart total must be positive" in alt_names
    assert any(b["trigger"] == "useEffect" for b in checkout["automatic_behaviours"])


@verifies("COM-2658", note="dedicated scenarios for sign-up gate and each product mode")
def test_reengineer_scenario_signup_gate_and_modes(tmp_path):
    """COM-2658 AC-3 (A2, E2): a fixture app with a sign-up gate tested by its
    own e2e spec and two product modes yields a scenario for the sign-up gate
    and for each product mode."""
    from src.cli.commands_agents import model_user_scenarios

    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"expo": "51.0.0"}}), encoding="utf-8"
    )
    app_dir = tmp_path / "app"
    server_dir = tmp_path / "server"
    e2e_dir = tmp_path / "e2e"
    app_dir.mkdir()
    server_dir.mkdir()
    e2e_dir.mkdir()
    (server_dir / "index.js").write_text(
        'app.post("/api/signup", () => {});\napp.get("/api/listings", () => {});\n',
        encoding="utf-8",
    )
    (app_dir / "dashboard.tsx").write_text(
        "type ProductMode = 'consumer' | 'agent';\n"
        "export default function DashboardScreen({ productMode }: { productMode: ProductMode }) {\n"
        "  if (productMode === 'consumer') {\n"
        "    fetch('/api/listings');\n"
        "  } else if (productMode === 'agent') {\n"
        "    fetch('/api/listings');\n"
        "  }\n"
        "  return null;\n"
        "}\n",
        encoding="utf-8",
    )
    (e2e_dir / "signup-gate.spec.ts").write_text(
        "import { test } from '@playwright/test';\n"
        "test('completes registration and licence verification gate', async ({ page }) => {\n"
        "  await page.goto('/signup');\n"
        "  await page.request.post('/api/signup');\n"
        "});\n",
        encoding="utf-8",
    )

    result = model_user_scenarios(tmp_path)
    scenarios = {s["name"]: s for s in result["scenarios"]}
    assert "Signup Gate" in scenarios
    assert scenarios["Signup Gate"]["kind"] == "gate"
    assert scenarios["Signup Gate"]["e2e_tests"] == ["e2e/signup-gate.spec.ts"]
    assert "POST /api/signup" in scenarios["Signup Gate"]["operations"]
    assert "Consumer Mode" in scenarios
    assert scenarios["Consumer Mode"]["kind"] == "mode"
    assert scenarios["Consumer Mode"]["mode"] == "consumer"
    assert "Agent Mode" in scenarios
    assert scenarios["Agent Mode"]["kind"] == "mode"
    assert scenarios["Agent Mode"]["mode"] == "agent"


@verifies("COM-2658", note="e2e tests used as evidence with covered share reported")
def test_reengineer_scenario_e2e_evidence_share(tmp_path):
    """COM-2658 AC-4 (E3): a fixture project with end-to-end tests uses them as
    evidence on matching scenarios and reports the share of tests covered."""
    from src.cli.commands_agents import model_user_scenarios

    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"expo": "51.0.0"}}), encoding="utf-8"
    )
    app_dir = tmp_path / "app"
    server_dir = tmp_path / "server"
    e2e_dir = tmp_path / "e2e"
    app_dir.mkdir()
    server_dir.mkdir()
    e2e_dir.mkdir()
    (server_dir / "index.js").write_text(
        'app.post("/api/login", () => {});\napp.get("/api/orders", () => {});\n',
        encoding="utf-8",
    )
    (app_dir / "login.tsx").write_text(
        "export default function LoginScreen() {\n"
        "  fetch('/api/login', { method: 'POST' });\n"
        "  return null;\n"
        "}\n",
        encoding="utf-8",
    )
    (app_dir / "orders.tsx").write_text(
        "export default function OrdersScreen() {\n"
        "  fetch('/api/orders');\n"
        "  return null;\n"
        "}\n",
        encoding="utf-8",
    )
    (e2e_dir / "login.spec.ts").write_text(
        "import { test } from '@playwright/test';\n"
        "test('signs in with valid credentials', async ({ page }) => {\n"
        "  await page.goto('/login');\n"
        "});\n",
        encoding="utf-8",
    )
    (e2e_dir / "orders.spec.ts").write_text(
        "import { test } from '@playwright/test';\n"
        "test('lists customer orders', async ({ page }) => {\n"
        "  await page.goto('/orders');\n"
        "});\n",
        encoding="utf-8",
    )
    (e2e_dir / "legacy-export.spec.ts").write_text(
        "import { test } from '@playwright/test';\n"
        "test('downloads legacy export archive', async ({ page }) => {\n"
        "  await page.goto('/legacy-export');\n"
        "});\n",
        encoding="utf-8",
    )

    result = model_user_scenarios(tmp_path)
    scenarios = {s["name"]: s for s in result["scenarios"]}
    assert scenarios["Login"]["e2e_tests"] == ["e2e/login.spec.ts"]
    assert scenarios["Orders"]["e2e_tests"] == ["e2e/orders.spec.ts"]
    e2e = result["e2e_tests"]
    assert e2e["total"] == 3
    assert e2e["covered"] == 2
    assert e2e["share"] == pytest.approx(2 / 3, rel=1e-3)
    assert e2e["covered_files"] == ["e2e/login.spec.ts", "e2e/orders.spec.ts"]
    assert e2e["uncovered_files"] == ["e2e/legacy-export.spec.ts"]


@verifies("COM-2729")
def test_setup_account_config_dir_probe_uses_folder(tmp_path):
    """Account setup writes credentials.config_dir and runs its probe with CLAUDE_CONFIG_DIR."""
    import sys

    import yaml

    from src.providers.mcp_access import McpAccess

    project = tmp_path / "proj"
    cdir = tmp_path / "claude-x"
    ambient = tmp_path / "ambient-other"
    project.mkdir()
    cdir.mkdir()
    ambient.mkdir()
    (cdir / ".credentials.json").write_text("{}", encoding="utf-8")
    (cdir / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "x@example.com"}}),
        encoding="utf-8",
    )

    env_dump = tmp_path / "probe_env.json"
    script = tmp_path / "mcp_probe.py"
    script.write_text(
        "import json, os, sys\n"
        f"open({str(env_dump)!r}, 'w', encoding='utf-8').write(json.dumps(dict(os.environ)))\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    print(json.dumps({'id': req['id'], 'result': {}}), flush=True)\n",
        encoding="utf-8",
    )
    stdio_access = McpAccess(
        transport="stdio",
        config={
            "mcpServers": {
                "spec-editor": {"command": sys.executable, "args": [str(script)]}
            }
        },
        allowed_tools=("get_methodology",),
    )

    with (
        patch(
            "src.providers.provider_setup.build_mcp_access",
            return_value=stdio_access,
        ),
        patch(
            "src.providers.provider_setup.accounts_path",
            return_value=tmp_path / "accounts.yaml",
        ),
    ):
        out = CliRunner().invoke(
            cli,
            [
                "account",
                "setup",
                "x",
                "--provider",
                "claude-code",
                "-p",
                str(project),
                "--login",
                "x@example.com",
                "--config-dir",
                str(cdir),
            ],
            env={
                "SPEC_EDITOR_QUIET": "1",
                "CLAUDE_CONFIG_DIR": str(ambient),
            },
        )

    assert out.exit_code == 0, out.output
    payload = json.loads(out.output)
    assert payload["mcp_probe"]["status"] == "passed", payload

    models = yaml.safe_load((project / "local.yaml").read_text())["llm"]["models"]
    expected_dir = str(cdir.resolve())
    assert models[0]["credentials"]["config_dir"] == expected_dir

    probe_env = json.loads(env_dump.read_text(encoding="utf-8"))
    assert probe_env["CLAUDE_CONFIG_DIR"] == expected_dir


@verifies("COM-2287")
def test_queue_url_no_warning_default_run(tmp_path, capsys, monkeypatch):
    import os

    from src.agents import events

    monkeypatch.delenv("SPEC_EDITOR_QUEUE_URL", raising=False)
    for key in [k for k in os.environ if k.startswith("E2E_")]:
        monkeypatch.delenv(key, raising=False)

    assert not hasattr(events, "_warned_missing_queue_url")

    # Project without local.yaml
    bare_proj = tmp_path / "bare"
    bare_proj.mkdir()
    for _ in range(2):
        assert events.get_queue_url(bare_proj) == f"file://{bare_proj / 'tasks'}"

    # Default project whose local.yaml has no queue_url
    default_proj = tmp_path / "default"
    default_proj.mkdir()
    (default_proj / "local.yaml").write_text("project_slug: demo\n", encoding="utf-8")
    for _ in range(2):
        assert events.get_queue_url(default_proj) == f"file://{default_proj / 'tasks'}"

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert "queue_url" not in captured.err
    assert "Redis" not in captured.err
    assert re.search(r"\[/?[a-z]+\]", captured.out + captured.err) is None
