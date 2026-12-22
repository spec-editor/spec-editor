"""Tests for the methodology refusals of add_relationship_tool.

A relationship whose target aspect is outside the type's ``target_aspects``,
or that would break a 1-to-1 / 1-to-many cardinality, is refused with a
reason and nothing is written; an allowed relationship is still written.


"""

from pathlib import Path

import pytest

from src.agents import tools
from src.agents.tools import add_relationship_tool, write_element_tool
from src.config._data_path import data_path
from src.config.methodology import Methodology, load_methodology
from src.storage.filesystem import FilesystemStorage
from src.storage.models import DependencyCycleRefusedError, Element, RelationshipEntry
from src.storage.parser import write_md_file
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1103")


_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: user_scenarios
    title: User scenarios
    element_types:
      - name: step
        title: Step
    relationship_types:
      - name: next_step
        title: Next step
        source_aspects: [user_scenarios]
        target_aspects: [user_scenarios]
        cardinality: 1-to-1
      - name: owns
        title: Owns
        source_aspects: [user_scenarios]
        target_aspects: [user_scenarios]
        cardinality: 1-to-many
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
"""


@pytest.fixture(autouse=True)
async def _identified_caller(tmp_path):
    """Relationship tests make identified writes, as required by COM-1803."""
    caller = tools._tool_caller.set("owner")
    project = tools._tool_project_path.set(str(tmp_path))
    try:
        yield
    finally:
        tools._tool_project_path.reset(project)
        tools._tool_caller.reset(caller)


async def _make_project(
    tmp_path: Path, yaml_text: str = _METHODOLOGY_YAML
) -> tuple[FilesystemStorage, Methodology]:
    methodology_path = tmp_path / "methodology.yaml"
    methodology_path.write_text(yaml_text, encoding="utf-8")
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(methodology_path)
    for element_id, aspect, element_type in (
        ("STP-1", "user_scenarios", "step"),
        ("STP-2", "user_scenarios", "step"),
        ("STP-3", "user_scenarios", "step"),
        ("MOD-1", "modules", "module"),
    ):
        result = await write_element_tool(
            storage,
            methodology,
            aspect=aspect,
            element_type=element_type,
            id=element_id,
            title=element_id,
            intent="create",
        )
        assert result["status"] == "ok", result
    return storage, methodology


def _targets(storage: FilesystemStorage, source_id: str, rel_type: str) -> list[str]:
    return [
        e.target
        for e in storage.read_element(source_id).relationships.get(rel_type, [])
    ]


async def test_add_relationship_refuses_target_aspect_outside_target_aspects(tmp_path):
    storage, methodology = await _make_project(tmp_path)

    result = await add_relationship_tool(
        storage, "STP-1", "next_step", "MOD-1", methodology=methodology
    )

    assert result["status"] == "error"
    assert "modules" in result["message"]
    assert _targets(storage, "STP-1", "next_step") == []


async def test_add_relationship_refuses_second_one_to_one_link(tmp_path):
    storage, methodology = await _make_project(tmp_path)
    first = await add_relationship_tool(
        storage, "STP-1", "next_step", "STP-2", methodology=methodology
    )
    assert first["status"] == "ok"

    from_linked_source = await add_relationship_tool(
        storage, "STP-1", "next_step", "STP-3", methodology=methodology
    )
    to_linked_target = await add_relationship_tool(
        storage, "STP-3", "next_step", "STP-2", methodology=methodology
    )

    assert from_linked_source["status"] == "error"
    assert "1-to-1" in from_linked_source["message"]
    assert to_linked_target["status"] == "error"
    assert "1-to-1" in to_linked_target["message"]
    assert _targets(storage, "STP-1", "next_step") == ["STP-2"]
    assert _targets(storage, "STP-3", "next_step") == []


async def test_add_relationship_refuses_one_to_one_when_endpoint_role_is_taken(
    tmp_path,
):
    storage, methodology = await _make_project(tmp_path)
    first = await add_relationship_tool(
        storage, "STP-1", "next_step", "STP-2", methodology=methodology
    )
    assert first["status"] == "ok"

    # STP-2 is already a target: it cannot become a source of the same type.
    target_is_source = await add_relationship_tool(
        storage, "STP-3", "next_step", "STP-1", methodology=methodology
    )
    source_is_target = await add_relationship_tool(
        storage, "STP-2", "next_step", "STP-3", methodology=methodology
    )

    assert target_is_source["status"] == "error"
    assert "1-to-1" in target_is_source["message"]
    assert source_is_target["status"] == "error"
    assert "1-to-1" in source_is_target["message"]
    assert _targets(storage, "STP-3", "next_step") == []
    assert _targets(storage, "STP-2", "next_step") == []


async def test_add_relationship_many_to_many_allows_repeats_but_refuses_aspect(
    tmp_path,
):
    yaml_text = _METHODOLOGY_YAML.replace(
        "cardinality: 1-to-many", "cardinality: many-to-many"
    )
    storage, methodology = await _make_project(tmp_path, yaml_text)

    results = [
        await add_relationship_tool(storage, s, "owns", t, methodology=methodology)
        for s, t in (("STP-1", "STP-2"), ("STP-1", "STP-3"), ("STP-3", "STP-2"))
    ]
    refused = await add_relationship_tool(
        storage, "STP-2", "owns", "MOD-1", methodology=methodology
    )

    assert [r["status"] for r in results] == ["ok", "ok", "ok"]
    assert _targets(storage, "STP-1", "owns") == ["STP-2", "STP-3"]
    assert refused["status"] == "error"
    assert "modules" in refused["message"]
    assert _targets(storage, "STP-2", "owns") == []


async def test_add_relationship_refuses_second_incoming_one_to_many_link(tmp_path):
    storage, methodology = await _make_project(tmp_path)
    first = await add_relationship_tool(
        storage, "STP-1", "owns", "STP-3", methodology=methodology
    )
    assert first["status"] == "ok"

    result = await add_relationship_tool(
        storage, "STP-2", "owns", "STP-3", methodology=methodology
    )

    assert result["status"] == "error"
    assert "1-to-many" in result["message"]
    assert _targets(storage, "STP-2", "owns") == []


async def test_add_relationship_refusal_leaves_allowed_relationship_written(tmp_path):
    storage, methodology = await _make_project(tmp_path)

    # One source may own many targets; only a second incoming link is refused.
    first = await add_relationship_tool(
        storage, "STP-1", "owns", "STP-2", methodology=methodology
    )
    second = await add_relationship_tool(
        storage, "STP-1", "owns", "STP-3", methodology=methodology
    )

    assert first["status"] == "ok"
    assert second["status"] == "ok"
    assert _targets(storage, "STP-1", "owns") == ["STP-2", "STP-3"]


async def test_waterfall_next_step_cardinality_is_many_to_many(tmp_path):
    from src.config.methodology import MethodologyManager

    if MethodologyManager().find("waterfall") is None:
        pytest.skip("waterfall methodology pack is not installed")
    for name in ("waterfall.yaml", "waterfall-ru.yaml"):
        methodology = load_methodology(data_path("methodologies") / name)
        assert methodology.version == "1.4"
        next_step = next(
            r
            for a in methodology.aspects
            for r in a.relationship_types
            if r.name == "next_step"
        )
        assert str(next_step.cardinality).endswith("many-to-many")


async def test_waterfall_next_step_cardinality_accepts_second_incoming(tmp_path):
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    storage = FilesystemStorage(tmp_path)
    for element_type, element_id, parent_id in (
        ("high_level_scenario", "HSC-1", None),
        ("detailed_scenario", "DSC-1", "HSC-1"),
    ):
        extra = {"parent": parent_id} if parent_id else {}
        parent = await write_element_tool(
            storage,
            methodology,
            aspect="user_scenarios",
            element_type=element_type,
            id=element_id,
            title=element_id,
            intent="create",
            **extra,
        )
        assert parent["status"] == "ok", parent
    for element_id in ("STP-1", "STP-2", "STP-3"):
        result = await write_element_tool(
            storage,
            methodology,
            aspect="user_scenarios",
            element_type="step",
            id=element_id,
            title=element_id,
            parent="DSC-1",
            intent="create",
        )
        assert result["status"] == "ok", result
    for target in ("STP-2", "STP-3"):
        added = await add_relationship_tool(
            storage, "STP-1", "next_step", target, methodology=methodology
        )
        assert added["status"] == "ok", added
    second_incoming = await add_relationship_tool(
        storage, "STP-3", "next_step", "STP-2", methodology=methodology
    )
    assert second_incoming["status"] == "ok", second_incoming
    assert _targets(storage, "STP-3", "next_step") == ["STP-2"]


async def test_tool_dispatch_returns_refusal_unchanged(tmp_path):
    from src.agents.tools import build_all_handlers

    storage, methodology = await _make_project(tmp_path)
    handlers = build_all_handlers(storage, methodology)

    direct = await add_relationship_tool(
        storage, "STP-1", "next_step", "MOD-1", methodology=methodology
    )
    dispatched = await handlers["add_relationship"](
        source_id="STP-1", rel_type="next_step", target_id="MOD-1"
    )

    assert dispatched == direct
    assert dispatched["status"] == "error"
    assert _targets(storage, "STP-1", "next_step") == []


@pytest.mark.parametrize("writer", ["storage", "relationship", "dedupe"])
@pytest.mark.parametrize("path", ["direct", "indirect", "self"])
@verifies("COM-2857", "COM-2857.refuse_dependency_cycle", "COM-2857#AC-1")
async def test_depends_on_cycle(tmp_path, writer, path):
    yaml_text = (
        _METHODOLOGY_YAML.replace("name: next_step", "name: depends_on")
        .replace("cardinality: 1-to-1", "cardinality: many-to-many")
        .replace(
            "target_aspects: [user_scenarios]",
            "target_aspects: [user_scenarios, modules]",
        )
    )
    storage, methodology = await _make_project(tmp_path, yaml_text)
    links = {
        "direct": [("STP-2", "STP-1")],
        "indirect": [("STP-2", "STP-3"), ("STP-3", "STP-1")],
        "self": [],
    }[path]
    for source, target in links:
        element = storage.read_element(source)
        element.relationships["depends_on"] = [
            RelationshipEntry(role="prerequisite", target=target)
        ]
        storage.write_element(element)

    async def write_link(target):
        if writer == "relationship":
            return await add_relationship_tool(
                storage, "STP-1", "depends_on", target, methodology=methodology
            )
        element = storage.read_element("STP-1")
        element.content = "This content must not be stored by a refused write."
        element.relationships["depends_on"] = [
            RelationshipEntry(role="prerequisite", target=target)
        ]
        if writer == "dedupe":
            element.id = "STP-4"
            return storage.write_element(element, intent="create")
        return storage.write_element(element)

    before = {p: p.read_bytes() for p in (tmp_path / "aspects").rglob("*.md")}
    cycle = {
        "direct": "STP-1 -> STP-2 -> STP-1",
        "indirect": "STP-1 -> STP-2 -> STP-3 -> STP-1",
        "self": "STP-1 -> STP-1",
    }[path]
    target = "STP-1" if path == "self" else "STP-2"
    if writer == "relationship":
        result = await write_link(target)
        assert result["status"] == "error", result
        assert cycle in result["message"]
    else:
        with pytest.raises(DependencyCycleRefusedError, match=cycle):
            await write_link(target)

    assert {p: p.read_bytes() for p in (tmp_path / "aspects").rglob("*.md")} == before
    assert _targets(storage, "STP-1", "depends_on") == []
    assert not storage.exists("STP-4")

    result = await write_link("MOD-1")
    if writer == "relationship":
        assert result["status"] == "ok", result
    else:
        assert result.element_id == "STP-1"
        assert result.merged == (writer == "dedupe")
    assert _targets(storage, "STP-1", "depends_on") == ["MOD-1"]


@verifies("COM-2857", "COM-2857#AC-1")
async def test_depends_on_cycle_create_is_atomic(tmp_path):
    storage, _ = await _make_project(tmp_path)
    element = storage.read_element("STP-1")
    element.relationships["depends_on"] = [
        RelationshipEntry(role="prerequisite", target="STP-4")
    ]
    storage.write_element(element)
    before = {p: p.read_bytes() for p in (tmp_path / "aspects").rglob("*.md")}

    with pytest.raises(DependencyCycleRefusedError, match="STP-4 -> STP-1 -> STP-4"):
        storage.write_element(
            Element(
                id="STP-4",
                title="New step",
                aspect="user_scenarios",
                element_type="step",
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="prerequisite", target="STP-1")
                    ]
                },
            ),
            intent="create",
        )

    assert not storage.exists("STP-4")
    assert {p: p.read_bytes() for p in (tmp_path / "aspects").rglob("*.md")} == before


@verifies("COM-2857", "COM-2857#AC-1")
async def test_depends_on_cycle_existing_can_be_repaired(tmp_path):
    storage, _ = await _make_project(tmp_path)
    for source, target in (("STP-1", "STP-2"), ("STP-2", "STP-1")):
        element = storage.read_element(source)
        element.relationships["depends_on"] = [
            RelationshipEntry(role="prerequisite", target=target)
        ]
        write_md_file(
            tmp_path / "aspects" / storage.get_element_path(source),
            element,
            schema=storage._schema,
        )
    storage = FilesystemStorage(tmp_path)

    element = storage.read_element("STP-1")
    element.content = "An existing cycle must not block an ordinary update."
    element.relationships["depends_on"][0].role = "updated prerequisite"
    storage.write_element(element)
    assert storage.read_element("STP-1").content == element.content

    element = storage.read_element("STP-1")
    element.relationships["depends_on"].append(
        RelationshipEntry(role="prerequisite", target="MOD-1")
    )
    storage.write_element(element)
    assert _targets(storage, "STP-1", "depends_on") == ["STP-2", "MOD-1"]

    element = storage.read_element("STP-3")
    element.relationships["depends_on"] = [
        RelationshipEntry(role="prerequisite", target="STP-1")
    ]
    storage.write_element(element)
    assert _targets(storage, "STP-3", "depends_on") == ["STP-1"]

    element = storage.read_element("STP-1")
    element.relationships["depends_on"] = []
    storage.write_element(element)
    assert _targets(storage, "STP-1", "depends_on") == []
    assert _targets(storage, "STP-2", "depends_on") == ["STP-1"]


@verifies("COM-2857", "COM-848")
async def test_depends_on_cycle_sources_remain_writable(tmp_path):
    storage, _ = await _make_project(tmp_path)
    for source, target in (("SRC-1", "SRC-2"), ("SRC-2", "SRC-1")):
        storage.write_element(
            Element(
                id=source,
                title=source,
                aspect="sources",
                element_type="source",
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="prerequisite", target=target)
                    ]
                },
            )
        )
    assert _targets(storage, "SRC-1", "depends_on") == ["SRC-2"]
    assert _targets(storage, "SRC-2", "depends_on") == ["SRC-1"]

    source = storage.read_element("SRC-2")
    source.relationships["depends_on"].append(
        RelationshipEntry(role="prerequisite", target="STP-1")
    )
    storage.write_element(source)
    element = storage.read_element("STP-1")
    element.relationships["depends_on"] = [
        RelationshipEntry(role="prerequisite", target="SRC-1")
    ]
    storage.write_element(element)
    assert _targets(storage, "STP-1", "depends_on") == ["SRC-1"]
