"""agents start / stop --services on temp dirs with stubbed process spawning."""

import os
import subprocess
import sys
import time

import pytest
from click.testing import CliRunner

from src.cli import commands_updown as ud
from src.cli.commands import cli
from src.cli.mcp_clients import CLIENTS
from src.tracing import implements_module, verifies

implements_module("COM-2129", "COM-2130", "COM-3098")
pytestmark = pytest.mark.usefixtures("usable_model_pool")


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home / ".spec-editor"))
    proj = tmp_path / "proj"
    proj.mkdir()
    spawned = []

    def fake_spawn(project, args):
        spawned.append(args[0])
        return os.getpid()  # a live pid, so the second run sees it running

    monkeypatch.setattr(ud, "_spawn", fake_spawn)
    monkeypatch.setattr(ud, "_licensed", lambda: False)
    monkeypatch.setattr(
        ud, "_service_commands", lambda p: {"mcp": ["mcp"], "ui": ["ui"]}
    )
    monkeypatch.setattr(
        ud,
        "_addresses",
        lambda p: {"mcp": "http://127.0.0.1:1/mcp", "web": "http://127.0.0.1:2"},
    )
    store = {}
    monkeypatch.setattr(ud, "_processes", lambda p: dict(store.get(str(p), {})))

    def rec(p, kind, pid):
        d = store.setdefault(str(p), {})
        d.pop(kind, None) if pid is None else d.__setitem__(kind, pid)

    monkeypatch.setattr(ud, "_record_process", rec)
    return proj, spawned, store


def invoke(*args):
    return CliRunner().invoke(cli, list(args))


def test_up_starts_installs_and_prints_addresses(env):
    proj, spawned, store = env
    r = invoke("agents", "start", "--services", "-p", str(proj))
    assert r.exit_code == 0, r.output
    assert spawned == ["mcp", "ui"]
    for name in ud.WORKFLOW_SKILLS:
        skill_file = proj / ud.SKILLS_DIR / name / "SKILL.md"
        assert skill_file.is_file()
    assert not (proj / ".claude" / "skills" / "spec-editor" / "SKILL.md").exists()
    assert "http://127.0.0.1:1/mcp" in r.output and "http://127.0.0.1:2" in r.output


def test_up_is_idempotent(env):
    proj, spawned, store = env
    invoke("agents", "start", "--services", "-p", str(proj))
    mtimes = {
        name: (proj / ud.SKILLS_DIR / name / "SKILL.md").stat().st_mtime_ns
        for name in ud.WORKFLOW_SKILLS
    }
    r = invoke("agents", "start", "--services", "-p", str(proj))
    assert r.exit_code == 0, r.output
    assert spawned == ["mcp", "ui"]
    assert "running" in r.output
    assert "skills: unchanged" in r.output
    for name, mtime in mtimes.items():
        assert (proj / ud.SKILLS_DIR / name / "SKILL.md").stat().st_mtime_ns == mtime


def test_up_dry_run_writes_and_starts_nothing(env):
    proj, spawned, store = env
    r = invoke("agents", "start", "--services", "-p", str(proj), "--dry-run")
    assert r.exit_code == 0, r.output
    assert spawned == [] and store == {}
    assert not (proj / ud.SKILLS_DIR).exists()
    assert "would write" in r.output
    assert "would start" in r.output
    for c in CLIENTS.values():
        assert not c.path(proj).exists()


def test_down_stops_only_this_project(env, monkeypatch):
    proj, spawned, store = env
    killed = []
    monkeypatch.setattr(ud.os, "killpg", lambda pid, sig: killed.append(pid))
    store[str(proj)] = {"mcp": os.getpid(), "ui": os.getpid()}
    store["/other"] = {"mcp": 99999999}
    r = invoke("agents", "stop", "--services", "-p", str(proj))
    assert r.exit_code == 0, r.output
    assert killed == [os.getpid(), os.getpid()]
    assert store[str(proj)] == {}
    assert store["/other"] == {"mcp": 99999999}


