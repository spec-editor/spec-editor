#!/usr/bin/env python3
"""Release check: every package of the release must carry the VERSION version.

    .venv/bin/python scripts/check_release_versions.py

Compares VERSION with the core (pyproject.toml), the editor extension manifest
(packages/vscode-extension/package.json) and the bundled editor extension
(.vsix, newest version in packages/vscode-extension). Each mismatch is printed
with the package, its file and both versions; exit code 1 when any differs,
else 0. No other package is named or read.

@implements COM-2054
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _norm(version: str) -> tuple[int, ...] | str:
    """2.0 and 2.0.0 are the same release; non-numeric versions compare as text."""
    if not re.fullmatch(r"\d+(\.\d+)*", version):
        return version
    parts = [int(p) for p in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _pyproject(path: Path) -> str | None:
    return (
        tomllib.loads(path.read_text(encoding="utf-8"))
        .get("project", {})
        .get("version")
    )


def _package_json(path: Path) -> str | None:
    return json.loads(path.read_text(encoding="utf-8")).get("version")


VSIX_DIR = "packages/vscode-extension"
VSIX_GLOB = "spec-editor-vscode-*.vsix"


def _newest_vsix(directory: Path) -> Path:
    """The bundled .vsix is the newest by file-name version (as the installer picks)."""

    def key(p: Path) -> tuple[int, ...]:
        stem = p.stem.removeprefix("spec-editor-vscode-")
        return tuple(int(x) if x.isdigit() else 0 for x in stem.split("."))

    found = sorted(directory.glob(VSIX_GLOB), key=key)
    if not found:
        raise FileNotFoundError(f"no {VSIX_GLOB} in {VSIX_DIR}")
    return found[-1]


def _vsix(path: Path) -> str | None:
    with zipfile.ZipFile(_newest_vsix(path)) as archive:
        return json.loads(archive.read("extension/package.json")).get("version")


PACKAGES = (
    ("core", "pyproject.toml", _pyproject),
    ("editor extension", "packages/vscode-extension/package.json", _package_json),
    ("bundled editor extension", VSIX_DIR, _vsix),
)


def violations(root: Path = ROOT) -> list[str]:
    try:
        release = (root / "VERSION").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        return [f"VERSION: cannot read release version ({exc})"]
    if not release:
        return ["VERSION: release version is missing"]
    found: list[str] = []
    for name, rel, read in PACKAGES:
        path = root / rel
        if read is _vsix:
            try:
                rel = _newest_vsix(path).relative_to(root).as_posix()
            except OSError:
                pass
        try:
            declared = read(path)
        except (
            OSError,
            ValueError,
            AttributeError,
            KeyError,
            zipfile.BadZipFile,
        ) as exc:
            found.append(
                f"{name} ({rel}): cannot read version ({exc}); VERSION {release}"
            )
            continue
        if (
            not isinstance(declared, str)
            or not declared
            or _norm(declared) != _norm(release)
        ):
            actual = "missing" if declared is None or declared == "" else repr(declared)
            found.append(
                f"{name} ({rel}): version {actual} differs from VERSION {release}"
            )
    return found


def main() -> int:
    found = violations()
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
