"""Describe the existing reengineer file-tree scope."""

from __future__ import annotations

import fnmatch
import os
import subprocess
from pathlib import Path

from src.config.project_runtime_paths import PROJECT_OWN_PATHS, PROJECT_RUNTIME_PATHS
from src.tracing import implements, implements_module
from src.ui.adapters.standalone import _EXCLUDED_DIRS

implements_module("COM-2781.describe_reengineer_scope")

_RUNTIME_DIRS: frozenset[str] = frozenset(
    entry.strip("/") for entry in PROJECT_RUNTIME_PATHS if entry.endswith("/")
)
_RUNTIME_FILE_PATTERNS: tuple[str, ...] = tuple(
    entry.lstrip("/") for entry in PROJECT_RUNTIME_PATHS if not entry.endswith("/")
)
SPEC_EDITOR_SKIPPED_DIRS: frozenset[str] = _RUNTIME_DIRS | frozenset(
    entry for entry in PROJECT_OWN_PATHS if "." not in entry
)


REENGINEER_SCOPE_HELP = (
    "Reads the project folder CODE_DIR on disk (default: the current folder), "
    "including files not tracked by git. Skipped folders: "
    + ", ".join(sorted(_EXCLUDED_DIRS | SPEC_EDITOR_SKIPPED_DIRS))
    + "."
)


@implements("COM-2781.describe_reengineer_scope", silent=True)
def is_spec_editor_path(rel: str | Path) -> bool:
    """True when ``rel`` (relative to project root) is a spec-editor own or runtime path."""
    parts = Path(rel).parts
    if not parts:
        return False
    top = parts[0]
    if top in PROJECT_OWN_PATHS or top in _RUNTIME_DIRS:
        return True
    if len(parts) == 1:
        return any(fnmatch.fnmatchcase(top, pat) for pat in _RUNTIME_FILE_PATTERNS)
    return False


@implements("COM-2781.describe_reengineer_scope", silent=True)
def walk_reengineer_files(code_dir: str | Path) -> list[Path]:
    """Walk ``code_dir`` excluding VCS/dependency dirs and spec-editor's own/runtime paths."""
    root = Path(code_dir)
    if not root.is_dir():
        return []
    result: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        is_root = not rel_dir.parts
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _EXCLUDED_DIRS
            and not (is_root and d in SPEC_EDITOR_SKIPPED_DIRS)
        ]
        for name in filenames:
            if name.startswith("."):
                continue
            rel = rel_dir / name
            if is_spec_editor_path(rel):
                continue
            result.append(rel)
    return sorted(result)


@implements("COM-2781.describe_reengineer_scope", silent=True)
def describe_reengineer_scope(code_dir: str | Path) -> str:
    """Name the folder and count its existing file-tree entries and untracked files."""
    root = Path(code_dir).resolve()
    files = walk_reengineer_files(root)
    tracked: set[Path] = set()
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "-z", "--"],
            capture_output=True,
            timeout=10,
        )
        if result.returncode == 0:
            tracked = {
                Path(os.fsdecode(name)) for name in result.stdout.split(b"\0") if name
            }
    except (OSError, subprocess.TimeoutExpired):
        pass
    untracked = sum(file not in tracked for file in files)
    return f"Reading project folder {root}: {len(files)} files, {untracked} untracked."


#: Folders whose UI files are screens; expo-router's ``app`` only in an Expo project.
SCREEN_DIRS = ("screens", "pages", "views")
EXPO_SCREEN_DIR = "app"
SCREEN_SUFFIXES = {".tsx", ".jsx", ".vue", ".svelte"}


def is_expo_project(root: str | Path) -> bool:
    """True when ``root``'s package.json depends on Expo."""
    try:
        return '"expo"' in (Path(root) / "package.json").read_text(errors="ignore")
    except OSError:
        return False


@implements("COM-2308", note="the one screen-file definition shared by the reengineer")
def is_screen_file(rel: Path, is_expo: bool) -> bool:
    """Whether the code file at ``rel`` (relative to the code root) is a screen.

    coverage count and the user-scenario step. Test files are never screens.
    """
    name, stem = rel.name, rel.stem
    if ".test." in name or ".spec." in name or "__tests__" in rel.parts:
        return False
    return rel.suffix in SCREEN_SUFFIXES and bool(
        stem == "page"
        or set(SCREEN_DIRS) & set(rel.parts[:-1])
        or stem.endswith("Screen")
        or (
            is_expo and EXPO_SCREEN_DIR in rel.parts[:-1] and stem[:1] not in {"_", "+"}
        )
    )
