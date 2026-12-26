"""spec-editor mcp install adapters on temp dirs."""

import json
import os
import re
import socket
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.cli.mcp_clients import CLIENTS
from src.tracing import implements_module, verifies

implements_module("COM-1321", "COM-1322", "COM-1323", "COM-1325", "COM-2983")


ALL = sorted(CLIENTS)


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData/Roaming"))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home / ".spec-editor"))
    monkeypatch.setenv("DSH_HOME", str(home / ".dsh"))
    monkeypatch.setenv("DSH_PROFILE", "web")
    proj = tmp_path / "proj"
    proj.mkdir()
    return proj


def run(proj, name, *extra):
    r = CliRunner().invoke(
        cli, ["mcp", "install", "--client", name, "-p", str(proj), *extra]
    )
    assert r.exit_code == 0, r.output
    return r


def target(proj, name):
    return CLIENTS[name].path(proj)


@verifies("COM-1321", note="check the install contract in temporary directories.")
def _assert_mcp_install_contract(env, name):
    """"""
    import yaml

    f = target(env, name)
    f.parent.mkdir(parents=True, exist_ok=True)
    if CLIENTS[name].fmt == "toml":
        f.write_text('[mcp_servers.other]\ncommand = "x"\n')
    elif CLIENTS[name].fmt == "yaml":
        f.write_text("# foreign comment\n- id: other\n  name: other-plugin\n")
    else:
        f.write_text(
            json.dumps({"keep": 1, CLIENTS[name].key: {"other": {"command": "x"}}})
        )
    sname = CLIENTS[name].server_name(env)
    foreign = f.read_bytes()
    before = f.stat().st_mtime_ns
    run(env, name, "--dry-run")
    assert f.read_bytes() == foreign
    assert f.stat().st_mtime_ns == before
    run(env, name)
    first = f.read_bytes()
    if CLIENTS[name].fmt == "yaml":
        doc = yaml.safe_load(first.decode())
        rows = [
            row
            for item in doc
            if isinstance(item, dict) and isinstance(item.get("insert"), list)
            for row in item["insert"]
        ]
        ours = next(r for r in rows if r.get("id") == sname)
        assert ours["name"] == "@deepseek-ai/dsh-mcp-client"
        assert ours["config"] == {
            "serverName": sname,
            "transport": "stdio",
            "command": "spec-editor",
            "args": ["mcp", "-p", str(env.resolve())],
            "failOnStartupError": False,
        }
        assert any(isinstance(i, dict) and i.get("id") == "other" for i in doc)
    else:
        config = (
            tomllib.loads(first.decode())
            if CLIENTS[name].fmt == "toml"
            else json.loads(first)
        )
        if name == "opencode":
            expected = {
                "type": "local",
                "command": ["spec-editor", "mcp", "-p", str(env.resolve())],
            }
        else:
            expected = {
                "command": "spec-editor",
                "args": ["mcp", "-p", str(env.resolve())],
            }
        assert config[CLIENTS[name].key][sname] == expected
        assert config[CLIENTS[name].key]["other"] == {"command": "x"}
    before = f.stat().st_mtime_ns
    run(env, name)
    assert f.read_bytes() == first
    assert f.stat().st_mtime_ns == before
    run(env, name, "--remove", "--dry-run")
    assert f.read_bytes() == first
    assert f.stat().st_mtime_ns == before
    run(env, name, "--remove")
    assert f.read_bytes() == foreign


@pytest.mark.parametrize("name", ALL, ids=[n.replace("-", "_") for n in ALL])
@verifies("COM-1321", "COM-1325")
def test_mcp_install_idempotent_dry_run_remove_foreign(env, name):
    """"""
    _assert_mcp_install_contract(env, name)


@pytest.mark.parametrize(
    "name",
    ["claude-code", "claude-desktop", "codex", "gemini"],
    ids=["claude_code", "claude_desktop", "codex", "gemini"],
)
@verifies(
    "COM-1321",
    "COM-1321.mcp_install_cmd",
    "COM-1322",
    note="the four mandatory clients share the full contract.",
)
def test_mandatory_clients(env, name):
    """"""
    assert CLIENTS[name].mandatory
    _assert_mcp_install_contract(env, name)


def test_mcp_install_registry_port_change(env, tmp_path):
    reg = tmp_path / "home/.spec-editor"
    reg.mkdir()
    rec = lambda port: json.dumps({"p": {"path": str(env.resolve()), "port": port}})
    (reg / "projects.json").write_text(rec(8001))
    run(env, "cursor")
    f = target(env, "cursor")
    assert "8001" in f.read_text()
    (reg / "projects.json").write_text(rec(9002))
    run(env, "cursor")
    assert "9002" in f.read_text() and "8001" not in f.read_text()


@pytest.mark.parametrize("name", ALL, ids=[n.replace("-", "_") for n in ALL])
def test_mcp_install_entry_appears_and_dry_run_writes_nothing(env, name):
    f = target(env, name)
    run(env, name, "--dry-run")
    assert not f.exists()
    run(env, name)
    text = f.read_text()
    sname = CLIENTS[name].server_name(env)
    if CLIENTS[name].fmt == "json":
        assert sname in json.loads(text)[CLIENTS[name].key]
    elif CLIENTS[name].fmt == "yaml":
        assert f"id: {sname}" in text
        assert f"serverName: {sname}" in text
    else:
        assert f"[mcp_servers.{sname}]" in text


