#!/usr/bin/env python3
"""Lint: no scratch spec (a file whose name contains "tmp") in packages/e2e/tests.

    .venv/bin/python scripts/check_e2e_no_tmp_specs.py

@implements REQ-207
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "packages" / "e2e" / "tests"


def main() -> int:
    bad = sorted(p for p in TESTS.rglob("*") if "tmp" in p.name.lower())
    for p in bad:
        print(f"scratch spec not allowed: {p.relative_to(ROOT)}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
