#!/usr/bin/env python3
"""CI lint: a config reference must point to a plugin present under plugins/.

    .venv/bin/python scripts/lint_plugin_references.py

A reference is the value of a ``plugin`` / ``*_plugin`` key, or each item of a
``plugins`` / ``*_plugins`` list, in any YAML config file of the repository
(``config/``, ``data/``, ``local*.yaml``). It resolves when the name is a
directory under ``plugins/``, a package inside ``plugins/*/src/*/`` (the
pipeline packages such as ``model_router`` live there), or one of the
pipeline packages that ``check_public_tree.PIPELINE_DIRS`` names.

@implements COM-997.lint_plugin_references
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from check_public_tree import PIPELINE_DIRS  # noqa: E402

CONFIG_GLOBS = ("config/**/*.yaml", "data/**/*.yaml", "local*.yaml", "*.yaml")
_SINGLE = re.compile(r"(^|_)plugin$")
_MANY = re.compile(r"(^|_)plugins$")


def available_plugins(root: Path = ROOT) -> set[str]:
    """Names a reference may resolve to."""
    names = set(PIPELINE_DIRS)
    for plugin in (root / "plugins").glob("*"):
        if not plugin.is_dir():
            continue
        names.add(plugin.name)
        for pkg in plugin.glob("src/*/"):
            names.add(pkg.name)
            names.update(p.name for p in pkg.iterdir() if p.is_dir())
    return names


def _references(node: Any, path: str = "") -> list[tuple[str, str]]:
    """``(setting, module)`` pairs; the setting is the dotted path to the key."""
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            setting = f"{path}.{key}" if path else str(key)
            if isinstance(key, str) and _SINGLE.search(key) and isinstance(value, str):
                found.append((setting, value))
            elif isinstance(key, str) and _MANY.search(key) and isinstance(value, list):
                found.extend(
                    (f"{setting}[{i}]", v)
                    for i, v in enumerate(value)
                    if isinstance(v, str)
                )
            else:
                found.extend(_references(value, setting))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            found.extend(_references(item, f"{path}[{i}]"))
    return found


def _resolves(module: str, present: set[str]) -> bool:
    """A dotted module resolves through the plugin that provides its top package."""
    return module in present or module.split(".", 1)[0] in present


def lint(root: Path = ROOT) -> list[str]:
    """One ``file: setting: plugin 'x' is not under plugins/`` line per bad reference."""
    present = available_plugins(root)
    files = sorted({p for g in CONFIG_GLOBS for p in root.glob(g) if p.is_file()})
    problems: list[str] = []
    for path in files:
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError):
            continue
        for setting, ref in _references(doc):
            if not _resolves(ref, present):
                problems.append(
                    f"{path.relative_to(root)}: {setting}: plugin '{ref}' is not under plugins/"
                )
    return problems


def main(root: Path = ROOT) -> int:
    problems = lint(root)
    for line in problems:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
