"""write_element refreshes the index before it writes (COM-1136)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import tracing
from src.storage import filesystem
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module

implements_module("COM-1136")


def _element(i: int, content: str = "body") -> Element:
    return Element(
        id=f"MOD-{i:04d}",
        aspect="modules",
        element_type="module",
        title=f"Module {i}",
        status=ElementStatus.DRAFT,
        content=content,
    )


@pytest.fixture
def spy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    seen: dict = {"events": [], "parsed": 0}
    real_emit = filesystem._emit_event
    real_parse = filesystem._fast_parse_file_with_base

    def emit(kind, payload=None, **fields):
        seen["events"].append((kind, payload))
        return real_emit(kind, payload, **fields)

    def parse(*args, **kwargs):
        seen["parsed"] += 1
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(filesystem, "_emit_event", emit)
    monkeypatch.setattr(filesystem, "_fast_parse_file_with_base", parse)
    return seen


def _rebuilt(seen: dict) -> list:
    return [p for k, p in seen["events"] if k == "index_rebuilt"]


def test_stale_index_sees_element_created_by_another_process(
    tmp_path: Path, spy: dict
) -> None:
    mine = FilesystemStorage(tmp_path)
    other = FilesystemStorage(tmp_path)
    mine.write_element(_element(1))
    other.write_element(_element(2))
    assert "MOD-0002" not in mine._index

    spy["events"].clear()
    mine._last_index_rebuilt_emit = None  # past the once-a-minute throttle (COM-1715)
    mine.write_element(_element(3))

    assert {"MOD-0001", "MOD-0002", "MOD-0003"} <= set(mine._index)
    events = _rebuilt(spy)
    assert len(events) == 1
    assert {"duration_ms", "files_parsed", "entry"} <= set(events[0])


def test_unchanged_file_set_parses_nothing_and_logs_nothing(
    tmp_path: Path, spy: dict
) -> None:
    storage = FilesystemStorage(tmp_path)
    storage.write_element(_element(1))
    storage.write_element(_element(2))

    spy["events"].clear()
    spy["parsed"] = 0
    storage.write_element(_element(2, content="changed by me"))

    assert spy["parsed"] == 0
    assert _rebuilt(spy) == []


def test_large_tree_one_file_changed_elsewhere_parses_only_that_file(
    tmp_path: Path, spy: dict
) -> None:
    mine = FilesystemStorage(tmp_path)
    for i in range(1, 3001):
        mine.write_element(_element(i))

    path = mine._aspects_path / mine._index["MOD-1500"]
    path.write_text(
        path.read_text(encoding="utf-8") + "\nEdited by another process.\n",
        encoding="utf-8",
    )

    spy["events"].clear()
    mine._last_walk = None
    mine._last_index_rebuilt_emit = None  # past the once-a-minute throttle (COM-1715)
    mine.close_watcher()
    spy["parsed"] = 0
    try:
        mine.write_element(_element(3001))

        assert spy["parsed"] == 1
        events = _rebuilt(spy)
        assert len(events) == 1
        assert events[0]["files_parsed"] == 1
        assert len(mine._index) == 3001
    finally:
        mine.close_watcher()
