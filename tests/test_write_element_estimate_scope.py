"""Estimate validation at the write_element boundary, with real model storage."""

from pathlib import Path

import pytest

from src.agents.tools import read_element, write_element_tool
from src.config.methodology import load_methodology
from src.journal.context import run_context
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element
from src.tracing import implements_module

implements_module("COM-2099.check_estimate_scope")


pytestmark = pytest.mark.usefixtures("identified_tool_caller")

_METHODS = Path(__file__).resolve().parents[1] / "data" / "methodologies"
_ESTIMATE = {"size": "S", "novelty": "new", "modules": [], "risk": "low"}


@pytest.fixture(params=["waterfall", "waterfall-ru"])
def project(tmp_path, request):
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="REQ-060",
            aspect="non_functional",
            element_type="requirement",
            title="Keep the document intact",
            content="The saved document keeps its text.",
            derived_from=["SRC-001"],
            attributes={
                "observation": {"text": "Original observation", "source": "SRC-001"},
                "acceptance": [{"id": "AC-1", "text": "Text survives a save"}],
            },
        )
    )
    return storage, load_methodology(_METHODS / f"{request.param}.yaml")


@pytest.mark.parametrize("with_estimate", [False, True])
@pytest.mark.parametrize(
    "change", ["round_trip", "tags", "observation", "confirmed", "deprecated"]
)
async def test_plain_updates_preserve_requirement(project, with_estimate, change):
    storage, methodology = project
    if with_estimate:
        element = storage.read_element("REQ-060")
        element.attributes["estimate"] = dict(_ESTIMATE)
        storage.write_element(element, intent="update")
    before = await read_element(storage, "REQ-060")
    update = {}
    if change == "round_trip":
        update = {key: before[key] for key in ("title", "content", "attributes")}
    elif change == "tags":
        update = {"tags": ["reviewed"]}
    elif change == "observation":
        update = {
            "attributes": {
                "observation": {
                    **before["attributes"]["observation"],
                    "text": "Updated observation",
                }
            }
        }
    else:
        update = {"status": change}

    with run_context(agent="human:test"):
        result = await write_element_tool(
            storage, methodology, id="REQ-060", intent="update", **update
        )
    assert result["status"] == "ok", result
    after = await read_element(storage, "REQ-060")
    expected = {**before, **update}
    expected["attributes"] = {**before["attributes"], **update.get("attributes", {})}
    for key in ("title", "content", "attributes", "status", "tags", "derived_from"):
        assert after[key] == expected[key], key


@pytest.mark.parametrize("status", [None, "deprecated"])
@pytest.mark.parametrize(
    "update",
    [
        {"content": "The saved document keeps its complete text and formatting."},
        {"title": "Preserve the saved document"},
        {"attributes": {"acceptance": [{"id": "AC-2", "text": "Formatting survives"}]}},
        {"attributes": {"estimate": {"size": "S"}}},
    ],
    ids=["content", "title", "acceptance", "estimate"],
)
async def test_requirement_changes_still_validate_estimate(project, status, update):
    storage, methodology = project
    before = storage.read_element("REQ-060")
    path = storage._aspects_path / storage._index[before.id]
    original = path.read_bytes()
    with run_context(agent="human:test"):
        result = await write_element_tool(
            storage, methodology, id=before.id, intent="update", status=status, **update
        )
    assert result["status"] == "error", result
    assert result["field"] == (
        "novelty"
        if "attributes" in update and "estimate" in update["attributes"]
        else "estimate"
    )
    assert path.read_bytes() == original


@pytest.mark.parametrize("field", ["content", "title", "acceptance", "estimate"])
async def test_requirement_edits_with_estimate_are_written(project, field):
    storage, methodology = project
    attributes = {"estimate": {**_ESTIMATE, "novelty": "edit"}}
    update = {}
    if field == "acceptance":
        attributes["acceptance"] = [{"id": "AC-2", "text": "Formatting survives"}]
    elif field != "estimate":
        update[field] = "Preserve the saved document and its complete formatting."
    result = await write_element_tool(
        storage,
        methodology,
        id="REQ-060",
        intent="update",
        attributes=attributes,
        **update,
    )
    assert result["status"] == "ok", result
    after = await read_element(storage, "REQ-060")
    assert after["attributes"]["estimate"] == attributes["estimate"]
    if field == "acceptance":
        assert after["attributes"][field] == attributes[field]
    elif field != "estimate":
        assert after[field] == update[field]


@pytest.mark.parametrize("status", [None, "deprecated"])
async def test_removing_estimate_is_validated(project, status):
    storage, methodology = project
    element = storage.read_element("REQ-060")
    element.attributes["estimate"] = dict(_ESTIMATE)
    storage.write_element(element, intent="update")
    path = storage._aspects_path / storage._index[element.id]
    original = path.read_bytes()

    with run_context(agent="human:test"):
        result = await write_element_tool(
            storage,
            methodology,
            id=element.id,
            intent="update",
            status=status,
            attributes={"estimate": None},
        )
    assert result["status"] == "error", result
    assert result["field"] == "estimate"
    assert path.read_bytes() == original


async def test_analysis_requirement_create_requires_estimate(project):
    storage, methodology = project
    result = await write_element_tool(
        storage,
        methodology,
        id="REQ-061",
        intent="create",
        aspect="non_functional",
        element_type="requirement",
        title="Another requirement",
        derived_from=["SRC-001"],
    )
    assert result["status"] == "error", result
    assert result["field"] == "estimate"
    assert not storage.exists("REQ-061")


async def test_requirement_without_source_trace_needs_no_estimate(project):
    storage, methodology = project
    result = await write_element_tool(
        storage,
        methodology,
        id="REQ-061",
        intent="create",
        aspect="non_functional",
        element_type="requirement",
        title="Directly authored requirement",
    )
    assert result["status"] == "ok", result
    result = await write_element_tool(
        storage,
        methodology,
        id="REQ-061",
        intent="update",
        content="A directly authored requirement can be edited without an estimate.",
    )
    assert result["status"] == "ok", result
    assert "estimate" not in storage.read_element("REQ-061").attributes
