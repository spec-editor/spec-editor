"""Describe the existing reengineer file-tree scope."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from src.tracing import implements, implements_module
from src.ui.adapters.standalone import _EXCLUDED_DIRS, StandaloneAdapter

implements_module("COM-2781.describe_reengineer_scope")


REENGINEER_SCOPE_HELP = (
    "Reads the project folder CODE_DIR on disk (default: the current folder), "
    "including files not tracked by git. Skipped folders: "
    + ", ".join(sorted(_EXCLUDED_DIRS))
    + "."
)


@implements("COM-2781.describe_reengineer_scope", silent=True)
def describe_reengineer_scope(code_dir: str | Path) -> str:
    """Name the folder and count its existing file-tree entries and untracked files."""
    root = Path(code_dir).resolve()
    files = StandaloneAdapter().walk_directory(root)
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
