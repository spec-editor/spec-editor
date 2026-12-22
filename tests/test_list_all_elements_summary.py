"""REQ-050 — ``list_all_elements`` ships summary fields only.

Attribute bodies (acceptance criteria, analysis blocks, change requests)
are unbounded and were 45% of a 1.5 MiB ``list_all_elements`` response on
this project, which is what made opening the Delivery Board a 3-6 s wait
(SRC-BUG-082). They now come from ``element_attributes``, on the ids a
caller actually needs.

Covered here: the per-element payload shape, that the response size no
longer tracks attribute size, and that the attributes are still reachable
— both directly and through the MCP tool surface.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from src.agents.tools import (
    add_relationship_tool,
    element_attributes,
    list_all_elements,
)
from src.config._data_path import data_path
from src.mcp.server import MCPHandler
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

#: Exactly what one element in the response may carry.
_EXPECTED_KEYS = {
    "aspect",
    "element_type",
    "id",
    "title",
    "status",
    "parent",
    "children",
    "relationships",
    "derived_from",
    "covered_by",
    "tags",
    "has_suspect_relationships",
    # REQ-038: a scalar flag, deliberately part of the summary payload —
    # it is what lets the web UI's unlinked views read off the page load's
    # single response instead of making a second, filtered call.
    "is_unlinked",
    # CON-167: file timestamps shown in the UI traces/elements table.
    "file_created",
    "file_modified",
}


def _project(tmp_path: Path, *, attribute_body: str = "x") -> FilesystemStorage:
    """Two linked requirements, the first carrying a fat attribute block."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "source").mkdir(exist_ok=True)
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="REQ-001",
            aspect="requirements",
            element_type="requirement",
            title="With attributes",
            status=ElementStatus.REVIEWED,
            tags=["perf"],
            relationships={
                "implements": [RelationshipEntry(role="implements", target="REQ-002")],
            },
            attributes={
                "acceptance": [{"id": "AC-1", "expected": attribute_body}],
                "analysis": {"approach": attribute_body},
            },
        )
    )
    storage.write_element(
        Element(
            id="REQ-002",
            aspect="requirements",
            element_type="requirement",
            title="Without attributes",
            status=ElementStatus.DRAFT,
        )
    )
    return storage


@pytest.mark.asyncio
async def test_list_all_elements_summary_fields_only(tmp_path: Path) -> None:
    """Every element carries the summary fields and nothing else."""
    storage = _project(tmp_path)

    result = await list_all_elements(storage)

    assert {e["id"] for e in result["elements"]} == {"REQ-001", "REQ-002"}
    for element in result["elements"]:
        assert set(element) == _EXPECTED_KEYS, element["id"]
        assert "attributes" not in element
        assert "content_hash" not in element

    fat = next(e for e in result["elements"] if e["id"] == "REQ-001")
    assert fat["title"] == "With attributes"
    assert fat["status"] == ElementStatus.REVIEWED
    assert fat["tags"] == ["perf"]
    # Lane/graph-relevant fields survive — dropping attributes must not cost
    # a board the edges it lays lanes out from.
    assert fat["relationships"]["implements"][0]["target"] == "REQ-002"


@pytest.mark.asyncio
async def test_list_all_elements_summary_fields_only_size_is_attribute_independent(
    tmp_path: Path,
) -> None:
    """A 100x bigger attribute body must not grow the response at all."""
    small = await list_all_elements(_project(tmp_path / "small", attribute_body="x"))
    large = await list_all_elements(
        _project(tmp_path / "large", attribute_body="x" * 10_000)
    )

    def _without_file_times(payload: dict) -> dict:
        return {
            **payload,
            "elements": [
                {
                    k: v
                    for k, v in el.items()
                    if k not in ("file_created", "file_modified")
                }
                for el in payload["elements"]
            ],
        }

    assert json.dumps(_without_file_times(small), default=str) == json.dumps(
        _without_file_times(large), default=str
    )


