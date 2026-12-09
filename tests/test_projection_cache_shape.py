"""A cached projection state whose top-level shape no longer matches
``projection.initial()`` must never be handed to ``fold`` — that is exactly
how a stale cache once turned into ``KeyError: 'task_records'`` the first
time a new event landed. :class:`~src.journal.projections.cache.ProjectionCache`
now compares a loaded state's top-level keys (and, when the projection
declares one, its ``"version"`` marker) against ``initial()`` before
resuming the fold, discarding and refolding from scratch on a mismatch.

Uses ``task_records`` (:class:`TaskRecordsProjection`) since it is the one
core projection with an explicit ``"version"`` marker in its shape.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.journal.projections.base import apply
from src.journal.projections.cache import ProjectionCache
from src.journal.projections.task_records import TaskRecordsProjection
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter


def _seed_journal(tmp_path: Path) -> None:
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"task_id": "T-1", "attempt": 1, "arm": {}})
    writer.append(
        "run/end",
        {"task_id": "T-1", "attempt": 1, "outcome": "success", "run_log": {}},
    )


def _write_raw_cache(tmp_path: Path, key: str, state: dict, last_seq: int) -> Path:
    cache_dir = tmp_path / "journal" / ".projections"
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{key}.json"
    path.write_text(
        json.dumps({"key": key, "last_seq": last_seq, "state": state}),
        encoding="utf-8",
    )
    return path


def _full_refold(tmp_path: Path) -> dict:
    return apply(TaskRecordsProjection(), JournalReader(tmp_path).iter_events())


def test_cache_missing_a_top_level_initial_key_is_discarded_and_recomputed(
    tmp_path: Path,
) -> None:
    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    _seed_journal(tmp_path)
    # A cache saved under an older shape of this same key, missing the
    # "task_records" key entirely (the exact shape that used to raise
    # KeyError: 'task_records' once fold() tried to read it).
    _write_raw_cache(tmp_path, "task_records", {"version": 1, "last_seq": 2}, 2)

    reader = JournalReader(tmp_path)
    state = ProjectionCache(tmp_path).get(TaskRecordsProjection(), reader)

    assert "task_records" in state
    assert state["task_records"]["T-1"]["attempts"]["1"]["outcome"] == "success"
    assert state == _full_refold(tmp_path)


def test_cache_with_a_stale_version_marker_is_discarded_and_recomputed(
    tmp_path: Path,
) -> None:
    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    _seed_journal(tmp_path)
    _write_raw_cache(
        tmp_path,
        "task_records",
        {"version": 999, "task_records": {}, "last_seq": 2},
        2,
    )

    reader = JournalReader(tmp_path)
    state = ProjectionCache(tmp_path).get(TaskRecordsProjection(), reader)

    assert state["version"] == TaskRecordsProjection().initial()["version"]
    assert state["task_records"]["T-1"]["attempts"]["1"]["outcome"] == "success"
    assert state == _full_refold(tmp_path)


def test_matching_shape_is_not_discarded(tmp_path: Path) -> None:
    """Control: an up-to-date cache is resumed, not thrown away."""

    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    _seed_journal(tmp_path)
    reader = JournalReader(tmp_path)
    first = ProjectionCache(tmp_path).get(TaskRecordsProjection(), reader)
    # The first save journals its own events (COM-2734: the missing-slot
    # incident) before the fold, so the state ends at the journal head.
    assert first["last_seq"] == JournalReader(tmp_path).last_seq()

    writer = JournalWriter(tmp_path)
    appended = writer.append(
        "task/failed",
        {"task_id": "T-2", "attempt": 1, "reason": "boom", "attribution": "other"},
    )

    reader = JournalReader(tmp_path)
    second = ProjectionCache(tmp_path).get(TaskRecordsProjection(), reader)
    assert second["last_seq"] == appended.seq
    # T-1 from the first fold survived the resume — proof it wasn't discarded.
    assert "T-1" in second["task_records"]
