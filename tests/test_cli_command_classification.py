"""CLI commands are classified; docs and menu name only public ones."""

import re
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from src.cli import menu
from src.cli.commands import cli
from src.cli.registry import COMMANDS, GROUPS, OPERATOR, PUBLIC, REDUNDANT
from src.config.project_runtime_paths import project_runtime_dir
from src.main import cli as main_cli  # noqa: F401  (registers plugin-free core)
from src.tracing import implements_module, verifies

implements_module("COM-1776", "COM-1777", "COM-2817", "COM-385", "COM-609")


def _core():
    return {
        n
        for n, c in cli.commands.items()
        if (getattr(c.callback, "__module__", "") or "src.").startswith("src.")
    }


def _public():
    return {n for n, s in COMMANDS.items() if s.kind == PUBLIC}


def test_every_core_command_classified():
    assert _core() <= set(COMMANDS)
    assert set(cli.commands) == set(COMMANDS)
    assert {s.kind for s in COMMANDS.values()} <= {PUBLIC, OPERATOR, REDUNDANT}


def test_public_commands_have_help_group_and_example():
    for name in _public():
        spec = COMMANDS[name]
        assert (cli.commands[name].help or "").strip(), name
        assert spec.group in GROUPS, name
        assert spec.example.startswith(f"spec-editor {name}"), name


@verifies("COM-1776", note="help reflects the registered classifications.")
def test_default_help_public_only_all_commands_lists_rest():
    """"""
    default = CliRunner().invoke(cli, ["--help"]).output
    full = CliRunner().invoke(cli, ["--all-commands"]).output
    for name, spec in COMMANDS.items():
        row = re.compile(rf"^\s+{re.escape(name)}\s", re.M)
        assert bool(row.search(default)) == (spec.kind == PUBLIC), name
        assert row.search(full), name
    normalized = " ".join(re.sub(r"-\n\s+", "-", full).split())
    for spec in COMMANDS.values():
        if spec.kind == REDUNDANT:
            assert f"Deprecated: use {spec.replacement}" in normalized
    for group in GROUPS:
        assert group in default


def test_operator_command_still_callable():
    assert CliRunner().invoke(cli, ["gate", "--help"]).exit_code == 0


def test_removed_command_is_no_such_command():
    r = CliRunner().invoke(cli, ["set-trace", "--help"])
    assert r.exit_code != 0 and "No such command" in r.output


@verifies("COM-1776", note="menu entries use the help's group order.")
def test_menu_uses_the_help_groups():
    """"""
    entries = menu.build_entries(cli)
    items = menu.menu_items(entries)
    headings = [item.split("\n", 1)[0] for item in items if "\n" in item]
    used = {COMMANDS[e.argv[0]].group for e, _ in entries if e.argv[0] in COMMANDS}
    assert headings == [f"{group}:" for group in GROUPS if group in used] + ["Help:"]


@pytest.mark.parametrize("hidden", [False, True])
def test_plugin_command_defaults_to_operator(monkeypatch, hidden):
    from src.cli.commands import _PluginCommandsGroup

    monkeypatch.setattr("src.cli.registry.COMMANDS", dict(COMMANDS))
    root = _PluginCommandsGroup(name="spec-editor")
    root._plugins_registered = True
    root.add_command(
        click.Command("plugin-maintenance", help="Maintain the plugin.", hidden=hidden)
    )
    assert "plugin-maintenance" not in CliRunner().invoke(root, ["--help"]).output
    with click.Context(root) as ctx:
        ctx.meta["all_commands"] = True
        assert "plugin-maintenance" in root.get_help(ctx)
    assert CliRunner().invoke(root, ["plugin-maintenance", "--help"]).exit_code == 0


def test_menu_rejects_operator_plugin_entry(monkeypatch):
    class Plugin:
        def register_cli_menu_entries(self):
            return [{"label": "Internal engine", "argv": ["engine"]}]

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [Plugin()])
    assert "Internal engine" not in [e.label for e, _ in menu.build_entries(cli)]


@verifies("COM-1777", note="command entries in docs and the menu are public.")
def test_quickstart_and_menu_name_only_public():
    """"""
    text = (Path(__file__).parent.parent / "docs" / "QUICKSTART.md").read_text()
    named = {
        m for m in re.findall(r"spec-editor ([a-z][a-z-]*)", text) if m in cli.commands
    }
    assert named <= _public(), named - _public()
    menu_names = {
        e.argv[0]
        for e, _ in menu.build_entries(cli)
        if not e.argv[0].startswith("-") and e.argv != menu.SETTINGS_ARGV
    }
    assert menu_names <= _public(), menu_names - _public()


