"""SRC-BUG-1792 E5: the storage boundary gate, with a baseline that may only shrink."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.journal.reader import JournalReader
from src.tracing import implements_module, verifies
from tests.architecture.storage_boundary import (
    ROOT,
    RULE_NAME,
    check_files,
    scan,
    violations_in_source,
)

implements_module("COM-2674", "COM-2122", "COM-3019")

BASELINE = Path(__file__).with_name("storage_boundary_baseline.json")
SCRIPT = Path(__file__).with_name("storage_boundary.py")


def _baseline() -> dict[str, int]:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def test_no_new_access_around_the_storage_layer() -> None:
    current, allowed = scan(), _baseline()
    new = {k: n for k, n in current.items() if n > allowed.get(k, 0)}
    assert not new, (
        "Model access outside src/storage (SRC-BUG-1792): reach the model through "
        "StorageAdapter (or the server over MCP), never through the aspects directory "
        f"or FilesystemStorage internals. New violations: {json.dumps(new, indent=1)}"
    )


def test_the_baseline_only_shrinks() -> None:
    current, allowed = scan(), _baseline()
    stale = {
        k: (n, current.get(k, 0)) for k, n in allowed.items() if current.get(k, 0) < n
    }
    assert not stale, (
        "Violations were removed: lower storage_boundary_baseline.json to the current "
        f"counts (baseline, now): {json.dumps(stale, indent=1)}"
    )


def test_the_gate_catches_a_planted_violation() -> None:
    planted = (
        "from pathlib import Path\n"
        "def leak(root, storage):\n"
        "    files = list((Path(root) / 'aspects').rglob('*.md'))\n"
        "    storage.refresh_if_changed()\n"
        "    return FilesystemStorage(root), files\n"
    )
    found = violations_in_source(planted)
    assert found[("aspects_path", "/")] == 1
    assert found[("file_member", "refresh_if_changed")] == 1
    assert found[("construct", "FilesystemStorage")] == 1


@verifies("COM-2674", "COM-2122")
def test_cli_reports_clean_file_as_empty_json_and_zero_exit(tmp_path: Path) -> None:
    target = tmp_path / "src" / "app" / "clean.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "def ok(storage):\n    return storage.list_all()\n", encoding="utf-8"
    )

    done = subprocess.run(
        [sys.executable, str(SCRIPT), "src/app/clean.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert json.loads(done.stdout) == []


@verifies("COM-2674", "COM-2122")
def test_cli_reports_planted_violations_in_rule_json_format(tmp_path: Path) -> None:
    target = tmp_path / "src" / "app" / "leak.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "from pathlib import Path\n"
        "def leak(root, storage):\n"
        "    files = list((Path(root) / 'aspects').rglob('*.md'))\n"
        "    storage.refresh_if_changed()\n"
        "    return FilesystemStorage(root), files\n",
        encoding="utf-8",
    )

    done = subprocess.run(
        [sys.executable, str(SCRIPT), "src/app/leak.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    findings = json.loads(done.stdout)
    assert findings == [
        {"file": "src/app/leak.py", "line": 3, "rule": RULE_NAME},
        {"file": "src/app/leak.py", "line": 4, "rule": RULE_NAME},
        {"file": "src/app/leak.py", "line": 5, "rule": RULE_NAME},
    ]


@verifies("COM-2674", "COM-2122")
def test_cli_excludes_storage_and_tests_and_scans_tree_without_args(
    tmp_path: Path,
) -> None:
    storage_file = tmp_path / "src" / "storage" / "fs.py"
    storage_file.parent.mkdir(parents=True, exist_ok=True)
    storage_file.write_text("x = FilesystemStorage(root)\n", encoding="utf-8")

    test_file = tmp_path / "tests" / "test_example.py"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text("x = FilesystemStorage(root)\n", encoding="utf-8")

    leak_file = tmp_path / "src" / "app" / "leak.py"
    leak_file.parent.mkdir(parents=True, exist_ok=True)
    leak_file.write_text(
        "def f(root):\n    return FilesystemStorage(root)\n", encoding="utf-8"
    )

    excluded = subprocess.run(
        [sys.executable, str(SCRIPT), "src/storage/fs.py", "tests/test_example.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert excluded.returncode == 0
    assert json.loads(excluded.stdout) == []

    whole_tree = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert whole_tree.returncode == 1
    assert json.loads(whole_tree.stdout) == [
        {"file": "src/app/leak.py", "line": 2, "rule": RULE_NAME},
    ]


@verifies("COM-3019")
def test_storage_boundary_gate_and_canary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify planted aspects-glob canary, shrinking baselines, pre-commit and CI wiring."""
    canary_source = (
        "import glob\ndef planted_glob():\n    return glob.glob('aspects/**/*.md')\n"
    )
    canary_counts = violations_in_source(canary_source)
    assert canary_counts[("aspects_path", "glob")] == 1

    canary_file = tmp_path / "src" / "app" / "canary.py"
    canary_file.parent.mkdir(parents=True, exist_ok=True)
    canary_file.write_text(canary_source, encoding="utf-8")

    scanned = scan(tmp_path)
    key = "src/app/canary.py::aspects_path::glob"
    assert scanned == {key: 1}

    # Without baseline coverage, check_files flags the planted aspects glob.
    assert check_files(root=tmp_path, baseline={}) == [
        {"file": "src/app/canary.py", "line": 3, "rule": RULE_NAME}
    ]

    # With a matching baseline, check_files and CLI --baseline pass.
    baseline_file = (
        tmp_path / "tests" / "architecture" / "storage_boundary_baseline.json"
    )
    baseline_file.parent.mkdir(parents=True, exist_ok=True)
    baseline_file.write_text(json.dumps({key: 1}), encoding="utf-8")

    assert check_files(root=tmp_path, baseline=baseline_file) == []
    cli_ok = subprocess.run(
        [sys.executable, str(SCRIPT), "--baseline", str(baseline_file)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_ok.returncode == 0
    assert json.loads(cli_ok.stdout) == []

    # Exceeding the baseline with a second planted glob fails check_files and CLI.
    canary_file.write_text(
        canary_source
        + "def second_glob(root):\n"
        + "    return root.glob('aspects/*.md')\n",
        encoding="utf-8",
    )
    assert check_files(root=tmp_path, baseline=baseline_file) == [
        {"file": "src/app/canary.py", "line": 5, "rule": RULE_NAME}
    ]
    cli_fail = subprocess.run(
        [sys.executable, str(SCRIPT), "--baseline", str(baseline_file)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_fail.returncode == 1
    assert json.loads(cli_fail.stdout) == [
        {"file": "src/app/canary.py", "line": 5, "rule": RULE_NAME}
    ]

    # Pre-commit (scripts/commit_gate.py) runs check_files with baseline support.
    commit_gate_path = ROOT / "scripts" / "commit_gate.py"
    spec = importlib.util.spec_from_file_location("commit_gate_test", commit_gate_path)
    assert spec is not None and spec.loader is not None
    commit_gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(commit_gate)

    monkeypatch.setattr(commit_gate, "ROOT", tmp_path)
    monkeypatch.delenv(commit_gate.ROLE_ENV_VAR, raising=False)
    monkeypatch.setattr(commit_gate, "_run_audit", lambda: (True, ""))

    assert commit_gate.main() == 1
    blocked = list(JournalReader(tmp_path).iter_events(kinds={"commit/blocked"}))
    assert any(e.payload.get("reason") == "storage_boundary_failed" for e in blocked)

    # Removing the extra violation brings the repo back within the baseline.
    canary_file.write_text(canary_source, encoding="utf-8")
    assert commit_gate.main() == 0

    # Removing the violation altogether makes the baseline entry stale (shrinking check).
    canary_file.write_text("def clean():\n    return []\n", encoding="utf-8")
    current_after_fix = scan(tmp_path)
    allowed_after_fix = json.loads(baseline_file.read_text(encoding="utf-8"))
    stale = {
        k: (n, current_after_fix.get(k, 0))
        for k, n in allowed_after_fix.items()
        if current_after_fix.get(k, 0) < n
    }
    assert stale == {key: (1, 0)}

    # CI workflows run the storage boundary gate with baseline support, and it passes on ROOT.
    expected_cmd = (
        "tests/architecture/storage_boundary.py "
        "--baseline tests/architecture/storage_boundary_baseline.json"
    )
    ci_template = (ROOT / "docs" / "ci-template.yml").read_text(encoding="utf-8")
    repo_ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert expected_cmd in ci_template
    assert expected_cmd in repo_ci

    repo_run = subprocess.run(
        [sys.executable, str(SCRIPT), "--baseline", str(BASELINE)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert repo_run.returncode == 0
    assert json.loads(repo_run.stdout) == []
