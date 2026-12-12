"""SRC-BUG-1792 E5: the storage boundary gate, with a baseline that may only shrink."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from src.tracing import implements_module, verifies
from tests.architecture.storage_boundary import RULE_NAME, scan, violations_in_source

implements_module("COM-2674", "COM-2122")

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
