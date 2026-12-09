"""Run the release gate through the real Playwright CLI without a browser.

Only the stand configuration is replaced: these are real collected tests,
results, reporters and process exit codes, driven by packages/e2e/run.sh.


"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module("REQ-239")


SUITE = Path(__file__).resolve().parents[1] / "packages/e2e"

# The gate runs the real Playwright CLI of the suite; a clean checkout (the
# public CI job) installs no npm dependencies.
pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not (SUITE / "node_modules/playwright").is_dir(),
    reason="needs node and the e2e suite's node modules (npm ci in packages/e2e)",
)


@pytest.fixture
def gate_runner(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout with spaces"
    suite = checkout / "packages/e2e"
    suite.mkdir(parents=True)
    shutil.copy2(SUITE / "run.sh", suite / "run.sh")
    shutil.copytree(SUITE / "reporters", suite / "reporters")
    scripts = checkout / "scripts"
    scripts.mkdir()
    (scripts / "check_e2e_no_tmp_specs.py").write_text("")

    # The runner still launches the installed Playwright CLI. Give that CLI a
    # tiny suite whose tests need neither a browser nor a loopback listener.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    launcher = bin_dir / "npx"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"os.execv({json.dumps(shutil.which('node'))}, "
        f"['node', {json.dumps(str(SUITE / 'node_modules/playwright/cli.js'))}, "
        "*sys.argv[2:], '--config=playwright.config.mjs'])\n"
    )
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def run(
        passed=19,
        failed=1,
        skipped=0,
        *,
        reporter="list",
        fatal=False,
        flaky=False,
        report_error=False,
        hang=False,
        args=(),
    ):
        (suite / "playwright.config.mjs").write_text(
            "export default { testDir: '.', workers: 1, retries: 0, "
            "reporter: [['null']], projects: [{name: 'e2e'}], "
            + ("globalTeardown: './teardown.mjs', " if fatal else "")
            + "};\n"
        )
        if fatal:
            (suite / "teardown.mjs").write_text(
                "export default () => { throw new Error('teardown failed'); };\n"
            )
        (suite / "gate.spec.mjs").write_text(
            f"import {{ test, expect }} from {json.dumps(str(SUITE / 'node_modules/playwright/test.mjs'))};\n"
            "import fs from 'node:fs';\n"
            + (
                "test.beforeAll(() => fs.mkdirSync(`${process.env.E2E_RUN_DIR}/release-gate.json`));\n"
                if report_error
                else ""
            )
            + f"for (let i = 0; i < {passed}; i++) test(`selected pass ${{i}}`, () => {{}});\n"
            f"for (let i = 0; i < {skipped}; i++) test.skip(`selected skip ${{i}}`, () => {{}});\n"
            f"for (let i = 0; i < {failed}; i++) test(`selected failure ${{i}}`, () => expect({str(flaky).lower()} && test.info().retry > 0).toBe(true));\n"
            + ("test('pending', () => new Promise(() => {}));\n" if hang else "")
        )
        result = subprocess.run(
            [
                str(suite / "run.sh"),
                "--no-report",
                *([f"--reporter={reporter}"] if reporter else []),
                *args,
            ],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            timeout=60,
        )
        folder_line = next(
            line
            for line in result.stdout.splitlines()
            if line.startswith("run folder:")
        )
        folder = Path(folder_line.removeprefix("run folder:").strip())
        return result, folder

    return run


@pytest.mark.parametrize(
    ("passed", "failed", "skipped", "expected"),
    [
        (772, 7, 12, 0),
        (19, 1, 0, 0),
        (18, 1, 1, 1),
        (18, 0, 2, 1),
        (0, 0, 2, 1),
        (0, 0, 0, 1),
    ],
)
def test_full_run_uses_collected_suite_size_and_counts_skips(
    gate_runner, passed, failed, skipped, expected
):
    result, folder = gate_runner(passed, failed, skipped)
    assert result.returncode == expected, result.stdout + result.stderr
    report = json.loads((folder / "release-gate.json").read_text())
    assert report["passed"] == passed
    assert report["total"] == passed + failed + skipped
    assert len(report["failures"]) == failed
    assert all(failure["errors"] for failure in report["failures"])
    assert f"{passed} of {passed + failed + skipped} passed" in result.stdout


@pytest.mark.parametrize("reporter", ["json", "null"])
def test_gate_does_not_depend_on_console_reporter(gate_runner, reporter):
    result, folder = gate_runner(reporter=reporter)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((folder / "release-gate.json").read_text())["passed"] == 19


@pytest.mark.parametrize("reporter", ["list", "json", "null"])
def test_explicit_reporter_keeps_acceptance_summary(gate_runner, reporter):
    """AC-3 reads the summary, including skips, regardless of process status."""
    _, folder = gate_runner(18, 1, 1, reporter=reporter)
    summary = (folder / "summary.md").read_text()
    assert "Passed: 18/20 (90.00%); failed: 1; skipped: 1" in summary
    assert "| selected failure 0 | e2e | failed |" in summary


def test_split_reporter_keeps_acceptance_summary(gate_runner):
    _, folder = gate_runner(reporter="", args=("--reporter", "list"))
    assert "Passed: 19/20 (95.00%)" in (folder / "summary.md").read_text()


def test_teardown_error_cannot_be_turned_into_a_passing_gate(gate_runner):
    result, _ = gate_runner(20, 0, fatal=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "teardown failed" in result.stdout + result.stderr


@pytest.mark.parametrize(
    "args", [("-gselected",), ("--max-failures=1",), ("gate.spec.mjs",)]
)
def test_filtered_or_early_stopping_run_keeps_playwright_failure(gate_runner, args):
    result, folder = gate_runner(args=args)
    assert result.returncode == 1, result.stdout + result.stderr
    assert not (folder / "release-gate.json").exists()


def test_default_reporters_also_use_the_gate(gate_runner):
    result, folder = gate_runner(reporter="")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((folder / "release-gate.json").read_text())["passed"] == 19


@pytest.mark.parametrize("args", [("--add-reporter", "json"), ("--add-reporter=json",)])
def test_additional_reporter_is_preserved(gate_runner, args):
    result, _ = gate_runner(reporter="null", args=args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"suites":' in result.stdout


def test_split_reporting_and_execution_options_preserve_full_run(gate_runner):
    result, folder = gate_runner(
        reporter="", args=("--reporter", "json", "--workers", "1")
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((folder / "release-gate.json").read_text())["passed"] == 19


@pytest.mark.parametrize("forbid_flaky", [False, True])
def test_retry_is_counted_once_and_flaky_policy_is_respected(gate_runner, forbid_flaky):
    result, folder = gate_runner(
        flaky=True,
        args=("--retries=1", *(("--fail-on-flaky-tests",) if forbid_flaky else ())),
    )
    assert result.returncode == int(forbid_flaky), result.stdout + result.stderr
    report = json.loads((folder / "release-gate.json").read_text())
    assert report["passed"] == report["total"] == 20
    assert report["flaky"] == 1


def test_global_timeout_cannot_pass_after_ninety_five_percent(gate_runner):
    result, folder = gate_runner(19, 0, hang=True, args=("--global-timeout=2000",))
    assert result.returncode != 0, result.stdout + result.stderr
    assert (
        json.loads((folder / "release-gate.json").read_text())["status"] == "timedout"
    )


def test_gate_report_write_error_cannot_pass(gate_runner):
    result, _ = gate_runner(20, 0, report_error=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "REQ-239 gate failed:" in result.stdout
