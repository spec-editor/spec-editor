"""Playwright end-to-end test: the OSS shell's single "Spec" section tab
(task 9.1's original multi-tab strip, now just "Spec" — see
below), its own sub-view tabs, and "tree follows the aspect" (task 9.2).

The web frontend is split into an OSS shell (``packages/frontend``)
that registers only its own "Spec" section (``shell/specSection.ts``:
Diagram + Trace map), and a separate plugin package that now owns the
Agents/Ops sections this test used to exercise directly. The shell's
plugin loader (``packages/frontend/src/shell/pluginLoader.ts``) asks
the MCP server's ``GET /capabilities`` for plugins to load; against a
fixture MCP server with no plugin UI wired up for it, zero plugin
sections register, so ``SectionTabs`` renders exactly one tab: "Spec"
(see ``ViewSwitcher.tsx::SectionTabs``, which now renders whatever
``shell/registry.ts`` has registered rather than a hardcoded three-tab
list). This test asserts exactly that OSS-only shape. The former
Agents/Ops-tab flow (its various groups and detail views, plus tab
persistence) lives with the plugin that provides those tabs; its tests
skip unless the MCP server's ``/capabilities`` reports a UI-bearing plugin.

Process handling (free ports, spawn the MCP HTTP server + Next.js dev
server as subprocesses, poll for readiness, drive one headless Chromium
page via ``window.__SPEC_EDITOR_MCP_PORT__`` + ``localStorage[...]`` +
``wait_until="load"`` — never ``"networkidle"``, the app's SSE connection
keeps the network busy forever) mirrors ``tests/test_e2e_diff_views.py``.

The fixture project is a small, purpose-built one (like
``test_e2e_diff_views.py``'s own ``_build_diff_project``, not the shared
``scripts/e2e_fixture.py`` project): the real ``methodology.yaml`` (for a
real "modules" aspect + "Modules" chip), one module (``MOD-1``), one
implementation element (``IMP-1``) and one source element (``SRC-BP-1``),
all written directly via ``storage.write_element``. ``IMP-1`` and
``SRC-BP-1`` are not targets of this file's own test; ``SRC-BP-1``'s
"sources" aspect group is the "Only this aspect" filter's negative case
below, and a plugin's own sidebar tests reuse this fixture shape. No
``agents.yaml`` is copied in on purpose: ``AgentRegistry.load()`` falls
back to its own hardcoded default teams/agents (``source="default"`` — see
``src/agents/registry.py``) when the project has none, which is all a
plugin-provided Agents tab needs to have something real to show.
"""

from __future__ import annotations

import shutil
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

MOD_ID = "MOD-1"
IMP_ID = "IMP-1"
BP_ID = "SRC-BP-1"


# =============================================================================
# Fixture project
# =============================================================================


def _build_navigation_project(target_dir: Path) -> Path:
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    project = target_dir
    project.mkdir(parents=True, exist_ok=True)
    (project / "source").mkdir(exist_ok=True)
    shutil.copy(REPO_ROOT / "methodology.yaml", project / "methodology.yaml")

    storage = FilesystemStorage(project)

    # ── A module (Reqs tree's "Modules" group; task 9.2's chip target). ──
    storage.write_element(
        Element(
            id=MOD_ID,
            aspect="modules",
            element_type="module",
            title="Checkout module",
            status=ElementStatus.CONFIRMED,
        ),
        dedupe_by_title=False,
    )

    # ── An implementation element (a plugin-provided view's target; not
    # used by this file's own assertions). ──
    storage.write_element(
        Element(
            id=IMP_ID,
            aspect="implementation",
            element_type="code_artifact",
            title="Fix checkout timeout",
            status=ElementStatus.CONFIRMED,
            attributes={
                "change_request": {
                    "origin": [],
                    "hypothesis": "connection pool exhausted under load",
                    "risk_class": "C",
                    "plan": [],
                }
            },
            relationships={"implements": [RelationshipEntry(role="implements", target=MOD_ID)]},
        ),
        dedupe_by_title=False,
    )

    # ── A source element in another aspect: the "some other aspect" negative
    # case for the "Only this aspect" filter toggle. ──
    storage.write_element(
        Element(
            id=BP_ID,
            aspect="sources",
            element_type="source",
            title="Export button does nothing",
            status=ElementStatus.DRAFT,
            content="Owner-captured UI feedback (fixture).",
            tags=["feedback"],
            attributes={"reporter": "test"},
        ),
        dedupe_by_title=False,
    )

    return project


# =============================================================================
# Small networking helpers (mirrors tests/test_e2e_diff_views.py)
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



