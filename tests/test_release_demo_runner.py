"""Exercise the release runner's CLI and output isolation without a browser.

The Atlas interaction and real MP4/poster checks live in demos/last-frame.spec.ts.
These tests substitute only the Playwright process at the shell boundary.


"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module("REQ-200")


RUNNER = Path(__file__).resolve().parents[1] / "packages/e2e/run.sh"


@pytest.fixture
def release_runner(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout with spaces"
    suite = checkout / "packages/e2e"
    suite.mkdir(parents=True)
    shutil.copy2(RUNNER, suite / "run.sh")
    scripts = checkout / "scripts"
    scripts.mkdir()
    (scripts / "check_e2e_no_tmp_specs.py").write_text("", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npx = bin_dir / "npx"
    npx.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "run = pathlib.Path(os.environ['E2E_RUN_DIR'])\n"
        "(run / 'invocation.json').write_text(json.dumps(sys.argv[1:]))\n"
        "with (run / 'invocations.jsonl').open('a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if os.environ.get('RUNNER_TEST_REPLACE_LOCK'):\n"
        "    pathlib.Path('runs/.run.lock/pid').write_text('123456789\\n')\n"
        "if os.environ.get('RUNNER_TEST_SETUP_FAILURE'):\n"
        "    pathlib.Path('.setup-error').write_text('stand startup refused\\n')\n"
        "sys.exit(int(os.environ.get('RUNNER_TEST_EXIT', '0')))\n",
        encoding="utf-8",
    )
    npx.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    # An old successful run must never be presented as this invocation's output.
    old_run = suite / "runs/old-run"
    old_run.mkdir(parents=True)
    (suite / "runs/latest").symlink_to(old_run, target_is_directory=True)
    monkeypatch.setenv("E2E_RUN_DIR", str(old_run))

    def run(*args):
        result = subprocess.run(
            [str(suite / "run.sh"), "--no-report", *args],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            timeout=15,
        )
        folder_line = next(
            line
            for line in result.stdout.splitlines()
            if line.startswith("run folder:")
        )
        folder = Path(folder_line.removeprefix("run folder:").strip())
        assert folder.is_dir()
        assert folder.parent == suite / "runs"
        assert folder != old_run
        lock = suite / "runs/.run.lock"
        if os.environ.get("RUNNER_TEST_REPLACE_LOCK"):
            assert (lock / "pid").read_text() == "123456789\n"
        else:
            assert not lock.exists()
        return result, folder, json.loads((folder / "invocation.json").read_text())

    return run


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        (
            [],
            [
                "main-path.spec.ts",
                "traceability.spec.ts",
                "video-gallery.spec.ts",
            ],
        ),
        (["--grep", "@release-demo"], ["--grep", r"@release-demo(?![\w-])"]),
        (["--grep", "@release-gallery"], ["--grep", r"@release-gallery(?![\w-])"]),
        (
            ["--grep", "@release-demo-main-path"],
            ["--grep", r"@release-demo-main-path(?![\w-])"],
        ),
        (["--grep=@release-demo-traces"], [r"--grep=@release-demo-traces(?![\w-])"]),
    ],
)
def test_demo_selects_screencasts_and_preserves_explicit_selectors(
    release_runner, selector, expected
):
    result, folder, args = release_runner("--demo", *selector)
    assert result.returncode == 0, result.stderr
    assert args == ["playwright", "test", "--project=demo", "--workers=1", *expected]
    assert f"videos:       {folder}/*.mp4" in result.stdout


def test_reshoot_gets_a_new_folder_even_with_an_inherited_run_dir(release_runner):
    first, first_folder, _ = release_runner("--demo")
    second, second_folder, _ = release_runner("--demo", "--grep", "@release-demo")
    assert first.returncode == second.returncode == 0
    assert first_folder != second_folder


@pytest.mark.parametrize(
    "selector",
    [["--grep", "@release-gallery-videos"], ["--grep=@release-gallery-videos"]],
)
def test_gallery_records_all_films_first_in_the_same_run(release_runner, selector):
    result, folder, _ = release_runner("--demo", *selector)
    assert result.returncode == 0, result.stderr
    invocations = [
        json.loads(line)
        for line in (folder / "invocations.jsonl").read_text().splitlines()
    ]
    assert invocations[0] == [
        "playwright",
        "test",
        "--project=demo",
        "--workers=1",
        "main-path.spec.ts",
        "traceability.spec.ts",
    ]
    assert len(invocations) == 2
    assert "@release-gallery-videos" in " ".join(invocations[1])


@pytest.mark.parametrize(
    "selector",
    [["--grep", "@release-demo-last-frame"], ["--grep=@release-demo-last-frame"]],
)
@verifies("REQ-284", note="@implements REQ-285")
def test_screencast_frame_checks_record_both_films_first(release_runner, selector):
    """"""
    result, folder, args = release_runner("--demo", *selector)
    assert result.returncode == 0, result.stderr
    invocations = [
        json.loads(line)
        for line in (folder / "invocations.jsonl").read_text().splitlines()
    ]
    assert invocations == [
        [
            "playwright",
            "test",
            "--project=demo",
            "--workers=1",
            "main-path.spec.ts",
            "traceability.spec.ts",
        ],
        args,
    ]
    assert args[:4] == ["playwright", "test", "--project=demo", "--workers=1"]
    assert args[4:] == (
        ["--grep", r"@release-demo-last-frame(?![\w-])"]
        if len(selector) == 2
        else [r"--grep=@release-demo-last-frame(?![\w-])"]
    )


def test_failed_recording_does_not_publish_a_gallery(release_runner, monkeypatch):
    monkeypatch.setenv("RUNNER_TEST_EXIT", "7")
    result, folder, _ = release_runner("--demo", "--grep", "@release-gallery-videos")
    assert result.returncode == 7
    assert len((folder / "invocations.jsonl").read_text().splitlines()) == 1


@pytest.mark.parametrize("exit_code", [1, 7, 130])
def test_playwright_failure_is_preserved(release_runner, monkeypatch, exit_code):
    monkeypatch.setenv("RUNNER_TEST_EXIT", str(exit_code))
    result, _, _ = release_runner("--demo")
    assert result.returncode == exit_code


def test_setup_failure_reports_its_own_folder(release_runner, monkeypatch):
    monkeypatch.setenv("RUNNER_TEST_SETUP_FAILURE", "1")
    monkeypatch.setenv("RUNNER_TEST_EXIT", "1")
    result, _, _ = release_runner("--demo", "--grep", "@release-demo")
    assert result.returncode == 87
    assert "E2E_SETUP_FAILED: stand startup refused" in result.stdout


def test_checks_keep_the_e2e_project(release_runner):
    result, _, args = release_runner("--grep", "@smoke")
    assert result.returncode == 0
    assert args == ["playwright", "test", "--project=e2e", "--grep", "@smoke"]


def test_leaves_a_subsequent_runners_lock_alone(release_runner, monkeypatch):
    monkeypatch.setenv("RUNNER_TEST_REPLACE_LOCK", "1")
    result, _, _ = release_runner("--demo")
    assert result.returncode == 0, result.stderr
