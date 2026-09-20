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

CHROME_BINARY = Path(
    "/Users/dmitry/Library/Caches/ms-playwright/chromium-1208/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)


# =============================================================================
# Networking helpers (mirrors tests/test_e2e_diff_views.py)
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
    # No --read-only: write_element/delete_element/add_relationship/
    # remove_relationship must all be present in tools/list.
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


def _mcp_call(mcp_port: int, method: str, params: dict) -> dict:
    """One JSON-RPC call over raw HTTP — used for this test's own server-
    state assertions, never through the UI (per the task's DoD)."""
    conn = HTTPConnection("127.0.0.1", mcp_port, timeout=10.0)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    conn.request("POST", "/mcp", body=body, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    data = json.loads(resp.read())
    conn.close()
    if "error" in data:
        raise RuntimeError(data["error"])
    return data["result"]


def _read_element(mcp_port: int, element_id: str) -> dict:
    result = _mcp_call(
        mcp_port, "tools/call", {"name": "read_element", "arguments": {"element_id": element_id}}
    )
    return json.loads(result["content"][0]["text"])


# =============================================================================
# The test
# =============================================================================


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
        pytest.skip(f"Chromium test binary not found at {CHROME_BINARY}")

    from scripts.e2e_fixture import build_project

    project = build_project(tmp_path / "e2e-edit-project")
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

                # ── 1. Edit MOD-1's title, save, verify via read_element ──
                page.goto(f"{base_url}?element=MOD-1", wait_until="load")
                page.locator('.panel-right .detail-id', has_text="MOD-1").first.wait_for(
                    state="visible", timeout=15000
                )

                edit_btn = page.get_by_test_id("edit-detail-edit-btn")
                edit_btn.wait_for(state="visible", timeout=10000)
                edit_btn.click()

                title_input = page.get_by_test_id("edit-form-title")
                title_input.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "00-edit-form.png"))

                title_input.fill("Checkout module (renamed by e2e)")
                page.get_by_test_id("edit-form-submit").click()

                # Saving re-fetches and returns to view mode — wait for the
                # Edit button to reappear (mode === "view" again) before
                # asserting server state.
                page.get_by_test_id("edit-detail-edit-btn").wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "01-after-edit-save.png"))

                mod1 = _read_element(mcp_port, "MOD-1")
                assert mod1["title"] == "Checkout module (renamed by e2e)", (
                    f"expected MOD-1's title to be updated server-side, got {mod1['title']!r}"
                )

                # ── 2. "＋ New sibling": create a second module ──
                new_sibling_btn = page.get_by_test_id("edit-detail-new-sibling-btn")
                new_sibling_btn.wait_for(state="visible", timeout=10000)
                new_sibling_btn.click()

                sibling_form = page.get_by_test_id("edit-form")
                sibling_form.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "02-new-sibling-form.png"))

                sibling_id_input = page.get_by_test_id("edit-form-id")
                sibling_id = sibling_id_input.input_value()
                assert sibling_id, "expected the id field to be auto-suggested"

                page.get_by_test_id("edit-form-title").fill("Second module (from e2e)")
                page.get_by_test_id("edit-form-submit").click()

                # Creating a sibling navigates the panel to the new element
                # (ElementDetail.onSaved -> onNavigate) — wait for its id to
                # show up in the header.
                page.locator(".panel-right .detail-id", has_text=sibling_id).first.wait_for(
                    state="visible", timeout=15000
                )

                created = _read_element(mcp_port, sibling_id)
                assert created["title"] == "Second module (from e2e)"
                assert created["aspect"] == "modules"
                assert created["element_type"] == "module"

                # ── 3. Add a relationship MOD-1 --depends_on--> <sibling> ──
                page.goto(f"{base_url}?element=MOD-1", wait_until="load")
                page.locator(".panel-right .detail-id", has_text="MOD-1").first.wait_for(
                    state="visible", timeout=15000
                )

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
                option = rel_form.locator(".edit-search-picker-option", has_text=sibling_id)
                option.first.wait_for(state="visible", timeout=10000)
                option.first.click()

                page.get_by_test_id("edit-rel-add-confirm").click()

                rel_row = page.locator('[data-testid="edit-rel-row"]', has_text=sibling_id)
                rel_row.first.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "04-relationship-added.png"))

                mod1_with_rel = _read_element(mcp_port, "MOD-1")
                depends_on = mod1_with_rel.get("relationships", {}).get("depends_on", [])
                assert any(e["target"] == sibling_id for e in depends_on), (
                    f"expected MOD-1.relationships.depends_on to contain {sibling_id}, got {depends_on}"
                )

                # ── 4. Remove that relationship ──
                rel_row.first.locator('[data-testid="edit-rel-remove-btn"]').click()
                confirm_btn = page.get_by_test_id("edit-confirm-confirm")
                confirm_btn.wait_for(state="visible", timeout=10000)
                page.screenshot(path=str(tmp_path / "05-remove-relationship-confirm.png"))
                confirm_btn.click()

                rel_row.first.wait_for(state="hidden", timeout=10000)

                mod1_after_remove = _read_element(mcp_port, "MOD-1")
                depends_on_after = mod1_after_remove.get("relationships", {}).get("depends_on", [])
                assert not any(e["target"] == sibling_id for e in depends_on_after), (
                    f"expected the relationship to {sibling_id} to be gone, got {depends_on_after}"
                )

                # ── 5. Delete the sibling, with confirmation ──
                page.goto(f"{base_url}?element={sibling_id}", wait_until="load")
                page.locator(".panel-right .detail-id", has_text=sibling_id).first.wait_for(
                    state="visible", timeout=15000
                )

                delete_btn = page.get_by_test_id("edit-detail-delete-btn")
                delete_btn.wait_for(state="visible", timeout=10000)
                delete_btn.click()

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