def test_shared_client_file_keeps_other_projects_entries(env, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    for name in ("claude-desktop", "codex"):
        run(env, name)
        run(other, name)
        text = target(env, name).read_text()
        assert "spec-editor-proj" in text and "spec-editor-other" in text
        run(env, name, "--remove")
        text = target(env, name).read_text()
        assert "spec-editor-proj" not in text and "spec-editor-other" in text


@verifies("COM-1323", note="ignore every project-local client file and tasks/.")
def test_init_ignore_rules_cover_machine_path_files_and_tasks(env):
    """"""
    from src.cli.commands_init import _write_ignore_rules

    _write_ignore_rules(env)
    rules = (env / ".gitignore").read_text().splitlines()
    assert "tasks/" in rules and ".cursor/mcp.json" in rules
    assert ".mcp.json" in rules and ".vscode/mcp.json" in rules
    for client in CLIENTS.values():
        if relative := client.project_file(env.resolve()):
            assert relative in rules


@pytest.mark.parametrize("name", ALL, ids=[n.replace("-", "_") for n in ALL])
@verifies("COM-1321", note="install/update/remove preserve foreign bytes.")
def test_mcp_install_foreign_servers_byte_for_byte(env, name):
    """"""
    c = CLIENTS[name]
    f = target(env, name)
    f.parent.mkdir(parents=True, exist_ok=True)
    if c.fmt == "toml":
        foreign = '[mcp_servers.other]\ncommand = "x"\nargs = ["a", "b"]\n'
        f.write_text(foreign)
        run(env, name)
        assert f.read_text().startswith(foreign)
        run(env, name, "--remove")
        assert f.read_text() == foreign
    elif c.fmt == "yaml":
        foreign = (
            "# Cordis profile patch with !!js\n"
            "- id: custom-ui\n"
            "  name: '@deepseek-ai/dsh-client-ui-chat'\n"
            "  config:\n"
            "    mode: !!js/function '() => 1'\n"
        )
        f.write_text(foreign)
        run(env, name)
        assert f.read_text().startswith(foreign)
        # Updating to HTTP endpoint keeps foreign text intact byte-for-byte.
        _registry(env, env.parent, {"ports": {"mcp": 8123}})
        run(env, name)
        assert f.read_text().startswith(foreign)
        assert "transport: streamable-http" in f.read_text()
        run(env, name, "--remove")
        assert f.read_text() == foreign
    else:
        servers = {
            "other": {"command": "x", "args": ["a"]},
            "third": {"url": "http://h/mcp"},
        }
        foreign = (
            '{\r\n "x" : [ 1e2, "\\u0061" ],\r\n "' + c.key + '" : {\r\n'
            '  "other" : { "command" : "x", "args": [ "a" ] },\r\n'
            '  "third" : {"url":"http://h/mcp"}\r\n }, "tail": true\r\n}\r\n'
        ).encode()
        f.write_bytes(foreign)
        run(env, name)
        first = f.read_bytes()
        got = json.loads(first)
        assert {k: got[c.key][k] for k in servers} == servers
        assert b'"x" : [ 1e2, "\\u0061" ]' in first
        assert b'"other" : { "command" : "x", "args": [ "a" ] }' in first
        assert b'"third" : {"url":"http://h/mcp"}' in first
        # Refreshing our entry must also preserve all foreign text.
        _registry(env, env.parent, {"ports": {"mcp": 8123}})
        run(env, name)
        run(env, name, "--remove")
        assert f.read_bytes() == foreign


@pytest.mark.parametrize("name", ALL, ids=[n.replace("-", "_") for n in ALL])
def test_mcp_client_adapter_declares_source_and_check_date(name):
    c = CLIENTS[name]
    assert c.doc.startswith("https://")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", c.checked)


def test_mcp_mandatory_adapters():
    assert {n for n, c in CLIENTS.items() if c.mandatory} == {
        "claude-code",
        "claude-desktop",
        "codex",
        "gemini",
    }


def test_vscode_skips_when_workspace_mcp_json_defines_spec_editor(env):
    (env / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"specEditor": {"command": "x"}}})
    )
    r = run(env, "vscode")
    assert "skipped" in r.output
    assert not target(env, "vscode").exists()


def test_vscode_writes_when_workspace_mcp_json_lacks_spec_editor(env):
    (env / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"other": {"command": "x"}}})
    )
    run(env, "vscode")
    assert "spec-editor" in json.loads(target(env, "vscode").read_text())["servers"]


def _registry(env, tmp_path, rec):
    reg = tmp_path / "home/.spec-editor"
    reg.mkdir(exist_ok=True)
    (reg / "projects.json").write_text(
        json.dumps({"p": {"path": str(env.resolve()), **rec}})
    )


@verifies("COM-1324")
def test_mcp_install_claude_code_registry_http_entry(env, tmp_path):
    """"""
    _registry(
        env,
        tmp_path,
        {"engine_url": "http://127.0.0.1:7001/mcp", "ports": {"mcp": 7002}},
    )
    out = run(env, "claude-code", "--dry-run").output
    assert "'type': 'http'" in out and "http://127.0.0.1:7001/mcp" in out
    assert not target(env, "claude-code").exists()

    _registry(env, tmp_path, {"ports": {"mcp": 7002}})
    out = run(env, "claude-code", "--dry-run").output
    assert "http://127.0.0.1:7002/mcp" in out and "'type': 'http'" in out

    _registry(env, tmp_path, {})
    out = run(env, "claude-code", "--dry-run").output
    assert "'command': 'spec-editor'" in out and "'type': 'http'" not in out


@verifies("COM-1324")
def test_end_to_end_isolated_project_sweep(env, tmp_path):
    """"""
    f = target(env, "claude-code")
    f.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    _registry(env, tmp_path, {"ports": {"mcp": 8001}})
    run(env, "claude-code")
    servers = json.loads(f.read_text())["mcpServers"]
    assert servers["spec-editor"] == {
        "type": "http",
        "url": "http://127.0.0.1:8001/mcp",
    }
    _registry(env, tmp_path, {"ports": {"mcp": 9002}})
    run(env, "claude-code")
    servers = json.loads(f.read_text())["mcpServers"]
    assert servers["spec-editor"]["url"] == "http://127.0.0.1:9002/mcp"
    assert servers["other"] == {"command": "x"}
    first = f.read_text()
    r = run(env, "claude-code")
    assert f.read_text() == first and "unchanged" in r.output