@verifies(
    "COM-2926",
    "COM-2926.flush_cli_op_events",
    note="every public CLI command that runs without a model prints no event store failed at exit.",
)
def test_public_cli_commands_no_event_store_failed(tmp_path):
    """"""
    import os
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor

    root = Path(__file__).resolve().parents[1]
    public = sorted(_public())
    assert public

    def _run_one(name: str) -> tuple[str, subprocess.CompletedProcess[str]]:
        base = tmp_path / name
        home = base / "home"
        home.mkdir(parents=True)
        proj = base / "proj"
        proj.mkdir()
        (proj / "methodology.yaml").write_text(
            "name: test\nversion: '1.0'\naspects: []\n"
        )
        invocations = {
            "init": ["init", "-p", str(base / "init_target"), "--dry-run"],
            "license": ["license", "status"],
            "agents": ["agents", "status"],
            "mcp": ["mcp", "install", "--client", "codex", "--remove", "-p", str(proj)],
        }
        argv = invocations.get(name, [name, "--help"])
        child_env = {
            **os.environ,
            "HOME": str(home),
            "APPDATA": str(home / "AppData/Roaming"),
            "SPEC_EDITOR_HOME": str(home / ".spec-editor"),
            "PYTHONPATH": str(root),
        }
        for var in ("SPEC_EDITOR_QUIET", "SPEC_EDITOR_PROJECT"):
            child_env.pop(var, None)
        proc = subprocess.run(
            [sys.executable, "-m", "src.main", *argv],
            cwd=proj,
            env=child_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return name, proc

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_run_one, public))

    for name, proc in results:
        allowed_exit = proc.returncode == 0 or (
            name == "agents"
            and proc.returncode == 69
            and "commercial plugin" in proc.stdout
        )
        assert allowed_exit, f"{name} exited {proc.returncode}: {proc.stderr}"
        lower_err = proc.stderr.lower()
        assert "event store failed" not in lower_err, f"{name}: {proc.stderr}"
        assert "journal event dropped" not in lower_err, f"{name}: {proc.stderr}"
        assert (
            "cannot schedule new futures after interpreter shutdown" not in lower_err
        ), f"{name}: {proc.stderr}"


@verifies(
    "COM-2926",
    "COM-2926.flush_cli_op_events",
    note="spec-editor agents status in a temporary initialised project exits cleanly with no store error or dropped event and persists op/finished via flush_cli_op_events.",
)
def test_agents_status_subprocess_clean_exit_and_op_finished(tmp_path):
    """"""
    import os
    import sqlite3
    import subprocess
    import sys

    from src.cli.commands_agents import commercial_plugin_present

    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "home"
    home.mkdir(parents=True)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "methodology.yaml").write_text("name: test\nversion: '1.0'\naspects: []\n")

    child_env = {
        **os.environ,
        "HOME": str(home),
        "APPDATA": str(home / "AppData/Roaming"),
        "SPEC_EDITOR_HOME": str(home / ".spec-editor"),
        "PYTHONPATH": str(root),
    }
    for var in ("SPEC_EDITOR_QUIET", "SPEC_EDITOR_PROJECT"):
        child_env.pop(var, None)
    if not commercial_plugin_present():
        child_env["SPEC_EDITOR_PROFILE"] = "oss"

    proc = subprocess.run(
        [sys.executable, "-m", "src.main", "agents", "status", "-p", str(proj)],
        cwd=proj,
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    lower_err = proc.stderr.lower()
    assert "event store failed" not in lower_err, proc.stderr
    assert "journal event dropped" not in lower_err, proc.stderr
    assert "cannot schedule new futures after interpreter shutdown" not in lower_err, (
        proc.stderr
    )

    op_db = project_runtime_dir(proj) / "op_events.db"
    assert op_db.is_file(), "expected op_events.db to be created by CLI tracing"
    with sqlite3.connect(op_db) as conn:
        rows = conn.execute(
            "SELECT event, element_id, operation, outcome "
            "FROM op_events WHERE event = 'op/finished'"
        ).fetchall()
    assert rows, "expected closing op/finished event in the journal"
    assert any(outcome == "ok" for _, _, _, outcome in rows), rows

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "from src import tracing\n"
                "from src.cli import commands\n"
                "from src.main import cli\n"
                "flushed = []\n"
                "_orig_flush = commands.flush_cli_op_events\n"
                "def _track_flush():\n"
                "    flushed.append(True)\n"
                "    return _orig_flush()\n"
                "commands.flush_cli_op_events = _track_flush\n"
                "try:\n"
                "    cli.main(['agents', 'status', '-p', sys.argv[1]])\n"
                "finally:\n"
                "    assert flushed, 'flush_cli_op_events was not called'\n"
                "    w = tracing._op_event_writer\n"
                "    assert w is None or not w.is_alive(), 'writer still alive after cli.main'\n"
            ),
            str(proj),
        ],
        cwd=proj,
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.returncode == 0, probe.stderr
    probe_err = probe.stderr.lower()
    assert "event store failed" not in probe_err, probe.stderr
    assert "journal event dropped" not in probe_err, probe.stderr
    assert "cannot schedule new futures after interpreter shutdown" not in probe_err, (
        probe.stderr
    )
