"""The `data-spec-id` markers survive the production build and reach the DOM.


(not stripped by the bundler) because breakpoint `about` bindings resolve
through it, exactly as ``@implements`` resolves code to elements."

``scripts/check-spec-id-markup.mjs`` already reads the markers out of the
sources and (rule ``not-built``) greps the static export for every id it
found. That catches a bundler that deletes the attribute wholesale, but a
grep cannot tell a live DOM node from a string that merely survived inside a
chunk: a JSX transform that kept the prop in the module and dropped it on the
way to ``createElement``, a minifier that renamed it, or a wrapper component
that swallowed ``...rest`` would all still grep clean. This suite is the other
half — it serves the *built* export, drives it with a real browser against a
real MCP server, and asks the rendered document itself which
``data-spec-id`` nodes exist.

Deliberately a smoke check, not a coverage check: what has to hold is that
the attribute is still an attribute after `next build`, so it pins a small
set of markers the shell always renders and the two contract rules that can
be read off the live document (every value is a real element id; a widget
node sits inside its screen node). Which components carry which id is
``scripts/check-spec-id-markup.mjs``'s job, against the sources, where a
violation names a file and a line.

Process handling mirrors ``tests/test_e2e_diagram.py`` (free ports, spawn the
MCP HTTP server, poll for readiness, ``window.__SPEC_EDITOR_MCP_PORT__``
before ``goto``, ``wait_until="load"`` — never ``"networkidle"``, the SSE
stream keeps the network busy forever). The one difference is the server in
front of the UI: ``python -m http.server`` over ``packages/frontend/out``
rather than ``next dev``, because a dev server is exactly what this check
must not look at.

Skips when the export has not been built — `make build-frontend` or
``npm run export`` in ``packages/frontend`` produces it, and CI's `frontend`
job builds it right before running this.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module(
    "REQ-006", "REQ-216", note='"The attribute MUST be present in production builds'
)


pytestmark = pytest.mark.usefixtures("loopback_listener")

from tests.installation_isolation import (
    allocate_worker_port,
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

BUILT_UI = REPO_ROOT / "packages" / "frontend" / "out"

# The maintainer's machine has only the full Chromium installed, never the
# headless-shell build Playwright launches by default, so a plain
# `chromium.launch()` fails there; CI installs the default one and has no
# such directory. Try the default first, fall back to this.
CHROME_BINARY = Path(
    "/Users/dmitry/Library/Caches/ms-playwright/chromium-1208/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)

SHELL_OVERLAYS = {"WID-031"}

# An element id of any methodology prefix (SCR-1, REQ-187, SRC-BUG-801), or a
# kebab-case slug naming a sub-part of a component (inbox-row, waiting-filters).
ELEMENT_ID = re.compile(r"^(?:[A-Z]+(?:-[A-Z]+)*-\d+|[a-z][a-z0-9]*(?:-[a-z0-9]+)*)$")

# Markers the shell renders on every load, whatever the project holds: the
# app screen itself, the tree panel and its filter, and the axis matrix
# (WID-012, which replaced the deprecated WID-013 section tabs). Kept short on
# purpose — see the module docstring.
REQUIRED_MARKERS = {"SCR-006", "WID-014", "WID-004", "WID-012"}


# =============================================================================
# Networking + process helpers (mirrors tests/test_e2e_diagram.py)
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


def _start_mcp(
    project_path: str, mcp_port: int, *, ui_port: int | None = None
) -> subprocess.Popen:
    return start_mcp_http(project_path, mcp_port, ui_port=ui_port)


def _serve_built_ui(port: int) -> subprocess.Popen:
    """Serve the static export the way the owner's local stand does — a plain
    file server over `packages/frontend/out`, no Next runtime involved."""
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "http.server",
            str(port),
            "--bind",
            "127.0.0.1",
            "--directory",
            str(BUILT_UI),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(REPO_ROOT),
    )


def _launch(pw):
    for kwargs in ({}, {"executable_path": str(CHROME_BINARY)}):
        if kwargs and not CHROME_BINARY.exists():
            continue
        try:
            return pw.chromium.launch(headless=True, **kwargs)
        except PlaywrightError:
            continue
    pytest.skip("no Chromium Playwright can launch")


def _stop(proc: subprocess.Popen | None) -> None:
    stop_process(proc)


# =============================================================================
# The test
# =============================================================================


def test_production_build_renders_spec_id_markers(tmp_path: Path) -> None:
    """The built bundle still puts `data-spec-id` on real DOM nodes."""
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    if not (BUILT_UI / "index.html").exists():
        pytest.skip(
            f"no production build at {BUILT_UI} — "
            "run `npm run export` in packages/frontend (or `make build-frontend`)"
        )

    project = build_project(tmp_path / "spec-id-built-project")
    from src.config.project_identity import load_project_identity

    project_key = load_project_identity(project).key
    observed: list[dict] = []
    mcp_port = _free_port()
    web_port = _free_port()

    mcp_proc = _start_mcp(str(project), mcp_port, ui_port=web_port)
    web_proc = None
    try:
        assert _wait_for_http(mcp_port, timeout=15.0), "MCP server didn't start"

        web_proc = _serve_built_ui(web_port)
        assert _wait_for_http(web_port, timeout=15.0), "static file server didn't start"

        with sync_playwright() as pw:
            browser = _launch(pw)
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.add_init_script(
                    f"window.__SPEC_EDITOR_MCP_PORT__={mcp_port};"
                    f"window.__SPEC_EDITOR_PROJECT_KEY__={project_key!r};"
                )
                page.goto(f"http://127.0.0.1:{web_port}/", wait_until="load")

                # The shell's own marker is the first thing the contract
                # promises, and waiting for it is also how this test waits
                # for hydration: the pre-rendered index.html carries only
                # the loading state (WID-011).
                page.wait_for_selector('[data-spec-id="SCR-006"]', timeout=20000)
                page.wait_for_selector('[data-spec-id="WID-014"]', timeout=20000)

                observed = page.evaluate(
                    """() => [...document.querySelectorAll('[data-spec-id]')].map((el) => ({
                        id: el.getAttribute('data-spec-id'),
                        screen: el.closest('[data-spec-id^="SCR-"]')?.getAttribute('data-spec-id')
                            ?? null,
                    }))"""
                )
                page.screenshot(path=str(tmp_path / "production-build.png"))
            finally:
                browser.close()
    finally:
        _stop(web_proc)
        _stop(mcp_proc)

    ids = {entry["id"] for entry in observed}
    assert ids, "the production build rendered no data-spec-id node at all"

    missing = REQUIRED_MARKERS - ids
    assert not missing, (
        f"markers absent from the rendered production build: {sorted(missing)} "
        f"(rendered: {sorted(ids)}) — the bundler stripped data-spec-id, "
        "so breakpoint `about` bindings cannot resolve"
    )

    # REQ-006 rule 1, read off the live document: no placeholder, no
    # computed value that minified into something unresolvable.
    bad = sorted(i for i in ids if not ELEMENT_ID.match(i or ""))
    assert not bad, f"rendered data-spec-id values that are not element ids: {bad}"

    # REQ-006 rule 2: a widget/control node is a descendant of a screen node.
    # WID-031 is the one shell overlay: a fixed-position capture trigger
    # mounted beside the screens, not inside one.
    orphans = sorted(
        {
            e["id"]
            for e in observed
            if not e["id"].startswith("SCR-")
            and e["id"] not in SHELL_OVERLAYS
            and e["screen"] is None
        }
    )
    assert not orphans, f"rendered outside any SCR-* node: {orphans}"