@verifies("COM-2246")
def test_server_start_registers_address(env, tmp_path, monkeypatch):
    """"""
    import src.mcp.server as srv

    reg = tmp_path / "home/.spec-editor"
    reg.mkdir(exist_ok=True)
    (reg / "projects.json").write_text(
        json.dumps(
            {
                "mine": {"path": str(env.resolve()), "ports": {"mcp": 7301}},
                "other": {"path": str(tmp_path / "o"), "ports": {"mcp": 7302}},
            }
        )
    )
    before = json.loads((reg / "projects.json").read_text())

    def served(key, port):
        class Boom(Exception):
            pass

        seen = {}

        def fake_run(*a, **k):
            seen["during"] = json.loads((reg / "projects.json").read_text())
            raise Boom

        monkeypatch.setattr(srv, "run_http_server", fake_run)
        monkeypatch.setattr(srv, "run_with_auto_restart", lambda f: f())
        srv._record_engine_url(key, env.resolve(), port)
        try:
            fake_run()
        except Boom:
            pass
        finally:
            srv._record_engine_url(key, env.resolve(), None)
        return seen["during"]

    during = served("mine", 7301)
    assert during["mine"]["engine_url"] == "http://127.0.0.1:7301/mcp"
    assert during["other"] == before["other"]
    after = json.loads((reg / "projects.json").read_text())
    assert after == before  # removed on stop; path and home unchanged


@verifies("COM-1321", "COM-1323", "COM-2246.register_engine_url")
def _serve_isolated(env, tmp_path, monkeypatch, during):
    """Run the real ``spec-editor mcp --transport http`` on a freshly registered project.

    Record the real registry and journal at the serving boundary. Background
    maintenance is outside this registration test and must not outlive it.

    """
    import threading
    from types import SimpleNamespace

    import yaml

    import src.agents.operator_on_duty as duty
    import src.mcp.loop_down as loop_down
    import src.mcp.server as srv
    from src.config.project_registry import register_project

    (env / "project.yaml").write_text(yaml.safe_dump({"key": "fresh", "name": "Fresh"}))
    (env / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n  - name: modules\n    title: Modules\n"
        "    element_types:\n      - name: module\n        title: Module\n"
    )
    (env / "source").mkdir(exist_ok=True)
    reg = tmp_path / "home/.spec-editor"
    reg.mkdir(exist_ok=True)
    register_project(reg, "fresh", env)
    with socket.socket() as s:  # a free port: a fixed one collides across runs
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    projects = reg / "projects.json"
    listeners = []
    bind = srv.bind_http_server

    def bind_listener(*args, **kwargs):
        listener = bind(*args, **kwargs)
        listeners.append(listener)
        return listener

    def fake_run(handler, host, bound_port, *a, **k):
        during["port"] = bound_port
        during["registry"] = json.loads(projects.read_text())
        during["handler"] = handler
        during["extra"] = during["probe"]() if "probe" in during else None

    monkeypatch.setattr(srv, "run_http_server", fake_run)
    monkeypatch.setattr(srv, "run_with_auto_restart", lambda f: f())
    monkeypatch.setattr(srv, "_start_plugin_services", lambda *a, **k: None)
    monkeypatch.setattr(srv, "_start_parent_watchdog", lambda: None)
    monkeypatch.setattr(srv, "bind_http_server", bind_listener)
    monkeypatch.setattr(srv.MCPHandler, "start_journal_bridge", lambda *a: None)
    # Replace only the server module's thread factory, keeping journal and
    # tracing threads real so their writes are drained by the shared fixture.
    server_threading = SimpleNamespace(**vars(threading))
    server_threading.Thread = lambda *a, **k: SimpleNamespace(start=lambda: None)
    monkeypatch.setattr(srv, "threading", server_threading)
    monkeypatch.setattr(duty, "start_duty_loop", lambda *a, **k: None)
    monkeypatch.setattr(loop_down, "start_loop_down_watch", lambda *a, **k: None)
    try:
        r = CliRunner().invoke(
            cli, ["mcp", "-p", str(env), "--transport", "http", "--port", str(port)]
        )
    finally:
        for listener in listeners:
            listener.server_close()
    return r, projects, port


@verifies("COM-2246", "COM-2246.register_engine_url")
def test_fresh_registration_http_entry(env, tmp_path, monkeypatch, loopback_listener):
    """ """
    during: dict = {}
    r, projects, port = _serve_isolated(env, tmp_path, monkeypatch, during)
    assert r.exit_code == 0, r.output
    url = f"http://127.0.0.1:{port}/mcp"
    assert during["registry"]["fresh"]["engine_url"] == url

    # No manual step: the address is read from the record while the server runs.
    projects.write_text(json.dumps(during["registry"]))
    run(env, "claude-code")
    entry = json.loads(target(env, "claude-code").read_text())["mcpServers"]
    assert entry["spec-editor"] == {"type": "http", "url": url}


@verifies("COM-2246", "COM-2246.register_engine_url")
def test_engine_sweep_isolated_project_registers(
    env, tmp_path, monkeypatch, loopback_listener
):
    """ """
    from src.journal.reader import JournalReader

    during: dict = {}
    r, projects, port = _serve_isolated(env, tmp_path, monkeypatch, during)
    assert r.exit_code == 0, r.output
    url = f"http://127.0.0.1:{port}/mcp"
    assert during["registry"]["fresh"]["engine_url"] == url
    assert during["registry"]["fresh"]["path"] == str(env.resolve())

    started = [
        e for e in JournalReader(env).iter_events() if e.kind == "server/restarted"
    ]
    assert len(started) == 1

    # Stopped: the address is gone, the rest of the record is unchanged.
    after = json.loads(projects.read_text())["fresh"]
    assert "engine_url" not in after
    assert after["path"] == str(env.resolve())


