"""GraphStorage is a StorageAdapter on embedded LadybugDB (COM-2667)."""

import pytest

from src.storage.adapter import StorageAdapter
from src.storage.graph_storage import GraphStorage
from src.storage.models import (
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementStatus,
    RelationshipEntry,
    StatusChangeActorMissingError,
)
from src.tracing import implements


@pytest.fixture
def storage(tmp_path):
    s = GraphStorage(tmp_path, db_path=str(tmp_path / "g.lbdb"))
    yield s
    s.close()


def _el(eid, title="T", aspect="a", etype="module", **kw):
    return Element(aspect=aspect, element_type=etype, id=eid, title=title, **kw)


@implements("COM-2667")
def test_graph_storage_is_adapter_and_reads_without_files(storage, tmp_path):
    assert isinstance(storage, StorageAdapter)
    storage.write_element(_el("MOD-001", "One", content="hello body"))
    storage.write_element(_el("MOD-002", "Two", aspect="b", parent="MOD-001"))
    assert storage.read_element("MOD-001").content == "hello body"
    assert storage.read_element("MOD-001").children == ["MOD-002"]
    assert storage.exists("MOD-002") and not storage.exists("MOD-009")
    assert [s.id for s in storage.list_all()] == ["MOD-001", "MOD-002"]
    assert [s.id for s in storage.list_aspect("b")] == ["MOD-002"]
    assert storage.count_all() == 2 and storage.count_aspect("a") == 1
    assert [s.id for s in storage.search("BODY")] == ["MOD-001"]
    assert [s.id for s in storage.find_related("MOD-001")] == ["MOD-002"]
    assert [s.id for s in storage.list_children("MOD-001")] == ["MOD-002"]
    assert storage.get_element_path("MOD-001") is None
    assert not list(tmp_path.rglob("*.md"))


@implements("COM-2667")
def test_revision_is_db_transaction_counter(storage):
    before = storage.revision_number()
    storage.write_element(_el("MOD-001"))
    assert storage.revision_number() == before + 1
    storage.read_element("MOD-001")
    storage.list_all()
    assert storage.revision_number() == before + 1
    with pytest.raises(ElementIdConflictError):
        storage.write_element(_el("MOD-001"), intent="create")
    assert storage.revision_number() == before + 1  # rolled back
    storage.delete_element("MOD-001")
    assert storage.revision_number() == before + 2


@implements("COM-2667")
def test_write_rules(storage):
    assert storage.write_element(_el("X-1", "Same")).element_id == "X-1"
    merged = storage.write_element(_el("X-2", "same"))
    assert merged.merged and merged.element_id == "X-1"
    with pytest.raises(ElementNotFoundForUpdateError):
        storage.write_element(_el("X-9"), intent="update")
    first = storage.write_element(_el("ignored", "N1"), id_prefix="MOD")
    second = storage.write_element(_el("ignored", "N2"), id_prefix="MOD")
    assert (first.element_id, second.element_id) == ("MOD-001", "MOD-002")
    with pytest.raises(StatusChangeActorMissingError):
        storage.write_element(_el("X-1", "Same", status=ElementStatus.REVIEWED))
    storage.write_element(_el("X-1", "Same", status=ElementStatus.REVIEWED), actor="t")
    assert [s.id for s in storage.list_by_status("reviewed")] == ["X-1"]
    assert [s.id for s in storage.list_by_type("a", "module")][0] == "MOD-001"


@implements("COM-2667")
def test_delete_cleans_references(storage):
    storage.write_element(_el("A-1", "a1"))
    storage.write_element(
        _el(
            "A-2",
            "a2",
            relationships={"uses": [RelationshipEntry(role="uses", target="A-1")]},
        )
    )
    assert storage.read_element("A-2").relationships["uses"][0].target == "A-1"
    assert [s.id for s in storage.find_related("A-2")] == ["A-1"]
    storage.delete_element("A-1")
    assert not storage.exists("A-1")
    assert storage.read_element("A-2").relationships == {}
