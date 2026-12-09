"""COM-1709: with SPEC_EDITOR_HOME set no command touches the real home's registry."""

import json
import os
import pwd
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.storage.registry_path import resolve_registry_path
from src.tracing import implements_module, verifies

implements_module("COM-1709.resolve_registry_path")


def _snapshot(registry):
    return registry.read_bytes() if registry.exists() else None


def test_registry_isolation_commands_leave_real_home_untouched(tmp_path, monkeypatch):
    user = tmp_path / "user"
    registry = user / ".spec-editor" / "projects.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{}\n")
    monkeypatch.setenv("HOME", str(user))
    home = tmp_path / "home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    assert resolve_registry_path() == home / "projects.json"
    project = tmp_path / "proj"
    project.mkdir()
    before = _snapshot(registry)
    runner = CliRunner()
    runner.invoke(cli, ["init", "-p", str(project), "--non-interactive", "--yes"])
    runner.invoke(cli, ["migrate", "-p", str(project), "--yes"])
    # The mcp command serves through src.mcp.server.mcp_server (REQ-216 stale-test update).
    with patch("src.mcp.server.mcp_server"):
        runner.invoke(
            cli, ["mcp", "-p", str(project), "--transport", "stdio"], input=""
        )
    assert _snapshot(registry) == before
    assert not home.exists() or (home / "projects.json").parent == home
    if (home / "projects.json").exists():
        assert isinstance(json.loads((home / "projects.json").read_text()), dict)


@pytest.fixture
def account_registry(tmp_path, monkeypatch):
    """A stand-in OS account; no test resolves the actual account registry."""
    user = tmp_path / "account"
    registry = user / ".spec-editor" / "projects.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b'{"existing": {"path": "/kept"}}\n')
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(user)))
    return registry


def _assert_refusal(registry, key, pid):
    from src.journal.reader import read_events

    events = read_events(
        registry.parent,
        kinds=["installation/live-registry-write-refused"],
        as_dicts=True,
    )
    assert len(events) == 1
    assert {k: events[0]["payload"][k] for k in ("key", "path", "pid")} == {
        "key": key,
        "path": str(registry.resolve()),
        "pid": pid,
    }


