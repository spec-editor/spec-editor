""""""

import subprocess

import pytest
from click.testing import CliRunner

from src.cli import commands_ui
from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-1340")


class _FakeServer:
    def __init__(self, addr, handler):
        self.server_address = addr
        self.closed = False

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        self.closed = True


class _FakeProc:
    terminated = False
    returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        _FakeProc.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode


def _setup(monkeypatch, tmp_path, running):
    (tmp_path / "index.html").write_text("<html><head></head></html>")
    monkeypatch.setattr(commands_ui, "locate_frontend_bundle", lambda: tmp_path)
    monkeypatch.setattr(
        commands_ui, "_find_mcp", lambda project: 41234 if running else None
    )
    monkeypatch.setattr(commands_ui, "_wait_for_mcp", lambda *args: None)
    # The ports come from the project's registry record (COM-2056), not a free-port probe.
    monkeypatch.setattr(
        "src.config.project_registry.project_ports",
        lambda project: {"ui": 3080, "mcp": 45678},
    )
    monkeypatch.setattr(commands_ui, "ThreadingHTTPServer", _FakeServer)
    opened = []
    monkeypatch.setattr(commands_ui.webbrowser, "open", opened.append)
    popen = []
    monkeypatch.setattr(
        commands_ui.subprocess, "Popen", lambda *a, **k: popen.append(a) or _FakeProc()
    )
    _FakeProc.terminated = False
    return opened, popen


def test_cli_ui_command_starts_mcp_and_stops_on_ctrl_c(monkeypatch, tmp_path):
    opened, popen = _setup(monkeypatch, tmp_path, running=False)
    res = CliRunner().invoke(
        cli, ["ui", "--no-open", "-p", str(tmp_path), "--port", "3999"]
    )
    assert res.exit_code == 0 and "http://127.0.0.1:3999" in res.output, res.output
    assert len(popen) == 1 and _FakeProc.terminated
    assert not opened


def test_cli_ui_command_attaches_to_running_mcp(monkeypatch, tmp_path):
    _, popen = _setup(monkeypatch, tmp_path, running=True)
    res = CliRunner().invoke(cli, ["ui", "--no-open", "-p", str(tmp_path)])
    assert res.exit_code == 0 and "http://127.0.0.1:3080" in res.output, res.output
    assert not popen and not _FakeProc.terminated


def test_ui_command_free_port(monkeypatch, tmp_path):
    _, popen = _setup(monkeypatch, tmp_path, running=False)
    fresh = []
    monkeypatch.setattr(commands_ui, "ensure_fresh_bundle", fresh.append)
    res = CliRunner().invoke(cli, ["ui", "--no-open", "-p", str(tmp_path)])
    assert res.exit_code == 0 and fresh == [tmp_path], res.output
    assert popen[0][0][popen[0][0].index("--port") + 1] == "45678"


def test_ui_command_closes_frontend_and_reaps_failed_child(monkeypatch, tmp_path):
    _, popen = _setup(monkeypatch, tmp_path, running=False)
    import click

    servers = []

    def server(*args):
        instance = _FakeServer(*args)
        servers.append(instance)
        return instance

    def fail(*args):
        raise click.ClickException("MCP failed")

    monkeypatch.setattr(commands_ui, "ThreadingHTTPServer", server)
    monkeypatch.setattr(commands_ui, "_wait_for_mcp", fail)
    res = CliRunner().invoke(cli, ["ui", "--no-open", "-p", str(tmp_path)])
    assert res.exit_code == 1 and "MCP failed" in res.output
    assert servers[0].closed and len(popen) == 1 and _FakeProc.terminated


def test_ui_command_busy_frontend_does_not_spawn_mcp(monkeypatch, tmp_path):
    _, popen = _setup(monkeypatch, tmp_path, running=False)

    def fail(*args):
        raise OSError("Address already in use")

    monkeypatch.setattr(commands_ui, "ThreadingHTTPServer", fail)
    res = CliRunner().invoke(cli, ["ui", "--no-open", "-p", str(tmp_path)])
    assert res.exit_code == 1 and "Address already in use" in res.output
    assert not popen


def test_ui_command_kills_child_that_does_not_terminate():
    class StuckProc(_FakeProc):
        killed = False

        def wait(self, timeout=None):
            if timeout:
                raise subprocess.TimeoutExpired("mcp", timeout)

        def kill(self):
            self.killed = True

    proc = StuckProc()
    commands_ui._stop_mcp(proc)
    assert proc.killed


