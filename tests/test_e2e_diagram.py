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


def test_diagram_pan_zoom_click_drilldown(tmp_path: Path) -> None:
    """Wheel/buttons zoom the diagram, a single click opens the detail
    panel for the right element, a double click drills down (breadcrumb +
    a smaller/different node set), and "Up" restores the original view."""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(f"Chromium test binary not found at {CHROME_BINARY}")

    project = build_project(tmp_path / "e2e-diagram-project")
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
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.add_init_script(f"window.__SPEC_EDITOR_MCP_PORT__={mcp_port};")
                page.goto(base_url, wait_until="load")
                page.evaluate(
                    "(v) => window.localStorage.setItem('specEditor.viewMode', v)", "diagram"
                )
                page.reload(wait_until="load")

                page.wait_for_selector('[data-testid="view-diagram"]', timeout=15000)

                # "implementation" (has a real IMP with cross-aspect
                # relationships — see module docstring) rather than
                # "modules" (whose only element, MOD-1, has none — drilling
                # into it wouldn't visibly change the node set). The sidebar
                # is open by default, so the aspect chips are hidden (owner
                # decision 2026-09-20 #1) — click the aspect's own tree
                # header instead, which does the same thing.
                impl_header = page.locator('[data-testid="tree-aspect-implementation"]')
                impl_header.first.wait_for(state="visible", timeout=15000)
                impl_header.first.click()

                page.wait_for_selector(".diagram-viewport svg", timeout=15000)
                # Let the initial "fit on first render" settle.
                page.wait_for_timeout(400)

                full_node_count = page.locator(".diagram-viewport svg g[id]").count()
                assert full_node_count >= 2, (
                    f"expected the full 'implementation' aspect diagram to have >=2 nodes, "
                    f"got {full_node_count}"
                )

                # ── 1. Wheel changes the transform wrapper's scale ──────
                transform_el = page.locator(".diagram-transform")
                scale_before = _parse_scale(transform_el.evaluate("el => el.style.transform"))

                box = page.locator(".diagram-viewport").bounding_box()
                assert box is not None
                cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                page.mouse.move(cx, cy)
                page.mouse.wheel(0, -300)  # scroll "up" -> zoom in
                page.wait_for_timeout(200)

                scale_after_wheel = _parse_scale(transform_el.evaluate("el => el.style.transform"))
                assert scale_after_wheel > scale_before, (
                    f"expected wheel-up to increase scale, {scale_before} -> {scale_after_wheel}"
                )

                # ── 2. +/-/Fit toolbar buttons work ──────────────────────
                zoom_readout = page.locator(".diagram-toolbar-zoom")

                page.locator(".diagram-toolbar button", has_text="+").click(force=True)
                page.wait_for_timeout(150)
                scale_after_plus = _parse_scale(transform_el.evaluate("el => el.style.transform"))
                assert scale_after_plus > scale_after_wheel, (
                    "expected the '+' button to increase scale further"
                )

                # U+2212 MINUS SIGN (not a hyphen) — matches MermaidDiagram.tsx's
                # zoom-out button glyph exactly.
                page.locator(".diagram-toolbar button", has_text="−").first.click(force=True)
                page.wait_for_timeout(150)
                scale_after_minus = _parse_scale(transform_el.evaluate("el => el.style.transform"))
                assert scale_after_minus < scale_after_plus, (
                    "expected the '-' button to decrease scale"
                )

                page.locator(".diagram-toolbar button", has_text="Fit").click(force=True)
                page.wait_for_timeout(200)
                fit_zoom_text = zoom_readout.inner_text()
                assert fit_zoom_text.strip().endswith("%"), f"unexpected zoom readout: {fit_zoom_text!r}"

                page.locator(".diagram-toolbar button", has_text="100%").click(force=True)
                page.wait_for_timeout(150)
                assert zoom_readout.inner_text().strip() == "100%", "expected the '100%' button to reset to 100%"

                # ── 3. Single click on IMP-1's node opens the right panel
                # with that element's id — the concrete D4 fix: before this
                # task, findNodeClick only ever saw the raw, unmapped SVG
                # group id and this never fired. ──────────────────────────
                imp_node = page.locator('.diagram-viewport svg g[id*="IMP_1"]')
                imp_node.first.wait_for(state="visible", timeout=5000)
                imp_node.first.click(force=True)

                detail_id = page.locator(".panel-right .detail-id")
                detail_id.wait_for(state="visible", timeout=5000)
                assert detail_id.inner_text().strip() == "IMP-1", (
                    f"expected the detail panel to show IMP-1, got {detail_id.inner_text()!r}"
                )

                # Re-fit now that the right panel narrowed the viewport, so
                # the double click below reliably lands on the same node.
                page.locator(".diagram-toolbar button", has_text="Fit").click(force=True)
                page.wait_for_timeout(200)

                # ── 4. Double click drills down: a breadcrumb with the
                # element id appears, and the diagram re-renders with a
                # different (here: smaller) node set. ─────────────────────
                imp_node.first.dblclick(force=True)
                page.wait_for_timeout(600)

                breadcrumb = page.locator(".diagram-breadcrumbs")
                breadcrumb.wait_for(state="visible", timeout=5000)
                breadcrumb_text = breadcrumb.inner_text()
                assert "IMP-1" in breadcrumb_text, (
                    f"expected the breadcrumb to contain IMP-1, got {breadcrumb_text!r}"
                )

                drilled_node_count = page.locator(".diagram-viewport svg g[id]").count()
                assert drilled_node_count != full_node_count, (
                    "expected drilling into IMP-1 to change the node count "
                    f"(full={full_node_count}, drilled={drilled_node_count})"
                )
                drilled_ids = page.locator(".diagram-viewport svg g[id]").evaluate_all(
                    "els => els.map(e => e.id)"
                )
                assert any("IMP_1" in i for i in drilled_ids), "expected IMP-1 itself still in the drilled view"

                page.screenshot(path=str(tmp_path / "diagram-drilled-down.png"))

                # ── 5. "↑ Up" restores the original (full aspect) view ──
                page.locator(".diagram-breadcrumb-up").click(force=True)
                page.wait_for_timeout(600)

                breadcrumb_after_up = page.locator(".diagram-breadcrumbs").inner_text()
                assert "IMP-1" not in breadcrumb_after_up, (
                    f"expected 'Up' to drop the IMP-1 crumb, got {breadcrumb_after_up!r}"
                )
                restored_node_count = page.locator(".diagram-viewport svg g[id]").count()
                assert restored_node_count == full_node_count, (
                    "expected 'Up' to restore the full node count "
                    f"(expected={full_node_count}, got={restored_node_count})"
                )

                page.screenshot(path=str(tmp_path / "diagram-restored.png"))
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
