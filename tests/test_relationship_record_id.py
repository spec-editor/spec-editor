"""COM-1520 -- relationship record ids are derived, never stored."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from src.agents.tools import element_attributes, read_element
from src.config._data_path import data_path
from src.storage.filesystem import (
    FilesystemStorage,
    derive_relationship_record_id,
    relationship_record_ids,
)
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1520")


def _rel(target: str, role: str = "implements") -> RelationshipEntry:
    return RelationshipEntry(role=role, target=target)


def _element(entries: list[RelationshipEntry]) -> Element:
    return Element(
        id="REQ-001",
        aspect="requirements",
        element_type="requirement",
        title="Source",
        status=ElementStatus.DRAFT,
        relationships={"implements": entries},
    )


def _storage(tmp_path: Path, entries: list[RelationshipEntry]) -> FilesystemStorage:
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "source").mkdir(exist_ok=True)
    storage = FilesystemStorage(tmp_path)
    for rid in ("REQ-002", "REQ-003"):
        storage.write_element(
            Element(
                id=rid,
                aspect="requirements",
                element_type="requirement",
                title=rid,
                status=ElementStatus.DRAFT,
            )
        )
    storage.write_element(_element(entries))
    return storage


def test_relationship_record_id_stable() -> None:
    a = derive_relationship_record_id("A", "implements", "B", "implements", 0)
    assert a == derive_relationship_record_id("A", "implements", "B", "implements", 0)
    assert a != derive_relationship_record_id("A", "implements", "B", "covers", 0)
    assert a != derive_relationship_record_id("A", "implements", "B", "implements", 1)
    el = _element([_rel("REQ-002"), _rel("REQ-002"), _rel("REQ-003")])
    assert relationship_record_ids(el) == relationship_record_ids(el)
    ids = relationship_record_ids(el)["implements"]
    assert len(set(ids)) == 3


def test_relationship_record_id_ordinal_shift() -> None:
    before = relationship_record_ids(
        _element([_rel("REQ-003"), _rel("REQ-002"), _rel("REQ-002")])
    )["implements"]
    after = relationship_record_ids(_element([_rel("REQ-003"), _rel("REQ-002")]))[
        "implements"
    ]
    # Removing the later duplicate leaves earlier records untouched.
    assert after == before[:2]
    # Removing the first of a group shifts the later one onto its id.
    first_removed = relationship_record_ids(
        _element([_rel("REQ-003"), _rel("REQ-002")])
    )
    assert first_removed["implements"][1] == before[1]
    # Records of other groups keep their ids when a record is inserted before them.
    inserted = relationship_record_ids(
        _element([_rel("REQ-002"), _rel("REQ-003"), _rel("REQ-002"), _rel("REQ-002")])
    )["implements"]
    assert inserted[1] == before[0]
    # Removing the first of two identical records: the survivor takes the first id.
    two = relationship_record_ids(_element([_rel("REQ-002"), _rel("REQ-002")]))[
        "implements"
    ]
    one = relationship_record_ids(_element([_rel("REQ-002")]))["implements"]
    assert one == [two[0]]
    assert two[0] != two[1]


@pytest.mark.asyncio
async def test_relationship_record_id_read_element(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.tracing._process_project", tmp_path.resolve())
    storage = _storage(tmp_path, [_rel("REQ-002"), _rel("REQ-003", "covers")])
    path = next(tmp_path.rglob("REQ-001*.md"))
    raw = path.read_bytes()
    expected = relationship_record_ids(storage.read_element("REQ-001"))["implements"]

    read = await read_element(storage, "REQ-001")
    assert [r["id"] for r in read["relationships"]["implements"]] == expected

    attrs = await element_attributes(storage, ["REQ-001"])
    assert [
        r["id"] for r in attrs["relationships"]["REQ-001"]["implements"]
    ] == expected
    assert len(set(expected)) == 2
    assert path.read_bytes() == raw

    # An unrelated edit (title) leaves the ids unchanged.
    el = storage.read_element("REQ-001")
    el.title = "Renamed"
    storage.write_element(el)
    again = await read_element(storage, "REQ-001")
    assert [r["id"] for r in again["relationships"]["implements"]] == expected
