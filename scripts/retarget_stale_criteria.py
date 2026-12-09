#!/usr/bin/env python3
"""One-off repair of accumulated criteria that name non-existent test paths.

    .venv/bin/python scripts/retarget_stale_criteria.py [--apply]

Every ``deterministic`` criterion of every open element (status not
``confirmed``/``deprecated``) whose command names a ``tests/...`` or
``plugins/*/tests/...`` path that does not exist is retargeted to the single
existing path with the same name under ``plugins/*/tests`` or ``tests``. Ambiguous or
unmatched paths are reported and left alone (they may be created by the
element's own plan). Each rewrite is journaled like in
``retarget_moved_test_paths``. The run goes through
``guard_bulk_criteria_operation``: a dry run by default, writes only with ``--apply``.

@implements COM-691
@implements COM-701
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from guard_bulk_criteria_operation import (  # noqa: E402
    BulkOperationRefused,
    guard_bulk_criteria_operation,
)
from retarget_moved_test_paths import _FRONT  # noqa: E402

from src.journal.writer import JournalWriter  # noqa: E402

CLOSED = {"confirmed", "deprecated"}
_TEST_PATH = re.compile(r"(?<![\w./-])((?:plugins/[\w-]+/)?tests/[\w./-]*[\w/])")


def _candidates(root: Path, name: str) -> list[str]:
    # a test keeps its name when moved, into plugins/*/tests or a tests/ subdir
    found = {*root.glob(f"plugins/*/tests/**/{name}"), *root.glob(f"tests/**/{name}")}
    return sorted(p.relative_to(root).as_posix() for p in found)


def find_stale(root: Path = ROOT) -> tuple[dict[str, str], list[str]]:
    """Return (old -> new map for resolvable paths, unresolved ``element#criterion: path``)."""
    path_map: dict[str, str] = {}
    unresolved: list[str] = []
    for md in sorted((root / "aspects").rglob("*.md")):
        m = _FRONT.match(md.read_text(encoding="utf-8"))
        meta = yaml.safe_load(m.group(1)) if m else None
        if not isinstance(meta, dict) or meta.get("status") in CLOSED:
            continue
        for crit in meta.get("acceptance") or []:
            if crit.get("kind") != "deterministic":
                continue
            for old in _TEST_PATH.findall(crit.get("command") or ""):
                if (root / old).exists() or old in path_map:
                    continue
                if (root / f"{old}.py").is_file():
                    # module path named without its suffix: pytest needs the file
                    path_map[old] = f"{old}.py"
                    continue
                found = _candidates(root, Path(old).name)
                if len(found) == 1:
                    path_map[old] = found[0]
                else:
                    unresolved.append(f"{meta.get('id', md.stem)}#{crit['id']}: {old}")
    return path_map, unresolved


def main(argv: list[str]) -> int:
    path_map, unresolved = find_stale()
    apply = "--apply" in argv
    try:
        report = guard_bulk_criteria_operation(
            path_map, ROOT, apply=apply, journal=JournalWriter(ROOT) if apply else None
        )
    except BulkOperationRefused as e:
        print(f"refused: {e}")
        return 2
    if apply:
        for r in report["applied"]:
            print(f"{r['element']}#{r['criterion']}: {r['old']} -> {r['new']}")
    else:
        for old, new in path_map.items():
            print(f"{old} -> {new}")
        print(f"dry run, touched by status: {report['counts']}; pass --apply to write")
    for item in unresolved:
        print(f"unresolved {item}")
    return 1 if unresolved else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