@pytest.mark.asyncio
async def test_list_all_elements_summary_fields_only_attributes_on_demand(
    tmp_path: Path,
) -> None:
    """``element_attributes`` serves what the list stopped shipping."""
    storage = _project(tmp_path)

    result = await element_attributes(storage, element_ids=["REQ-001", "NOPE-999"])

    assert result["count"] == 1
    assert result["missing"] == ["NOPE-999"]
    assert result["attributes"]["REQ-001"]["acceptance"] == [
        {"id": "AC-1", "expected": "x", "needs_vision": False}
    ]
    assert result["attributes"]["REQ-001"]["analysis"] == {"approach": "x"}

    # Omitting the ids is allowed and returns everything, including the
    # empty attribute dict of an element that has none.
    everything = await element_attributes(storage)
    assert set(everything["attributes"]) == {"REQ-001", "REQ-002"}
    assert everything["attributes"]["REQ-002"] == {}
    assert everything["missing"] == []


def test_list_all_elements_summary_fields_only_over_mcp(tmp_path: Path) -> None:
    """The same split across the MCP tool surface a UI client sees."""
    _project(tmp_path)
    handler = MCPHandler(project_path=tmp_path, writable=False)

    names = {t["name"] for t in handler.handle_request("tools/list")["tools"]}
    assert {"list_all_elements", "element_attributes"} <= names

    listed = json.loads(
        handler.handle_request(
            "tools/call", {"name": "list_all_elements", "arguments": {}}
        )["content"][0]["text"]
    )
    assert all("attributes" not in e for e in listed["elements"])

    attrs = json.loads(
        handler.handle_request(
            "tools/call",
            {"name": "element_attributes", "arguments": {"element_ids": ["REQ-001"]}},
        )["content"][0]["text"]
    )
    assert attrs["attributes"]["REQ-001"]["analysis"] == {"approach": "x"}


#: What one element carries under ``fields="tree"`` — no edges, tags,
#: covered_by or derived_from; the two flags stay.
_TREE_KEYS = {
    "aspect",
    "element_type",
    "id",
    "title",
    "status",
    "parent",
    "children",
    "has_suspect_relationships",
    "is_unlinked",
}

#: REQ-050: above this the tree list is fetched lazily per parent.
_TREE_BYTE_BUDGET = 500_000


@pytest.mark.asyncio
async def test_list_all_elements_tree_fields_only(tmp_path: Path) -> None:
    """``fields="tree"`` drops relationships, tags, covered_by, derived_from."""
    storage = _project(tmp_path)

    result = await list_all_elements(storage, fields="tree")

    assert {e["id"] for e in result["elements"]} == {"REQ-001", "REQ-002"}
    for element in result["elements"]:
        # keys holding their default (false flag, no parent/children) are left out
        assert set(element) <= _TREE_KEYS, element["id"]
        assert {"id", "title", "status", "aspect", "element_type"} <= set(element)


@pytest.mark.asyncio
async def test_list_all_elements_tree_byte_size_under_budget(tmp_path: Path) -> None:
    """Print the tree list's byte size and hold it under 500,000."""
    storage = _project(tmp_path, attribute_body="x" * 10_000)
    for i in range(3, 303):
        storage.write_element(
            Element(
                id=f"REQ-{i:03d}",
                aspect="requirements",
                element_type="requirement",
                title=f"Requirement {i}",
                status=ElementStatus.DRAFT,
                tags=["perf"],
                relationships={
                    "implements": [
                        RelationshipEntry(role="implements", target="REQ-002")
                    ],
                },
            )
        )

    tree = await list_all_elements(storage, fields="tree")
    full = await list_all_elements(storage)
    tree_size = len(json.dumps(tree, default=str).encode())
    full_size = len(json.dumps(full, default=str).encode())

    print(f"tree list: {tree_size} bytes ({len(tree['elements'])} elements)")
    print(f"summary list: {full_size} bytes")
    assert tree_size < _TREE_BYTE_BUDGET
    assert tree_size < full_size


@pytest.mark.asyncio
@verifies("WID-063", "CON-117")
async def test_list_all_elements_keeps_has_suspect_relationships(
    tmp_path: Path,
) -> None:
    """WID-063/CON-117: the flag the element card reads stays in the summary."""
    storage = _project(tmp_path)

    before = await list_all_elements(storage)
    assert all(e["has_suspect_relationships"] is False for e in before["elements"])

    await add_relationship_tool(storage, "REQ-002", "relates_to", "REQ-001")
    target = storage.read_element("REQ-001")
    target.title = "With attributes, renamed"
    storage.write_element(target)

    after = await list_all_elements(storage)
    by_id = {e["id"]: e for e in after["elements"]}
    assert all("has_suspect_relationships" in e for e in by_id.values())
    assert by_id["REQ-002"]["has_suspect_relationships"] is True
