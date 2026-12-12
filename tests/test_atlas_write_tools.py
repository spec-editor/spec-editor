"""Atlas write tools: revision-checked create/update/delete/relationships."""

import asyncio
import time
from pathlib import Path

import pytest

from src.agents import tools_atlas as atlas_tools
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies

implements_module("COM-1514", "COM-1515")


METHODOLOGY = load_methodology(
    Path(__file__).resolve().parent.parent / "data" / "methodologies" / "waterfall.yaml"
)


@pytest.fixture
def storage(tmp_path):
    return FilesystemStorage(tmp_path)


def run(coro):
    return asyncio.run(coro)


def _create(storage, id_, title="T", aspect="user_scenarios", et="step"):
    return run(
        atlas_tools.atlas_write_element_tool(
            storage,
            "create",
            storage.current_revision(),
            id_,
            aspect=aspect,
            element_type=et,
            title=title,
        )
    )


def _touch(storage, id_, title):
    time.sleep(0.02)
    el = storage.read_element(id_)
    storage.write_element(el.model_copy(update={"title": title}))


def test_atlas_stale_revision_write_refused(storage):
    assert _create(storage, "STP-1")["status"] == "ok"
    stale = storage.current_revision()
    _touch(storage, "STP-1", "Changed")
    out = run(
        atlas_tools.atlas_write_element_tool(
            storage, "update", stale, "STP-1", title="Mine"
        )
    )
    assert out["code"] == "stale_revision"
    assert out["currentRevision"] == storage.current_revision()
    assert out["changedElements"] == ["STP-1"]
    assert storage.read_element("STP-1").title == "Changed"


def test_atlas_create_taken_id_never_merges_by_title(storage):
    _create(storage, "STP-1", "Same")
    out = _create(storage, "STP-1", "Same")
    assert out["code"] == "id_taken"
    out = _create(storage, "STP-2", "Same")
    assert out["status"] == "ok" and storage.exists("STP-2")


def test_atlas_update_preserves_unprovided_fields(storage):
    run(
        atlas_tools.atlas_write_element_tool(
            storage,
            "create",
            storage.current_revision(),
            "STP-1",
            aspect="user_scenarios",
            element_type="step",
            title="T",
            content="body",
            tags=["a"],
        )
    )
    out = run(
        atlas_tools.atlas_write_element_tool(
            storage, "update", storage.current_revision(), "STP-1", title="New"
        )
    )
    assert out["delta"]["updated"] == ["STP-1"]
    el = storage.read_element("STP-1")
    assert (el.title, el.content, el.tags) == ("New", "body", ["a"])


def test_atlas_delete_stale_refused_then_applied(storage):
    _create(storage, "STP-1")
    stale = storage.current_revision()
    _touch(storage, "STP-1", "Changed")
    out = run(atlas_tools.atlas_delete_element_tool(storage, stale, "STP-1"))
    assert out["code"] == "stale_revision" and storage.exists("STP-1")
    out = run(
        atlas_tools.atlas_delete_element_tool(
            storage, storage.current_revision(), "STP-1"
        )
    )
    assert out["delta"]["deleted"] == ["STP-1"] and not storage.exists("STP-1")


def test_atlas_parallel_records_next_step_many_to_many(storage):
    _create(storage, "STP-1")
    _create(storage, "STP-2")
    _create(storage, "STP-3")
    ids = []
    for src, role in (("STP-1", "a"), ("STP-1", "b")):
        out = run(
            atlas_tools.atlas_add_relationship_tool(
                storage,
                storage.current_revision(),
                src,
                "next_step",
                "STP-2",
                role=role,
                methodology=METHODOLOGY,
            )
        )
        assert out["status"] == "ok", out
        ids.append(out["delta"]["relationshipsAdded"][0]["recordId"])
    # many-to-many: STP-3 may also lead into STP-2 (merge)
    out = run(
        atlas_tools.atlas_add_relationship_tool(
            storage,
            storage.current_revision(),
            "STP-3",
            "next_step",
            "STP-2",
            methodology=METHODOLOGY,
        )
    )
    assert out["status"] == "ok"
    assert len(storage.read_element("STP-1").relationships["next_step"]) == 2
    out = run(
        atlas_tools.atlas_remove_relationship_tool(
            storage, storage.current_revision(), "STP-1", ids[0]
        )
    )
    assert out["delta"]["relationshipsRemoved"][0]["recordId"] == ids[0]
    assert [
        e.record_id for e in storage.read_element("STP-1").relationships["next_step"]
    ] == [ids[1]]


