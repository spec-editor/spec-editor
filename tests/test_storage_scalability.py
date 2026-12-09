"""Storage scalability tests."""

import time
from pathlib import Path

import pytest

import src.storage.filesystem as fs_mod
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module

implements_module("REQ-003")


COUNT = 1000


def _make(i: int) -> Element:
    return Element(
        id=f"MOD-{i:05d}",
        aspect="modules",
        element_type="module",
        title=f"Scalability Module {i}",
        status=ElementStatus.DRAFT,
        content=f"Scalability element number {i} with searchable content.",
    )


@pytest.fixture
def storage(tmp_path: Path) -> FilesystemStorage:
    s = FilesystemStorage(tmp_path / "project")
    for i in range(1, COUNT + 1):
        s.write_element(_make(i))
    return s


def test_1000_elements_within_one_second(storage: FilesystemStorage) -> None:
    """Index rebuild, list_all and search each finish in < 1s at 1000 elements."""
    t = time.perf_counter()
    storage._rebuild_index()
    rebuild = time.perf_counter() - t

    t = time.perf_counter()
    listed = storage.list_all()
    list_t = time.perf_counter() - t

    t = time.perf_counter()
    found = storage.search("Scalability")
    search_t = time.perf_counter() - t

    assert len(listed) >= COUNT
    assert len(found) >= COUNT
    assert rebuild < 1.0, f"rebuild {rebuild:.3f}s"
    assert list_t < 1.0, f"list_all {list_t:.3f}s"
    assert search_t < 1.0, f"search {search_t:.3f}s"


def test_write_does_not_degrade_with_element_count(tmp_path: Path) -> None:
    """Per-write cost at 1000 elements stays close to cost at ~50 elements."""
    s = FilesystemStorage(tmp_path / "project")

    def timed(start: int, n: int) -> float:
        t = time.perf_counter()
        for i in range(start, start + n):
            s.write_element(_make(i))
        return (time.perf_counter() - t) / n

    for i in range(1, 51):
        s.write_element(_make(i))
    small = timed(51, 20)
    for i in range(71, COUNT + 1):
        s.write_element(_make(i))
    large = timed(COUNT + 1, 20)
    assert large < max(small * 5, 0.05), f"small={small:.4f}s large={large:.4f}s"


def test_rebuild_uses_cache(storage: FilesystemStorage, monkeypatch) -> None:
    """A rebuild with unchanged files re-parses nothing."""
    storage._rebuild_index()
    calls: list[object] = []
    real = fs_mod._fast_parse_file_with_base

    def spy(arg, *a, **kw):
        calls.append(arg)
        return real(arg, *a, **kw)

    monkeypatch.setattr(fs_mod, "_fast_parse_file_with_base", spy)
    storage._rebuild_index()
    assert calls == []
    assert len(storage.list_all()) == COUNT
