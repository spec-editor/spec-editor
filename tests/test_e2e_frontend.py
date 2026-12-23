"""E2E tests for the Next.js frontend with a real MCP server.

Starts the MCP server and Next.js dev server, then verifies:
- Frontend page loads correctly
- MCP proxy rewrite works
- MCP tools are callable through the proxy
- Frontend correctly renders MCP data

References:
    E2E-FRONTEND-001: Frontend + MCP server integration
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("loopback_listener")

from tests.installation_isolation import (
    package_workspace,
    start_mcp_http,
    stop_process,
)

# =============================================================================
# Helpers
# =============================================================================


def _make_project(tmp_path: Path) -> Path:
    """Create a minimal spec-editor project."""
    project = tmp_path / "frontend-e2e-project"
    project.mkdir(exist_ok=True)
    (project / "methodology.yaml").write_text(
        "name: e2e-frontend\nversion: '1.0'\naspects:\n  - name: modules\n    title: Modules\n    element_types:\n      - name: module\n        title: Module\n",
        encoding="utf-8",
    )
    (project / "project.yaml").write_text("key: t\n", encoding="utf-8")
    (project / "source").mkdir(exist_ok=True)
    (project / "aspects").mkdir(exist_ok=True)
    (project / "aspects" / "modules").mkdir(exist_ok=True)
    return project


def _wait_for_http(port: int, path: str = "/", timeout: float = 15.0) -> bool:
    """Wait for an HTTP server to be ready."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            req_timeout = min(15.0, max(1.0, deadline - time.time()))
            conn = HTTPConnection("127.0.0.1", port, timeout=req_timeout)
            conn.request("GET", path)
            resp = conn.getresponse()
            resp.read()
            status = resp.status
            conn.close()
            if 200 <= status < 500:
                return True
            time.sleep(0.3)
        except Exception:
            time.sleep(0.3)
    return False


# =============================================================================
# E2E: Frontend + MCP server
# =============================================================================


class TestFrontendE2E:
    """E2E: Frontend loads, connects to MCP, renders data."""

    @pytest.fixture(autouse=True)
    def _ports(self, worker_port):
        self.MCP_PORT = worker_port()
        self.FRONTEND_PORT = worker_port()

    def _start_mcp(self, project_path: str) -> subprocess.Popen:
        """Start MCP server as subprocess, serving the project by its key (COM-1361)."""
        return start_mcp_http(project_path, self.MCP_PORT)

    def _start_frontend(self, mcp_port: int, frontend_port: int) -> subprocess.Popen:
        """Start Next.js dev server."""
        frontend_dir = package_workspace("frontend")
        env = os.environ.copy()
        # The /api/mcp proxy takes the stand's full MCP address (REQ-112).
        env["SPEC_MCP_URL"] = f"http://127.0.0.1:{mcp_port}/mcp"
        env["SPEC_NEXT_DIST_DIR"] = ".next"

        proc = subprocess.Popen(
            ["npm", "run", "dev", "--", "-p", str(frontend_port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(frontend_dir),
            env=env,
            start_new_session=True,
        )
        return proc

    def test_frontend_page_loads(self, tmp_path: Path):
        """Frontend page loads and contains Spec Editor title."""
        project = _make_project(tmp_path)
        mcp_proc = self._start_mcp(str(project))
        frontend_proc = None

        try:
            assert _wait_for_http(self.MCP_PORT, timeout=10.0), (
                "MCP server didn't start"
            )
            frontend_proc = self._start_frontend(self.MCP_PORT, self.FRONTEND_PORT)
            assert _wait_for_http(self.FRONTEND_PORT, timeout=60.0), (
                "Frontend didn't start"
            )

            # Fetch page
            conn = HTTPConnection("127.0.0.1", self.FRONTEND_PORT, timeout=10)
            conn.request("GET", "/")
            resp = conn.getresponse()
            html = resp.read().decode()
            conn.close()

            assert resp.status == 200, f"Expected 200, got {resp.status}"
            assert "Spec Editor" in html, "Page should contain 'Spec Editor'"
            assert 'id="__next"' in html, "Page should be Next.js rendered"
        finally:
            stop_process(frontend_proc, timeout=5.0, process_group=True)
            stop_process(mcp_proc, timeout=5.0)

    def test_frontend_proxy_mcp(self, tmp_path: Path):
        """Frontend proxy /api/mcp forwards to MCP server."""
        project = _make_project(tmp_path)
        mcp_proc = self._start_mcp(str(project))
        frontend_proc = None

        try:
            assert _wait_for_http(self.MCP_PORT, timeout=10.0)
            frontend_proc = self._start_frontend(self.MCP_PORT, self.FRONTEND_PORT)
            assert _wait_for_http(self.FRONTEND_PORT, timeout=60.0)

            # Proxy MCP request through frontend
            conn = HTTPConnection("127.0.0.1", self.FRONTEND_PORT, timeout=10)
            conn.request(
                "POST",
                "/api/mcp",
                body=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {},
                    }
                ),
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            data = json.loads(resp.read())
            conn.close()

            assert resp.status == 200, f"Proxy returned {resp.status}"
            assert "result" in data, "Should have MCP result"
            assert data["result"]["serverInfo"]["name"] == "spec-editor-mcp"
        finally:
            stop_process(frontend_proc, timeout=5.0, process_group=True)
            stop_process(mcp_proc, timeout=5.0)

    def test_mcp_write_read_via_frontend_proxy(self, tmp_path: Path):
        """Write and read elements through the frontend proxy."""
        project = _make_project(tmp_path)
        mcp_proc = self._start_mcp(str(project))
        frontend_proc = None

        try:
            assert _wait_for_http(self.MCP_PORT, timeout=10.0)
            frontend_proc = self._start_frontend(self.MCP_PORT, self.FRONTEND_PORT)
            assert _wait_for_http(self.FRONTEND_PORT, timeout=60.0)

            def proxy_call(tool: str, args: dict) -> dict:
                conn = HTTPConnection("127.0.0.1", self.FRONTEND_PORT, timeout=10)
                conn.request(
                    "POST",
                    "/api/mcp",
                    body=json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {"name": tool, "arguments": args},
                        }
                    ),
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                data = json.loads(resp.read())
                conn.close()
                return data

            # Write element
            result = proxy_call(
                "write_element",
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "id": "PROXY-E2E-001",
                    "title": "Proxy E2E Element",
                    "content": "Created via frontend proxy",
                    "intent": "create",
                },
            )
            assert "result" in result, "Write should succeed"
            write_result = result["result"]["content"][0]["text"]

            # Read back
            result = proxy_call("read_element", {"element_id": "PROXY-E2E-001"})
            text = result["result"]["content"][0]["text"]
            element = json.loads(text)
            assert element.get("id") == "PROXY-E2E-001", (write_result, element)
            assert element["title"] == "Proxy E2E Element"
        finally:
            stop_process(frontend_proc, timeout=5.0, process_group=True)
            stop_process(mcp_proc, timeout=5.0)
