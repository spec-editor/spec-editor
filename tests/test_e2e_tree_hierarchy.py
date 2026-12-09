"""Playwright end-to-end test: the web sidebar's Reqs tree renders a real
NESTED hierarchy per aspect instead of one flat list (owner defect,
translated: "The tree on the left still isn't done — for example, in the
modules aspect individual components end up for some reason at the same
level (in the same list) as the modules themselves. And that's the case
in every aspect, unlike the VSCode extension.").

`packages/frontend/src/components/ElementTree.tsx` now builds each
aspect's forest via `components/sidebar/treeModel.ts::buildAspectForest`
(mirroring the VS Code extension's `SpecTreeProvider.getChildren`,
`packages/vscode-extension/src/extension.ts` ~L3701-3790) instead of
rendering every element of the aspect in one flat `<div>`. This test
drives the real thing end-to-end against the real project's own
`aspects/modules/` data, where the hierarchy is well known:
``MOD-003`` (VSCode Extension UI Module) → ``MOD-006`` (Frontend Pages
Module, ``parent: MOD-003``) → ``COM-002`` (Home Page (index.tsx),
``parent: MOD-006``).

Process handling (free ports, MCP HTTP server + Next.js dev server as
subprocesses, poll for readiness, one headless Chromium page via
``window.__SPEC_EDITOR_MCP_PORT__`` + ``wait_until="load"`` — never
``"networkidle"``, the app's SSE connection keeps the network busy
forever) mirrors ``tests/test_e2e_breakpoint_self.py`` /
``tests/test_e2e_navigation.py``. The fixture project is the same "real
methodology + real ``aspects/``" shape ``test_e2e_breakpoint_self.py``
uses (so ``MOD-003``/``MOD-006``/``COM-002`` are the actual, already
cross-referenced elements — no need for a hand-built fixture project to
fake a parent/child chain). Screenshots go to
``test-results/tree_hierarchy/`` (gitignored, same convention as
``test-results/`` elsewhere) rather than pytest's ``tmp_path`` so they
survive for manual review after the run.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.tracing import verifies
from tests.installation_isolation import (
    allocate_worker_port,
    artifact_dir,
    package_workspace,
    start_mcp_http,
    stop_process,
)
from tests.own_model import skip_without_own_model

pytestmark = [pytest.mark.usefixtures("loopback_listener"), skip_without_own_model]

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

SCREENSHOT_DIR = artifact_dir("e2e_tree_hierarchy")

# Real-project ids (aspects/modules/*.md) used as the hierarchy under
# test — confirmed directly against the on-disk YAML frontmatter:
#   MOD-003.children includes MOD-006, MOD-007, ... (and cross-aspect
#     CA-* ids, which must be ignored under the "modules" aspect).
#   MOD-006.parent == MOD-003; MOD-006.children includes COM-002.
#   COM-002.parent == MOD-006 (a leaf: no `children` of its own).
MOD_ROOT_ID = "MOD-003"
MOD_MID_ID = "MOD-006"
LEAF_ID = "COM-002"
LEAF_TITLE_NEEDLE = "index.tsx"  # COM-002: "Home Page (index.tsx)"


# =============================================================================
# Fixture project (mirrors tests/test_e2e_breakpoint_self.py's _build_project)
# =============================================================================


def _build_project(target_dir: Path) -> Path:
    """Real methodology + real ``aspects/`` (so MOD-003/MOD-006/COM-002 are
    the actual, already cross-referenced elements), a fresh minimal
    ``local.yaml`` — deliberately not a copy of the real project's, so no
    owner-specific config leaks into a test fixture."""
    project = target_dir
    project.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO_ROOT / "methodology.yaml", project / "methodology.yaml")
    shutil.copytree(REPO_ROOT / "skills", project / "skills")
    # The v1 agents.yaml is migrated away (COM-1737); the server needs the project key.
    shutil.copy(REPO_ROOT / "project.yaml", project / "project.yaml")
    shutil.copytree(
        REPO_ROOT / "aspects",
        project / "aspects",
        ignore=shutil.ignore_patterns("_deleted", ".DS_Store"),
    )
    (project / "source").mkdir(exist_ok=True)
    return project


@pytest.fixture
@verifies(
    "REQ-151", "REQ-216", note="a later memory-budget test in the same serial run"
)
def tree_project(tmp_path: Path):
    """The copied real model is ~30 MB; remove it on pass and failure.



    finds no large tree left under the pytest base dir.
    """
    project = _build_project(tmp_path / "e2e-tree-hierarchy-project")
    try:
        yield project
    finally:
        shutil.rmtree(project, ignore_errors=True)


# =============================================================================
# Small networking helpers (mirrors tests/test_e2e_breakpoint_self.py)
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


# =============================================================================
# The test
# =============================================================================


@verifies("COM-2817", note="the pinned build is a macOS application.")
def test_reqs_tree_nests_elements_by_parent_child(tree_project: Path) -> None:
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(
            f"macOS Chromium test binary not found at {CHROME_BINARY} "
            f"(platform: {sys.platform})"
        )

    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

    project = tree_project

    mcp_port = _free_port()
    frontend_port = _free_port()

    mcp_proc = _start_mcp(str(project), mcp_port)
    frontend_proc: subprocess.Popen | None = None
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
                page.goto(base_url, wait_until="load")

                # ── Spec tab is the default; with the sidebar open the
                # aspect chips are hidden (owner decision 2026-09-20 #1),
                # so clicking the "modules" aspect's own tree header (task
                # 9.2) expands and scrolls to that aspect group instead. ──
                modules_group = page.locator('[data-testid="tree-aspect-modules"]')
                modules_group.wait_for(state="visible", timeout=15000)
                modules_group.click()

                root_row = page.locator(f'[data-element-id="{MOD_ROOT_ID}"]')
                root_row.wait_for(state="visible", timeout=10000)

                # ── 01: collapsed roots — MOD-003 is a root row with a
                # chevron (it has children within "modules"); COM-002
                # (two levels down) must NOT be rendered at all yet. ──
                root_toggle = page.locator(
                    f'[data-testid="tree-node-toggle-{MOD_ROOT_ID}"]'
                )
                root_toggle.wait_for(state="visible", timeout=10000)
                assert root_toggle.inner_text().strip() == "▶", (
                    f"expected {MOD_ROOT_ID} to start collapsed, got {root_toggle.inner_text()!r}"
                )
                assert page.locator(f'[data-element-id="{LEAF_ID}"]').count() == 0, (
                    f"{LEAF_ID} must not be rendered before its ancestors are expanded "
                    "(this is exactly the owner's flat-list defect)"
                )
                page.screenshot(path=str(SCREENSHOT_DIR / "01-collapsed-roots.png"))

                # ── Expand MOD-003 → MOD-006 becomes visible (a nested
                # child row, not a flat sibling of MOD-003). ──
                root_toggle.click()
                mid_row = page.locator(f'[data-element-id="{MOD_MID_ID}"]')
                mid_row.wait_for(state="visible", timeout=10000)
                # The toggle button only toggles — it must not select.
                assert "selected" not in (root_row.get_attribute("class") or ""), (
                    "clicking the expand chevron must not select the element"
                )
                assert page.locator(f'[data-element-id="{LEAF_ID}"]').count() == 0, (
                    f"{LEAF_ID} must still not be rendered until {MOD_MID_ID} is expanded too"
                )

                # ── Expand MOD-006 → COM-002 becomes visible, nested two
                # levels under MOD-003 (depth=2). ──
                mid_toggle = page.locator(
                    f'[data-testid="tree-node-toggle-{MOD_MID_ID}"]'
                )
                mid_toggle.wait_for(state="visible", timeout=10000)
                mid_toggle.click()
                leaf_row = page.locator(f'[data-element-id="{LEAF_ID}"]')
                leaf_row.wait_for(state="visible", timeout=10000)
                leaf_style = leaf_row.get_attribute("style") or ""
                assert "--tree-depth:2" in leaf_style.replace(" ", ""), (
                    f"expected {LEAF_ID} at depth 2, got style={leaf_style!r}"
                )
                page.screenshot(
                    path=str(SCREENSHOT_DIR / "02-expanded-mod003-mod006-com002.png")
                )

                # ── Deep link (?element=COM-002): a fresh navigation must
                # reveal the row with every ancestor node expanded and the
                # row itself `.selected`, exactly as a diagram click on a
                # nested component would. ──
                page.goto(f"{base_url}?element={LEAF_ID}", wait_until="load")
                deep_link_row = page.locator(f'[data-element-id="{LEAF_ID}"]')
                deep_link_row.wait_for(state="visible", timeout=15000)
                assert "selected" in (deep_link_row.get_attribute("class") or ""), (
                    "COM-002 must be `.selected` after the ?element= deep link"
                )
                assert page.locator(f'[data-element-id="{MOD_MID_ID}"]').is_visible()
                assert page.locator(f'[data-element-id="{MOD_ROOT_ID}"]').is_visible()
                page.screenshot(path=str(SCREENSHOT_DIR / "03-deep-link-reveal.png"))

                # ── Filter: matches + ancestors as dimmed context rows,
                # the matching subtree auto-expanded. ──
                # The placeholder now counts what is shown ("Filter N of M elements").
                filter_input = page.locator(".tree-filter-input-wrap input")
                filter_input.wait_for(state="visible", timeout=10000)
                filter_input.fill(LEAF_TITLE_NEEDLE)

                filtered_leaf = page.locator(f'[data-element-id="{LEAF_ID}"]')
                filtered_leaf.wait_for(state="visible", timeout=10000)
                assert "element-item--context" not in (
                    filtered_leaf.get_attribute("class") or ""
                ), "the matching element itself must not be styled as context"

                context_mid = page.locator(f'[data-element-id="{MOD_MID_ID}"]')
                context_root = page.locator(f'[data-element-id="{MOD_ROOT_ID}"]')
                context_mid.wait_for(state="visible", timeout=10000)
                context_root.wait_for(state="visible", timeout=10000)
                assert "element-item--context" in (
                    context_mid.get_attribute("class") or ""
                ), f"{MOD_MID_ID} is an ancestor-only context row while filtering"
                assert "element-item--context" in (
                    context_root.get_attribute("class") or ""
                ), f"{MOD_ROOT_ID} is an ancestor-only context row while filtering"
                # A sibling with no match anywhere under it must be
                # pruned out entirely, not merely hidden.
                assert page.locator('[data-element-id="MOD-007"]').count() == 0, (
                    "a non-matching, non-ancestor sibling must be pruned while filtering"
                )
                page.screenshot(path=str(SCREENSHOT_DIR / "04-filter-with-context.png"))
            finally:
                browser.close()
    finally:
        stop_process(frontend_proc, process_group=True)
        stop_process(mcp_proc)
