""""""

import os

from click.testing import CliRunner

from src.agents.duty_runtime import check_duplicate_execution_loops
from src.cli.commands import cli
from src.dispatcher import (
    Dispatcher,
    ProcessOps,
    supervise_project_processes,
    supervise_registered_projects,
)
from src.tracing import implements_module

implements_module(
    "COM-342", note="one dispatcher per installation, one engine per project."
)


def _project(key, running, events, base):
    def alive(kind):
        return running.get((key, kind))

    def start(kind):
        running[(key, kind)] = base + (kind == "loop")
        return running[(key, kind)]

    return Dispatcher(
        ProcessOps(alive, start), lambda t, p: events.append((t, p)), project=key
    )


def test_second_dispatcher_is_refused(tmp_path, usable_model_pool):
    (tmp_path / "runtime").mkdir(exist_ok=True)
    (tmp_path / "runtime" / "dispatcher.pid").write_text(str(os.getpid()))
    out = CliRunner().invoke(
        cli, ["agents", "start", "--installation", "-p", str(tmp_path)]
    )
    assert out.exit_code == 0
    assert f"dispatcher already running (pid {os.getpid()})" in out.output
    assert (tmp_path / "runtime" / "dispatcher.pid").read_text() == str(os.getpid())


def test_second_engine_of_same_project_is_not_started():
    running, events = {}, []
    d = _project("a", running, events, 100)
    assert supervise_project_processes(d) == ["engine", "loop"]
    assert supervise_project_processes(d) == []
    assert [
        p["pid"]
        for t, p in events
        if t == "project/restarted" and p["kind"] == "engine"
    ] == [100]


def test_engines_of_two_projects_run_at_once():
    running, events = {}, []
    ds = {
        "a": _project("a", running, events, 100),
        "b": _project("b", running, events, 200),
    }
    supervise_registered_projects(ds)
    assert running[("a", "engine")] == 100 and running[("b", "engine")] == 200
    assert running[("a", "loop")] == 101 and running[("b", "loop")] == 201


def test_orphan_loop_after_promotion_leaves_exactly_one_loop_and_names_pids():
    """SRC-BUG-749: orphan loop and control-server child loop start together."""
    stopped, asked = [], []
    loops = [{"pid": 4001, "parent_pid": 1}, {"pid": 4002, "parent_pid": 3000}]
    result = check_duplicate_execution_loops(
        loops, 3000, stop=stopped.append, ask=asked.append
    )
    assert result == stopped == [4001]
    assert "4001" in asked[0] and "4002" in asked[0]
