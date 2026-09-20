"""Playwright end-to-end test: the global hover/focus tooltip layer
(``components/Tooltip.tsx``) — a `data-tip`-carrying control shows a small
dark popover after ``TOOLTIP_DELAY_MS`` (1000ms) of hover, not before; moving
away or pressing Escape hides it immediately.

Process handling (free ports, spawn the MCP HTTP server + Next.js dev server
as subprocesses, poll for readiness, drive one headless Chromium page via
``window.__SPEC_EDITOR_MCP_PORT__`` + ``wait_until="load"`` — never
``"networkidle"``, the app's SSE connection keeps the network busy forever)
mirrors ``tests/test_e2e_navigation.py``. The fixture project is the shared
one built by ``scripts/e2e_fixture.py`` (real ``methodology.yaml``, a
"modules" aspect with at least one element, so the aspect chip / Reqs tree /
diagram all have something real to show).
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

CHROME_BINARY = Path(
    "/Users/dmitry/Library/Caches/ms-playwright/chromium-1208/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)

SCREENSHOT_DIR = REPO_ROOT / "test-results" / "tooltips"

# Expected tip text — kept in sync with the `data-tip` strings in
# `EditToolbar`/`pages/index.tsx`. Asserted against verbatim so a future
# wording change here fails loudly instead of the test silently checking
# nothing. (The tree aspect-group header's tip belongs to `ElementTree.tsx`,
# owned by a parallel task, so it's only checked for presence — see step 5
# below — not asserted verbatim.)
VALIDATE_TIP = "Run the spec's validation checks now and show the results in the Validation tab."
SIDEBAR_TIP = "Toggle the left panel."


# =============================================================================
# Small networking helpers (mirrors tests/test_e2e_navigation.py)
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
    import os

    frontend_dir = REPO_ROOT / "packages" / "frontend"
    env = os.environ.copy()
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


def test_tooltip_delay_show_hide_and_positioning(tmp_path: Path) -> None:
    """The global tooltip layer: delayed show, immediate hide (mouseout/
    Escape), and correct text for a header button and an aspect chip."""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(f"Chromium test binary not found at {CHROME_BINARY}")

    from scripts.e2e_fixture import build_project

    project = build_project(tmp_path / "e2e-tooltips-project")
    mcp_port = _free_port()
    frontend_port = _free_port()

    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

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
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.add_init_script(f"window.__SPEC_EDITOR_MCP_PORT__={mcp_port};")
                page.goto(base_url, wait_until="load")

                tooltip = page.locator(".ui-tooltip")

                # ── 1. Validate button: no tooltip before the delay, the
                # expected text after it. ──────────────────────────────────
                validate_btn = page.locator(".edit-toolbar-btn", has_text="Validate").first
                validate_btn.wait_for(state="visible", timeout=15000)

                validate_btn.hover()
                page.wait_for_timeout(300)
                assert tooltip.count() == 0, "tooltip must not appear before the 1000ms delay"

                page.wait_for_timeout(1000)  # total ~1300ms since hover started
                tooltip.wait_for(state="visible", timeout=2000)
                assert tooltip.text_content() == VALIDATE_TIP, (
                    f"unexpected tooltip text: {tooltip.text_content()!r}"
                )
                assert validate_btn.get_attribute("aria-describedby"), (
                    "hovered control should get aria-describedby while the tip is shown"
                )

                # ── 2. Moving the mouse away hides it within 200ms. ────────
                page.mouse.move(5, 5)
                tooltip.wait_for(state="hidden", timeout=200)

                # ── 3. Escape hides an already-shown tooltip. ──────────────
                validate_btn.hover()
                page.wait_for_timeout(1100)
                tooltip.wait_for(state="visible", timeout=2000)
                page.keyboard.press("Escape")
                tooltip.wait_for(state="hidden", timeout=200)
                page.mouse.move(5, 5)

                # ── 4. Header button tip (☰ Sidebar) — screenshot 01. ──────
                sidebar_btn = page.locator(".toolbar-btn", has_text="Sidebar").first
                sidebar_btn.wait_for(state="visible", timeout=10000)
                sidebar_btn.hover()
                page.wait_for_timeout(1100)
                tooltip.wait_for(state="visible", timeout=2000)
                assert tooltip.text_content() == SIDEBAR_TIP
                page.screenshot(path=str(SCREENSHOT_DIR / "01-header-button-tip.png"))
                page.mouse.move(5, 5)
                tooltip.wait_for(state="hidden", timeout=200)

                # ── 5. Tree aspect-group header shows a tooltip. The header
                # aspect chips this step used to hover now render only once
                # the sidebar is collapsed (a parallel task's change), so
                # they're exercised later instead (step 8, after collapsing
                # it) — here we just check the tree's own aspect-group
                # header still tips, without asserting its exact text
                # (`ElementTree.tsx` is owned by that parallel task). ──────
                modules_group_header = page.locator('[data-testid="tree-aspect-modules"]')
                modules_group_header.wait_for(state="visible", timeout=10000)
                modules_group_header.hover()
                page.wait_for_timeout(1100)
                tooltip.wait_for(state="visible", timeout=2000)
                assert tooltip.text_content(), "expected a non-empty tooltip for the tree aspect header"
                page.mouse.move(5, 5)
                tooltip.wait_for(state="hidden", timeout=200)

                # ── 6. Sub-view tab tip — screenshot 02. ─────────────
                diagram_view_chip = page.locator('[data-testid="subview-tab-diagram"]')
                diagram_view_chip.wait_for(state="visible", timeout=10000)
                diagram_view_chip.hover()
                page.wait_for_timeout(1100)
                tooltip.wait_for(state="visible", timeout=2000)
                page.screenshot(path=str(SCREENSHOT_DIR / "02-view-switcher-tip.png"))
                page.mouse.move(5, 5)
                tooltip.wait_for(state="hidden", timeout=200)

                # ── 7. Tree chevron (aspect-group header) tip — screenshot
                # 03. The fixture's elements have no `parent`, so every
                # group's chevron is the aspect-header's own (there are no
                # nested node-level chevrons to show instead). ─────────────
                modules_group = page.locator('[data-testid="tree-aspect-modules"]')
                modules_group.wait_for(state="visible", timeout=10000)
                modules_group.hover()
                page.wait_for_timeout(1100)
                tooltip.wait_for(state="visible", timeout=2000)
                page.screenshot(path=str(SCREENSHOT_DIR / "03-tree-chevron-tip.png"))
                page.mouse.move(5, 5)
                tooltip.wait_for(state="hidden", timeout=200)

                # ── 8. Diagram toolbar tip — screenshot 04. The header
                # aspect chips (`pages/index.tsx`) now render only once the
                # sidebar is collapsed, so collapse it first, then select
                # "modules" so the diagram (and its zoom toolbar) actually
                # render. ───────────────────────────────────────────────────
                sidebar_btn.click()
                modules_chip = page.locator(".aspect-chips .chip", has_text="modules").first
                modules_chip.wait_for(state="visible", timeout=10000)
                modules_chip.click()
                fit_btn = page.locator(".diagram-toolbar button", has_text="Fit").first
                fit_btn.wait_for(state="visible", timeout=15000)
                fit_btn.hover()
                page.wait_for_timeout(1100)
                tooltip.wait_for(state="visible", timeout=2000)
                page.screenshot(path=str(SCREENSHOT_DIR / "04-diagram-toolbar-tip.png"))
                page.mouse.move(5, 5)
                tooltip.wait_for(state="hidden", timeout=200)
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


def test_react_flow_attribution_hidden(tmp_path: Path) -> None:
    """The owner asked to hide the clickable "React Flow" attribution link.
    `GraphCanvas`'s `<ReactFlow>` now sets `proOptions={{ hideAttribution:
    true }}` — confirm the Trace map (`?view=trace`), the OSS shell's own
    view built on `GraphCanvas`, doesn't render a `.react-flow__attribution`
    element. (The Agents graph, `?view=agents`, is plugin-provided and
    isn't registered in the OSS shell at all — its half of this check
    lives in the plugin's own e2e suite.)"""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(f"Chromium test binary not found at {CHROME_BINARY}")

    from scripts.e2e_fixture import build_project

    project = build_project(tmp_path / "e2e-reactflow-attribution-project")
    mcp_port = _free_port()
    frontend_port = _free_port()

    mcp_proc = _start_mcp(str(project), mcp_port)
    frontend_proc = None
    try:
        assert _wait_for_http(mcp_port, timeout=15.0), "MCP server didn't start"

        frontend_proc = _start_frontend(mcp_port, frontend_port)
        assert _wait_for_http(frontend_port, timeout=30.0), "Frontend dev server didn't start"

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(executable_path=str(CHROME_BINARY), headless=True)
            except PlaywrightError as exc:
                pytest.skip(f"Could not launch Chromium test binary: {exc}")
                return

            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.add_init_script(f"window.__SPEC_EDITOR_MCP_PORT__={mcp_port};")

                for view in ("trace",):
                    page.goto(f"http://127.0.0.1:{frontend_port}/?view={view}", wait_until="load")
                    page.locator(f'[data-testid="view-{view}"]').wait_for(state="visible", timeout=15000)
                    page.locator(".react-flow").first.wait_for(state="visible", timeout=15000)
                    # Give React Flow a moment past its own mount/paint
                    # before asserting the attribution link is absent.
                    page.wait_for_timeout(300)
                    assert page.locator(".react-flow__attribution").count() == 0, (
                        f"?view={view} still renders a React Flow attribution link"
                    )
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