def test_down_dry_run_stops_nothing(env, monkeypatch):
    proj, spawned, store = env
    killed = []
    monkeypatch.setattr(ud.os, "killpg", lambda pid, sig: killed.append(pid))
    store[str(proj)] = {"mcp": os.getpid()}
    r = invoke("agents", "stop", "--services", "-p", str(proj), "--dry-run")
    assert r.exit_code == 0 and "would stop" in r.output
    assert killed == [] and store[str(proj)] == {"mcp": os.getpid()}


def test_down_cut_delegates_to_worker_stop(env, monkeypatch):
    proj, spawned, store = env
    monkeypatch.setattr(ud, "_licensed", lambda: True)
    calls = []
    import src.cli.commands_agents as ag

    monkeypatch.setattr(
        ag, "_call", lambda cmd, p, **kw: calls.append((cmd, kw)) or {"status": "ok"}
    )
    r = invoke("agents", "stop", "--services", "-p", str(proj), "--cut")
    assert r.exit_code == 0, r.output
    assert calls == [("worker_stop", {"cut": True, "dry_run": False})]


@verifies(
    "COM-2130", note="unrecorded servers of the project stop, others keep running."
)
def test_stop_services_unrecorded_servers(env, tmp_path):
    """"""
    proj, _spawned, store = env
    other = tmp_path / "other"
    other.mkdir()
    # A stand-in ``src.main``: the real command lines without real servers.
    fake = tmp_path / "fake"
    (fake / "src").mkdir(parents=True)
    (fake / "src" / "__init__.py").write_text("")
    (fake / "src" / "main.py").write_text(
        "import time\nprint('up', flush=True)\ntime.sleep(120)\n"
    )
    children = []

    def start(*args, cwd=fake):
        child = subprocess.Popen(
            [sys.executable, "-m", "src.main", *args],
            cwd=cwd,
            env={**os.environ, "PYTHONPATH": str(fake), "SPEC_EDITOR_PROJECT": ""},
            stdout=subprocess.PIPE,
        )
        children.append(child)
        assert child.stdout.readline().strip() == b"up"
        return child

    try:
        ours = [
            start("ui", "-p", str(proj), "--no-open"),
            start("mcp", "-p", str(proj), "--transport", "http"),
            start("mcp", cwd=proj),
            start("mcp", f"--path={proj}", "--supervised"),
        ]
        kept = [
            start("ui", "-p", str(other), "--no-open"),
            start("mcp", cwd=other),
            start("agents", "status", "-p", str(proj)),
        ]

        r = invoke("agents", "stop", "--services", "-p", str(proj), "--dry-run")
        assert r.exit_code == 0, r.output
        for child in ours:
            assert f"(pid {child.pid})" in r.output
        assert all(c.poll() is None for c in children)

        r = invoke("agents", "stop", "--services", "-p", str(proj))
        assert r.exit_code == 0, r.output
        for child in ours:
            child.wait(timeout=10)
            assert f"stopped (pid {child.pid})" in r.output
        for child in kept:
            assert child.poll() is None
            assert f"(pid {child.pid})" not in r.output
        assert not store.get(str(proj))
    finally:
        for child in children:
            child.kill()
            child.wait()
            child.stdout.close()


# A stand-in ``src`` package: the real command lines without real servers. With
# ``--supervised`` it restarts a server child whenever that child exits.
_STANDIN = """\
import subprocess, sys, time

if "--supervised" in sys.argv:
    child_args = [a for a in sys.argv[1:] if a != "--supervised"]
    while True:
        child = subprocess.Popen(
            [sys.executable, "-m", "src.main", *child_args], stdout=subprocess.PIPE
        )
        child.stdout.readline()
        print(child.pid, flush=True)
        child.wait()
print("up", flush=True)
time.sleep(120)
"""


