"""Layout regression for REQ-077: one npm package layout, no workspaces."""

from __future__ import annotations

import json
from pathlib import Path

from src.tracing import implements_module

implements_module("REQ-077")


ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"
NON_NPM_LOCKS = ("pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock")


def _package_dirs() -> list[Path]:
    return [p.parent for p in PACKAGES.glob("*/package.json")]


def test_no_workspace_yaml_files():
    found = list(ROOT.glob("*-workspace.yaml"))
    found += [p for d in _package_dirs() for p in d.glob("*-workspace.yaml")]
    assert not found, f"workspace files must not exist: {found}"


def test_no_root_npm_manifest_or_lock():
    # Each package owns its manifest and lock; a root layer breaks `npm ci`.
    stray = [n for n in ("package.json", "package-lock.json") if (ROOT / n).exists()]
    assert not stray, f"root npm files must not exist: {stray}"


def test_no_workspaces_field_in_any_package_json():
    for d in _package_dirs():
        data = json.loads((d / "package.json").read_text(encoding="utf-8"))
        assert "workspaces" not in data, f"{d.name}/package.json declares workspaces"


def test_only_npm_lockfiles_in_packages():
    bad = [d / n for d in _package_dirs() for n in NON_NPM_LOCKS if (d / n).exists()]
    assert not bad, f"non-npm lock files: {bad}"
    assert (PACKAGES / "frontend" / "package-lock.json").exists()