def test_ui_command_opens_browser_by_default(monkeypatch, tmp_path):
    opened, _ = _setup(monkeypatch, tmp_path, running=True)

    class Timer:
        def __init__(self, delay, callback, args):
            self.callback = callback
            self.args = args

        def start(self):
            self.callback(*self.args)

        def cancel(self):
            pass

    monkeypatch.setattr(commands_ui.threading, "Timer", Timer)
    result = CliRunner().invoke(cli, ["ui", "-p", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert opened == ["http://127.0.0.1:3080"]


def test_ui_command_free_port_refuses_foreign_mcp(monkeypatch, tmp_path):
    import json

    class Response:
        status = 200

        def read(self):
            return json.dumps({"project": {"path": "/another-project"}}).encode()

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args):
            pass

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(commands_ui.http.client, "HTTPConnection", Connection)
    (tmp_path / "runtime").mkdir(exist_ok=True)
    (tmp_path / "runtime" / "mcp-http.json").write_text('{"port":45678}')
    assert commands_ui._find_mcp(tmp_path) is None


@pytest.mark.usefixtures("loopback_listener")
def test_ui_page_injects_mcp_port_and_proxies_to_mcp(tmp_path):
    """Regression of SRC-BUG-744 F2: MCP calls reach the project's MCP server, not the page."""
    import http.client
    import threading
    from functools import partial
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Mcp(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    (tmp_path / "index.html").write_text("<html><head></head></html>")
    mcp = ThreadingHTTPServer(("127.0.0.1", 0), _Mcp)
    handler = type(
        "H",
        (commands_ui._UiHandler,),
        {"project_path": "/p", "mcp_port": mcp.server_address[1]},
    )
    ui = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(handler, directory=str(tmp_path))
    )
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (mcp, ui)]
    for t in threads:
        t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", ui.server_address[1])
        conn.request("GET", "/")
        page = conn.getresponse().read().decode()
        assert f"__SPEC_EDITOR_MCP_PORT__={mcp.server_address[1]}" in page
        conn.request("POST", "/api/mcp", body=b"{}")
        resp = conn.getresponse()
        assert (resp.status, resp.read()) == (200, b"ok")
    finally:
        for s in (mcp, ui):
            s.shutdown()
            s.server_close()


def test_find_mcp_trusts_explicit_control_port(monkeypatch, tmp_path):
    monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", "8088")
    assert commands_ui._find_mcp(tmp_path) == 8088


@verifies("COM-3231")
def test_cli_publish_command_configurable_endpoint(monkeypatch, tmp_path):
    import json
    import sys
    import types

    from src.cli import commands_publish
    from src.config.layered_settings import DEFAULTS, PROJECT_KEYS

    assert "publish_endpoint" in PROJECT_KEYS
    assert (
        DEFAULTS["publish_endpoint"]
        == "https://publish.spec-editor.com/api/v1/publish"
    )

    calls: list[tuple[str, str, dict]] = []

    fake_export = types.ModuleType("src.export.publish_snapshot")

    def _fake_export(project_path, repo_url):
        return {
            "project": str(project_path),
            "repo_url": repo_url,
            "elements": [],
        }

    fake_export.export_publish_snapshot = _fake_export
    monkeypatch.setitem(sys.modules, "src.export.publish_snapshot", fake_export)

    class _FakeResp:
        def __init__(self, url: str):
            self._body = json.dumps({"url": url}).encode("utf-8")

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        calls.append((req.full_url, req.get_method(), body))
        return _FakeResp(f"https://viewer.example/s/{len(calls)}")

    monkeypatch.setattr(commands_publish.urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.delenv("SPEC_EDITOR_PUBLISH_ENDPOINT", raising=False)
    monkeypatch.delenv("SPEC_EDITOR__PUBLISH_ENDPOINT", raising=False)

    runner = CliRunner()

    # 1. Explicitly empty endpoint fails cleanly.
    (tmp_path / "local.yaml").write_text("publish_endpoint: ''\n", encoding="utf-8")
    res_missing = runner.invoke(
        cli,
        ["publish", "-p", str(tmp_path), "--repo-url", "https://github.com/org/repo"],
    )
    assert res_missing.exit_code != 0
    assert "publish endpoint" in res_missing.output.lower()

    # 2. Configured via local.yaml publish_endpoint.
    (tmp_path / "local.yaml").write_text(
        "publish_endpoint: https://yaml.example/upload\n", encoding="utf-8"
    )
    res_yaml = runner.invoke(
        cli,
        ["publish", "-p", str(tmp_path), "--repo-url", "https://github.com/org/repo"],
    )
    assert res_yaml.exit_code == 0, res_yaml.output
    assert "https://viewer.example/s/1" in res_yaml.output
    assert calls[-1][0] == "https://yaml.example/upload"
    assert calls[-1][1] == "POST"
    assert calls[-1][2]["repo_url"] == "https://github.com/org/repo"

    # 3. Environment override via SPEC_EDITOR__PUBLISH_ENDPOINT (LayeredSettings).
    monkeypatch.setenv("SPEC_EDITOR__PUBLISH_ENDPOINT", "https://env.example/upload")
    res_env = runner.invoke(
        cli,
        ["publish", "-p", str(tmp_path), "--repo-url", "https://github.com/org/repo"],
    )
    assert res_env.exit_code == 0, res_env.output
    assert "https://viewer.example/s/2" in res_env.output
    assert calls[-1][0] == "https://env.example/upload"

    # 4. Explicit --endpoint CLI flag overrides env and local.yaml.
    res_flag = runner.invoke(
        cli,
        [
            "publish",
            "-p",
            str(tmp_path),
            "--endpoint",
            "https://flag.example/upload",
            "--repo-url",
            "https://github.com/org/repo",
        ],
    )
    assert res_flag.exit_code == 0, res_flag.output
    assert "https://viewer.example/s/3" in res_flag.output
    assert calls[-1][0] == "https://flag.example/upload"

    # 5. Direct helper call matches contract signature.
    live_url = commands_publish.publish_snapshot_cli(
        path=str(tmp_path),
        endpoint="https://direct.example/upload",
        repo_url="https://github.com/org/repo",
    )
    assert live_url == "https://viewer.example/s/4"
    assert calls[-1][0] == "https://direct.example/upload"
