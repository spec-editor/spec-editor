"""A read of an id that is not in the model does not rebuild the element index on every call.

Each miss used to rebuild the whole index (a walk and a stat of every element file); engine rules
that read many missing ids held one sweep for 15 minutes (SRC-BUG-1668).
"""

import pytest

from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies


def _module(element_id):
    return Element(
        id=element_id,
        aspect="modules",
        element_type="module",
        title=f"Module {element_id}",
        status=ElementStatus.DRAFT,
        content="Index miss test element.",
    )


def _counted(storage, monkeypatch):
    calls = []
    real = storage._rebuild_index

    def rebuild():
        calls.append(1)
        return real()

    monkeypatch.setattr(storage, "_rebuild_index", rebuild)
    return calls


def _refreshes(storage, monkeypatch):
    calls = []
    real = storage._refresh_changed

    def refresh(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(storage, "_refresh_changed", refresh)
    return calls


@verifies(
    "COM-409", note="A storage that never missed rebuilds on its first miss, as before."
)
def test_first_miss_of_a_new_storage_rebuilds(tmp_path, monkeypatch):
    """"""
    FilesystemStorage(tmp_path).write_element(_module("MOD-001"))
    storage = FilesystemStorage(tmp_path)
    other = FilesystemStorage(tmp_path)
    other.write_element(_module("MOD-003"))
    calls = _counted(storage, monkeypatch)
    assert storage._resolve_path("MOD-003").name == "MOD-003.md"
    assert len(calls) <= 1


@verifies(
    "COM-1715",
    note="Twenty reads of a missing id with an unchanged model cost at most one rebuild.",
)
def test_twenty_misses_one_rebuild(tmp_path, monkeypatch):
    """"""
    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")
    storage = FilesystemStorage(tmp_path)
    storage.write_element(_module("MOD-001"))
    calls = _counted(storage, monkeypatch)
    refreshes = _refreshes(storage, monkeypatch)
    for _ in range(20):
        with pytest.raises(KeyError):
            storage._resolve_path("MOD-999")
    assert len(calls) + len(refreshes) <= 1
    assert storage._resolve_path("MOD-001").name == "MOD-001.md"


@verifies(
    "COM-1715",
    note="A file another storage instance wrote is found by the first read after the fingerprint changed.",
)
def test_other_instance_written_found(tmp_path, monkeypatch):
    """"""
    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")
    storage = FilesystemStorage(tmp_path)
    storage.write_element(_module("MOD-001"))
    with pytest.raises(KeyError):
        storage._resolve_path("MOD-002")
    FilesystemStorage(tmp_path).write_element(_module("MOD-002"))
    assert storage._resolve_path("MOD-002").name == "MOD-002.md"
    assert storage.read_element("MOD-002").title == "Module MOD-002"
