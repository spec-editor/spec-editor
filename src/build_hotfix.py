"""Owner policy gate of the build hotfix command.

Dependencies are injected so the gate is testable without touching a build.



"""

import hashlib
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from src.hotfix_restart import file_modules
from src.tracing import implements, implements_module

implements_module("COM-2544", "COM-2541", note="func:`apply_build_hotfix`.")


ALLOWED_ROLES = ("owner", "devops", "duty-coordinator")
REFUSED_ROLE = "role-not-allowed"
REFUSED_PATH = "path-outside-policy"


@dataclass
class HotfixAuthorization:
    """Outcome of the gate: refused runs change nothing."""

    allowed: bool
    reason: str = ""
    hashes: dict[str, str] = field(default_factory=dict)


def _within(path: str, prefix: str) -> bool:
    p = PurePosixPath(path)
    if ".." in p.parts or p.is_absolute():
        return False
    root = PurePosixPath(prefix.rstrip("/"))
    return p == root or root in p.parents


@implements("COM-2544")
def authorize_build_hotfix(
    role: str,
    paths: Iterable[str],
    *,
    policy: dict[str, Any] | None,
    recompute_hashes: Callable[[list[str]], dict[str, str]],
) -> HotfixAuthorization:
    """

    The owner policy lists roles and path prefixes. Another role, or any path
    outside the policy, is refused and recompute_hashes is never called; only
    an allowed run recomputes the reviewed-read hashes.
    """
    files = list(paths)
    roles = {r for r in ((policy or {}).get("roles") or []) if r in ALLOWED_ROLES}
    prefixes = list((policy or {}).get("paths") or [])
    if role not in roles:
        return HotfixAuthorization(False, REFUSED_ROLE)
    if not files or not all(any(_within(f, p) for p in prefixes) for f in files):
        return HotfixAuthorization(False, REFUSED_PATH)
    return HotfixAuthorization(True, hashes=recompute_hashes(files))


APPLIED_EVENT = "build/hotfix-applied"
FAILED_EVENT = "build/hotfix-failed"
REFUSED_EVENT = "build/hotfix-refused"

_PATCH_FILE = re.compile(r"^\+\+\+ (?:b/)?(\S+)", re.MULTILINE)


@dataclass
class HotfixResult:
    """Outcome of apply_build_hotfix."""

    status: str  # applied | failed | refused
    files: list[str] = field(default_factory=list)
    hashes: dict[str, str] = field(default_factory=dict)
    detail: str = ""
    restarted: list[str] = field(default_factory=list)


def patch_files(patch: str) -> list[str]:
    """The tree-relative paths a unified diff touches, in order."""
    seen: dict[str, None] = {}
    for name in _PATCH_FILE.findall(patch):
        if name != "/dev/null":
            seen[name] = None
    return list(seen)


def _hash_files(root: Path, files: list[str]) -> dict[str, str]:
    return {
        f: hashlib.sha256((root / f).read_bytes()).hexdigest()
        for f in files
        if (root / f).is_file()
    }


def _snapshot(roots: list[Path], files: list[str]) -> dict[Path, bytes | None]:
    return {
        r / f: ((r / f).read_bytes() if (r / f).is_file() else None)
        for r in roots
        for f in files
    }


def _restore(snap: Mapping[Path, bytes | None]) -> None:
    for path, data in snap.items():
        if data is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)


def _self_check(
    root: Path, modules: list[str], tests: list[str], run: Callable[..., Any]
) -> str:
    """Import ``modules`` and run ``tests`` in a subprocess; "" when green."""
    env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    steps = []
    if modules:
        steps.append(
            [
                sys.executable,
                "-c",
                "import importlib,sys\n"
                "[importlib.import_module(m) for m in sys.argv[1:]]",
                *modules,
            ]
        )
    if tests:
        steps.append([sys.executable, "-m", "pytest", "-q", *tests])
    for cmd in steps:
        proc = run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            return ((proc.stdout or "") + (proc.stderr or ""))[
                -2000:
            ] or f"exit {proc.returncode}"
    return ""


@implements("COM-2541")
def apply_build_hotfix(
    patch: str,
    *,
    role: str,
    policy: dict[str, Any] | None,
    build_root: Path,
    tree_root: Path,
    modules: Iterable[str] = (),
    tests: Iterable[str] = (),
    emit: Callable[[str, Mapping[str, Any]], None],
    restart: Callable[[list[str], bool], list[str]] | None = None,
    run: Callable[..., Any] = subprocess.run,
    dry_run: bool = False,
) -> HotfixResult:
    """

    Authorize, apply ``patch`` to the pinned build and the tree, prove it by a
    real import and the named tests in a subprocess. A failed apply or
    self-check restores every touched file byte for byte and journals one
    ``build/hotfix-failed`` event; success journals ``build/hotfix-applied``
    with the files and their hashes. ``restart`` gets the modules of the
    patched files and the self-check verdict. ``dry_run`` only authorizes and
    checks that the patch applies: nothing is written or journalled.
    """
    files = patch_files(patch)
    auth = authorize_build_hotfix(
        role,
        files,
        policy=policy,
        recompute_hashes=lambda f: _hash_files(build_root, f),
    )
    if not auth.allowed:
        if not dry_run:
            emit(REFUSED_EVENT, {"role": role, "files": files, "reason": auth.reason})
        return HotfixResult("refused", files, detail=auth.reason)
    roots = (
        [build_root]
        if build_root.resolve() == tree_root.resolve()
        else [build_root, tree_root]
    )
    if dry_run:
        for root in roots:
            proc = run(
                ["git", "apply", "--check", "--unsafe-paths", "-"],
                cwd=root,
                input=patch,
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                detail = f"apply failed in {root}: {(proc.stderr or '').strip()}"
                return HotfixResult("failed", files, detail=detail)
        return HotfixResult("dry-run", files)
    snap = _snapshot(roots, files)
    error = ""
    for root in roots:
        proc = run(
            ["git", "apply", "--unsafe-paths", "-"],
            cwd=root,
            input=patch,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            error = f"apply failed in {root}: {(proc.stderr or '').strip()}"
            break
    if not error:
        error = _self_check(build_root, list(modules), list(tests), run)
    changed = file_modules(files)
    if error:
        _restore(snap)
        emit(FAILED_EVENT, {"files": files, "error": error})
        if restart is not None:
            restart(changed, False)
        return HotfixResult("failed", files, detail=error)
    hashes = _hash_files(build_root, files)
    emit(APPLIED_EVENT, {"files": files, "hashes": hashes})
    restarted = restart(changed, True) if restart is not None else []
    return HotfixResult("applied", files, hashes, restarted=restarted)
