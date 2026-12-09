"""Verify stand preparation: a stale plugin bundle is rebuilt, not deferred on."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-2333", "COM-2334")


ATLAS_DIR = Path("plugins") / "atlas"
BUNDLE = Path("dist-plugin") / "atlas.js"
BUILD_COMMAND = ["npm", "run", "build:plugin"]
#: A deferral naming its own remedy is repeated at most this many times.
MAX_REMEDY_DEFERRALS = 2


def _bundle_is_stale(atlas: Path) -> bool:
    bundle = atlas / BUNDLE
    if not bundle.is_file():
        return True
    built_at = bundle.stat().st_mtime_ns
    return any(
        path.stat().st_mtime_ns > built_at
        for path in (atlas / "src").rglob("*")
        if path.is_file()
    )


def _first_error_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in lines:
        if "error" in line.lower():
            return line
    return lines[0] if lines else "build:plugin failed without output"


@implements("COM-2333")
def rebuild_stale_plugin_bundle(
    repo: str | Path,
    verify: Callable[[], object],
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict[str, object]:
    """Rebuild a bundle older than any plugins/atlas/src file, then run ``verify``.

    A failed rebuild defers the verify with the first error line of the build
    output as its cause.


    """
    atlas = Path(repo) / ATLAS_DIR
    rebuilt = False
    if _bundle_is_stale(atlas):
        done = run(BUILD_COMMAND, cwd=atlas, capture_output=True, text=True)
        if done.returncode != 0:
            return {
                "deferred": True,
                "rebuilt": False,
                "cause": _first_error_line((done.stdout or "") + (done.stderr or "")),
            }
        rebuilt = True
    return {"deferred": False, "rebuilt": rebuilt, "result": verify()}


@implements("COM-2334")
def guard_remedy_deferral(
    cause: str,
    remedy_command: str,
    previous_causes: Iterable[str],
    *,
    remedy_run: bool = False,
    incident_names_remedy: bool = False,
) -> bool:
    """Whether the verify may be deferred with ``cause`` once more.

    A cause that names its own remedy command is not repeated more than twice
    unless the remedy has been run or one incident names it.


    """
    if remedy_command not in cause or remedy_run or incident_names_remedy:
        return True
    return sum(1 for prior in previous_causes if prior == cause) < MAX_REMEDY_DEFERRALS
