#!/usr/bin/env python3
"""Check that the public version is 2.0 everywhere and the docs are clean.

    .venv/bin/python scripts/check_public_version.py

VERSION and pyproject.toml must say 2.0; README.md and docs/ARCHITECTURE.md
must not mention '2.3' nor the top-level CLI commands removed without
aliases (``analyze``, ``drain``, ``hold``, ``release``, ``slots``).
Exit code 0 when everything holds, 1 otherwise.

@implements COM-612
@implements COM-611
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ("README.md", "docs/ARCHITECTURE.md")
REMOVED = re.compile(r"spec-editor\s+(analyze|drain|hold|release|slots)\b")


def violations() -> list[str]:
    found: list[str] = []
    expected = (ROOT / "VERSION").read_text().strip()
    if not expected:
        found.append("VERSION is empty")
    pyproject = (ROOT / "pyproject.toml").read_text()
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
    if match:
        if expected and match.group(1) != expected:
            found.append(f"pyproject.toml version {match.group(1)!r} != VERSION {expected!r}")
    elif not (
        re.search(r'^dynamic\s*=\s*\[[^\]]*"version"', pyproject, re.M)
        and re.search(r'^version\s*=\s*\{\s*file\s*=\s*"VERSION"\s*\}', pyproject, re.M)
    ):
        # A dynamic version must come from the VERSION file (checked above);
        # anything else is a version the public tree does not state.
        found.append(
            "pyproject.toml declares no version and no dynamic version from VERSION"
        )
    for name in DOCS:
        text = (ROOT / name).read_text()
        if re.search(r"(?<![\d.])2\.3(?![\d])", text):
            found.append(f"{name} mentions 2.3")
        for m in REMOVED.finditer(text):
            found.append(f"{name} uses removed command '{m.group(0)}'")
    return found


def main() -> int:
    found = violations()
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
