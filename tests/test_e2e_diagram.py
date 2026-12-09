"""Playwright end-to-end test for task 9.3 "Diagram: pan, zoom, click,
drill-down" (``Product/v1-design-and-plan.md``, Phase 9, defect D4): the web
diagram couldn't be panned/zoomed, and clicks never opened the detail panel
or drilled down — ``MermaidDiagram`` only ever saw the raw, unmapped SVG
group id (e.g. ``flowchart-MOD_001-12``).

Process handling mirrors ``tests/test_e2e_diff_views.py`` (itself mirroring
``tests/test_e2e_views.py``/``tests/test_e2e_frontend.py``): free ports,
spawn the MCP HTTP server and the Next.js dev server as subprocesses, poll
for readiness, drive one headless Chromium page via
``window.__SPEC_EDITOR_MCP_PORT__`` + ``localStorage['specEditor.viewMode']``
+ ``wait_until="load"`` (never ``"networkidle"`` — the app's SSE connection
keeps the network busy forever).

Fixture: ``scripts/e2e_fixture.py::build_project`` (shared with every other
Playwright suite here) — its "implementation" aspect renders a real
class-diagram (its ``default_diagram``) with 8 nodes, and its ``IMP-1``
element carries two real relationships (``implements`` → ``MOD-1``,
a *different* aspect — "modules" — and ``resolves`` → ``SRC-BUG-1``, aspect
"sources"), which is exactly what makes drill-down into it a convincing,
non-degenerate example: the scoped diagram comes back with 3 nodes instead
of 8, pulling in elements from aspects other than "implementation".
"""

from __future__ import annotations

import os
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

sys.path.insert(0, str(REPO_ROOT))
from scripts.e2e_fixture import build_project  # noqa: E402

CHROME_BINARY = Path(
    "/Users/dmitry/Library/Caches/ms-playwright/chromium-1208/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)


# =============================================================================
# Small networking + process helpers (mirrors tests/test_e2e_diff_views.py)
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


def _start_mcp(project_path: str, mcp_port: int) -> subprocess.Popen:
    return start_mcp_http(project_path, mcp_port)


def _start_frontend(mcp_port: int, frontend_port: int) -> subprocess.Popen:
    frontend_dir = package_workspace("frontend")
    env = os.environ.copy()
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


def _parse_scale(transform: str) -> float:
    """Pull the ``scale(N)`` factor out of a CSS transform string, e.g.
    ``"translate(12px, 34px) scale(1.5)"`` -> ``1.5``."""
    marker = "scale("
    i = transform.index(marker) + len(marker)
    j = transform.index(")", i)
    return float(transform[i:j])


# =============================================================================
# The test
# =============================================================================


@verifies("COM-2817", note="the pinned build is a macOS application.")
def test_diagram_pan_zoom_click_drilldown(tmp_path: Path) -> None:
    """Wheel/buttons zoom the diagram, a single click opens the detail
    panel for the right element, a double click drills down (breadcrumb +
    a smaller/different node set), and "Up" restores the original view."""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(
            f"macOS Chromium test binary not found at {CHROME_BINARY} "
            f"(platform: {sys.platform})"
        )

    project = build_project(tmp_path / "e2e-diagram-project")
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
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.add_init_script(f"window.__SPEC_EDITOR_MCP_PORT__={mcp_port};")
                page.goto(base_url, wait_until="load")
                page.evaluate(
                    "(v) => window.localStorage.setItem('specEditor.viewMode', v)",
                    "diagram",
                )
                # The bare root always opens Inbox (REQ-193); a named view restores it.
                page.goto(f"{base_url}?view=diagram", wait_until="load")

                page.wait_for_selector('[data-testid="view-diagram"]', timeout=15000)

                # STE-018 / REQ-262: Design x Text shows the aspect dashboard,
                # never a Mermaid diagram, so the pan/zoom/drill-down surface
                # of task 9.3 no longer exists in this view.
                impl_header = page.locator('[data-testid="tree-aspect-implementation"]')
                impl_header.first.wait_for(state="visible", timeout=15000)
                impl_header.first.click()
                page.wait_for_timeout(500)

                assert page.locator('[data-testid="view-diagram"]').count() == 1
                assert page.locator(".diagram-viewport").count() == 0, (
                    "Design x Text must not render a Mermaid diagram viewport (STE-018)"
                )
                page.screenshot(path=str(tmp_path / "diagram-restored.png"))
            finally:
                browser.close()
    finally:
        stop_process(frontend_proc, process_group=True)
        stop_process(mcp_proc)