def _fake_mcp_server(posts):
    """A stand-in shared server: GET is the health check, POST answers JSON-RPC."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append((req, self.headers.get("Mcp-Session-Id")))
            if "id" not in req:  # a notification: accepted, no answer
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = json.dumps(
                {"jsonrpc": "2.0", "id": req.get("id"), "result": {"serverInfo": {}}}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "s1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/mcp"


@verifies(
    "COM-2543",
    "COM-2543.forward_stdio_to_server",
    note="bound network waits and cleanup.",
)
def test_forward_stdio_to_server(env, tmp_path, monkeypatch, loopback_listener):
    """"""
    import io
    import threading
    import time

    import yaml

    import src.mcp.stdio_forward as fwd
    from src.config.project_registry import register_engine_url, register_project
    from src.storage.filesystem import FilesystemStorage

    monkeypatch.setattr(fwd, "START_TIMEOUT_S", 5.0)
    monkeypatch.setattr(fwd, "POST_TIMEOUT_S", 2.0)
    opener = fwd.urllib.request.build_opener(fwd.urllib.request.ProxyHandler({}))
    monkeypatch.setattr(fwd.urllib.request, "urlopen", opener.open)
    (env / "project.yaml").write_text(yaml.safe_dump({"key": "fresh", "name": "Fresh"}))
    reg = tmp_path / "home/.spec-editor"
    reg.mkdir(exist_ok=True)
    register_project(reg, "fresh", env)

    def no_load(*a, **k):
        raise AssertionError("the stdio command loaded the project")

    monkeypatch.setattr(FilesystemStorage, "__init__", no_load)
    monkeypatch.setattr("src.mcp.server.mcp_server", no_load)
    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})

    # A server is running: initialize is forwarded, answered, nothing is spawned.
    posts: list = []
    httpd, url = _fake_mcp_server(posts)
    try:
        register_engine_url(reg, "fresh", url)
        monkeypatch.setattr(fwd.subprocess, "Popen", no_load)
        out = io.StringIO()
        t0 = time.monotonic()
        fwd.run(env, stdin=io.StringIO(f"{init}\n{note}\n"), stdout=out)
        assert time.monotonic() - t0 < 2.0
        answers = [json.loads(line) for line in out.getvalue().splitlines()]
        assert answers == [{"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {}}}]
        assert [p[0]["method"] for p in posts] == [
            "initialize",
            "notifications/initialized",
        ]
        assert posts[1][1] == "s1"  # the session id is carried on
    finally:
        httpd.shutdown()
        httpd.server_close()
        register_engine_url(reg, "fresh", None)

    # No server: the first command starts exactly one, a second attaches to it.
    spawned: list = []
    started: list = []

    def fake_popen(argv, **kw):
        spawned.append(argv)

        def boot():
            time.sleep(0.5)
            httpd2, url2 = _fake_mcp_server(posts)
            started.append(httpd2)
            register_engine_url(reg, "fresh", url2)

        threading.Thread(target=boot, daemon=True).start()
        return SimpleNamespace(poll=lambda: 0)  # nothing real to stop

    monkeypatch.setattr(fwd.subprocess, "Popen", fake_popen)
    outs = [io.StringIO(), io.StringIO()]
    cmds = [
        threading.Thread(target=fwd.run, args=(env, io.StringIO(init + "\n"), o))
        for o in outs
    ]
    try:
        for c in cmds:
            c.start()
        for c in cmds:
            c.join(timeout=30)
        assert len(spawned) == 1
        assert spawned[0][-4:] == ["-p", str(env), "--transport", "http"]
        for o in outs:
            assert json.loads(o.getvalue())["result"] == {"serverInfo": {}}
        assert not (reg / "fresh.mcp-start.lock").exists()
    finally:
        for h in started:
            h.shutdown()
            h.server_close()


@verifies(
    "COM-1321", note="global Codex file: one entry per project, foreign text kept."
)
def test_shared_global_file(env, tmp_path):
    """"""
    other = tmp_path / "other"
    other.mkdir()
    f = target(env, "codex")
    f.parent.mkdir(parents=True, exist_ok=True)
    foreign = '# mine\n[mcp_servers.other]\ncommand = "x"\nargs = ["a"]\n'
    f.write_text(foreign)
    run(other, "codex")
    other_entry = f.read_bytes()
    r = run(env, "codex")
    assert str(f) in r.output and "written" in r.output
    text = f.read_text()
    assert text.startswith(foreign)
    for project in (env, other):
        sname = CLIENTS["codex"].server_name(project.resolve())
        assert text.count(f"[mcp_servers.{sname}]") == 1
    assert "codex: unchanged" in run(env, "codex").output
    assert f.read_text() == text
    run(env, "codex", "--remove")
    assert f.read_bytes() == other_entry
    run(other, "codex", "--remove")
    assert f.read_text() == foreign


@verifies("COM-1321", note="same folder name or a dotted one: separate, valid entries.")
def test_shared_global_file_same_folder_name(env, tmp_path):
    """"""
    twin = tmp_path / "elsewhere" / "proj"
    dotted = tmp_path / "my app.v2"
    twin.mkdir(parents=True)
    dotted.mkdir()
    projects = [env, twin, dotted]
    for project in projects:
        run(project, "codex")
    servers = tomllib.loads(target(env, "codex").read_text())["mcp_servers"]
    assert sorted(s["args"][-1] for s in servers.values()) == sorted(
        str(p.resolve()) for p in projects
    )
    run(twin, "codex", "--remove")
    servers = tomllib.loads(target(env, "codex").read_text())["mcp_servers"]
    assert sorted(s["args"][-1] for s in servers.values()) == sorted(
        str(p.resolve()) for p in (env, dotted)
    )


def _prepared_codex(env, tmp_path, monkeypatch):
    """A global Codex file holding another project's entry, with ``codex`` detected."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    codex = bin_dir / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n")
    codex.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    f = target(env, "codex")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(
        b'# mine\nmodel = "m"\n\n[mcp_servers.spec-editor]\n'
        b'command = "spec-editor"\nargs = ["mcp", "-p", "/other/project"]\n'
    )
    return f


