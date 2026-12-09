"""Shared fixtures for every test under tests/, including top-level files.

The repository conftest re-exports bound_project for plugin and pytester suites;
the binding implementation lives here once for the whole tests tree (REQ-216).
"""

import pytest

from src.tracing import verifies


def pytest_collection_modifyitems(config, items):
    """Keep slow tests out of a run that names no marker expression.

    The project addopts deselect them; an isolated run with ``-o addopts=``
    would otherwise start the 856k-event memory budget (REQ-151, REQ-216).
    """
    if config.getoption("markexpr"):
        return
    slow = [i for i in items if i.get_closest_marker("slow")]
    if slow:
        config.hook.pytest_deselected(items=slow)
        items[:] = [i for i in items if i not in slow]


def _skipped_needs_plugin(report, path: str, line: int) -> None:
    from tests.needs_plugin import NEEDS_PLUGIN

    report.outcome = "skipped"
    report.longrepr = (path, line, f"Skipped: {NEEDS_PLUGIN}")


@pytest.hookimpl(wrapper=True)
@verifies("COM-2816")
def pytest_runtest_makereport(item, call):
    """A test that hits the unavailable-plugin error skips: needs the plugin.

    The error is raised only when no plugin provides the name the test asked
    for, so with a plugin installed the test runs as written. Only a lookup
    made by test code counts: core code that needs the plugin still fails.

    """
    from tests.needs_plugin import failed_for_plugin

    report = yield
    if report.failed and failed_for_plugin(call.excinfo):
        _skipped_needs_plugin(report, str(item.path), (item.location[1] or 0) + 1)
    return report


@pytest.hookimpl(wrapper=True)
@verifies("COM-2816")
def pytest_make_collect_report(collector):
    """A test module whose import needs the plugin skips as a whole."""
    from pathlib import Path

    from tests.needs_plugin import module_needs_plugin

    report = yield
    if (
        report.failed
        and isinstance(collector, pytest.Module)
        and module_needs_plugin(str(report.longrepr), Path.cwd())
    ):
        _skipped_needs_plugin(report, str(collector.path), 0)
    return report


@pytest.fixture(autouse=True)
@verifies("COM-1672", "REQ-216", "REQ-364", "REQ-366")
def bound_project(request, tmp_path, tmp_path_factory, monkeypatch):
    """Isolate the installation and bind every test to its throwaway project."""
    import json

    import yaml

    from src import tracing
    from src.config.project_registry import register_project
    from tests.installation_isolation import _ENV

    if request.node.get_closest_marker("live_environment"):
        yield
        return
    # Tests may undo their own patches mid-test. The process binding and
    # installation paths must survive until this fixture itself tears down.
    with pytest.MonkeyPatch.context() as patch:
        for key, value in _ENV.items():
            patch.setenv(key, value)
        bound = tmp_path
        home = tmp_path_factory.mktemp("installation")
        patch.setenv("SPEC_EDITOR_HOME", str(home))
        patch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(bound / "loop-state"))
        patch.setenv("SPEC_EDITOR_QUEUE_URL", f"file://{bound / 'queue'}")
        manifest = bound / "project.yaml"
        if not manifest.exists():
            manifest.write_text("key: t\n", encoding="utf-8")
        patch.setenv("SPEC_EDITOR_PROJECT", str(bound))
        patch.chdir(bound)
        patch.setattr(tracing, "_process_project", None)
        # Each bound project represents a fresh process. A previous test's
        # telemetry quota must not suppress this project's journal events.
        patch.setattr(tracing, "_rate_window", [0.0, 0, False])
        key = yaml.safe_load(manifest.read_text(encoding="utf-8"))["key"]
        record = register_project(home, key, bound, home=True)
        port = int(_ENV["SPEC_EDITOR_TEST_PORT_BASE"])
        record["ports"] = {"mcp": port, "ui": port + 1}
        (home / "projects.json").write_text(json.dumps({key: record}), encoding="utf-8")
        # Bound after the registration: an unbound process records no span events,
        # so the project's event store starts without the fixture's own calls.
        tracing.bind_from_args_or_env(bound)
        # Setup itself emits events; the test starts with a fresh quota.
        tracing._rate_window[:] = [0.0, 0, False]
        try:
            yield bound
        finally:
            # Finish queued journal writes before restoring the process binding.
            try:
                tracing.drain_op_events()
            finally:
                # Restore test patches before our own context restores the worker.
                monkeypatch.undo()

                # Each test simulates a fresh process: cached SQLite handles
                # and event buses must not accumulate across installations.
                from contextlib import ExitStack

                from src.journal import reset_journal_cache, store
                from src.storage import filesystem

                buses = list(filesystem._event_bus_cache.values())
                filesystem._event_bus_cache.clear()
                with ExitStack() as cleanup:
                    cleanup.callback(store.close_all_journal_connections)
                    cleanup.callback(reset_journal_cache)
                    for bus in buses:
                        cleanup.callback(bus.close)


@pytest.fixture(autouse=True)
def _cli_process(monkeypatch, bound_project):
    """Give each in-process CLI launch the fresh binding of a real process."""
    from click.testing import CliRunner

    from src import tracing

    invoke = CliRunner.invoke

    def invoke_process(self, *args, **kwargs):
        tracing.drain_op_events()
        previous = tracing._process_project
        command = args[0] if args else kwargs.get("cli")
        # The root group runs process startup. A directly invoked subcommand
        # uses the process project already supplied by the binding fixture.
        if (
            command is not None
            and command.callback is not None
            and command.callback.__module__ == "src.cli.commands"
        ):
            tracing._process_project = None
        try:
            return invoke(self, *args, **kwargs)
        finally:
            tracing.drain_op_events()
            tracing._process_project = previous

    monkeypatch.setattr(CliRunner, "invoke", invoke_process)


@pytest.fixture
async def identified_tool_caller(bound_project):
    """Identify authorized tool tests through the real caller context (SRC-BUG-796)."""
    from src.agents import tools

    caller = tools._tool_caller.set("owner")
    project = tools._tool_project_path.set(str(bound_project))
    try:
        yield
    finally:
        tools._tool_project_path.reset(project)
        tools._tool_caller.reset(caller)


@pytest.fixture
@verifies("REQ-215")
def capture_op_events(monkeypatch):
    """The ``(kind, payload)`` events captured by the shared helper.

    Delegates to ``tests.op_event_capture.capture_events``, the one helper the
    plugin tests use too; it leaves out the operation wrapper's spans.
    """
    from tests.op_event_capture import capture_events

    return capture_events(monkeypatch)


@pytest.fixture
@verifies("COM-2816")
def plugin_agent_commands():
    """Skip a test of the agent commands the plugin provides: needs the plugin."""
    from src.cli.commands_agents import commercial_plugin_present
    from tests.needs_plugin import NEEDS_PLUGIN

    if not commercial_plugin_present():
        pytest.skip(NEEDS_PLUGIN)


@pytest.fixture
def usable_model_pool(monkeypatch):
    """Pass the COM-2730 pool preflight in a test about what follows it."""
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool",
        lambda path, **_options: None,
    )


@pytest.fixture
def agent_runtime(monkeypatch):
    """Pass the COM-2815 runtime check in a test with a faked contour start."""
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: True)


@pytest.fixture
def answering_mcp(monkeypatch):
    """Pass the COM-2809 MCP server wait in a test with a faked contour start."""
    monkeypatch.setattr(
        "src.cli.commands_agents.wait_for_project_mcp", lambda path, bound: ""
    )