@pytest.fixture
def standin(tmp_path):
    """``start(*command, project_env=...)`` runs a real stand-in process."""
    fake = tmp_path / "fake"
    (fake / "src" / "mcp").mkdir(parents=True)
    (fake / "bin").mkdir()
    (fake / "src" / "__init__.py").write_text("")
    (fake / "src" / "mcp" / "__init__.py").write_text("")
    for script in ("src/main.py", "src/mcp/server.py", "bin/spec-editor"):
        (fake / script).write_text(_STANDIN)
    (fake / "src" / "__main__.py").write_text("import src.main\n")
    children = []

    def start(*command, project_env=""):
        if command[0] == "spec-editor":
            command = (str(fake / "bin" / "spec-editor"), *command[1:])
        env = {**os.environ, "PYTHONPATH": str(fake), "E2E_PROJECT_DIR": ""}
        env["SPEC_EDITOR_PROJECT"] = str(project_env)
        child = subprocess.Popen(
            [sys.executable, *command], cwd=fake, env=env, stdout=subprocess.PIPE
        )
        children.append(child)
        child.first_line = child.stdout.readline().strip()
        assert child.first_line
        return child

    yield start
    for child in children:
        child.kill()
        child.wait()
        child.stdout.close()


def _projects_pair(tmp_path):
    proj, other = tmp_path / "proj", tmp_path / "other"
    proj.mkdir(exist_ok=True)
    other.mkdir()
    return proj, other


@verifies("COM-2130", note="every way of starting a server is found and stopped.")
def test_stop_services_start_forms(env, standin, tmp_path):
    """"""
    proj, other = _projects_pair(tmp_path)
    ours = [
        standin("-m", "src.main", "ui", "-p", str(proj)),
        standin("spec-editor", "mcp", "-p", str(proj)),
        standin("-m", "src.mcp.server", project_env=proj),
        standin("-X", "utf8", "-W", "ignore", "-m", "src", "ui", f"-p{proj}"),
    ]
    kept = standin("spec-editor", "mcp", "-p", str(other))

    r = invoke("agents", "stop", "--services", "-p", str(proj))

    assert r.exit_code == 0, r.output
    for child in ours:
        child.wait(timeout=10)
        assert f"stopped (pid {child.pid})" in r.output
    assert kept.poll() is None


@verifies("COM-2130", note="the supervisor stops too, so no server comes back.")
def test_stop_services_supervisor_no_restart(env, standin, tmp_path):
    """"""
    import psutil

    proj, _other = _projects_pair(tmp_path)
    supervisor = standin("-m", "src.main", "mcp", "-p", str(proj), "--supervised")
    first = psutil.Process(int(supervisor.first_line))
    # The stand-in really restarts: a killed server child is replaced.
    first.kill()
    second = psutil.Process(int(supervisor.stdout.readline()))
    assert second.pid != first.pid and second.is_running()

    try:
        r = invoke("agents", "stop", "--services", "-p", str(proj))

        assert r.exit_code == 0, r.output
        supervisor.wait(timeout=10)
        # Any child the supervisor started before it died is in its output.
        started = [second.pid, *map(int, supervisor.stdout.read().split())]
        assert not [pid for pid in started if psutil.pid_exists(pid)]
        assert ud._discover(proj) == []
    finally:
        supervisor.kill()
        supervisor.wait(timeout=10)
        for _kind, proc, _supervised in ud._discover(proj):
            proc.kill()
            try:
                proc.wait(timeout=5)
            except psutil.Error:
                pass