def _interactive_init(env, answers):
    r = CliRunner().invoke(cli, ["init", "--path", str(env)], input=answers)
    assert r.exit_code == 0, r.output
    return r.output


@verifies(
    "COM-1323",
    "COM-1323.offer_mcp_install",
    note="default answers leave the global file unchanged.",
)
def test_init_default_answers_leave_global_codex_file_unchanged(
    env, tmp_path, monkeypatch
):
    """"""
    f = _prepared_codex(env, tmp_path, monkeypatch)
    before = f.read_bytes()
    out = _interactive_init(env, "\n" * 60)
    assert "Register the MCP server in codex" in out and str(f) in out
    assert f.read_bytes() == before
    r = CliRunner().invoke(cli, ["init", "--path", str(env), "--non-interactive"])
    assert r.exit_code == 0, r.output
    assert f.read_bytes() == before


@verifies(
    "COM-1321",
    "COM-1321.mcp_install_cmd",
    "COM-1323.offer_mcp_install",
    "COM-1323",
    note="an explicit yes keeps the other project's entry.",
)
def test_init_yes_keeps_other_project_entry_in_shared_global_file(
    env, tmp_path, monkeypatch
):
    """"""
    f = _prepared_codex(env, tmp_path, monkeypatch)
    before = f.read_text()
    # Answer yes to the Codex question only; every other question gets its default.
    real_confirm = click.confirm

    def confirm(text, *args, **kwargs):
        if "Register the MCP server in codex" in text:
            assert str(f) in text and kwargs.get("default") is False
            return True
        return real_confirm(text, *args, **kwargs)

    monkeypatch.setattr(click, "confirm", confirm)
    out = _interactive_init(env, "\n" * 60)
    assert f.read_text().startswith(before)
    servers = tomllib.loads(f.read_text())["mcp_servers"]
    mine = CLIENTS["codex"].server_name(env.resolve())
    assert servers["spec-editor"]["args"][-1] == "/other/project"
    assert servers[mine]["args"][-1] == str(env.resolve())
    assert f"codex: written ({f})" in out.replace("\n", "")


@verifies("COM-1323", "COM-1323.offer_mcp_install")
def test_init_git_status_hides_machine_path_files_and_tasks(env):
    """"""
    r = CliRunner().invoke(cli, ["init", "--path", str(env), "--non-interactive"])
    assert r.exit_code == 0, r.output
    r = CliRunner().invoke(cli, ["mcp", "install", "--all", "-p", str(env)])
    assert r.exit_code == 0, r.output
    (env / "tasks").mkdir(exist_ok=True)
    (env / "tasks" / "task.json").write_text("{}")
    inside = [f for c in CLIENTS.values() if (f := c.project_file(env.resolve()))]
    assert inside and all((env / f).is_file() for f in inside)
    # Not vacuous: stdio entries carry the absolute project path.
    assert any(str(env.resolve()) in (env / f).read_text() for f in inside)
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    listed = [line[3:] for line in status.splitlines()]
    assert not [p for p in listed if p in inside or p.startswith("tasks/")], status


@pytest.mark.parametrize("non_interactive", [False, True])
@verifies(
    "COM-1323",
    "COM-1323.offer_mcp_install",
    note="default answers write no client or external home files outside the installation registry.",
)
def test_init_defaults_preserve_all_files_outside_project(
    env, tmp_path, monkeypatch, non_interactive
):
    """"""
    _prepared_codex(env, tmp_path, monkeypatch)
    home = tmp_path / "home"
    registry = home / ".spec-editor"
    registry.mkdir()
    (registry / "projects.json").write_text("{}\n")

    def snapshot():
        return {
            str(p.relative_to(home)): p.read_bytes()
            for p in home.rglob("*")
            if p.is_file() and p.relative_to(home).parts[0] != ".spec-editor"
        }

    before = snapshot()
    args = ["init", "--path", str(env)]
    if non_interactive:
        args.extend(["--non-interactive", "--yes"])
    result = CliRunner().invoke(cli, args, input="\n" * 60)
    assert result.exit_code == 0, result.output
    assert snapshot() == before


@pytest.mark.parametrize("remove", [False, True])
@verifies(
    "COM-1321",
    "COM-1321.mcp_install_cmd",
    note="the console names the change before any write.",
)
def test_mcp_install_previews_file_and_entry_before_writing(env, monkeypatch, remove):
    """"""
    name = "claude-code"
    file = target(env, name)
    if remove:
        run(env, name)
    previews = []
    echo, write = click.echo, Path.write_bytes

    def record_echo(message=None, *args, **kwargs):
        previews.append(str(message))
        return echo(message, *args, **kwargs)

    def check_write(path, data):
        if path == file:
            assert any(
                str(file) in message
                and "spec-editor = " in message
                and ("remove" if remove else "'command': 'spec-editor'") in message
                for message in previews
            ), previews
        return write(path, data)

    monkeypatch.setattr(click, "echo", record_echo)
    monkeypatch.setattr(Path, "write_bytes", check_write)
    result = run(env, name, *(["--remove"] if remove else []))
    assert f"{name}: {'removed' if remove else 'written'} ({file})" in result.output


