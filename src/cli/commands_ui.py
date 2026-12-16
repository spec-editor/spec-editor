"""Serve the project's built frontend and proxy its MCP server."""

from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import click

from src.cli.commands import cli, console
from src.cli.commands_updown import _processes, _record_process, _terminate
from src.cli.frontend_bundle import (
    build_checkout_bundle,
    ensure_fresh_bundle,
    locate_frontend_bundle,
)
from src.services.self_update import project_servers
from src.services.web_update import SESSION_HEADER, WebUpdate
from src.tracing import implements, implements_module

implements_module("COM-1340", "COM-2057")


_HOP_HEADERS = {
    "host",
    "connection",
    "transfer-encoding",
    "keep-alive",
    "upgrade",
    "proxy-connection",
}


class _UiHandler(SimpleHTTPRequestHandler):
    """Static files and same-origin MCP, model, SSE and plugin routes."""

    mcp_port = 0
    project_path = ""
    project_key = ""
    update: WebUpdate | None = None

    def _local_request(self) -> bool:
        """The Host, and the Origin if sent, name this UI on the loopback."""
        addr = self.server.server_address
        port = addr[1] if isinstance(addr, tuple) and len(addr) > 1 else 0
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (
            origin is None or origin in {f"http://{host}" for host in hosts}
        )

    @implements("COM-2853.start_web_update", note="served by the UI, never proxied.")
    def _update_route(self) -> bool:
        """GET and POST /api/update: the release result, and the start of an update."""
        if self.update is None or self.path.split("?", 1)[0] != "/api/update":
            return False
        if not self._local_request():
            self.send_error(403, "Only the local web UI may use this route")
        elif self.command == "GET":
            self._send_json(200, self.update.status())
        elif self.command == "POST":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                asked = json.loads(self.rfile.read(length))
                package, version = asked.get("package"), asked.get("version")
                now = asked.get("now") is True
            except (ValueError, AttributeError):
                self.send_error(400, "Invalid JSON")
                return True
            session = self.headers.get(SESSION_HEADER)
            self._send_json(*self.update.start(session, package, version, now))
        else:
            self.send_error(405)
        return True

    def _send_json(self, status: int, answer: dict) -> None:
        body = json.dumps(answer).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass

    def _proxy(self) -> bool:
        path, separator, query = self.path.partition("?")
        if path.startswith("/api/"):
            target = (
                path
                if path.startswith(
                    ("/api/model/", "/api/v1/", "/api/atlas/", "/api/funnel/")
                )
                else path[4:]
            )
        elif path.startswith("/plugins/") or path == "/capabilities":
            target = path
        else:
            return False
        if separator:
            target += "?" + query
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or None
        conn = http.client.HTTPConnection("127.0.0.1", self.mcp_port, timeout=600)
        headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() not in _HOP_HEADERS and k.lower() != "x-project-key"
        }
        headers["X-Project-Key"] = self.project_key  # COM-2057
        try:
            conn.request(self.command, target, body=body, headers=headers)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException):
            conn.close()
            self.send_error(502, "Project MCP server is unavailable")
            return True
        try:
            self.send_response(resp.status)
            for key, value in resp.getheaders():
                if key.lower() not in _HOP_HEADERS:
                    self.send_header(key, value)
            self.end_headers()
            while chunk := resp.read1(8192):
                self.wfile.write(chunk)
                self.wfile.flush()
        finally:
            conn.close()
        return True

    def do_GET(self) -> None:  # noqa: N802
        if self._update_route() or self._proxy():
            return
        if self.path.split("?", 1)[0] in ("/", "/index.html"):
            page = (Path(self.directory) / "index.html").read_text(encoding="utf-8")
            project = json.dumps(self.project_path).replace("<", "\\u003c")
            # REQ-115: the page reaches MCP through the injected port, the same contract the deploy
            # uses for the stand; without it the client posted MCP calls to the page URL (404).
            script = (
                f"<script>window.__SPEC_EDITOR_PROJECT_PATH__={project};"
                f"window.__SPEC_EDITOR_MCP_PORT__={int(self.mcp_port)};"
                f"window.__SPEC_EDITOR_PROJECT_KEY__={json.dumps(self.project_key)};"
            )
            if self.update is not None and self._local_request():
                session = json.dumps(self.update.session)
                script += f"window.__SPEC_EDITOR_UPDATE_SESSION__={session};"
            script += "</script>"
            page = page.replace("<head>", "<head>" + script, 1)
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        if not (self._update_route() or self._proxy()):
            self.send_error(404)

    do_DELETE = do_POST  # noqa: N815
    do_PUT = do_POST  # noqa: N815
    do_PATCH = do_POST  # noqa: N815


