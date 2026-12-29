"""Tests for top-level ``spec-editor start`` / ``stop`` and subfolder root discovery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from src.cli import commands_agents, commands_updown
from src.cli.commands import cli
from src.config.engine import find_project_root
from src.tracing import verifies


def _make_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "methodology.yaml").write_text("name: waterfall\n", encoding="utf-8")
    (root / "aspects").mkdir()
    (root / "aspects" / "sources").mkdir()
    (root / "aspects" / "sources" / "SRC-001.md").write_text(
        "---\nid: SRC-001\n---\n", encoding="utf-8"
    )
    return root


def _stub_start_services(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[Path, bool]]
) -> None:
    def fake_start(project: Path, dry_run: bool) -> dict[str, Any]:
        calls.append((project, dry_run))
        return {
            "dry_run": dry_run,
            "services": {"mcp": "would start", "ui": "would start"},
            "addresses": {
                "mcp": "http://127.0.0.1:<auto>/mcp",
                "web": "http://127.0.0.1:<auto>",
            },
        }

    monkeypatch.setattr(commands_updown, "start_services", fake_start)


@verifies("COM-600")
def test_find_project_root_walks_upward_from_deep_subfolder(tmp_path: Path) -> None:
    project = _make_project(tmp_path / "proj")
    deep = project / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    assert find_project_root(deep) == project.resolve()
    assert find_project_root(project) == project.resolve()


@verifies("COM-600")
def test_start_dry_run_from_root_and_subfolder_without_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    sub = project / "src" / "sub"
    sub.mkdir(parents=True)
    calls: list[tuple[Path, bool]] = []
    _stub_start_services(monkeypatch, calls)
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    before = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))

    runner = CliRunner()
    monkeypatch.chdir(project)
    r_root = runner.invoke(cli, ["start", "--dry-run"])
    assert r_root.exit_code == 0, r_root.output

    monkeypatch.chdir(sub)
    r_sub = runner.invoke(cli, ["start", "--dry-run", "--json"])
    assert r_sub.exit_code == 0, r_sub.output
    data = json.loads(r_sub.output)
    assert data["dry_run"] is True

    assert calls == [(project.resolve(), True), (project.resolve(), True)]
    after = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))
    assert after == before


@verifies("COM-600")
def test_start_no_ui_delegates_to_contours_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    sub = project / "pkg" / "deep"
    sub.mkdir(parents=True)

    service_calls: list[tuple[Path, bool]] = []
    _stub_start_services(monkeypatch, service_calls)

    agent_calls: list[dict[str, Any]] = []

    def fake_agents_start(
        role: Any,
        services: bool,
        installation: bool,
        unit: Any,
        dry_run: bool,
        path: str,
        all_projects: bool,
        backend: str | None = None,
    ) -> dict[str, Any]:
        agent_calls.append(
            {
                "services": services,
                "dry_run": dry_run,
                "path": path,
                "backend": backend,
            }
        )
        return {"dry_run": dry_run, "projects": []}

    monkeypatch.setattr(commands_agents.agents_start, "callback", fake_agents_start)
    monkeypatch.chdir(sub)

    result = CliRunner().invoke(
        cli, ["start", "--no-ui", "--dry-run", "--backend", "se-loop"]
    )
    assert result.exit_code == 0, result.output
    assert service_calls == []
    assert agent_calls == [
        {
            "services": False,
            "dry_run": True,
            "path": str(project.resolve()),
            "backend": "se-loop",
        }
    ]


@verifies("COM-600")
def test_stop_dry_run_from_subfolder_without_path_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    sub = project / "src" / "sub"
    sub.mkdir(parents=True)
    calls: list[tuple[Path, bool, bool]] = []

    def fake_stop(proj: Path, cut: bool, dry_run: bool) -> None:
        calls.append((proj, cut, dry_run))

    monkeypatch.setattr(commands_updown, "stop_services", fake_stop)
    monkeypatch.chdir(sub)

    result = CliRunner().invoke(cli, ["stop", "--dry-run", "--cut"])
    assert result.exit_code == 0, result.output
    assert calls == [(project.resolve(), True, True)]


@verifies("COM-600")
def test_start_all_iterates_registered_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _make_project(tmp_path / "p1")
    p2 = _make_project(tmp_path / "p2")
    calls: list[tuple[Path, bool]] = []
    _stub_start_services(monkeypatch, calls)

    monkeypatch.setattr(
        "src.config.project_registry.scope_records",
        lambda path, all_flag: {
            "p1": {"path": str(p1)},
            "p2": {"path": str(p2)},
        },
    )
    monkeypatch.chdir(p1)

    result = CliRunner().invoke(cli, ["start", "--all", "--dry-run", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["dry_run"] is True
    assert len(data["projects"]) == 2
    assert calls == [(p1.resolve(), True), (p2.resolve(), True)]


@verifies("COM-3115", "COM-3115.launch_se_server_control_contour")
def test_ensure_control_contour_native_receiver_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    native_receiver = pytest.importorskip("spec_editor_core_bridge.receiver")

    from src.mcp import control_contour as cc

    project = _make_project(tmp_path / "migrated")
    resolved = str(project.resolve())
    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("SPEC_EDITOR_CONTROL_CONTOUR_BACKEND", raising=False)
    monkeypatch.setattr(cc, "_port_answers", lambda _port: False)

    def _write_descriptor(payload: dict[str, Any]) -> Path:
        desc = native_receiver.descriptor_path(project)
        desc.parent.mkdir(parents=True, exist_ok=True)
        desc.write_text(json.dumps(payload), encoding="utf-8")
        desc.chmod(0o600)
        return desc

    _write_descriptor(
        {
            "version": 1,
            "project": resolved,
            "pid": 42_000,
            "state": "stopped",
            "mode": "stopped",
        }
    )
    assert native_receiver.enabled(project) is True
    assert native_receiver.receiver_status(project)["mode"] == "stopped"

    fake_bin = tmp_path / "bin" / "se-server"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SPEC_EDITOR_SE_SERVER_BIN", str(fake_bin))

    live: set[int] = set()
    monkeypatch.setattr(cc, "_alive", lambda pid: pid in live)
    launches: list[list[str]] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def poll(self) -> None:
            return None

    def fake_popen(argv: list[str], **kw: Any) -> _FakeProc:
        pid = 95_000 + len(launches) + 1
        live.add(pid)
        launches.append(list(argv))
        if argv and argv[0] == str(fake_bin):
            _write_descriptor(
                {
                    "version": 1,
                    "project": resolved,
                    "pid": pid,
                    "state": "ready",
                    "mode": "receiver",
                    "address": "127.0.0.1:41111",
                    "token": "a" * 64,
                }
            )
        return _FakeProc(pid)

    monkeypatch.setattr(cc.subprocess, "Popen", fake_popen)

    # 1. With se-server binary present, ensure_control_contour starts Python MCP
    #    and launches se-server with --upstream pointing at the Python MCP port.
    assert cc.ensure_control_contour(project, port=41_088) == "started"
    assert len(launches) == 2
    assert launches[0][1:4] == ["-m", "src.main", "mcp"]
    se_argv = launches[1]
    assert se_argv[0] == str(fake_bin)
    assert (
        "--project" in se_argv and se_argv[se_argv.index("--project") + 1] == resolved
    )
    assert (
        "--upstream" in se_argv
        and se_argv[se_argv.index("--upstream") + 1] == "http://127.0.0.1:41088"
    )
    assert native_receiver.receiver_status(project)["mode"] == "receiver"

    # Repeat call sees the ready receiver and spawns no duplicate.
    assert cc.ensure_control_contour(project, port=41_088) == "starting"
    assert len(launches) == 2

    # 2. When se-server binary is absent and receiver is stopped, falls back to ensure_receiver.
    _write_descriptor(
        {
            "version": 1,
            "project": resolved,
            "pid": 42_000,
            "state": "stopped",
            "mode": "stopped",
        }
    )
    monkeypatch.setattr(
        cc,
        "se_server_binary",
        lambda *_a, **_kw: (_ for _ in ()).throw(FileNotFoundError("no se-server")),
    )
    fallback_calls: list[str] = []

    def fake_ensure_receiver(proj: str | Path) -> None:
        fallback_calls.append(str(Path(proj).resolve()))
        _write_descriptor(
            {
                "version": 1,
                "project": resolved,
                "pid": 95_999,
                "state": "ready",
                "mode": "receiver",
                "address": "127.0.0.1:41112",
                "token": "b" * 64,
            }
        )

    monkeypatch.setattr(native_receiver, "ensure_receiver", fake_ensure_receiver)

    assert cc.ensure_control_contour(project, port=41_088) == "starting"
    assert fallback_calls == [resolved]
    assert native_receiver.receiver_status(project)["mode"] == "receiver"
    assert len(launches) == 2


@verifies("COM-2129")
def test_start_cli_ensures_native_receiver_and_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    native_receiver = pytest.importorskip("spec_editor_core_bridge.receiver")

    from src.mcp import control_contour as cc

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home / ".spec-editor"))
    monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", "41099")
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)

    project = _make_project(tmp_path / "proj")
    resolved = str(project.resolve())

    def _write_descriptor(payload: dict[str, Any]) -> Path:
        desc = native_receiver.descriptor_path(project)
        desc.parent.mkdir(parents=True, exist_ok=True)
        desc.write_text(json.dumps(payload), encoding="utf-8")
        desc.chmod(0o600)
        return desc

    _write_descriptor(
        {
            "version": 1,
            "project": resolved,
            "pid": 42_000,
            "state": "stopped",
            "mode": "stopped",
        }
    )

    fake_bin = tmp_path / "bin" / "se-server"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SPEC_EDITOR_SE_SERVER_BIN", str(fake_bin))

    spawned: list[str] = []
    store: dict[str, dict[str, int]] = {}
    live_pids: set[int] = {os.getpid()}
    real_alive = commands_updown._alive
    monkeypatch.setattr(
        commands_updown,
        "_alive",
        lambda pid: (pid in live_pids) or real_alive(pid),
    )
    monkeypatch.setattr(
        cc,
        "_alive",
        lambda pid: (pid in live_pids) or real_alive(pid),
    )
    monkeypatch.setattr(
        commands_updown,
        "_spawn",
        lambda _p, args: spawned.append(args[0]) or os.getpid(),
    )
    monkeypatch.setattr(commands_updown, "_licensed", lambda: False)
    monkeypatch.setattr(
        commands_updown,
        "_service_commands",
        lambda _p: {"mcp": ["mcp"], "ui": ["ui"]},
    )
    monkeypatch.setattr(
        commands_updown,
        "_addresses",
        lambda _p: {
            "mcp": "http://127.0.0.1:41099/mcp",
            "web": "http://127.0.0.1:41100",
        },
    )
    monkeypatch.setattr(
        commands_updown, "_processes", lambda p: dict(store.get(str(p), {}))
    )

    def _rec(p: Path, kind: str, pid: int | None) -> None:
        d = store.setdefault(str(p), {})
        d.pop(kind, None) if pid is None else d.__setitem__(kind, pid)

    monkeypatch.setattr(commands_updown, "_record_process", _rec)
    monkeypatch.setattr(commands_agents, "require_usable_model_pool", lambda _p: None)

    se_launches: list[list[str]] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def poll(self) -> None:
            return None

    def fake_popen(argv: list[str], **kw: Any) -> _FakeProc:
        pid = 97_000 + len(se_launches) + 1
        live_pids.add(pid)
        se_launches.append(list(argv))
        _write_descriptor(
            {
                "version": 1,
                "project": resolved,
                "pid": pid,
                "state": "ready",
                "mode": "receiver",
                "address": "127.0.0.1:41131",
                "token": "c" * 64,
            }
        )
        return _FakeProc(pid)

    monkeypatch.setattr(cc.subprocess, "Popen", fake_popen)

    runner = CliRunner()
    monkeypatch.chdir(project)

    # 1. --dry-run reports "receiver: would start" without side effects.
    before = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))
    r_dry = runner.invoke(cli, ["start", "--dry-run"])
    assert r_dry.exit_code == 0, r_dry.output
    assert "receiver: would start" in r_dry.output
    assert spawned == []
    assert se_launches == []
    assert store == {}
    after = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))
    assert after == before

    # 2. Real `spec-editor start` launches receiver and records PID.
    r_start = runner.invoke(cli, ["start"])
    assert r_start.exit_code == 0, r_start.output
    assert len(se_launches) == 1
    assert native_receiver.receiver_status(project)["mode"] == "receiver"
    rec_pid = store[resolved]["receiver"]
    assert rec_pid == 97_001
    assert f"receiver: started (pid {rec_pid})" in r_start.output

    # 3. Repeat `spec-editor start` is idempotent and spawns no duplicate.
    r_repeat = runner.invoke(cli, ["start"])
    assert r_repeat.exit_code == 0, r_repeat.output
    assert len(se_launches) == 1
    assert f"receiver: running (pid {rec_pid})" in r_repeat.output