@verifies(
    "COM-1321",
    "COM-1321.mcp_install_cmd",
    note="removing an absent entry is a byte-identical no-op.",
)
def test_mcp_install_remove_missing_entry_preserves_toml_bytes(env):
    """"""
    file = target(env, "codex")
    file.parent.mkdir(parents=True)
    foreign = b'# other settings\r\nmodel = "x"\r\n\r\n\r\n'
    file.write_bytes(foreign)
    before = file.stat().st_mtime_ns
    result = run(env, "codex", "--remove")
    assert file.read_bytes() == foreign
    assert file.stat().st_mtime_ns == before
    assert "codex: unchanged" in result.output


@verifies(
    "COM-1321",
    "COM-1321.mcp_install_cmd",
    note="quoted owned tables and subtables stay isolated.",
)
def test_mcp_install_codex_preserves_foreign_comments_and_tables(env):
    """"""
    file = target(env, "codex")
    file.parent.mkdir(parents=True)
    name = CLIENTS["codex"].server_name(env)
    before = '# root\nmodel = "x"\n\n[mcp_servers.other]\ncommand = "other"\n'
    after = '# keep this comment\n[mcp_servers.third]\ncommand = "third"\n'
    file.write_text(
        before + f'\n[mcp_servers."{name}"] # ours\ncommand = "stale"\n'
        f'[mcp_servers."{name}".env]\nTOKEN = "stale"\n' + after
    )
    run(env, "codex")
    first = file.read_text()
    assert first.startswith(before) and first.endswith(after)
    assert tomllib.loads(first)["mcp_servers"][name] == CLIENTS["codex"].entry(
        env, None
    )
    run(env, "codex")
    assert file.read_text() == first
    run(env, "codex", "--remove")
    assert file.read_text() == before + after


@verifies(
    "COM-1321",
    "COM-1321.mcp_install_cmd",
    note="the two explicit client selections are exclusive.",
)
def test_mcp_install_rejects_client_with_all(env):
    """"""
    result = CliRunner().invoke(
        cli, ["mcp", "install", "--client", "codex", "--all", "-p", str(env)]
    )
    assert result.exit_code == 2
    assert "either --client or --all" in result.output
    assert not target(env, "codex").exists()


@verifies("COM-1321", "COM-1322", note="automatic selection uses the adapter registry.")
def test_mcp_install_detects_clients_without_explicit_selection(env, monkeypatch):
    """"""
    from src.cli.mcp_clients import Client

    monkeypatch.setattr(Client, "detected", lambda self: self.mandatory)
    result = CliRunner().invoke(cli, ["mcp", "install", "-p", str(env)])
    assert result.exit_code == 0, result.output
    for name, client in CLIENTS.items():
        assert target(env, name).exists() == client.mandatory


@verifies("COM-1323", note="help and documentation match the registry exactly.")
def test_mcp_help_and_integration_doc_list_registry_clients():
    """"""
    result = CliRunner().invoke(cli, ["mcp", "--help"])
    assert result.exit_code == 0, result.output
    clients = result.output.split("Clients:", 1)[1].split("Options:", 1)[0]
    assert {name.strip() for name in clients.split(",")} == set(CLIENTS)
    doc = (
        Path(__file__).resolve().parents[2] / "docs/EXTENSION_INTEGRATION.md"
    ).read_text()
    clients = doc.split("Supported clients (`--client` names):", 1)[1].split(".", 1)[0]
    assert {name.strip() for name in clients.split(",")} == set(CLIENTS)


@verifies(
    "COM-2812",
    "COM-2812.keep_stdio_clean",
    note="the real command: pure stdout, no process left.",
)
def test_stdio_stdout_and_no_leftover(env, tmp_path):
    """"""
    import psutil
    import yaml

    from src.config.project_registry import project_list, register_project

    (env / "project.yaml").write_text(yaml.safe_dump({"key": "pure", "name": "Pure"}))
    (env / "aspects").mkdir()
    reg = tmp_path / "home/.spec-editor"
    reg.mkdir()
    register_project(reg, "pure", env)
    root = Path(__file__).resolve().parents[2]
    (env / "methodology.yaml").write_bytes(
        (root / "data/methodologies/software.yaml").read_bytes()
    )
    child_env = {**os.environ, "PYTHONPATH": str(root)}
    for name in ("SPEC_EDITOR_QUIET", "SPEC_EDITOR_PROJECT"):
        child_env.pop(name, None)

    def of_project():
        return [
            proc
            for proc in psutil.process_iter(["cmdline"])
            if str(env) in " ".join(proc.info["cmdline"] or [])
        ]

    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    try:
        command = subprocess.Popen(
            [sys.executable, "-m", "src.main", "mcp", "-p", str(env)],
            cwd=env,
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out, err = command.communicate(request + "\n", timeout=100)
        assert command.returncode == 0, err
        messages = [json.loads(line) for line in out.splitlines()]
        assert [m["jsonrpc"] for m in messages] == ["2.0"], out
        assert messages[0]["id"] == 1 and "result" in messages[0], out + err
        assert messages[0]["result"]["tools"], out
        assert of_project() == []
        assert "engine_url" not in project_list(reg)["pure"]
    finally:
        for proc in of_project():
            proc.kill()
            try:
                proc.wait(timeout=5)
            except psutil.Error:
                pass


@verifies(
    "COM-2926",
    "COM-2926.flush_cli_op_events",
    note="mcp install --client codex --remove flushes closing op events before shutdown with empty stderr.",
)
def test_mcp_install_remove_subprocess_clean_exit(env):
    """"""
    import sqlite3

    (env / "methodology.yaml").write_text("name: test\nversion: '1.0'\naspects: []\n")
    run(env, "codex")
    assert target(env, "codex").exists()

    root = Path(__file__).resolve().parents[2]
    child_env = {**os.environ, "PYTHONPATH": str(root)}
    for name in ("SPEC_EDITOR_QUIET", "SPEC_EDITOR_PROJECT"):
        child_env.pop(name, None)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.main",
            "mcp",
            "install",
            "--client",
            "codex",
            "--remove",
            "-p",
            str(env),
        ],
        cwd=env,
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == "", proc.stderr
    assert "codex: removed" in proc.stdout, proc.stdout

    from src.config.project_runtime_paths import project_runtime_dir

    op_db = project_runtime_dir(env) / "op_events.db"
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
                "from src.main import cli\n"
                "_orig = tracing._stop_event_writer_at_exit\n"
                "def _check():\n"
                "    w = tracing._op_event_writer\n"
                "    assert w is None or not w.is_alive(), 'writer still alive at atexit'\n"
                "    _orig()\n"
                "tracing._stop_event_writer_at_exit = _check\n"
                "cli.main(['mcp', 'install', '--client', 'codex', '--remove', '-p', sys.argv[1]])\n"
            ),
            str(env),
        ],
        cwd=env,
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stderr == "", probe.stderr


