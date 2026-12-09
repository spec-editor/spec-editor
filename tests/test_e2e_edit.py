"""Playwright end-to-end test for task 9.6 — web-UI editing: create/edit/
delete elements, add/remove relationships, "Validate"/"Export" — from
`ElementDetail`'s new Edit/Delete/"＋ New sibling" controls and
`RelationshipEditor` (`packages/frontend/src/components/edit/*`).

Process handling mirrors ``tests/test_e2e_diff_views.py`` (itself mirroring
``tests/test_e2e_views.py``): free ports, spawn the MCP HTTP server
(writable — no ``--read-only``, since `write_element`/`delete_element`/
`add_relationship`/`remove_relationship` must all be present) and the
Next.js dev server as subprocesses, poll for readiness, drive one headless
Chromium page via ``window.__SPEC_EDITOR_MCP_PORT__`` + ``wait_until="load"``
(never ``"networkidle"`` — the app's SSE connection keeps the network busy
forever).

Uses ``scripts/e2e_fixture.py::build_project`` for the temp project, per the
task's own instructions — heavier than a bespoke fixture would need to be
for this test alone, but it's the one shared *writable* fixture builder, and
its ``MOD-1`` (aspect ``modules``, element_type ``module``, no parent, no
existing relationships) is a convenient, real element to edit/relate/
sibling-create against without disturbing anything else in the fixture the
other e2e suites depend on.

Every assertion about the *server's* state (post-save title, the new
sibling existing, the relationship appearing/disappearing, the sibling
being gone after delete) goes through `read_element` over raw HTTP
JSON-RPC — never inferred from the UI alone — per the task's own DoD
("Playwright: ... assert the new element exists via `read_element` ...
delete it with confirmation → `read_element` errors").

`ElementForm`'s create mode is exercised here through `ElementDetail`'s
"＋ New sibling" button rather than through `EditToolbar`'s own "＋ New
element" modal: `EditToolbar` is exported for the coordinator to mount in
`pages/index.tsx` (out of scope for this task — see that component's own
header comment for its contract), so it isn't mounted anywhere yet. Task
9.6's own row 7 anticipated exactly this and asked for the "＋ New sibling"
entry point specifically so create-mode is testable without touching
`pages/index.tsx`.
"""

from __future__ import annotations

import json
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

