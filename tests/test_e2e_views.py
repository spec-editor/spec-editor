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
rewrite (which needs ``SPEC_MCP_URL`` baked in at request time), the page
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

import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.tracing import verifies

pytestmark = pytest.mark.usefixtures("loopback_listener")

from tests.installation_isolation import (
    allocate_worker_port,
    package_workspace,
    start_mcp_http,
    stop_process,
)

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
    return allocate_worker_port()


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
    return start_mcp_http(project_path, mcp_port)


def _start_frontend(mcp_port: int, frontend_port: int) -> subprocess.Popen:
    frontend_dir = package_workspace("frontend")
    env = __import__("os").environ.copy()
    # The /api/mcp proxy takes the stand's full MCP address (REQ-112).
    env["SPEC_MCP_URL"] = f"http://127.0.0.1:{mcp_port}/mcp"
    env["SPEC_NEXT_DIST_DIR"] = ".next"
    return subprocess.Popen(
        ["npm", "run", "dev", "--", "-p", str(frontend_port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(frontend_dir),
        env=env,
        start_new_session=True,
    )


# =============================================================================
# The test
# =============================================================================


@verifies("REQ-216", "COM-2817", note="the pinned build is a macOS application.")
def test_all_views_load_without_errors(tmp_path: Path) -> None:
    """Diagram and Trace map each render their root container, show their
    expected content, and throw no pageerror / TypeError / ReferenceError.


    """
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(
            f"macOS Chromium test binary not found at {CHROME_BINARY} "
            f"(platform: {sys.platform})"
        )

    project = build_project(tmp_path / "e2e-views-project")
    mcp_port = _free_port()
    frontend_port = _free_port()

    mcp_proc = _start_mcp(str(project), mcp_port)
    frontend_proc = None
    try:
        assert _wait_for_http(mcp_port, timeout=15.0), "MCP server didn't start"

        frontend_proc = _start_frontend(mcp_port, frontend_port)
        assert _wait_for_http(frontend_port, timeout=30.0), (
            "Frontend dev server didn't start"
        )

        base_url = f"http://127.0.0.1:{frontend_port}/"

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(
                    executable_path=str(CHROME_BINARY), headless=True
                )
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
                        "(v) => window.localStorage.setItem('specEditor.viewMode', v)",
                        view,
                    )
                    # The bare root always opens Inbox (REQ-193); a named view restores
                    # the stored view mode.
                    page.goto(f"{base_url}?view={view}", wait_until="load")
                    page.wait_for_timeout(4000)

                    assert not page_errors, (
                        f"[{view}] uncaught pageerror(s): {page_errors}"
                    )
                    assert not console_errors, (
                        f"[{view}] fatal console error(s): {console_errors}"
                    )

                    root = page.locator(f'[data-testid="view-{view}"]')
                    assert root.count() >= 1, (
                        f"[{view}] root container [data-testid=view-{view}] not found"
                    )

                    screenshot_path = tmp_path / f"view-{view}.png"
                    page.screenshot(path=str(screenshot_path))

                # The Trace map graph itself: Design × Graph `view=trace` is
                # the Atlas plugin's traces (REQ-178); the React Flow trace
                # map stays under Run × Graph, drawn for a selected element.
                page.goto(
                    f"{base_url}?time=run&media=image&view=lifecycle&element=MOD-1",
                    wait_until="load",
                )
                nodes = page.locator('[data-testid="view-run-image"] .react-flow__node')
                nodes.first.wait_for(state="visible", timeout=15000)
                assert not page_errors, (
                    f"[run-image] uncaught pageerror(s): {page_errors}"
                )
                assert not console_errors, (
                    f"[run-image] fatal console error(s): {console_errors}"
                )
                assert nodes.count() > 0, "trace map: expected >0 .react-flow__node"

                page.screenshot(path=str(tmp_path / "view-run-image.png"))
            finally:
                browser.close()
    finally:
        stop_process(frontend_proc, process_group=True)
        stop_process(mcp_proc)
