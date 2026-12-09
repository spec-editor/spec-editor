"""Browser-free CLI checks for runner screenshot selection and rate comparison."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module(
    "REQ-310", "REQ-500", note="the real Playwright CLI; skip naming what is absent."
)


SUITE = Path(__file__).resolve().parents[1] / "packages/e2e"


@pytest.mark.skipif(
    shutil.which("node") is None or not (SUITE / "node_modules/playwright").is_dir(),
    reason="needs node and the e2e suite's node modules (npm ci in packages/e2e)",
)
@pytest.mark.parametrize("skip", [None, "0", "1"])
def test_runner_screenshot_selection_uses_real_playwright_config(tmp_path, skip):
    """Collect only two throwaway specs, with the production config and CLI."""
    suite = tmp_path / "suite with spaces"
    tests = suite / "tests"
    tests.mkdir(parents=True)
    shutil.copy2(SUITE / "playwright.config.ts", suite)
    shutil.copytree(SUITE / "reporters", suite / "reporters")
    (suite / "package.json").write_text('{"type": "module"}\n')
    (suite / "node_modules").symlink_to(
        SUITE / "node_modules", target_is_directory=True
    )
    for name in ("global-setup.ts", "global-teardown.ts"):
        (suite / name).write_text("export default async () => {};\n")
    (tests / "a.spec.ts").write_text(
        'import { test, expect } from "@playwright/test";\n'
        'test("visual", async ({ page }) => { await expect(page).toHaveScreenshot(); });\n'
    )
    # The functional filename ends in the visual filename: ignore patterns
    # must match a complete path segment, or the runner loses both specs.
    (tests / "ba.spec.ts").write_text(
        'import { test } from "@playwright/test";\ntest("functional", () => {});\n'
    )
    env = dict(os.environ, E2E_RUN_DIR=str(suite / "run"))
    env.pop("E2E_SKIP_SCREENSHOTS", None)
    if skip is not None:
        env["E2E_SKIP_SCREENSHOTS"] = skip
    result = subprocess.run(
        [
            "node",
            str(SUITE / "node_modules/playwright/cli.js"),
            "test",
            "--config",
            str(suite / "playwright.config.ts"),
            "--project=e2e",
            "--list",
            "--reporter=json",
        ],
        cwd=suite,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["errors"] == []
    assert {entry["file"] for entry in report["suites"]} == (
        {"ba.spec.ts"} if skip == "1" else {"a.spec.ts", "ba.spec.ts"}
    )


def _write_run(folder, passed, total, flaky, *, overrides=None):
    folder.mkdir()
    gate = dict(
        status="failed" if passed < total else "passed",
        total=total,
        passed=passed,
        flaky=flaky,
        unrun=0,
        interrupted=0,
        errors=[],
    )
    gate.update(overrides or {})
    (folder / "release-gate.json").write_text(json.dumps(gate))
    percent = 100 * passed / total if total else 0
    (folder / "summary.md").write_text(f"Passed: {passed}/{total} ({percent:.2f}%)\n")
    return folder


def _compare(runner, local):
    return subprocess.run(
        ["node", str(SUITE / "compare-pass-rates.mjs"), str(runner), str(local)],
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    ("runner", "local", "expected"),
    [
        ((98, 100, 0), (98, 100, 0), 0),
        ((91, 100, 1), (98, 100, 1), 1),
        ((29, 30, 1), (30, 30, 0), 0),  # Exact flaky boundary despite float rounding.
        ((49, 50, 0), (97, 100, 1), 0),
        ((49, 50, 0), (96, 100, 1), 1),
    ],
)
def test_pass_rate_comparison_includes_skips_and_flaky_boundary(
    tmp_path, runner, local, expected
):
    result = _compare(
        _write_run(tmp_path / "runner", *runner), _write_run(tmp_path / "local", *local)
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert f"({runner[0]}/{runner[1]})" in result.stdout
    assert f"({local[0]}/{local[1]})" in result.stdout
    assert result.stdout.rstrip().endswith("PASS" if expected == 0 else "FAIL")


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "timedout"},
        {"unrun": 1},
        {"interrupted": 1},
        {"errors": ["setup failed"]},
        {"flaky": -1},
        {"flaky": 21},
        {"total": 21},
    ],
)
def test_pass_rate_comparison_rejects_incomplete_or_inconsistent_runs(
    tmp_path, overrides
):
    result = _compare(
        _write_run(tmp_path / "runner", 19, 20, 0, overrides=overrides),
        _write_run(tmp_path / "local", 19, 20, 0),
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "REQ-310: FAIL:" in result.stderr


def test_pass_rate_comparison_rejects_empty_runs(tmp_path):
    result = _compare(
        _write_run(tmp_path / "runner", 0, 0, 0),
        _write_run(tmp_path / "local", 0, 0, 0),
    )
    assert result.returncode == 2, result.stdout + result.stderr


def test_pass_rate_comparison_reads_summary_instead_of_gate_passed(tmp_path):
    runner = _write_run(tmp_path / "runner", 19, 20, 0)
    local = _write_run(tmp_path / "local", 19, 20, 0)
    # Expected failures count as successful outcomes in the release gate;
    # REQ-310's judge reads the summary's Passed count.
    (runner / "summary.md").write_text("Passed: 18/20 (90.00%); skipped: 1\n")
    result = _compare(runner, local)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "(18/20)" in result.stdout


def test_pass_rate_comparison_requires_summary_results(tmp_path):
    runner = _write_run(tmp_path / "runner", 0, 20, 0)
    local = _write_run(tmp_path / "local", 19, 20, 0)
    (runner / "summary.md").write_text("No tests executed; pass rate unavailable.\n")
    result = _compare(runner, local)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "no Passed: N/M line" in result.stderr