def test_atlas_stale_revision_relationship_and_rule_refusal(storage):
    _create(storage, "STP-1")
    _create(storage, "MOD-1", aspect="modules", et="module")
    stale = storage.current_revision()
    _create(storage, "STP-2")
    out = run(
        atlas_tools.atlas_add_relationship_tool(
            storage, stale, "STP-1", "next_step", "STP-2", methodology=METHODOLOGY
        )
    )
    assert out["code"] == "stale_revision"
    out = run(
        atlas_tools.atlas_add_relationship_tool(
            storage,
            storage.current_revision(),
            "STP-1",
            "next_step",
            "MOD-1",
            methodology=METHODOLOGY,
        )
    )
    assert out["code"] == "methodology_rule" and "next_step" in out["message"]


def test_atlas_acknowledgement_schema(storage):
    alloc = run(atlas_tools.atlas_allocate_id_tool(storage, "user_scenarios", "step"))
    assert alloc["revision"] == storage.current_revision()
    out = _create(storage, alloc["id"])
    assert set(out) == {"status", "revision", "delta"}
    assert out["delta"]["version"] == 2
    assert out["revision"] == storage.current_revision()
    assert out["delta"]["created"] == [alloc["id"]]


def test_atlas_uses_modules_depends_on_declaration(storage):
    """A Sources declaration of the same name must not reject module edits."""
    _create(storage, "MOD-1", "One", aspect="modules", et="module")
    _create(storage, "MOD-2", "Two", aspect="modules", et="module")
    out = run(
        atlas_tools.atlas_add_relationship_tool(
            storage,
            storage.current_revision(),
            "MOD-1",
            "depends_on",
            "MOD-2",
            methodology=METHODOLOGY,
        )
    )
    assert out["status"] == "ok", out
    record_id = out["delta"]["relationshipsAdded"][0]["recordId"]
    assert (
        storage.read_element("MOD-1").relationships["depends_on"][0].target == "MOD-2"
    )
    out = run(
        atlas_tools.atlas_remove_relationship_tool(
            storage, storage.current_revision(), "MOD-1", record_id
        )
    )
    assert out["status"] == "ok", out
    assert not storage.read_element("MOD-1").relationships.get("depends_on")


def test_atlas_relationship_rule_matches_both_endpoint_aspects(storage):
    methodology = METHODOLOGY.model_copy(deep=True)
    modules = next(a for a in methodology.aspects if a.name == "modules")
    rule = next(r for r in modules.relationship_types if r.name == "depends_on")
    modules.relationship_types.insert(
        0, rule.model_copy(update={"target_aspects": ["requirements"]})
    )
    _create(storage, "MOD-1", "One", aspect="modules", et="module")
    _create(storage, "MOD-2", "Two", aspect="modules", et="module")
    out = run(
        atlas_tools.atlas_add_relationship_tool(
            storage,
            storage.current_revision(),
            "MOD-1",
            "depends_on",
            "MOD-2",
            methodology=methodology,
        )
    )
    assert out["status"] == "ok", out


@verifies("COM-2458")
def test_atlas_refuse_self_violates(storage, tmp_path):
    from src.journal.reader import JournalReader

    _create(storage, "CON-112", "Self", aspect="user_scenarios", et="step")
    _create(storage, "STP-1", "One", aspect="user_scenarios", et="step")
    _create(storage, "STP-2", "Two", aspect="user_scenarios", et="step")

    rev = storage.current_revision()
    before = JournalReader(tmp_path).last_seq()

    for meth in (METHODOLOGY, None):
        out = run(
            atlas_tools.atlas_add_relationship_tool(
                storage,
                rev,
                "CON-112",
                "violates",
                "CON-112",
                methodology=meth,
            )
        )
        assert out["status"] == "refused"
        assert "CON-112" in out["message"]
        assert "violates" not in storage.read_element("CON-112").relationships
        assert storage.current_revision() == rev
        assert JournalReader(tmp_path).last_seq() == before

    # Other relationship types remain unaffected.
    ok = run(
        atlas_tools.atlas_add_relationship_tool(
            storage,
            rev,
            "STP-1",
            "next_step",
            "STP-2",
            methodology=METHODOLOGY,
        )
    )
    assert ok["status"] == "ok", ok