@verifies(
    "COM-1323",
    "COM-1323.offer_mcp_install",
    note="per-client defaults register only project files, preview existing files before write, and honor yes/no choices.",
)
def test_init_per_client_defaults_and_existing_file_preview(env, tmp_path, monkeypatch):
    from src.cli.commands_core import console as cli_console
    from src.cli.mcp_clients import Client
    from src.cli.mcp_install import http_url

    project = env.resolve()
    detected = {"claude-code", "codex", "vscode"}
    monkeypatch.setattr(Client, "detected", lambda self: self.name in detected)

    codex_file = target(project, "codex")
    codex_file.parent.mkdir(parents=True, exist_ok=True)
    codex_before = (
        b'# mine\nmodel = "m"\n\n[mcp_servers.spec-editor]\n'
        b'command = "spec-editor"\nargs = ["mcp", "-p", "/other/project"]\n'
    )
    codex_file.write_bytes(codex_before)

    vscode_file = target(project, "vscode")
    vscode_file.parent.mkdir(parents=True, exist_ok=True)
    vscode_before = json.dumps(
        {"servers": {"other": {"command": "other-mcp"}}}
    ).encode()
    vscode_file.write_bytes(vscode_before)

    claude_file = target(project, "claude-code")
    assert not claude_file.exists()

    printed: list[str] = []
    prompts: list[tuple[str, object]] = []
    saw_vscode_preview_before_confirm = False
    saw_codex_preview_before_confirm = False
    saw_vscode_preview_before_write = False

    real_print = cli_console.print
    real_confirm = click.confirm
    real_write_bytes = Path.write_bytes

    def _has_preview(messages: list[str], file_path: Path, client_name: str) -> bool:
        client = CLIENTS[client_name]
        sname = client.server_name(project)
        entry = client.entry(project, http_url(project))
        expected = f"{sname} = {entry}"
        return any(str(file_path) in msg and expected in msg for msg in messages)

    def spy_print(*args, **kwargs):
        printed.append(" ".join(str(a) for a in args))
        return real_print(*args, **kwargs)

    def spy_confirm(text, *args, **kwargs):
        nonlocal saw_vscode_preview_before_confirm, saw_codex_preview_before_confirm
        if "Register the MCP server in " in text:
            prompts.append((text, kwargs.get("default")))
            if " in vscode " in text:
                assert vscode_file.read_bytes() == vscode_before
                saw_vscode_preview_before_confirm = _has_preview(
                    printed, vscode_file, "vscode"
                )
            if " in codex " in text:
                assert codex_file.read_bytes() == codex_before
                saw_codex_preview_before_confirm = _has_preview(
                    printed, codex_file, "codex"
                )
        return real_confirm(text, *args, **kwargs)

    def spy_write_bytes(path, data):
        nonlocal saw_vscode_preview_before_write
        if path == vscode_file:
            saw_vscode_preview_before_write = _has_preview(
                printed, vscode_file, "vscode"
            )
        return real_write_bytes(path, data)

    monkeypatch.setattr(cli_console, "print", spy_print)
    monkeypatch.setattr(click, "confirm", spy_confirm)
    monkeypatch.setattr(Path, "write_bytes", spy_write_bytes)

    out = _interactive_init(env, "\n" * 60)

    # E1: one prompt per detected client, default yes for project files and no for external files.
    assert len(prompts) == 3, prompts
    by_client = {}
    for text, default in prompts:
        for name in detected:
            if f"Register the MCP server in {name} (" in text:
                by_client[name] = (text, default)
    assert set(by_client) == detected
    assert str(claude_file) in by_client["claude-code"][0]
    assert by_client["claude-code"][1] is True
    assert str(codex_file) in by_client["codex"][0]
    assert by_client["codex"][1] is False
    assert str(vscode_file) in by_client["vscode"][0]
    assert by_client["vscode"][1] is True

    # E2: existing files were previewed (file path + added entry) before confirmation and write.
    assert saw_vscode_preview_before_confirm, printed
    assert saw_codex_preview_before_confirm, printed
    assert saw_vscode_preview_before_write, printed

    # Default answers register only project-local files and leave global Codex byte-identical.
    url = http_url(project)
    assert claude_file.is_file()
    claude_servers = json.loads(claude_file.read_text())["mcpServers"]
    assert claude_servers["spec-editor"] == CLIENTS["claude-code"].entry(project, url)
    vscode_servers = json.loads(vscode_file.read_text())["servers"]
    assert vscode_servers["other"] == {"command": "other-mcp"}
    assert vscode_servers["spec-editor"] == CLIENTS["vscode"].entry(project, url)
    assert codex_file.read_bytes() == codex_before
    assert "codex: written" not in out

    # A1: explicit yes for claude-code and no for codex writes .mcp.json and leaves global Codex unchanged.
    proj2 = tmp_path / "proj2"
    proj2.mkdir()
    proj2_resolved = proj2.resolve()
    detected.clear()
    detected.update({"claude-code", "codex"})

    def explicit_confirm(text, *args, **kwargs):
        if "Register the MCP server in claude-code (" in text:
            assert kwargs.get("default") is True
            return True
        if "Register the MCP server in codex (" in text:
            assert kwargs.get("default") is False
            return False
        return real_confirm(text, *args, **kwargs)

    monkeypatch.setattr(click, "confirm", explicit_confirm)
    _interactive_init(proj2, "\n" * 60)

    proj2_claude = target(proj2_resolved, "claude-code")
    assert proj2_claude.is_file()
    assert json.loads(proj2_claude.read_text())["mcpServers"]["spec-editor"] == (
        CLIENTS["claude-code"].entry(proj2_resolved, http_url(proj2_resolved))
    )
    assert codex_file.read_bytes() == codex_before


