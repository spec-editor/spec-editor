"""Wheel data files: bundle only the .vsix built for the VERSION version, or none.

@implements COM-2055
"""

import json
import re
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from setuptools import setup

ROOT = Path(__file__).resolve().parent
VSIX_DIR = "packages/vscode-extension"


def _release(version: str) -> str:
    # VS Code uses three numeric components: 2.0.0 is the VERSION 2.0 release.
    if re.fullmatch(r"\d+(\.\d+)*", version):
        while version.endswith(".0"):
            version = version[:-2]
    return version


def _vsix_files() -> list[str]:
    release = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not release:
        return []
    version = _release(release)
    for vsix in sorted((ROOT / VSIX_DIR).glob("spec-editor-vscode-*.vsix")):
        if not vsix.is_file():
            continue
        try:
            with ZipFile(vsix) as archive:
                manifest = json.loads(archive.read("extension/package.json"))
            declared = manifest.get("version")
        except (OSError, BadZipFile, KeyError, ValueError, AttributeError):
            continue
        if isinstance(declared, str) and declared and _release(declared) == version:
            return [f"{VSIX_DIR}/{vsix.name}"]
    return []


setup(data_files=[("share/spec-editor", _vsix_files())])