def _capabilities_has_ui_plugin(mcp_port: int) -> bool:
    """True when the fixture MCP server reports any plugin with a UI."""
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{mcp_port}/capabilities", timeout=5) as r:
            data = json.load(r)
    except Exception:
        return False
    return any(
        (p.get("ui") or {}).get("manifest_url")
        for p in data.get("plugins", [])
    )

def test_spec_section_tab_and_tree_follows_aspect(tmp_path: Path) -> None:
    """The app bar renders exactly one section tab ("Spec" — no Pro bundle
    loaded), that section's own sub-view tabs (Diagram/Trace map),
    "tree follows the aspect" (9.2), and view-mode persistence across a
    reload."""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(f"Chromium test binary not found at {CHROME_BINARY}")

    project = _build_navigation_project(tmp_path / "e2e-nav-project")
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
                page.goto(base_url, wait_until="load")

                # ── App bar: exactly one section tab ("Spec") — the OSS
                # shell only ever registers its own Spec section; Agents/Ops
                # only exist once a Pro bundle loads (not the case here). ──
                section_tabs = page.locator('[data-testid="section-tabs"] [role="tab"]')
                section_tabs.first.wait_for(state="visible", timeout=15000)
                # The OSS shell registers only Spec; a plugin bundle (served
                # by the fixture MCP when a UI-bearing plugin is installed)
                # adds Agents and Ops. Decide from the server's own
                # capabilities so this test is valid in both layouts.
                expected_tabs = 3 if _capabilities_has_ui_plugin(mcp_port) else 1
                # Wait for the plugin loader to actually settle
                # (`window.__specEditor.plugins.status`, set by
                # `shell/pluginLoader.ts`'s `startPluginLoad`) instead of a
                # fixed sleep "hoping" a Pro bundle had enough time to
                # register — deterministic and as fast as the real load is.
                page.wait_for_function(
                    "() => window.__specEditor && window.__specEditor.plugins "
                    "&& window.__specEditor.plugins.status === 'ready'",
                    timeout=15000,
                )
                assert section_tabs.count() == expected_tabs, (
                    f"expected {expected_tabs} section tab(s) for this server "
                    f"(UI plugin {'present' if expected_tabs == 3 else 'absent'}), "
                    f"got {section_tabs.count()}"
                )
                page.locator('[data-testid="section-tab-spec"]').wait_for(
                    state="visible", timeout=5000
                )

                # ── View bar: the Spec section's own sub-view tabs (Diagram,
                # Trace map) — the only two views the OSS shell registers. ──
                for mode in ("diagram", "trace"):
                    page.locator(f'[data-testid="subview-tab-{mode}"]').wait_for(
                        state="visible", timeout=10000
                    )
                page.screenshot(path=str(tmp_path / "view-switcher.png"))

                # ── owner decision (2026-09-20) #1: the sidebar is open
                # here, so the aspect chips are hidden — clicking the
                # "modules" aspect's own tree header does what the chip used
                # to (task 9.2: expand + scroll to the Modules group), and
                # "Only this aspect" still filters the tree down to it. ──
                modules_group = page.locator('[data-testid="tree-aspect-modules"]')
                modules_group.wait_for(state="visible", timeout=15000)
                modules_group.click()
                mod_item = page.locator(f'[data-element-id="{MOD_ID}"]')
                mod_item.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "reqs-modules-expanded.png"))

                only_aspect_toggle = page.locator('[data-testid="tree-only-aspect-toggle"]')
                only_aspect_toggle.wait_for(state="visible", timeout=5000)
                only_aspect_toggle.click()
                # The "sources" group (the SRC-BP-1 fixture element lives
                # there) must disappear once filtered to "modules" only.
                # Playwright's "hidden" state is satisfied by full DOM
                # removal too.
                page.locator('[data-testid="tree-aspect-sources"]').wait_for(
                    state="hidden", timeout=10000
                )
                # "Modules" itself must still be there.
                modules_group.wait_for(state="visible", timeout=5000)
                page.screenshot(path=str(tmp_path / "reqs-only-aspect-filtered.png"))

                # ── State persists across reload: the view mode (generic
                # shell localStorage persistence — unrelated to any
                # plugin-provided view; the plugin's own e2e suite covers
                # its views). ──
                page.evaluate(
                    "() => { window.localStorage.setItem('specEditor.viewMode', 'trace'); }"
                )
                page.reload(wait_until="load")
                page.locator('[data-testid="view-trace"]').wait_for(
                    state="visible", timeout=15000
                )
                section_tab_spec = page.locator('[data-testid="section-tab-spec"]')
                section_tab_spec.wait_for(state="visible", timeout=15000)
                classes = section_tab_spec.get_attribute("class") or ""
                assert "active" in classes, (
                    f"expected Spec tab to be active after reload, class={classes!r}"
                )
                page.screenshot(path=str(tmp_path / "persisted-state.png"))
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
