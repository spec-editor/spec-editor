"""Tests for the WID-062 element lineage traversal (src/storage/lineage.py)."""

from pathlib import Path

import pytest

from src.agents.tools import add_relationship_tool, write_element_tool
from src.config.methodology import Methodology, load_methodology
from src.storage.filesystem import FilesystemStorage
from src.storage.lineage import build_lineage
from src.storage.models import Element
from src.tracing import implements_module

implements_module("WID-062")


pytestmark = pytest.mark.usefixtures("identified_tool_caller")

_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: data_entities
    title: Data entities
    element_types:
      - name: entity
        title: Entity
"""


def _make_project(tmp_path: Path) -> tuple[FilesystemStorage, Methodology]:
    methodology_path = tmp_path / "methodology.yaml"
    methodology_path.write_text(_METHODOLOGY_YAML, encoding="utf-8")
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(methodology_path)
    return storage, methodology


async def test_structural_parent_and_children_grouped_up_and_down(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Parent",
        id="ENT-001",
    )
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Child",
        id="ENT-002",
        parent="ENT-001",
    )

    lineage = build_lineage(storage, "ENT-002")
    assert lineage["root"] == {
        "id": "ENT-002",
        "title": "Child",
        "aspect": "data_entities",
        "status": "draft",
    }
    up_parent = lineage["up"]["parent"][0]
    assert up_parent["id"] == "ENT-001"
    assert up_parent["title"] == "Parent"
    assert up_parent["aspect"] == "data_entities"
    assert up_parent["status"] == "draft"
    assert up_parent["suspect"] is None
    assert up_parent["cycle"] is False
    assert "groups" not in up_parent  # leaf: ENT-001 has no further ancestors
    assert lineage["down"] == {}

    lineage_from_parent = build_lineage(storage, "ENT-001")
    down_child = lineage_from_parent["down"]["parent"][0]
    assert down_child["id"] == "ENT-002"
    assert down_child["suspect"] is None
    assert lineage_from_parent["up"] == {}


async def test_derived_from_is_up_and_covered_by_is_down(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
    )
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Derived",
        id="ENT-002",
        derived_from=["ENT-001"],
    )
    covering = Element(
        aspect="data_entities",
        element_type="entity",
        id="ENT-003",
        title="Covering",
    )
    storage.write_element(covering)
    target = storage.read_element("ENT-002")
    target.covered_by = ["ENT-003"]
    storage.write_element(target)

    lineage = build_lineage(storage, "ENT-002")
    assert [n["id"] for n in lineage["up"]["derived_from"]] == ["ENT-001"]
    assert [n["id"] for n in lineage["down"]["covered_by"]] == ["ENT-003"]


async def test_generic_relationship_type_is_down_from_source_up_from_target(
    tmp_path: Path,
):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Requirement",
        id="ENT-001",
    )
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Test",
        id="ENT-002",
    )
    await add_relationship_tool(storage, "ENT-001", "verified_by", "ENT-002")

    down = build_lineage(storage, "ENT-001")["down"]
    assert [n["id"] for n in down["verified_by"]] == ["ENT-002"]

    up = build_lineage(storage, "ENT-002")["up"]
    assert [n["id"] for n in up["verified_by"]] == ["ENT-001"]


async def test_deep_chain_transitive_to_leaves(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    for i in range(1, 5):
        await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            title=f"E{i}",
            id=f"ENT-00{i}",
            parent=f"ENT-00{i - 1}" if i > 1 else None,
        )

    lineage = build_lineage(storage, "ENT-004")
    node = lineage["up"]["parent"][0]
    assert node["id"] == "ENT-003"
    node = node["groups"]["parent"][0]
    assert node["id"] == "ENT-002"
    node = node["groups"]["parent"][0]
    assert node["id"] == "ENT-001"
    assert "groups" not in node  # ENT-001 is the root of the chain — a leaf going up


async def test_cycle_is_marked_and_traversal_stops_without_hanging(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="A",
        id="ENT-001",
    )
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="B",
        id="ENT-002",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    await add_relationship_tool(storage, "ENT-002", "relates_to", "ENT-001")

    lineage = build_lineage(storage, "ENT-001")

    down_first = lineage["down"]["relates_to"][0]
    assert down_first["id"] == "ENT-002"
    assert down_first["cycle"] is False
    down_second = down_first["groups"]["relates_to"][0]
    assert down_second["id"] == "ENT-001"
    assert down_second["cycle"] is True
    assert "groups" not in down_second  # traversal stopped at the cycle


async def test_suspect_state_passed_through_for_typed_relationship(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
    )
    await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")

    down = build_lineage(storage, "ENT-001")["down"]["relates_to"][0]
    assert down["suspect"] is False
    assert down["changed_side"] is None
    assert down["changed_at"] is None

    await write_element_tool(
        storage,
        methodology,
        intent="update",
        aspect="data_entities",
        element_type="entity",
        title="Target renamed",
        id="ENT-002",
    )
    down = build_lineage(storage, "ENT-001")["down"]["relates_to"][0]
    assert down["suspect"] is True
    assert down["changed_side"] == "target"


def test_unknown_element_raises_key_error(tmp_path: Path):
    storage, _ = _make_project(tmp_path)
    with pytest.raises(KeyError):
        build_lineage(storage, "ENT-999")


async def test_dangling_reference_is_skipped_not_an_error(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    # DSC-015 refuses a missing parent at the tool boundary. Seed the
    # damaged model directly to exercise the lineage reader's tolerance.
    storage.write_element(
        Element(
            aspect="data_entities",
            element_type="entity",
            title="Orphan",
            id="ENT-001",
            parent="ENT-404",
        )
    )

    lineage = build_lineage(storage, "ENT-001")
    assert lineage["up"] == {}
