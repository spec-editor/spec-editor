"""The web UI fetches the element list once per page load.



AC-1 counts `list_all_elements` calls per page load. What makes that count
one is structural: `packages/frontend/src/mcp/elementList.ts` is the only
place that calls the tool, and every component reads through it, so
several components mounting on one page load share a single round-trip
(the in-flight promise while pending, the resolved value afterwards). The
runtime side of the contract — dedupe, per-argument caching, invalidation
on write/delete/SSE/project switch — is covered by the frontend unit
suite (`src/mcp/__tests__/elementList.test.ts`); this test guards the
structural half: a component that goes back to calling the tool itself
would silently restore the extra round-trips.

Plugin views (Ops, Delivery, Timeline, Trace, ...) mount on the same page
load as the shell's own tree/validation panel, so they are held to the
same rule — they read through `plugins/<name>/ui/src/mcp/elementList.ts`,
a shim onto the shell's one fetch (a local copy of the module would get
its own cache, hence its own extra call). A plugin bundle therefore has NO
file allowed to invoke the tool.
"""

import re
from pathlib import Path

from src.tracing import implements_module

implements_module("REQ-038")


REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "packages" / "frontend" / "src"
PLUGIN_UI_SRCS = sorted(
    p for p in (REPO_ROOT / "plugins").glob("*/ui/src") if p.is_dir()
)

#: The single module allowed to call the tool.
SHARED_FETCH = FRONTEND_SRC / "mcp" / "elementList.ts"

#: `callToolJson<...>("list_all_elements"` — the call may wrap across
#: lines, so the source is whitespace-normalized before matching.
CALL_RE = re.compile(r'callToolJson\s*(?:<[^(]*>)?\s*\(\s*"list_all_elements"')


def _sources() -> list[Path]:
    roots = [FRONTEND_SRC, *PLUGIN_UI_SRCS]
    files = [
        p
        for root in roots
        for ext in ("*.ts", "*.tsx")
        for p in root.rglob(ext)
        if "__tests__" not in p.parts and p != SHARED_FETCH
    ]
    assert files, f"no frontend sources found under {FRONTEND_SRC}"
    return sorted(files)


def test_single_list_all_elements_per_page_load() -> None:
    assert SHARED_FETCH.is_file(), f"missing shared element-list fetch: {SHARED_FETCH}"
    shared = SHARED_FETCH.read_text(encoding="utf-8")
    assert CALL_RE.search(re.sub(r"\s+", " ", shared)), (
        f"{SHARED_FETCH.name} is expected to be the one caller of list_all_elements"
    )

    offenders = [
        str(path.relative_to(REPO_ROOT))
        for path in _sources()
        if CALL_RE.search(re.sub(r"\s+", " ", path.read_text(encoding="utf-8")))
    ]

    assert not offenders, (
        "these files call list_all_elements directly instead of the shared "
        "per-page-load fetch (mcp/elementList.ts), which adds one extra call "
        f"per page load (REQ-038): {offenders}"
    )