@pytest.mark.parametrize(
    "route", ["installation-home", "user-home", "explicit", "symlink"]
)
@pytest.mark.parametrize("writer", ["register", "process"])
@verifies("COM-2789", note="pytest writes through every path alias are refused.")
def test_live_registry_write_refused(
    tmp_path, monkeypatch, account_registry, route, writer
):
    """"""
    from src.cli.commands_updown import _record_process
    from src.config.process_env import TEST_PROCESS_ENV
    from src.config.project_registry import register_project, registry_home

    registry = account_registry
    monkeypatch.delenv(TEST_PROCESS_ENV, raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    if route == "user-home":
        monkeypatch.setenv("HOME", str(registry.parent.parent))
        monkeypatch.delenv("SPEC_EDITOR_HOME", raising=False)
        home = registry_home()
    elif route == "installation-home":
        monkeypatch.setenv("SPEC_EDITOR_HOME", str(registry.parent))
        home = registry_home()
    elif route == "symlink":
        home = tmp_path / "alias"
        home.symlink_to(registry.parent, target_is_directory=True)
    else:
        home = registry.parent
    # Explicit paths and account aliases stay protected when HOME is unrelated.
    if route != "user-home":
        monkeypatch.setenv("HOME", str(tmp_path / "other-user"))
    project = tmp_path / "blocked-project"
    project.mkdir()
    (project / "project.yaml").write_text("key: blocked\n")
    before = registry.read_bytes()
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    with pytest.raises(PermissionError) as refused:
        if writer == "process":
            _record_process(project, "server", 123)
        else:
            register_project(home, "blocked", project)
    assert str(registry.resolve()) in str(refused.value)
    assert registry.read_bytes() == before
    _assert_refusal(registry, "blocked", os.getpid())

    isolated = tmp_path / "isolated"
    register_project(isolated, "allowed", project)
    assert json.loads((isolated / "projects.json").read_text())["allowed"][
        "path"
    ] == str(project)


@pytest.mark.parametrize("manifest_exists", [False, True])
@verifies("COM-2789", note="migration refuses before file/stream/directory changes.")
def test_live_registry_write_refused_migration(
    tmp_path, account_registry, manifest_exists
):
    """"""
    from src.cli.migrate_project_identity import (
        _path_hash_prefix,
        migrate_project_identity,
    )

    registry = account_registry
    project = tmp_path / "migration-project"
    project.mkdir()
    manifest = project / "project.yaml"
    if manifest_exists:
        manifest.write_text("key: migration\nid: stable\n")
    builds = registry.parent / "builds" / project.name
    builds.mkdir(parents=True)
    (builds / "kept").write_bytes(b"build")
    loops = registry.parent / "control-loop.json"
    loops.write_text(json.dumps({str(project): {"pid": 123}}))
    before = {p: p.read_bytes() for p in (registry, loops, builds / "kept")}
    manifest_before = _snapshot(manifest)
    old = _path_hash_prefix(project)
    mutations = []
    store = SimpleNamespace(
        keys=lambda pattern: [f"{old}:tasks:coding"] if pattern.startswith(old) else [],
        rename=lambda *args: mutations.append(args),
        delete=lambda *args: mutations.append(args),
    )
    with pytest.raises(PermissionError) as refused:
        migrate_project_identity(
            project,
            store,
            key="migration",
            home_dir=registry.parent,
            emit=lambda *_: None,
        )
    assert str(registry.resolve()) in str(refused.value)
    assert {p: p.read_bytes() for p in before} == before
    assert _snapshot(manifest) == manifest_before
    assert not (builds.parent / "migration").exists()
    assert mutations == []
    _assert_refusal(registry, "migration", os.getpid())


@pytest.mark.parametrize("mode", ["marked", "pytest-child", "cli", "unmarked"])
@verifies("COM-2789", note="inherited marks protect child interpreters and CLIs.")
def test_live_registry_write_refused_child(
    tmp_path, monkeypatch, account_registry, mode
):
    """"""
    from src.config.process_env import TEST_PROCESS_ENV
    from src.providers.account import build_child_env

    registry = account_registry
    project = tmp_path / "child-project"
    project.mkdir()
    (project / "project.yaml").write_text("key: child\n")
    env = dict(os.environ)
    env.pop(TEST_PROCESS_ENV, None)
    env.pop("PYTEST_CURRENT_TEST", None)
    if mode == "pytest-child":
        env["PYTEST_CURRENT_TEST"] = "parent-test (call)"
    elif mode != "unmarked":
        env[TEST_PROCESS_ENV] = "1"
    env = build_child_env(None, base=env)
    env["SPEC_EDITOR_HOME"] = str(registry.parent)
    env["SPEC_EDITOR_PROJECT"] = str(project)
    env["HOME"] = str(tmp_path / "unrelated-home")
    script = """
import os, pwd, sys
from pathlib import Path
from types import SimpleNamespace
pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=sys.argv[1])
from src.config.project_registry import register_project
project = Path(sys.argv[2])
print(os.getpid(), flush=True)
if sys.argv[3] == 'cli':
    import click
    from src.cli.commands import cli
    from src.cli.commands_updown import _record_process
    @click.command('registry-write-probe')
    def probe():
        _record_process(project, 'server', 123)
    cli.add_command(probe)
    cli(['registry-write-probe'], standalone_mode=False)
else:
    register_project(Path(os.environ['SPEC_EDITOR_HOME']), 'child', project)
"""
    before = registry.read_bytes()
    child = subprocess.run(
        [sys.executable, "-c", script, str(registry.parent.parent), str(project), mode],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    pid = int(child.stdout.splitlines()[0])
    if mode == "unmarked":
        assert child.returncode == 0, child.stderr
        assert json.loads(registry.read_text())["child"]["path"] == str(project)
        from src.journal.reader import read_events

        assert (
            read_events(
                registry.parent, kinds=["installation/live-registry-write-refused"]
            )
            == []
        )
    else:
        assert child.returncode != 0
        assert "PermissionError" in child.stderr, child.stderr
        assert str(registry.resolve()) in child.stderr
        assert registry.read_bytes() == before
        _assert_refusal(registry, "child", pid)