@verifies("COM-2130", note="no process of the project stays recorded; others do.")
def test_stop_services_clears_registry(standin, tmp_path, monkeypatch):
    """"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home / ".spec-editor"))
    monkeypatch.setattr(ud, "_licensed", lambda: False)
    proj, other = _projects_pair(tmp_path)
    for folder in (proj, other):
        (folder / "project.yaml").write_text(f"key: {folder.name}\nid: {folder.name}\n")
    ours = {
        kind: standin("-m", "src.main", kind, "-p", str(proj)) for kind in ("ui", "mcp")
    }
    kept = standin("-m", "src.main", "mcp", "-p", str(other))
    for kind, child in ours.items():
        ud._record_process(proj, kind, child.pid)
    ud._record_process(other, "mcp", kept.pid)

    def snapshot():
        return {p: p.read_bytes() for p in (home / ".spec-editor").rglob("*.json")}

    before = snapshot()
    assert before
    r = invoke("agents", "stop", "--services", "-p", str(proj), "--dry-run")
    assert r.exit_code == 0, r.output
    assert snapshot() == before
    assert all(c.poll() is None for c in [*ours.values(), kept])

    r = invoke("agents", "stop", "--services", "-p", str(proj))
    assert r.exit_code == 0, r.output
    for child in ours.values():
        child.wait(timeout=10)
    assert ud._processes(proj) == {}
    assert ud._processes(other) == {"mcp": kept.pid}
    assert kept.poll() is None

    # A record left by an exited process is dropped, not reported as stopped.
    gone = ours["ui"].pid
    ud._record_process(proj, "ui", gone)
    for flags in (("--dry-run",), ()):
        r = invoke("agents", "stop", "--services", "-p", str(proj), *flags)
        assert r.exit_code == 0, r.output
        assert f"(pid {gone})" not in r.output and "ui: not running" in r.output
    assert ud._processes(proj) == {}


@verifies("COM-2130", note="servers are signalled only after the loop stop returns.")
def test_stop_services_loop_first(env, standin, tmp_path, monkeypatch):
    """"""
    import src.cli.commands_agents as ag

    proj, _other = _projects_pair(tmp_path)
    calls = []

    for flags, cut in (((), False), (("--cut",), True)):
        servers = [
            standin("-m", "src.main", kind, "-p", str(proj)) for kind in ("ui", "mcp")
        ]

        def loop_stop(command, path, **kwargs):
            time.sleep(0.2)  # a signal sent before this stop would have landed by now
            calls.append((command, kwargs["cut"], [s.poll() for s in servers]))
            return {"status": "ok"}

        monkeypatch.setattr(ud, "_licensed", lambda: True)
        monkeypatch.setattr(ag, "_call", loop_stop)

        r = invoke("agents", "stop", "--services", "-p", str(proj), *flags)

        assert r.exit_code == 0, r.output
        assert calls[-1] == ("worker_stop", cut, [None, None])
        for server in servers:
            server.wait(timeout=10)
    assert len(calls) == 2


@verifies("COM-2129")
def test_workflow_skills_install_and_links(env, monkeypatch):
    proj, _spawned, _store = env
    monkeypatch.setattr(
        "src.cli.mcp_clients.shutil.which",
        lambda b: f"/usr/bin/{b}" if b in ("claude", "codex") else None,
    )
    legacy = proj / ".claude" / "skills" / "spec-editor" / "SKILL.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("---\nname: spec-editor\n---\nlegacy\n", encoding="utf-8")

    r = invoke("agents", "start", "--services", "-p", str(proj))
    assert r.exit_code == 0, r.output

    assert len(ud.WORKFLOW_SKILLS) == 4
    assert not legacy.exists()
    assert not legacy.parent.exists()

    for name in ud.WORKFLOW_SKILLS:
        assert name.startswith("spec-editor-")
        skill_file = proj / ".agents" / "skills" / name / "SKILL.md"
        assert skill_file.is_file()
        text = skill_file.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert f"name: {name}\n" in text
        assert "description:" in text
        assert any(
            tool in text
            for tool in (
                "search_elements",
                "read_element",
                "write_element",
                "run_validate",
                "code_bindings",
                "impact_report",
            )
        )
        claude_link = proj / ".claude" / "skills" / name
        assert claude_link.is_symlink()
        assert claude_link.resolve() == skill_file.parent.resolve()

    assert not (proj / ".codex" / "skills").exists()

    mtimes = {
        name: (proj / ".agents" / "skills" / name / "SKILL.md").stat().st_mtime_ns
        for name in ud.WORKFLOW_SKILLS
    }
    r2 = invoke("agents", "start", "--services", "-p", str(proj))
    assert r2.exit_code == 0, r2.output
    assert "skills: unchanged" in r2.output
    for name, mtime in mtimes.items():
        assert (
            proj / ".agents" / "skills" / name / "SKILL.md"
        ).stat().st_mtime_ns == mtime


@verifies("COM-2129")
def test_workflow_skills_keep_user_edit_and_dry_run(env, monkeypatch):
    proj, _spawned, _store = env
    monkeypatch.setattr(
        "src.cli.mcp_clients.shutil.which",
        lambda b: f"/usr/bin/{b}" if b == "claude" else None,
    )

    dry = invoke("agents", "start", "--services", "-p", str(proj), "--dry-run")
    assert dry.exit_code == 0, dry.output
    assert "would write" in dry.output
    assert "would link" in dry.output
    assert not (proj / ".agents" / "skills").exists()
    assert not (proj / ".claude" / "skills").exists()

    r1 = invoke("agents", "start", "--services", "-p", str(proj))
    assert r1.exit_code == 0, r1.output

    edited_name = "spec-editor-read-context"
    edited_file = proj / ".agents" / "skills" / edited_name / "SKILL.md"
    user_text = (
        "---\nname: spec-editor-read-context\ndescription: Custom\n---\n\nUser edit.\n"
    )
    edited_file.write_text(user_text, encoding="utf-8")

    stale_name = "spec-editor-write-source"
    stale_file = proj / ".agents" / "skills" / stale_name / "SKILL.md"
    old_managed = ud._render_workflow_skill(
        stale_name, "Old description", "Old body.\n"
    )
    stale_file.write_text(old_managed, encoding="utf-8")

    dry2 = invoke("agents", "start", "--services", "-p", str(proj), "--dry-run")
    assert dry2.exit_code == 0, dry2.output
    assert f".agents/skills/{edited_name}/SKILL.md" in dry2.output
    assert "would refresh" in dry2.output
    assert edited_file.read_text(encoding="utf-8") == user_text
    assert stale_file.read_text(encoding="utf-8") == old_managed

    r2 = invoke("agents", "start", "--services", "-p", str(proj))
    assert r2.exit_code == 0, r2.output
    assert f".agents/skills/{edited_name}/SKILL.md" in r2.output
    assert "kept (edited)" in r2.output
    assert edited_file.read_text(encoding="utf-8") == user_text

    expected_desc, expected_body = ud.WORKFLOW_SKILLS[stale_name]
    assert stale_file.read_text(encoding="utf-8") == ud._render_workflow_skill(
        stale_name, expected_desc, expected_body
    )


@verifies("COM-3098")
def test_workflow_skills_down_removes_only_installed(env, monkeypatch):
    proj, _spawned, _store = env
    killed = []
    monkeypatch.setattr(ud.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(ud.os, "killpg", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(
        "src.cli.mcp_clients.shutil.which",
        lambda b: f"/usr/bin/{b}" if b == "claude" else None,
    )

    r_up = invoke("agents", "start", "--services", "-p", str(proj))
    assert r_up.exit_code == 0, r_up.output

    foreign_skill = proj / ".agents" / "skills" / "sample-foreign" / "SKILL.md"
    foreign_skill.parent.mkdir(parents=True)
    foreign_skill.write_text("foreign skill\n", encoding="utf-8")
    foreign_claude_file = proj / ".claude" / "skills" / "sample-note.md"
    foreign_claude_file.write_text("keep me\n", encoding="utf-8")
    foreign_claude_link = proj / ".claude" / "skills" / "sample-foreign"
    foreign_claude_link.symlink_to(
        os.path.relpath(foreign_skill.parent, foreign_claude_link.parent)
    )

    dry = invoke("agents", "stop", "--services", "-p", str(proj), "--dry-run")
    assert dry.exit_code == 0, dry.output
    assert "would remove" in dry.output
    for name in ud.WORKFLOW_SKILLS:
        assert (proj / ".agents" / "skills" / name / "SKILL.md").is_file()
        assert (proj / ".claude" / "skills" / name).is_symlink()

    r_down = invoke("agents", "stop", "--services", "-p", str(proj))
    assert r_down.exit_code == 0, r_down.output
    for name in ud.WORKFLOW_SKILLS:
        assert not (proj / ".agents" / "skills" / name).exists()
        assert not (proj / ".claude" / "skills" / name).exists()
        assert not (proj / ".claude" / "skills" / name).is_symlink()

    assert foreign_skill.read_text(encoding="utf-8") == "foreign skill\n"
    assert foreign_claude_file.read_text(encoding="utf-8") == "keep me\n"
    assert foreign_claude_link.is_symlink()


@verifies("COM-2129")
def test_start_services_native_receiver_e2e(env, tmp_path, monkeypatch):
    import json
    from pathlib import Path

    native_receiver = pytest.importorskip("spec_editor_core_bridge.receiver")

    from src.mcp import control_contour as cc

    proj, _spawned, store = env
    resolved = str(proj.resolve())
    monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", "41088")

    def _write_descriptor(payload):
        desc = native_receiver.descriptor_path(proj)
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
    assert native_receiver.enabled(proj) is True
    assert native_receiver.receiver_status(proj)["mode"] == "stopped"

    fake_bin = tmp_path / "bin" / "se-server"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SPEC_EDITOR_SE_SERVER_BIN", str(fake_bin))

    launches = []
    live_pids = {os.getpid()}
    real_alive = ud._alive
    monkeypatch.setattr(ud, "_alive", lambda pid: (pid in live_pids) or real_alive(pid))
    monkeypatch.setattr(cc, "_alive", lambda pid: (pid in live_pids) or real_alive(pid))

    class _FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    def fake_popen(argv, **kw):
        pid = 96_000 + len(launches) + 1
        live_pids.add(pid)
        launches.append(list(argv))
        _write_descriptor(
            {
                "version": 1,
                "project": resolved,
                "pid": pid,
                "state": "ready",
                "mode": "receiver",
                "address": "127.0.0.1:41121",
                "token": "a" * 64,
            }
        )
        return _FakeProc(pid)

    monkeypatch.setattr(cc.subprocess, "Popen", fake_popen)

    # 1. --dry-run reports "receiver: would start" without side effects.
    r_dry = invoke("agents", "start", "--services", "-p", str(proj), "--dry-run")
    assert r_dry.exit_code == 0, r_dry.output
    assert "receiver: would start" in r_dry.output
    assert launches == []
    assert store == {}
    assert native_receiver.receiver_status(proj)["mode"] == "stopped"

    # 2. Real start launches se-server --upstream, waits for ready, records PID.
    r_start = invoke("agents", "start", "--services", "-p", str(proj))
    assert r_start.exit_code == 0, r_start.output
    assert len(launches) == 1
    se_argv = launches[0]
    assert se_argv[0] == str(fake_bin)
    assert (
        "--project" in se_argv and se_argv[se_argv.index("--project") + 1] == resolved
    )
    assert (
        "--upstream" in se_argv
        and se_argv[se_argv.index("--upstream") + 1] == "http://127.0.0.1:41088"
    )
    assert native_receiver.receiver_status(proj)["mode"] == "receiver"
    se_pid = store[str(proj)]["receiver"]
    assert se_pid == 96_001
    assert f"receiver: started (pid {se_pid})" in r_start.output

    # 3. Repeat start is idempotent and spawns no duplicate.
    r_repeat = invoke("agents", "start", "--services", "-p", str(proj))
    assert r_repeat.exit_code == 0, r_repeat.output
    assert len(launches) == 1
    assert f"receiver: running (pid {se_pid})" in r_repeat.output

    # 4. Fallback to ensure_receiver when se-server binary is absent.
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
    fallback_calls = []

    def fake_ensure_receiver(p):
        fallback_calls.append(str(Path(p).resolve()))
        live_pids.add(96_999)
        _write_descriptor(
            {
                "version": 1,
                "project": resolved,
                "pid": 96_999,
                "state": "ready",
                "mode": "receiver",
                "address": "127.0.0.1:41122",
                "token": "b" * 64,
            }
        )

    monkeypatch.setattr(native_receiver, "ensure_receiver", fake_ensure_receiver)

    r_fallback = invoke("agents", "start", "--services", "-p", str(proj))
    assert r_fallback.exit_code == 0, r_fallback.output
    assert fallback_calls == [resolved]
    assert native_receiver.receiver_status(proj)["mode"] == "receiver"
    assert store[str(proj)]["receiver"] == 96_999
    assert "receiver: started (pid 96999)" in r_fallback.output


@verifies("COM-2130")
def test_stop_services_native_receiver_e2e(standin, tmp_path, monkeypatch):
    import src.cli.commands_agents as ag

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home / ".spec-editor"))

    proj, other = _projects_pair(tmp_path)
    for folder in (proj, other):
        (folder / "project.yaml").write_text(
            f"key: {folder.name}\nid: {folder.name}\n", encoding="utf-8"
        )

    ui_proc = standin("-m", "src.main", "ui", "-p", str(proj))
    mcp_proc = standin("-m", "src.main", "mcp", "-p", str(proj))
    receiver_proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; print('ready', flush=True); time.sleep(120)",
        ],
        stdout=subprocess.PIPE,
    )
    other_receiver = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; print('ready', flush=True); time.sleep(120)",
        ],
        stdout=subprocess.PIPE,
    )
    try:
        assert receiver_proc.stdout.readline().strip() == b"ready"
        assert other_receiver.stdout.readline().strip() == b"ready"

        ud._record_process(proj, "ui", ui_proc.pid)
        ud._record_process(proj, "mcp", mcp_proc.pid)
        ud._record_process(proj, "receiver", receiver_proc.pid)
        ud._record_process(other, "receiver", other_receiver.pid)

        events = []

        def fake_loop_stop(command, path, **kwargs):
            events.append(
                (
                    "loop_stop",
                    kwargs.get("dry_run"),
                    ui_proc.poll() is None,
                    mcp_proc.poll() is None,
                    receiver_proc.poll() is None,
                )
            )
            return {"status": "ok"}

        monkeypatch.setattr(ud, "_licensed", lambda: True)
        monkeypatch.setattr(ag, "_call", fake_loop_stop)

        real_terminate = ud._terminate

        def tracked_terminate(processes):
            pids = [p.pid for p in processes]
            if receiver_proc.pid in pids:
                events.append(
                    (
                        "receiver_stop",
                        ui_proc.poll() is not None,
                        mcp_proc.poll() is not None,
                    )
                )
            return real_terminate(processes)

        monkeypatch.setattr(ud, "_terminate", tracked_terminate)

        # 1. --dry-run lists receiver without signalling or clearing registry.
        r_dry = invoke("agents", "stop", "--services", "-p", str(proj), "--dry-run")
        assert r_dry.exit_code == 0, r_dry.output
        assert f"receiver: would stop (pid {receiver_proc.pid})" in r_dry.output
        assert receiver_proc.poll() is None
        assert ud._processes(proj).get("receiver") == receiver_proc.pid

        # 2. Real stop shuts down loop, then UI/MCP, then tracked receiver, and clears registry.
        r_stop = invoke("agents", "stop", "--services", "-p", str(proj))
        assert r_stop.exit_code == 0, r_stop.output
        assert f"receiver: stopped (pid {receiver_proc.pid})" in r_stop.output
        ui_proc.wait(timeout=10)
        mcp_proc.wait(timeout=10)
        receiver_proc.wait(timeout=10)

        assert ("loop_stop", False, True, True, True) in events
        assert ("receiver_stop", True, True) in events
        assert events.index(("loop_stop", False, True, True, True)) < events.index(
            ("receiver_stop", True, True)
        )
        assert ud._processes(proj) == {}
        assert ud._processes(other) == {"receiver": other_receiver.pid}
        assert other_receiver.poll() is None
    finally:
        for proc in (receiver_proc, other_receiver):
            proc.kill()
            proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
