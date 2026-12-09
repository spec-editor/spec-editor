"""Storage compare-and-apply of expectedRevision under the write lock."""

import time

import pytest

from src import tracing
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, StaleRevisionError
from src.tracing import implements_module, verifies

implements_module("COM-1513")


def _element(element_id: str, title: str) -> Element:
    return Element(aspect="modules", element_type="module", id=element_id, title=title)


@pytest.mark.parametrize("project_bound", [True, False])
@verifies("COM-897", "COM-1513")
def test_atlas_stale_revision_refused_with_current_revision(
    tmp_path, monkeypatch, project_bound
):
    if not project_bound:
        monkeypatch.setattr(tracing, "_process_project", None)
    storage = FilesystemStorage(tmp_path)
    _, rev1 = storage.apply_with_revision(
        storage.current_revision(), _element("MOD-1", "One"), "create"
    )
    stale = storage.current_revision()
    time.sleep(0.02)
    _, rev2 = storage.apply_with_revision(rev1, _element("MOD-1", "Two"), "update")
    assert rev2 != rev1

    with pytest.raises(StaleRevisionError) as exc:
        storage.apply_with_revision(stale, _element("MOD-1", "Three"), "update")

    assert exc.value.current == rev2
    assert exc.value.changed == ["MOD-1"]
    assert rev2 in str(exc.value)
    assert storage.current_revision() == rev2
    assert storage.read_element("MOD-1").title == "Two"
    if project_bound:
        from src.journal.reader import JournalReader

        events = JournalReader(tmp_path).iter_events(kinds=["element/changed"])
        assert [event.payload["action"] for event in events] == ["created", "updated"]
