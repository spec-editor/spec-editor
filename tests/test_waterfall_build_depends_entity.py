"""Behaviour of the shipped waterfall methodology through the write tools.

build_artifact attributes (COM-2314), depends_on targets (COM-2316) and the
refusal of module implements entity naming its alternative (COM-2318).
"""

import pytest

from src.agents import tools
from src.agents.tools import add_relationship_tool, write_element_tool
from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.tracing import verifies


@pytest.fixture(autouse=True)
async def _identified_caller(tmp_path):
    caller = tools._tool_caller.set("owner")
    project = tools._tool_project_path.set(str(tmp_path))
    try:
        yield
    finally:
        tools._tool_project_path.reset(project)
        tools._tool_caller.reset(caller)


async def _write(storage, methodology, aspect, element_type, id, **attributes):
    return await write_element_tool(
        storage,
        methodology,
        aspect=aspect,
        element_type=element_type,
        id=id,
        title=id,
        intent="create",
        attributes=attributes or None,
    )


async def _project(tmp_path):
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(data_path("methodologies/waterfall.yaml"))
    for aspect, etype, eid in (
        ("modules", "module", "MOD-1"),
        ("modules", "module", "MOD-2"),
        ("data_entities", "entity", "ENT-1"),
        ("sources", "source", "SRC-1"),
    ):
        assert (await _write(storage, methodology, aspect, etype, eid))[
            "status"
        ] == "ok"
    return storage, methodology


@verifies("COM-2314")
async def test_build_artifact_accepts_its_four_attributes(tmp_path):
    """"""
    storage, methodology = await _project(tmp_path)
    result = await _write(
        storage,
        methodology,
        "implementation",
        "build_artifact",
        "BLD-1",
        build_command="make build-core",
        output="*.whl",
        tool="twine",
        inputs="src/",
    )
    assert result["status"] == "ok", result
    attrs = storage.read_element("BLD-1").attributes
    assert attrs == {
        "build_command": "make build-core",
        "output": "*.whl",
        "tool": "twine",
        "inputs": "src/",
    }, attrs


@verifies("COM-2314")
async def test_build_artifact_refusal_lists_accepted_attributes(tmp_path):
    """"""
    storage, methodology = await _project(tmp_path)
    result = await _write(
        storage, methodology, "implementation", "build_artifact", "BLD-2", bogus="x"
    )
    assert result["status"] == "error"
    for name in ("build_command", "output", "tool", "inputs"):
        assert name in result["message"]


@verifies("COM-2316")
async def test_depends_on_module_to_module_and_build_artifact(tmp_path):
    """"""
    storage, methodology = await _project(tmp_path)
    built = await _write(
        storage, methodology, "implementation", "build_artifact", "BLD-1"
    )
    assert built["status"] == "ok"
    for target in ("MOD-2", "BLD-1"):
        result = await add_relationship_tool(
            storage, "MOD-1", "depends_on", target, methodology=methodology
        )
        assert result["status"] == "ok", result


@verifies("COM-2316")
async def test_depends_on_refused_target_names_allowed_types(tmp_path):
    """"""
    storage, methodology = await _project(tmp_path)
    result = await add_relationship_tool(
        storage, "MOD-1", "depends_on", "ENT-1", methodology=methodology
    )
    assert result["status"] == "error"
    assert "modules" in result["message"] and "implementation" in result["message"]
    # sources keep their own restriction
    refused = await add_relationship_tool(
        storage, "SRC-1", "depends_on", "MOD-1", methodology=methodology
    )
    assert refused["status"] == "error"
    assert "sources" in refused["message"]


@verifies("COM-2318")
async def test_module_implements_entity_refusal_names_operates_on(tmp_path):
    """"""
    storage, methodology = await _project(tmp_path)
    result = await add_relationship_tool(
        storage, "MOD-1", "implements", "ENT-1", methodology=methodology
    )
    assert result["status"] == "error"
    assert "Allowed alternative" in result["message"]
    assert "operates_on" in result["message"]
    ok = await add_relationship_tool(
        storage, "MOD-1", "operates_on", "ENT-1", methodology=methodology
    )
    assert ok["status"] == "ok", ok
