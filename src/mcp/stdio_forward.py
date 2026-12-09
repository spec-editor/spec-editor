"""Stdio MCP command that forwards to the project's one shared server.

The command never loads the project: it reads JSON-RPC lines from stdin, posts
each to the server address in the project's registry record (``engine_url``) and
writes the answers to stdout. With no server running it starts one shared HTTP
server (under a start lock, so a second command attaches to the one being
started) and forwards to it; only that server process holds the model.
Stdout carries only JSON-RPC messages, and a server this command started is
stopped when stdin closes.

"""

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import IO, Any

from src.tracing import implements, implements_module

implements_module("COM-2543", "COM-2543.forward_stdio_to_server", "COM-2812")
implements_module("COM-2812", "COM-2812.keep_stdio_clean")


STOP_GRACE_S = 5.0
START_TIMEOUT_S = 60.0
PROBE_TIMEOUT_S = 1.0
POST_TIMEOUT_S = 600.0
POLL_INTERVAL_S = 0.2


def record_url(project: Path) -> str | None:
    """``engine_url`` of the project's installation registry record, or ``None``."""
    from src.config.project_identity import load_project_identity
    from src.config.project_registry import project_list, registry_home

    key = load_project_identity(project).key
    record = project_list(registry_home()).get(key) or {}
    return str(record["engine_url"]) if record.get("engine_url") else None


def is_up(url: str | None, timeout_s: float = PROBE_TIMEOUT_S) -> bool:
    """``True`` iff ``GET url`` answers 2xx (the server's MCP health check)."""
    if not url:
        return False
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            return 200 <= int(response.status) < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _try_lock(path: Path) -> bool:
    """Create the start lock; a lock older than the start timeout is stale."""
    try:
        if time.time() - path.stat().st_mtime > START_TIMEOUT_S:
            path.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


def ensure_server(
    project: Path,
    lock_dir: Path | None = None,
    spawned: list[subprocess.Popen] | None = None,
) -> str:
    """The running server's address; starts the shared server or waits for the one starting.

    A server started here is added to ``spawned``.
    """
    url = record_url(project)
    if is_up(url):
        return str(url)
    from src.config.project_registry import registry_home

    home = lock_dir or registry_home()
    home.mkdir(parents=True, exist_ok=True)
    from src.config.project_identity import load_project_identity

    lock = home / f"{load_project_identity(project).key}.mcp-start.lock"
    deadline = time.monotonic() + START_TIMEOUT_S
    locked = _try_lock(lock)
    try:
        if locked:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "src",
                    "mcp",
                    "-p",
                    str(project),
                    "--transport",
                    "http",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            if spawned is not None:
                spawned.append(proc)
        while time.monotonic() < deadline:
            url = record_url(project)
            if is_up(url):
                return str(url)
            time.sleep(POLL_INTERVAL_S)
    finally:
        if locked:
            lock.unlink(missing_ok=True)
    raise RuntimeError(
        f"no spec-editor server for {project} within {START_TIMEOUT_S:.0f}s"
    )


@implements("COM-2812.keep_stdio_clean", silent=True)
def stop_server(proc: subprocess.Popen) -> None:
    """Stop a server this command started, with every process under it."""
    if proc.poll() is not None:
        return
    import psutil

    try:
        root = psutil.Process(proc.pid)
        children = root.children(recursive=True)
    except psutil.Error:
        return
    # SIGINT lets the server run its own cleanup (it removes its registry address).
    for member, sig in [(root, signal.SIGINT)] + [
        (c, signal.SIGTERM) for c in children
    ]:
        try:
            member.send_signal(sig)
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs([root, *children], timeout=STOP_GRACE_S)
    for member in alive:
        try:
            member.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=STOP_GRACE_S)
    try:
        proc.wait(timeout=STOP_GRACE_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=STOP_GRACE_S)


def _decode(body: bytes, content_type: str) -> list[str]:
    """JSON-RPC messages of a response, plain JSON or an event stream."""
    text = body.decode("utf-8", "replace")
    if "text/event-stream" not in content_type:
        return [text.strip()] if text.strip() else []
    return [
        line[5:].strip()
        for line in text.splitlines()
        if line.startswith("data:") and line[5:].strip()
    ]


def forward(url: str, line: str, session: dict[str, str]) -> list[str]:
    """Post one request line to the server; the answer lines (none for notifications)."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session.get("id"):
        headers["Mcp-Session-Id"] = session["id"]
    request = urllib.request.Request(url, data=line.encode(), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=POST_TIMEOUT_S) as response:
            if response.headers.get("Mcp-Session-Id"):
                session["id"] = response.headers["Mcp-Session-Id"]
            return _decode(response.read(), response.headers.get("Content-Type", ""))
    except urllib.error.HTTPError as exc:
        return _decode(exc.read(), exc.headers.get("Content-Type", ""))


def _error(line: str, message: str) -> str | None:
    try:
        req_id = json.loads(line).get("id")
    except (ValueError, AttributeError):
        req_id = None
    if req_id is None:
        return None
    return json.dumps(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": message}}
    )


def _message(answer: str) -> str | None:
    """``answer`` as one JSON-RPC line, or ``None`` when it is not a JSON-RPC message."""
    try:
        value = json.loads(answer)
    except ValueError:
        return None
    items = value if isinstance(value, list) else [value]
    if not items or not all(isinstance(i, dict) and "jsonrpc" in i for i in items):
        return None
    return json.dumps(value, ensure_ascii=False)


@implements("COM-2812.keep_stdio_clean", silent=True)
def run(
    project: Path,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
    server_url: str | None = None,
) -> None:
    """Forward every stdin request to the project's server until stdin closes.

    A server started on the way is stopped before returning; one that was only
    attached to keeps running.

    """
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    url: Any = server_url
    session: dict[str, str] = {}
    spawned: list[subprocess.Popen] = []
    try:
        for raw in stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                url = url or ensure_server(project, spawned=spawned)
                try:
                    answers = forward(url, line, session)
                except urllib.error.URLError as exc:
                    if not isinstance(exc.reason, ConnectionRefusedError):
                        raise
                    # The server was stopped and never got the request: send it
                    # to a new or another shared server (COM-2543).
                    url = ensure_server(project, spawned=spawned)
                    answers = forward(url, line, session)
                messages = [m for m in map(_message, answers) if m]
                if answers and not messages:
                    raise RuntimeError(f"not a JSON-RPC answer: {answers[0][:200]}")
            except (RuntimeError, urllib.error.URLError, OSError) as exc:
                url = None
                error = _error(line, f"spec-editor server unavailable: {exc}")
                messages = [error] if error else []
            for message in messages:
                stdout.write(message + "\n")
            stdout.flush()
    finally:
        for proc in spawned:
            stop_server(proc)