@verifies(
    "COM-2983",
    "COM-2983.sync_agent_instructions",
    note="init with consent writes the marked section once, stays idempotent on second init, and mcp install --remove deletes only the marked section.",
)
def test_init_agent_instruction_section_idempotent_and_remove(env, monkeypatch):
    from src.cli.mcp_clients import Client
    from src.cli.mcp_install import _INSTRUCTIONS_END, _INSTRUCTIONS_START

    project = env.resolve()
    monkeypatch.setattr(Client, "detected", lambda self: self.name == "claude-code")

    claude_md = project / "CLAUDE.md"
    existing = "# Project Instructions\n\nKeep all custom guidance intact.\n"
    claude_md.write_text(existing, encoding="utf-8")

    real_confirm = click.confirm
    grant_instructions = {"value": False}

    def confirm(text, *args, **kwargs):
        if "Register the MCP server in claude-code" in text:
            return True
        if "coding-agent instructions" in text:
            assert str(claude_md) in text
            assert kwargs.get("default") is False
            return grant_instructions["value"]
        return real_confirm(text, *args, **kwargs)

    monkeypatch.setattr(click, "confirm", confirm)

    # Without consent: CLAUDE.md is untouched.
    _interactive_init(env, "\n" * 60)
    assert claude_md.read_text(encoding="utf-8") == existing

    # First init with consent: writes the marked section once with read + update rules.
    grant_instructions["value"] = True
    _interactive_init(env, "\n" * 60)
    after_first = claude_md.read_text(encoding="utf-8")
    assert after_first.startswith(existing)
    assert after_first.count(_INSTRUCTIONS_START) == 1
    assert after_first.count(_INSTRUCTIONS_END) == 1
    assert "get_context_for_file" in after_first
    assert "After changing code" in after_first
    assert "out of date" in after_first

    # Second init with consent: idempotent, still one marked section and unchanged content.
    _interactive_init(env, "\n" * 60)
    assert claude_md.read_text(encoding="utf-8") == after_first
    assert claude_md.read_text(encoding="utf-8").count(_INSTRUCTIONS_START) == 1

    # mcp install --remove removes only the marked section and leaves existing content intact.
    run(env, "claude-code", "--remove")
    assert claude_md.read_text(encoding="utf-8") == existing
    assert _INSTRUCTIONS_START not in claude_md.read_text(encoding="utf-8")


@verifies(
    "COM-2983",
    "COM-2983.sync_agent_instructions",
    note="mcp install honors consent, idempotency, read-only mode, and --remove.",
)
def test_mcp_install_agent_instruction_modes_and_remove(env):
    from src.cli.mcp_install import _INSTRUCTIONS_END, _INSTRUCTIONS_START

    project = env.resolve()
    agents_md = project / "AGENTS.md"
    claude_md = project / "CLAUDE.md"

    # Without consent: neither creates nor modifies the instruction file.
    run(env, "codex")
    assert not agents_md.exists()

    existing = "# Custom Agent Rules\n\nDo not delete this.\n"
    agents_md.write_text(existing, encoding="utf-8")
    run(env, "codex", "--no-instructions")
    assert agents_md.read_text(encoding="utf-8") == existing

    # With consent: writes marked section once with read-before-change and update-after-change rules.
    r1 = run(env, "codex", "--instructions")
    assert "codex instructions: written" in r1.output
    first = agents_md.read_text(encoding="utf-8")
    assert first.startswith(existing)
    assert first.count(_INSTRUCTIONS_START) == 1
    assert first.count(_INSTRUCTIONS_END) == 1
    assert "get_context_for_file" in first
    assert "After changing code" in first
    assert "out of date" in first

    # Second run: idempotent, leaves one section and exact same text.
    r2 = run(env, "codex", "--instructions")
    assert "codex instructions: unchanged" in r2.output
    assert agents_md.read_text(encoding="utf-8") == first

    # Read-only mode: writes only the read-before-change rule and omits update-after-change.
    run(env, "claude-code", "--instructions", "--read-only")
    ro_text = claude_md.read_text(encoding="utf-8")
    assert ro_text.count(_INSTRUCTIONS_START) == 1
    assert ro_text.count(_INSTRUCTIONS_END) == 1
    assert "get_context_for_file" in ro_text
    assert "After changing code" not in ro_text
    assert "out of date" not in ro_text

    # Switching an existing full section to read-only replaces in-place without duplication.
    run(env, "codex", "--instructions", "--read-only")
    codex_ro = agents_md.read_text(encoding="utf-8")
    assert codex_ro.startswith(existing)
    assert codex_ro.count(_INSTRUCTIONS_START) == 1
    assert "get_context_for_file" in codex_ro
    assert "After changing code" not in codex_ro

    # --remove deletes only the marked section and leaves all other content intact.
    run(env, "codex", "--remove")
    assert agents_md.read_text(encoding="utf-8") == existing
    assert _INSTRUCTIONS_START not in agents_md.read_text(encoding="utf-8")

    # --remove on a file containing only the marked section removes it cleanly.
    run(env, "claude-code", "--remove")
    assert not claude_md.exists()