def _mcp_running(port: int, project: Path) -> bool:
    """A listening socket is usable only when it serves this project."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        conn.request("GET", "/capabilities")
        response = conn.getresponse()
        data = json.loads(response.read())
        identity = data.get("project") or {}
        return response.status == 200 and identity.get("path") == str(project)
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _find_mcp(project: Path) -> int | None:
    candidates = []
    # An explicit SPEC_EDITOR_CONTROL_PORT wins: runtime/mcp-http.json is rewritten by any
    # server started on this project (a stand copy too), so the live UI pins the blue MCP port.
    # It is trusted as configured: a busy blue server may miss the 0.5 s liveness probe.
    if os.environ.get("SPEC_EDITOR_CONTROL_PORT"):
        return int(os.environ["SPEC_EDITOR_CONTROL_PORT"])
    try:
        record = json.loads((project / "runtime" / "mcp-http.json").read_text())
        candidates.append(int(record["port"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    from src.config.project_registry import project_ports

    candidates.append(project_ports(project)["mcp"])
    return next((port for port in candidates if _mcp_running(port, project)), None)


def _wait_for_mcp(proc: subprocess.Popen, port: int, project: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise click.ClickException(
                f"Project MCP server exited during startup (exit {proc.returncode})."
            )
        if _mcp_running(port, project):
            return
        time.sleep(0.1)
    raise click.ClickException(
        "Project MCP server did not become ready within 60 seconds."
    )


def _stop_mcp(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _restart_servers(project: Path) -> None:
    """Start every other HTTP MCP server of ``project`` again, on the new code.

    A stdio server belongs to the editor that started it and is left alone.
    """
    for kind, proc in project_servers(project):
        if kind != "mcp":
            continue
        args = proc.cmdline()  # type: ignore[attr-defined]
        if not {"http", "--transport=http"} & set(args):
            continue
        cwd, env = proc.cwd(), proc.environ()  # type: ignore[attr-defined]
        old = proc.pid  # type: ignore[attr-defined]
        _terminate([proc])
        child = subprocess.Popen(args, cwd=cwd, env=env, start_new_session=True)
        if _processes(project).get("mcp") == old:
            _record_process(project, "mcp", child.pid)
        if "--port" in args[:-1]:
            # The new UI must find it, not start a second server beside it.
            _wait_for_mcp(child, int(args[args.index("--port") + 1]), project)


@implements("COM-2853.start_web_update", note="the safe restart after the check.")
def _restart_updated(project: Path, port: int) -> None:
    """Restart the project's servers, then replace this UI with the new version."""
    try:
        _restart_servers(project)
    except Exception as exc:  # noqa: BLE001 -- the UI still comes back
        click.echo(f"A project server was not restarted: {exc}", err=True)
    sys.stdout.flush()
    sys.stderr.flush()
    command = [sys.executable, "-P", "-m", "src.main", "ui", "-p", str(project)]
    command += ["--port", str(port), "--no-open"]
    os.execv(sys.executable, command)  # noqa: S606 — our own argv


@cli.command(name="ui")
@click.option(
    "--path",
    "-p",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Project path",
)
@click.option(
    "--port",
    default=None,
    type=click.IntRange(0, 65535),
    help="Frontend port (default: the project record's web UI port)",
)
@click.option("--no-open", is_flag=True, help="Only print the URL")
@click.option(
    "--json", "as_json", is_flag=True, help="Print the start record as one JSON line"
)
@implements("COM-600", note="p/--path and --json like every command.")
def ui_cmd(path: str, port: int | None, no_open: bool, as_json: bool) -> None:
    """Start the project's web interface on 127.0.0.1."""
    from src.config.engine import resolve_project_path

    project = resolve_project_path(Path(path).resolve()) or Path(path).resolve()
    bundle = locate_frontend_bundle() or build_checkout_bundle()
    if bundle is None:
        raise click.ClickException(
            "No built frontend found. Install a wheel that ships it, or set "
            "SPEC_EDITOR_FRONTEND_DIR to a static export of packages/frontend."
        )
    ensure_fresh_bundle(bundle)
    # A stop signal ends the command cleanly (exit 0) and runs the cleanup below.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    server = None
    mcp_proc = None
    browser_timer = None
    restart = threading.Event()
    try:
        # Bind the frontend first: an occupied --port must not orphan an MCP child.
        from src.config.project_identity import load_project_identity
        from src.config.project_registry import project_ports

        if port is None:
            port = project_ports(project)["ui"]
        handler = type(
            "Handler",
            (_UiHandler,),
            {
                "project_path": str(project),
                "project_key": load_project_identity(project).key,
            },
        )
        server = ThreadingHTTPServer(
            ("127.0.0.1", port), partial(handler, directory=str(bundle))
        )
        mcp_port = _find_mcp(project)
        if mcp_port is None:
            mcp_port = project_ports(project)["mcp"]  # COM-2056: the recorded port
            mcp_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "src.main",
                    "mcp",
                    "-p",
                    str(project),
                    "--transport",
                    "http",
                    "--port",
                    str(mcp_port),
                ],
                env={
                    **os.environ,
                    "SPEC_EDITOR_PROJECT": str(project),
                    # COM-2057: started from a project folder, the child must import
                    # this same `src`, not whatever the folder or site-packages hold.
                    "PYTHONPATH": os.pathsep.join(
                        p
                        for p in (
                            str(Path(__file__).resolve().parents[2]),
                            os.environ.get("PYTHONPATH", ""),
                        )
                        if p
                    ),
                },
            )
            _wait_for_mcp(mcp_proc, mcp_port, project)
        handler.mcp_port = mcp_port  # type: ignore[attr-defined]  # class attribute set at runtime

        def request_restart() -> None:
            restart.set()
            server.shutdown()

        handler.update = WebUpdate(project, request_restart)  # type: ignore[attr-defined]
        bound_port = server.server_address[1]
        url = f"http://127.0.0.1:{bound_port}"
        if as_json:
            click.echo(
                json.dumps({"url": url, "mcp_port": mcp_port, "project": str(project)}),
                nl=True,
            )
        else:
            console.print(url)
        if not no_open:
            browser_timer = threading.Timer(0.5, webbrowser.open, args=(url,))
            browser_timer.daemon = True
            browser_timer.start()
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        if browser_timer is not None:
            browser_timer.cancel()
        if server is not None:
            server.server_close()
        if mcp_proc is not None:
            _stop_mcp(mcp_proc)
    if restart.is_set():
        _restart_updated(project, bound_port)
