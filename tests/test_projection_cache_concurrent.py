"""Concurrent projection-cache writers must not crash each other (unique temp
files; found 2026-09-19 as an intermittent FileNotFoundError on replace).

Uses ``element_versions`` as the exercised projection — core's own
remaining ``PROJECTIONS`` key as of phase 11.2 (``run_tree`` moved to the
plugin); the behaviour under test (concurrent cache-file writers) is
generic and doesn't depend on which projection it is.
"""

from __future__ import annotations

import threading
from pathlib import Path

from src.journal.projections import PROJECTIONS
from src.journal.projections.cache import ProjectionCache
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.storage.content_store import ContentStore


def test_parallel_first_writes_do_not_raise(tmp_path: Path) -> None:
    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    writer = JournalWriter(tmp_path)
    blobs = ContentStore(tmp_path, subdir="blobs")
    for i in range(20):
        writer.append(
            "element/changed",
            {
                "element_id": f"MOD-{i:03d}",
                "action": "created",
                "before_hash": None,
                "after_hash": blobs.put(f"Element {i}"),
            },
            run_id=f"run-{i}",
            agent="a",
        )
    errors: list[BaseException] = []

    def fold() -> None:
        try:
            ProjectionCache(tmp_path).get(
                PROJECTIONS["element_versions"], JournalReader(tmp_path)
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=fold) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    state = ProjectionCache(tmp_path).get(
        PROJECTIONS["element_versions"], JournalReader(tmp_path)
    )
    assert len(state.get("elements", {})) == 20
    assert (
        not list((tmp_path / ".spec-editor").rglob("*.tmp"))
        if (tmp_path / ".spec-editor").exists()
        else True
    )