CHROME_BINARY = Path(
    "/Users/dmitry/Library/Caches/ms-playwright/chromium-1208/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)


# =============================================================================
# Networking helpers (mirrors tests/test_e2e_diff_views.py)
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
    # No --read-only: write_element/delete_element/add_relationship/
    # remove_relationship must all be present in tools/list.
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


def _mcp_call(mcp_port: int, method: str, params: dict) -> dict:
    """One JSON-RPC call over raw HTTP — used for this test's own server-
    state assertions, never through the UI (per the task's DoD)."""
    conn = HTTPConnection("127.0.0.1", mcp_port, timeout=10.0)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    conn.request(
        "POST", "/mcp", body=body, headers={"Content-Type": "application/json"}
    )
    resp = conn.getresponse()
    data = json.loads(resp.read())
    conn.close()
    if "error" in data:
        raise RuntimeError(data["error"])
    return data["result"]


def _read_element(mcp_port: int, element_id: str) -> dict:
    result = _mcp_call(
        mcp_port,
        "tools/call",
        {"name": "read_element", "arguments": {"element_id": element_id}},
    )
    return json.loads(result["content"][0]["text"])


@verifies("REQ-216", note="the stale panel-based flow updated to the current card.")
def _element_url(base_url: str, element_id: str) -> str:
    """Address of the element's design card (design × text, WID-012)."""
    return f"{base_url}?element={element_id}&time=design&media=text"


def _wait_for_card(page, element_id: str) -> None:
    """Wait for the design card header to show ``element_id``."""
    page.locator(
        '[data-testid="design-header-id"]', has_text=element_id
    ).first.wait_for(state="visible", timeout=15000)


def _card_action(page, testid: str) -> None:
    """Run one card action; CON-094 keeps Edit/New sibling/Delete in the overflow menu."""
    page.locator('[data-testid="element-card-overflow-btn"]').first.click()
    action = page.get_by_test_id(testid)
    action.wait_for(state="visible", timeout=10000)
    action.click()


# =============================================================================
# The test
# =============================================================================


@verifies("COM-2817", note="the pinned build is a macOS application.")
def test_edit_create_relate_delete_from_web_ui(tmp_path: Path) -> None:
    """Edit MOD-1's title and save (verified via `read_element`); create a
    sibling module via "＋ New sibling" (verified to exist via
    `read_element`); add a relationship from MOD-1 to the new sibling and
    remove it again (both verified via `read_element`'s `relationships`);
    delete the sibling with confirmation (verified as gone via
    `read_element`)."""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not CHROME_BINARY.exists():
        pytest.skip(
            f"macOS Chromium test binary not found at {CHROME_BINARY} "
            f"(platform: {sys.platform})"
        )

    from scripts.e2e_fixture import build_project

    project = build_project(tmp_path / "e2e-edit-project")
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

                # ── 1. Edit MOD-1's title, save, verify via read_element ──
                page.goto(_element_url(base_url, "MOD-1"), wait_until="load")
                _wait_for_card(page, "MOD-1")
                _card_action(page, "edit-detail-edit-btn")

                title_input = page.get_by_test_id("edit-form-title")
                title_input.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "00-edit-form.png"))

                title_input.fill("Checkout module (renamed by e2e)")
                page.get_by_test_id("edit-form-submit").click()

                # Saving re-fetches and returns to view mode — wait for the
                # form to close and the card header to return before
                # asserting server state.
                page.get_by_test_id("edit-form").wait_for(state="hidden", timeout=10000)
                _wait_for_card(page, "MOD-1")
                page.screenshot(path=str(tmp_path / "01-after-edit-save.png"))

                mod1 = _read_element(mcp_port, "MOD-1")
                assert mod1["title"] == "Checkout module (renamed by e2e)", (
                    f"expected MOD-1's title to be updated server-side, got {mod1['title']!r}"
                )

                # ── 2. "＋ New sibling": create a second module ──
                _card_action(page, "edit-detail-new-sibling-btn")

                sibling_form = page.get_by_test_id("edit-form")
                sibling_form.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "02-new-sibling-form.png"))

                sibling_id_input = page.get_by_test_id("edit-form-id")
                sibling_id = sibling_id_input.input_value()
                assert sibling_id, "expected the id field to be auto-suggested"

                page.get_by_test_id("edit-form-title").fill("Second module (from e2e)")
                page.get_by_test_id("edit-form-submit").click()

                # The design × text card has no onNavigate, so creating a
                # sibling returns the card to view mode on the same element.
                sibling_form.wait_for(state="hidden", timeout=15000)

                created = _read_element(mcp_port, sibling_id)
                assert created["title"] == "Second module (from e2e)"
                assert created["aspect"] == "modules"
                assert created["element_type"] == "module"

                # ── 3. Add a relationship MOD-1 --depends_on--> <sibling> ──
                page.goto(_element_url(base_url, "MOD-1"), wait_until="load")
                _wait_for_card(page, "MOD-1")
                # The relationship editor sits behind the card's «Edit links».
                page.locator('[data-testid="design-edit-links"]').first.click()

                add_rel_btn = page.get_by_test_id("edit-rel-add-btn")
                add_rel_btn.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "03-relationship-editor.png"))
                add_rel_btn.click()

                rel_form = page.get_by_test_id("edit-rel-add-form")
                rel_form.wait_for(state="visible", timeout=10000)
                rel_form.locator("select").select_option("depends_on")

                target_input = rel_form.locator("input.edit-search-picker-input")
                target_input.fill(sibling_id)
                # Wait for the search dropdown's matching option, then pick it.
                option = rel_form.locator(
                    ".edit-search-picker-option", has_text=sibling_id
                )
                option.first.wait_for(state="visible", timeout=10000)
                option.first.click()

                page.get_by_test_id("edit-rel-add-confirm").click()

                rel_row = page.locator(
                    '[data-testid="edit-rel-row"]', has_text=sibling_id
                )
                rel_row.first.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "04-relationship-added.png"))

                mod1_with_rel = _read_element(mcp_port, "MOD-1")
                depends_on = mod1_with_rel.get("relationships", {}).get(
                    "depends_on", []
                )
                assert any(e["target"] == sibling_id for e in depends_on), (
                    f"expected MOD-1.relationships.depends_on to contain {sibling_id}, got {depends_on}"
                )

                # ── 4. Remove that relationship ──
                rel_row.first.locator('[data-testid="edit-rel-remove-btn"]').click()
                confirm_btn = page.get_by_test_id("edit-confirm-confirm")
                confirm_btn.wait_for(state="visible", timeout=10000)
                page.screenshot(
                    path=str(tmp_path / "05-remove-relationship-confirm.png")
                )
                confirm_btn.click()

                rel_row.first.wait_for(state="hidden", timeout=10000)

                mod1_after_remove = _read_element(mcp_port, "MOD-1")
                depends_on_after = mod1_after_remove.get("relationships", {}).get(
                    "depends_on", []
                )
                assert not any(e["target"] == sibling_id for e in depends_on_after), (
                    f"expected the relationship to {sibling_id} to be gone, got {depends_on_after}"
                )

                # ── 5. Delete the sibling, with confirmation ──
                page.goto(_element_url(base_url, sibling_id), wait_until="load")
                _wait_for_card(page, sibling_id)
                _card_action(page, "edit-detail-delete-btn")

                delete_confirm = page.get_by_test_id("edit-confirm-confirm")
                delete_confirm.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "06-delete-confirm.png"))
                delete_confirm.click()

                page.locator(".empty-state", has_text="deleted").first.wait_for(
                    state="visible", timeout=10000
                )

                with pytest.raises(RuntimeError):
                    result = _read_element(mcp_port, sibling_id)
                    if "error" in result:
                        raise RuntimeError(result["error"])
            finally:
                browser.close()
    finally:
        stop_process(frontend_proc, process_group=True)
        stop_process(mcp_proc)
