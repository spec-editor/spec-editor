"""E2E: trace level set from outside reaches a running MCP server process.

The server runs as a separate process on a temp project; the level is set
through tracestorage from the test process, and `query_runtime` of the server
shows the events without a restart.

References:
    COM-758: effective level filters op events; delivery events always recorded
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.tracing import verifies

pytestmark = pytest.mark.usefixtures("loopback_listener")

from src.journal.store import append_op_event
from src.storage.trace_config import set_trace
from tests.installation_isolation import allocate_worker_port, stop_process

ROOT = Path(__file__).resolve().parent.parent
ELEMENT = "MOD-004"


def _make_project(tmp_path: Path) -> Path:
    project = tmp_path / "test-project"
    (project / "aspects" / "modules").mkdir(parents=True)
    (project / "source").mkdir()
    (project / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n  - name: modules\n    title: Modules\n"
        "    element_types:\n      - name: module\n        title: Module\n",
        encoding="utf-8",
    )
    # The server starts only for a project with a key (COM-1361).
    (project / "project.yaml").write_text("key: t\n", encoding="utf-8")
    return project


def _free_port() -> int:
    return allocate_worker_port()


def _call(port: int, name: str, args: dict) -> dict:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(
        "POST",
        "/mcp",
        body=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    data = json.loads(conn.getresponse().read())
    conn.close()
    return json.loads(data["result"]["content"][0]["text"])


@pytest.fixture
def server(tmp_path: Path, loopback_listener):
    project = _make_project(tmp_path)
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k != "SPEC_EDITOR_PLUGINS_PATH"}
    env["SPEC_EDITOR_PROJECT"] = str(project)
    env["SPEC_EDITOR_LOG_BEGIN_END"] = "1"
    proc = subprocess.Popen(  # noqa: S603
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
            str(port),
        ],
        cwd=project,
        env={**env, "PYTHONPATH": str(ROOT)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            pytest.fail("MCP server process exited during startup")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.2)
    else:
        stop_process(proc)
        pytest.fail("MCP server did not start")
    try:
        yield project, port
    finally:
        stop_process(proc)


def _wait_for_events(
    port: int, project: Path, predicate, timeout: float = 15.0
) -> list[dict]:
    deadline = time.time() + timeout
    events: list[dict] = []
    while time.time() < deadline:
        _call(port, "read_element", {"element_id": ELEMENT})
        result = _call(
            port, "query_runtime", {"project_path": str(project), "element": ELEMENT}
        )
        events = result.get("events", [])
        if predicate(events):
            return events
        time.sleep(0.5)
    return events


@verifies("COM-758")
class TestTraceLevelLiveE2E:
    """"""

    def test_info_level_shows_in_running_server_without_restart(self, server):
        project, port = server
        # Default level is warn: info op events are not recorded.
        _call(port, "read_element", {"element_id": ELEMENT})
        time.sleep(1)
        before = _call(
            port, "query_runtime", {"project_path": str(project), "element": ELEMENT}
        )
        assert not [e for e in before.get("events", []) if e["level"] == "info"]

        set_trace(project, element=ELEMENT, host="default", level="info")
        events = _wait_for_events(
            port, project, lambda evs: any(e["level"] == "info" for e in evs)
        )
        assert [e for e in events if e["level"] == "info"], events

    def test_delivery_event_stored_at_error_level(self, server):
        project, port = server
        set_trace(project, element=ELEMENT, host="default", level="error")
        append_op_event(
            project,
            {
                "element_id": ELEMENT,
                "operation": "e2e_probe",
                "event": "delivery/e2e-probe",
                "level": "info",
                "message": "delivery probe",
                "host": "default",
            },
        )
        result = _call(
            port, "query_runtime", {"project_path": str(project), "element": ELEMENT}
        )
        assert any(e["event"] == "delivery/e2e-probe" for e in result["events"]), result
