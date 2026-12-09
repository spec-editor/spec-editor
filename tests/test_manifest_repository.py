"""Editor extension manifests name the product's repository."""

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-1251")


ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"


def _install_sh_repository():
    urls = set(
        re.findall(r'^\s*REPO_URL="([^"]+)"', (ROOT / "install.sh").read_text(), re.M)
    )
    assert len(urls) == 1, urls
    return urls.pop().removesuffix(".git")


def _manifest_repositories():
    vscode = json.loads((PACKAGES / "vscode-extension" / "package.json").read_text())
    jetbrains = ET.parse(
        PACKAGES
        / "jetbrains-extension"
        / "src"
        / "main"
        / "resources"
        / "META-INF"
        / "plugin.xml"
    )
    zed = tomllib.loads((PACKAGES / "zed-extension" / "extension.toml").read_text())
    return {
        "vscode": vscode["repository"],
        "jetbrains": jetbrains.getroot().find("vendor").get("url"),
        "zed": zed["repository"],
    }


def test_manifest_repository_is_the_one_install_sh_clones():
    expected = _install_sh_repository()
    assert _manifest_repositories() == dict.fromkeys(
        ("vscode", "jetbrains", "zed"), expected
    )
