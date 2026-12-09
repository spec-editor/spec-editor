"""Lint check refuses tmp-named specs in packages/e2e/tests."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from shutil import copyfile

import pytest

from src.tracing import implements_module

implements_module("REQ-207")


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_e2e_no_tmp_specs.py"


@pytest.fixture
def checkout(tmp_path):
    """Exercise the real CLI without adding scratch specs to the live suite."""
    (tmp_path / "scripts").mkdir()
    copyfile(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    (tmp_path / "packages" / "e2e" / "tests").mkdir(parents=True)
    copyfile(
        ROOT / "packages" / "e2e" / "run.sh", tmp_path / "packages" / "e2e" / "run.sh"
    )
    return tmp_path


def _run(checkout) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(checkout / "scripts" / SCRIPT.name)],
        cwd=checkout,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "name",
    [
        "x-tmp.spec.ts",
        "zz-tmp.spec.ts",
        "nested/probe-TMP.spec.ts",
        "pretmpost.spec.ts",
    ],
)
def test_fails_with_tmp_spec_and_passes_without(checkout, name):
    scratch = checkout / "packages" / "e2e" / "tests" / name
    scratch.parent.mkdir(parents=True, exist_ok=True)
    scratch.write_text("")
    result = _run(checkout)
    assert result.returncode == 1
    assert str(scratch.relative_to(checkout)) in result.stderr
    scratch.unlink()
    assert _run(checkout).returncode == 0


def test_reports_every_scratch_entry_in_sorted_order(checkout):
    tests_dir = checkout / "packages" / "e2e" / "tests"
    (tests_dir / "z-tmp.spec.ts").write_text("")
    (tests_dir / "a-tmp.spec.ts-snapshots").mkdir()
    result = _run(checkout)
    assert result.returncode == 1
    assert result.stderr.splitlines() == [
        "scratch spec not allowed: packages/e2e/tests/a-tmp.spec.ts-snapshots",
        "scratch spec not allowed: packages/e2e/tests/z-tmp.spec.ts",
    ]


def test_allows_real_specs_and_ignores_tmp_outside_tests(checkout):
    (checkout / "packages" / "e2e" / "tests" / "atlas-edit.spec.ts").write_text("")
    (checkout / "packages" / "e2e" / "_qa_tmp.mjs").write_text("")
    result = _run(checkout)
    assert result.returncode == 0
    assert result.stderr == ""


def test_e2e_runner_refuses_scratch_before_starting_the_suite(checkout):
    (checkout / "packages" / "e2e" / "tests" / "x-tmp.spec.ts").write_text("")
    result = subprocess.run(
        ["bash", str(checkout / "packages" / "e2e" / "run.sh"), "--no-report"],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "scratch spec not allowed: packages/e2e/tests/x-tmp.spec.ts" in result.stderr
    assert not (checkout / "packages" / "e2e" / "runs").exists()
