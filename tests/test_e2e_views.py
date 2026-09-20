"""Playwright end-to-end test: the OSS shell's two views — Diagram and
Trace map — load without errors and show the expected content, against a
real MCP server + a real Next.js dev server.

This is the OSS twin of the plugin's own e2e view test (split out so
the public repository no longer describes or exercises the closed
loop): that file exercises every additional, plugin-only view against
the plugin-extended fixture; this one sticks to the two views the OSS
shell itself registers, against the OSS-only fixture
(``scripts/e2e_fixture.py::build_project`` with no plugin installed).

Reference implementations mirrored here:
    - ``tests/test_e2e_frontend.py`` — how to start the MCP server (HTTP
      transport, subprocess) and the Next.js dev server, and how to poll
      for readiness (``_wait_for_http``). This test reuses that same
      "spawn both as subprocesses, poll, then talk to them" shape.
    - ``tests/test_verifier_promoter.py``'s ``_build_project`` — how to
      build a temp spec-editor project directly via ``FilesystemStorage``
      (copy ``methodology.yaml``, write ``Element``s with
      ``dedupe_by_title=False`` for system/test-assigned ids) instead of
      going through MCP tool calls.

Frontend/MCP wiring: rather than the Next.js dev server's own ``/api/mcp``
rewrite (which needs ``SPEC_MCP_PORT`` baked in at request time), the page
is given ``window.__SPEC_EDITOR_MCP_PORT__`` via ``add_init_script`` before
first navigation — see ``src/mcp/McpClient.ts::getMcpUrl`` — so the browser
talks to the MCP HTTP server directly regardless of which port Next.js
picked. ``next dev`` (not a static export) is used because this app is a
single-route SPA: the very first request compiles the whole page once,
every ``ViewSwitcher`` mode after that is a client-side state change with
no further compilation, so there is no repeated per-route compile cost to
avoid — and it reflects the current source tree with no separate build
step, unlike ``packages/frontend/out``'s (now stale) static export.

Each view is selected the same way ``docs``/memory describes: write
``specEditor.viewMode`` to ``localStorage`` and reload (the view mode is
only read once, on mount, via ``useState(() => loadViewMode())``), with
``wait_until="load"`` (never ``"networkidle"`` — the app's SSE connection
keeps the network perpetually busy).
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - exercised only when playwright is absent
    sync_playwright = None
    PlaywrightError = Exception

REPO_ROOT = Path(__file__).parent.parent

# The fixture-project builder (formerly this module's own `_build_project`)
# now lives in scripts/e2e_fixture.py (task 6.6) so both this pytest suite
# and packages/e2e's global-setup.ts build the exact same fixture project
# from one place. See that module's docstring for the element/journal
# inventory and its "Enrichment" note.
sys.path.insert(0, str(REPO_ROOT))
from scripts.e2e_fixture import build_project  # noqa: E402

CHROME_BINARY = Path(
    "/Users/dmitry/Library/Caches/ms-playwright/chromium-1208/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)

# The two views the OSS shell registers (shell/specSection.ts) — every
# other ``ViewSwitcher.tsx`` mode is plugin-only and covered by the
# plugin's own e2e view test instead.
ALL_VIEWS = [
    "diagram",
    "trace",
]

# console.error text containing either of these fails the test (see module
# docstring / task spec) — other console.error noise (warnings logged as
# errors, network hiccups, etc.) is tolerated.
_FATAL_CONSOLE_MARKERS = ("TypeError", "ReferenceError")


# =============================================================================
# Small networking helpers (mirrors tests/test_e2e_frontend.py)
# =============================================================================


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_http(port: int, path: str = "/", timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            conn = HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.request("GET", path)
            resp = conn.getresponse()
            resp.read()
            conn.close()
            return True
        except Exception:
            time.sleep(0.3)
    return False


# =============================================================================
# MCP + frontend process management (mirrors tests/test_e2e_frontend.py)
# =============================================================================


def _start_mcp(project_path: str, mcp_port: int) -> subprocess.Popen:
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            f"from src.mcp.server import mcp_server; "
            f"mcp_server(path='{project_path}', transport='http', port={mcp_port}, host='127.0.0.1')",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(REPO_ROOT),
    )


def _start_frontend(mcp_port: int, frontend_port: int) -> subprocess.Popen:
    frontend_dir = REPO_ROOT / "packages" / "frontend"
    env = __import__("os").environ.copy()
    env["SPEC_MCP_PORT"] = str(mcp_port)
    return subprocess.Popen(
        ["npm", "run", "dev", "--", "-p", str(frontend_port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(frontend_dir),
        env=env,
    )


# =============================================================================
# The test
# =============================================================================


def test_all_views_load_without_errors(tmp_path: Path) -> None:
    """Diagram and Trace map each render their root container, show their
    expected content, and throw no pageerror / TypeError / ReferenceError."""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(f"Chromium test binary not found at {CHROME_BINARY}")

    project = build_project(tmp_path / "e2e-views-project")
    mcp_port = _free_port()
    frontend_port = _free_port()

    mcp_proc = _start_mcp(str(project), mcp_port)
    frontend_proc = None
    try:
        assert _wait_for_http(mcp_port, timeout=15.0), "MCP server didn't start"

        frontend_proc = _start_frontend(mcp_port, frontend_port)
        assert _wait_for_http(frontend_port, timeout=30.0), "Frontend dev server didn't start"

        base_url = f"http://127.0.0.1:{frontend_port}/"

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(executable_path=str(CHROME_BINARY), headless=True)
            except PlaywrightError as exc:
                pytest.skip(f"Could not launch Chromium test binary: {exc}")
                return

            try:
                page = browser.new_page()
                page.add_init_script(f"window.__SPEC_EDITOR_MCP_PORT__={mcp_port};")

                page_errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))

                def _on_console(msg: object) -> None:
                    if getattr(msg, "type", None) != "error":
                        return
                    text = msg.text  # type: ignore[attr-defined]
                    if any(marker in text for marker in _FATAL_CONSOLE_MARKERS):
                        console_errors.append(text)

                page.on("console", _on_console)

                page.goto(base_url, wait_until="load")

                for view in ALL_VIEWS:
                    page_errors.clear()
                    console_errors.clear()

                    page.evaluate(
                        "(v) => window.localStorage.setItem('specEditor.viewMode', v)", view
                    )
                    page.reload(wait_until="load")
                    page.wait_for_timeout(4000)

                    assert not page_errors, f"[{view}] uncaught pageerror(s): {page_errors}"
                    assert not console_errors, f"[{view}] fatal console error(s): {console_errors}"

                    root = page.locator(f'[data-testid="view-{view}"]')
                    assert root.count() >= 1, f"[{view}] root container [data-testid=view-{view}] not found"

                    if view == "trace":
                        count = page.locator('[data-testid="view-trace"] .react-flow__node').count()
                        assert count > 0, "trace: expected >0 .react-flow__node"

                    screenshot_path = tmp_path / f"view-{view}.png"
                    page.screenshot(path=str(screenshot_path))
            finally:
                browser.close()
    finally:
        if frontend_proc:
            frontend_proc.terminate()
            try:
                frontend_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                frontend_proc.kill()
        mcp_proc.terminate()
        try:
            mcp_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            mcp_proc.kill()
