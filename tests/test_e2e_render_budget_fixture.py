""""""

import time

from scripts.e2e_fixture import seed_render_budget_project
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element
from src.tracing import implements_module

implements_module(
    "WID-080", note="S26's stand has real persisted children before navigation."
)


def test_render_budget_fixture_persists_1200_children_with_one_parent_write(
    tmp_path, monkeypatch
):
    (tmp_path / "aspects").mkdir()
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(id="MOD-1", aspect="modules", element_type="module", title="Checkout")
    )
    writes = []
    original_write = FilesystemStorage.write_element

    def write(self, element, *args, **kwargs):
        writes.append(element.id)
        return original_write(self, element, *args, **kwargs)

    monkeypatch.setattr(FilesystemStorage, "write_element", write)
    start = time.monotonic()
    ids = seed_render_budget_project(tmp_path, 1200)
    elapsed = time.monotonic() - start
    fresh = FilesystemStorage(tmp_path)
    assert len(ids) == 1200
    assert fresh.read_element("MOD-1").children == ids
    assert len(fresh.list_all()) == 1201
    for id_ in ids:
        child = fresh.read_element(id_)
        assert child.parent == "MOD-1"
        assert child.title == f"Perf seed {id_}"
    assert writes == ["MOD-1"]
    # Setup used to exhaust the five-minute test before the browser opened.
    assert elapsed < 30
