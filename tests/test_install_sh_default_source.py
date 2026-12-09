"""install.sh default install source."""

import os
import stat
import subprocess
from pathlib import Path

from src.tracing import implements_module, verifies

implements_module("COM-1249", note="@implements COM-1336")


ROOT = Path(__file__).resolve().parent.parent

STUB = """#!/usr/bin/env bash
case "$1" in
  -c) echo 3.12 ;;
  --version) echo "Python 3.12.0" ;;
  -m)
    echo "$*" >> "$STUB_LOG"
    if [ "$2" = playwright ]; then exit "${STUB_BROWSER_EXIT:-0}"; fi
    ;;
esac
"""
SE = """#!/usr/bin/env bash
echo "spec-editor, version 2.0"
"""


def _run(tmp_path, ver="2.0", browser_exit=0):
    for name, body in (("py", STUB), ("spec-editor", SE.replace("2.0", ver))):
        f = tmp_path / name
        f.write_text(body)
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "log"
    env = dict(
        os.environ,
        HOME=str(tmp_path),
        STUB_LOG=str(log),
        SHELL="/bin/none",
        STUB_BROWSER_EXIT=str(browser_exit),
    )
    r = subprocess.run(
        [
            "bash",
            str(ROOT / "install.sh"),
            "--no-venv",
            "--python",
            str(tmp_path / "py"),
            "--dir",
            str(tmp_path / "d"),
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    return r, log.read_text().splitlines()


def test_install_sh_default_source_pypi(tmp_path):
    r, calls = _run(tmp_path, ver="2.1.0")
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls == [
        "-m pip install --upgrade spec-editor>=2.0",
        "-m pip install playwright",
        "-m playwright install chromium",
    ]
    assert "version 2.1.0" in r.stdout


def test_install_sh_min_version_refuses_lower(tmp_path):
    r, calls = _run(tmp_path, ver="0.2.1")
    assert calls == ["-m pip install --upgrade spec-editor>=2.0"]
    assert r.returncode != 0
    out = r.stdout + r.stderr
    assert "0.2.1" in out and "MIN_VERSION 2.0" in out
    assert "installed successfully" not in out


@verifies("COM-1600", note="bootstrap cannot silently succeed without its browser.")
def test_install_sh_browser_failure_reports_install_command(tmp_path):
    """"""
    result, calls = _run(tmp_path, ver="2.1.0", browser_exit=1)
    assert result.returncode == 1
    assert calls[-1] == "-m playwright install chromium"
    assert f"{tmp_path}/py -m playwright install chromium" in result.stdout
    assert "installed successfully" not in result.stdout


@verifies("COM-1600", note="no system Python or sibling binary installs the browser.")
def test_install_sh_browser_uses_venv_python(tmp_path):
    """"""
    install_dir = tmp_path / "install"
    bindir = install_dir / ".venv/bin"
    bindir.mkdir(parents=True)
    scripts = {
        tmp_path / "system-python": STUB.replace('echo "$*"', 'echo "system $*"'),
        bindir / "python": STUB,
        bindir / "pip": '#!/bin/sh\necho "venv pip $*" >> "$STUB_LOG"\n',
        bindir / "spec-editor": SE,
    }
    for path, body in scripts.items():
        path.write_text(body)
        path.chmod(0o755)
    log = tmp_path / "calls"
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "install.sh"),
            "--python",
            str(tmp_path / "system-python"),
            "--dir",
            str(install_dir),
        ],
        env=dict(os.environ, HOME=str(tmp_path), SHELL="/bin/none", STUB_LOG=str(log)),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert log.read_text().splitlines() == [
        "venv pip install --upgrade spec-editor>=2.0",
        "-m pip install playwright",
        "-m playwright install chromium",
    ]


@verifies("COM-1600", note="the real make target prepares the browser for its Python.")
def test_candidate_browser_bootstrap_uses_venv_python(tmp_path):
    """"""
    bindir = tmp_path / ".venv/bin"
    bindir.mkdir(parents=True)
    python = bindir / "python"
    python.write_text(STUB)
    python.chmod(0o755)
    (tmp_path / "VERSION").write_text("2.0")
    log = tmp_path / "calls"
    result = subprocess.run(
        ["make", "-f", str(ROOT / "Makefile"), "candidate-browser"],
        cwd=tmp_path,
        env=dict(os.environ, STUB_LOG=str(log)),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert log.read_text().splitlines() == [
        "-m pip install playwright",
        "-m playwright install chromium",
    ]
