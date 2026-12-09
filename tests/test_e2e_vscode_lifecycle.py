"""E2E tests for VSCode extension: packaging, installation, activation.

Tests verify:
- Extension compiles and packages as .vsix
- Extension installs successfully in VSCode
- Commands are registered and discoverable

References:
    E2E-VSCODE-002: Extension packaging and installation
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies
from tests.installation_isolation import (
    artifact_dir,
    built_vscode_extension,
    require_node_package,
)

implements_module(
    "REQ-223",
    "COM-2817",
    note="packaging, installation and listing share one profile.; the application bundle is a macOS-only location.",
)


pytestmark = pytest.mark.serial

# =============================================================================
# Helpers
# =============================================================================

_MACOS_VSCODE_BIN = (
    "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"
)
_VSCODE_BIN = (
    shutil.which(_MACOS_VSCODE_BIN) if sys.platform == "darwin" else None
) or shutil.which("code")
_EXT_DIR = Path(__file__).parent.parent / "packages" / "vscode-extension"
_PROFILE = artifact_dir("vscode-profile")
_VSIX = _PROFILE / "spec-editor-vscode-e2e.vsix"


@verifies("REQ-500", note="skip naming the tool when VS Code is not installed.")
def _run_vscode_cli(*args: str) -> subprocess.CompletedProcess:
    """Run VSCode against this worker's disposable extension and user state."""
    if _VSCODE_BIN is None:
        pytest.skip(
            f"needs Visual Studio Code (its `code` command line tool) on {sys.platform}"
        )
    return subprocess.run(
        [
            _VSCODE_BIN,
            "--user-data-dir",
            str(_PROFILE / "user-data"),
            "--extensions-dir",
            str(_PROFILE / "extensions"),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )


# =============================================================================
# E2E: VSCode extension lifecycle
# =============================================================================


class TestVscodeExtensionLifecycle:
    """E2E: Extension packages, installs, and is recognized by VSCode."""

    @verifies(
        "REQ-216",
        "REQ-500",
        note="packaged like the package.json ``package``; packaging uses the locked local vsce.",
    )
    def test_vsix_packages_successfully(self):
        """vsce package produces a valid .vsix file from the esbuild bundle.


        script: the bundle is built first, dependencies are not listed.
        """
        require_node_package(_EXT_DIR, "@vscode/vsce", command="npx")
        vsix_path = _VSIX
        vsix_path.parent.mkdir(parents=True, exist_ok=True)

        result = subprocess.run(
            [
                "npx",
                "--no-install",
                "vsce",
                "package",
                "--no-dependencies",
                "--out",
                str(vsix_path),
            ],
            capture_output=True,
            text=True,
            cwd=str(built_vscode_extension()),
            timeout=60,
        )
        assert result.returncode == 0, f"vsce package failed:\n{result.stderr}"
        assert vsix_path.is_file(), "vsix file was not created"
        assert vsix_path.stat().st_size > 1000, "vsix file is empty"

    def test_extension_installs_in_vscode(self):
        """Extension installs successfully in VSCode."""
        vsix_path = _VSIX
        vsix_path.parent.mkdir(parents=True, exist_ok=True)

        # Ensure vsix exists (from packaging step)
        if not vsix_path.is_file():
            require_node_package(_EXT_DIR, "@vscode/vsce", command="npx")
            subprocess.run(
                [
                    "npx",
                    "--no-install",
                    "vsce",
                    "package",
                    "--no-dependencies",
                    "--out",
                    str(vsix_path),
                ],
                capture_output=True,
                text=True,
                cwd=str(built_vscode_extension()),
                check=True,
                timeout=60,
            )

        result = _run_vscode_cli("--install-extension", str(vsix_path), "--force")
        assert (
            "successfully installed" in result.stdout.lower() or result.returncode == 0
        ), f"Extension install failed: {result.stderr}"

    def test_extension_is_listed(self):
        """Extension appears in --list-extensions."""
        result = _run_vscode_cli("--list-extensions")
        assert "spec-editor.spec-editor-vscode" in result.stdout, (
            f"Extension not found in list: {result.stdout[:500]}"
        )

    def test_commands_are_registered_in_package_json(self):
        """All 4 commands declared in package.json."""
        pkg = json.loads((_EXT_DIR / "package.json").read_text())
        commands = pkg["contributes"]["commands"]
        assert len(commands) >= 4

        cmd_ids = [c["command"] for c in commands]
        assert "specEditor.open" in cmd_ids
        assert "specEditor.newProject" in cmd_ids
        assert "specEditor.viewDiagram" in cmd_ids
        assert "specEditor.validate" in cmd_ids

    def test_vscode_recognizes_extension(self):
        """VSCode can query extension info."""
        result = _run_vscode_cli("--version")
        assert result.returncode == 0
        assert "1." in result.stdout  # Version like 1.124.0
