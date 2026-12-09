"""COM-2852: the one-line update notice after a CLI command, against a fake index."""

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.cli.commands import cli
from src.services import release_check
from src.tracing import verifies

ROOT = Path(__file__).resolve().parents[1]


class _Stream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run the CLI with installed 2.0 and a fake index that lists 2.0.1."""
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    for name in ("CI", "SPEC_EDITOR_QUIET", "SPEC_EDITOR_RELEASE_CHECK"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(release_check, "__version__", "2.0")
    answer = json.dumps({"releases": {"2.0.1": [{"yanked": False}]}}).encode()
    monkeypatch.setattr(release_check, "_fetch_index", lambda: answer)
    monkeypatch.setattr(
        release_check, "_start_refresh", release_check.refresh_release_cache
    )

    def invoke(*args: str, tty: bool = True) -> tuple[int, str, str]:
        out, err = _Stream(tty), _Stream(tty)
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", out)
            patch.setattr(sys, "stderr", err)
            with pytest.raises(SystemExit) as exit_info:
                cli.main(list(args), prog_name="spec-editor")
        return exit_info.value.code, out.getvalue(), err.getvalue()

    return invoke


@verifies("COM-2852")
def test_terminal_run_ends_with_one_stderr_line(run):
    notice = "Update available: spec-editor 2.0 -> 2.0.1. Run: spec-editor update"
    _, out, err = run("license", "status")
    assert err.splitlines().count(notice) == 1
    assert err.splitlines()[-1] == notice
    assert notice not in out


@verifies("COM-2852")
def test_failed_command_keeps_its_exit_code_and_notifies_last(run):
    notice = "Update available: spec-editor 2.0 -> 2.0.1. Run: spec-editor update"
    code, _, err = run("license", "status", "--no-such-option")
    assert code == 2
    assert err.splitlines()[-1] == notice


@verifies("COM-2852")
@pytest.mark.parametrize(
    ("args", "env", "tty"),
    [
        (("--json",), {}, True),
        (("--quiet",), {}, True),
        (("-q",), {}, True),
        ((), {"SPEC_EDITOR_QUIET": "1"}, True),
        ((), {"CI": "true"}, True),
        ((), {}, False),
    ],
)
def test_no_notice(run, monkeypatch, args, env, tty):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _, out, err = run("license", "status", *args, tty=tty)
    assert "2.0.1" not in out + err
    assert "spec-editor update" not in out + err


@verifies("COM-2852")
@pytest.mark.parametrize(
    "releases",
    [
        {"2.1.0rc1": [{"yanked": False}]},
        {"2.0.1": [{"yanked": True}]},
    ],
    ids=["pre-release", "yanked"],
)
def test_no_notice_for_pre_release_or_yanked(run, monkeypatch, releases):
    reads = []

    def fetch_index() -> bytes:
        reads.append(releases)
        return json.dumps({"releases": releases}).encode()

    monkeypatch.setattr(release_check, "_fetch_index", fetch_index)
    code, out, err = run("license", "status")
    assert reads == [releases]
    assert code == 0
    for version in releases:
        assert version not in out + err
    assert "spec-editor update" not in out + err


@verifies("COM-2852")
@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo terminal")
def test_repository_install_on_a_terminal_prints_the_line(tmp_path):
    import pty

    home = tmp_path / "home"
    home.mkdir()
    (home / release_check.CACHE_FILE).write_text(
        json.dumps({"checked_at": time.time(), "latest": "2.0.1"})
    )
    script = (
        "from src.services import release_check\n"
        "release_check.__version__ = '2.0'\n"
        "from src.main import cli\n"
        "cli.main(['license', 'status'], prog_name='spec-editor')\n"
    )
    notice = "Update available: spec-editor 2.0 -> 2.0.1. Run: spec-editor update"
    env = {**os.environ, "SPEC_EDITOR_HOME": str(home), "PYTHONPATH": str(ROOT)}
    for name in ("CI", "SPEC_EDITOR_QUIET", "SPEC_EDITOR_RELEASE_CHECK"):
        env.pop(name, None)
    primary, secondary = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        stdin=secondary,
        stdout=secondary,
        stderr=secondary,
    )
    os.close(secondary)
    chunks = []
    try:
        while chunk := os.read(primary, 4096):
            chunks.append(chunk)
    except OSError:  # Linux reports the closed terminal as an error
        pass
    finally:
        os.close(primary)
    process.wait(timeout=60)
    lines = b"".join(chunks).decode().splitlines()
    notices = [line for line in lines if "Update available" in line]
    assert notices == [notice]
    assert lines[-1] == notice
