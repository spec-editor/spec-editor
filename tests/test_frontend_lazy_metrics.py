"""The web UI requests run_metrics only when the Metrics tab is opened.



AC-1 counts `run_metrics` calls per page load: none when a diagram or
pipeline page opens, one when the user switches to the Metrics tab. What
makes that count zero is structural:
`packages/frontend/src/mcp/useMetrics.ts` is the only place that calls the
tool, its request is gated behind the hook's `enabled` argument, and the one
consumer (`ValidationPanel`) enables it only while its Metrics tab is the
active one. Every page that mounts the panel therefore loads with the call
switched off.

The runtime half of the contract — no call on a load that opens on the
Issues tab, exactly one once the Metrics tab is opened, none on further tab
switches — is covered by the frontend unit suite
(`src/components/__tests__/ValidationPanel.test.tsx`). This test guards the
structural half: an eager call site (a second caller of the tool, or a
consumer that hard-enables the hook) would silently bring the per-page-load
call back.
"""

import re
from pathlib import Path

from src.tracing import implements_module

implements_module("REQ-039")


REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "packages" / "frontend" / "src"

#: The single module allowed to call the tool — and to own its lazy switch.
METRICS_HOOK = FRONTEND_SRC / "mcp" / "useMetrics.ts"

#: The one consumer of the hook: the SCR-008 dashboard's Metrics tab.
DASHBOARD = FRONTEND_SRC / "components" / "ValidationPanel.tsx"

#: `callToolJson<...>("run_metrics"` — the call may wrap across lines, so
#: the source is whitespace-normalized before matching.
CALL_RE = re.compile(r'callToolJson\s*(?:<[^(]*>)?\s*\(\s*"run_metrics"')

#: The hook takes the lazy switch...
HOOK_SIGNATURE_RE = re.compile(r"export function useMetrics\([^)]*\benabled: boolean")
#: ...and starts no request while it is off.
HOOK_GUARD_RE = re.compile(r"if \(!enabled\) return")

#: Any `useMetrics(...)` call, to check what each consumer passes as the switch.
USE_METRICS_CALL_RE = re.compile(r"useMetrics\(([^)]*)\)")

#: The dashboard's own switch: the Metrics tab being the active one.
TAB_GATED_RE = re.compile(r'useMetrics\(\s*mcp,\s*activeTab === "metrics"\s*\)')


def _normalized(path: Path) -> str:
    return re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))


def _sources() -> list[Path]:
    files = [
        p
        for ext in ("*.ts", "*.tsx")
        for p in FRONTEND_SRC.rglob(ext)
        if "__tests__" not in p.parts
    ]
    assert files, f"no frontend sources found under {FRONTEND_SRC}"
    return sorted(files)


def test_run_metrics_lazy_on_metrics_tab() -> None:
    assert METRICS_HOOK.is_file(), f"missing shared metrics hook: {METRICS_HOOK}"
    hook = _normalized(METRICS_HOOK)
    assert CALL_RE.search(hook), (
        f"{METRICS_HOOK.name} is expected to be the one caller of run_metrics"
    )
    assert HOOK_SIGNATURE_RE.search(hook), (
        f"{METRICS_HOOK.name} must take REQ-039's `enabled: boolean` switch"
    )
    assert HOOK_GUARD_RE.search(hook), (
        f"{METRICS_HOOK.name} must make no request while `enabled` is false"
    )

    extra_callers = [
        str(path.relative_to(REPO_ROOT))
        for path in _sources()
        if path != METRICS_HOOK and CALL_RE.search(_normalized(path))
    ]
    assert not extra_callers, (
        "these files call run_metrics directly instead of going through the "
        "lazy shared hook (mcp/useMetrics.ts), which makes the call happen on "
        f"page load again (REQ-039): {extra_callers}"
    )

    # Every consumer must gate the hook on something — a hard-coded `true`
    # is an eager load wearing the lazy hook's signature.
    eager: list[str] = []
    for path in _sources():
        if path == METRICS_HOOK:
            continue
        for args in USE_METRICS_CALL_RE.findall(_normalized(path)):
            switch = args.split(",", 1)[1].strip() if "," in args else ""
            if switch in ("", "true"):
                eager.append(f"{path.relative_to(REPO_ROOT)}: useMetrics({args})")
    assert not eager, (
        "these useMetrics call sites load metrics eagerly instead of only "
        f"while the metrics are on screen (REQ-039): {eager}"
    )

    assert TAB_GATED_RE.search(_normalized(DASHBOARD)), (
        f"{DASHBOARD.name} must ask for metrics only while its Metrics tab is "
        'active: useMetrics(mcp, activeTab === "metrics")'
    )
