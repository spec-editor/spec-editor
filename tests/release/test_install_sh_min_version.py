"""install.sh refuses a version below MIN_VERSION and prints the installed one."""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module("COM-1249")


INSTALL_SH = Path(__file__).resolve().parents[2] / "install.sh"


def _run_install(tmp_path: Path, served: str) -> subprocess.CompletedProcess:
    home = tmp_path / "home"
    install_dir = tmp_path / "inst"
    bin_dir = install_dir / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    home.mkdir()
    # Reuse the venv; stub package/browser installation and the CLI version.
    stubs = {
        "pip": "#!/bin/sh\nexit 0\n",
        "python": "#!/bin/sh\nexit 0\n",
        "spec-editor": f'#!/bin/sh\necho "spec-editor, version {served}"\n',
    }
    for name, body in stubs.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "SHELL": "/bin/sh",
        "PYTHON_BIN": sys.executable,
    }
    return subprocess.run(
        ["bash", str(INSTALL_SH), "--dir", str(install_dir)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.skipif(sys.version_info < (3, 11), reason="install.sh needs Python 3.11+")
def test_install_sh_min_version_refuses_old(tmp_path):
    result = _run_install(tmp_path, "0.2.1")
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "0.2.1" in out
    assert "MIN_VERSION" in out


@pytest.mark.skipif(sys.version_info < (3, 11), reason="install.sh needs Python 3.11+")
def test_install_sh_min_version_accepts_2x(tmp_path):
    result = _run_install(tmp_path, "2.0.3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2.0.3" in result.stdout


def test_install_sh_syntax_is_valid():
    result = subprocess.run(
        ["bash", "-n", str(INSTALL_SH)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
