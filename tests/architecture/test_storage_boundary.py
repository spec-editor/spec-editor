"""SRC-BUG-1792 E5: the storage boundary gate, with a baseline that may only shrink."""

from __future__ import annotations

import json
from pathlib import Path

from tests.architecture.storage_boundary import scan, violations_in_source

BASELINE = Path(__file__).with_name("storage_boundary_baseline.json")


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
