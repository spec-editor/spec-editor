"""Tests for ENT-002/FIE-027/FIE-033 relationship version snapshots.

Exercises the persistence half of "suspect link" state: a RelationshipEntry
(src/storage/models.py) records linked_at plus a content fingerprint of both
endpoints (source_version/target_version) whenever a relationship is
created. Covers the two creation paths — add_relationship_tool and
write_element_tool's auto "consists_of" link to a new child's parent —
and reading relationships stored before these fields existed (FIE-033):
never suspect, never an error, never mutated by the read (REQ-010 — the
one-off backfill migration lives in src/cli/commands_migrate.py, covered
by tests/test_migrate.py).




"""

from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module("ENT-002", "FIE-027", "FIE-033")


pytestmark = pytest.mark.usefixtures("identified_tool_caller")

from src.agents.tools import (
    add_relationship_tool,
    confirm_relationship_tool,
    find_related,
    read_element,
    remove_relationship_tool,
    write_element_tool,
)
from src.config.methodology import Methodology, load_methodology
from src.storage.filesystem import FilesystemStorage
from src.storage.parser import frontmatter_to_element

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


async def test_add_relationship_tool_populates_snapshot(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )

    result = await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    assert result["status"] == "ok"

    element = storage.read_element("ENT-001")
    entry = element.relationships["relates_to"][0]
    assert entry.linked_at is not None
    assert entry.source_version is not None
    assert entry.target_version is not None
    assert entry.confirmed_by is None
    assert entry.confirmed_at is None


async def test_delete_and_recreate_reseeds_snapshot(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    first_linked_at = (
        storage.read_element("ENT-001").relationships["relates_to"][0].linked_at
    )

    await remove_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    assert "relates_to" not in storage.read_element("ENT-001").relationships

    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    entry = storage.read_element("ENT-001").relationships["relates_to"][0]
    assert entry.linked_at is not None
    assert entry.source_version is not None
    assert entry.target_version is not None
    assert entry.confirmed_by is None
    assert first_linked_at is not None


async def test_parent_child_auto_link_populates_snapshot(tmp_path: Path):
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Parent",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Child",
        id="ENT-002",
        parent="ENT-001",
        intent="create",
    )

    parent = storage.read_element("ENT-001")
    entry = parent.relationships["consists_of"][0]
    assert entry.target == "ENT-002"
    assert entry.linked_at is not None
    assert entry.source_version is not None
    assert entry.target_version is not None


async def test_suspect_flips_true_when_either_side_changes_then_stays_false(
    tmp_path: Path,
):
    """FIE-027 acceptance: editing either endpoint's content flips
    suspect=true for the relationship; editing neither leaves it false.
    Exercises the two read paths that must expose suspect without extra
    queries: read_element() and find_related().
    """
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )
    # A third element linking to ENT-001, so find_related() on it returns
    # ENT-001's own summary (with ENT-001's relates_to->ENT-002 link) —
    # find_related() only walks outgoing links, so this is how its output
    # is exercised for a link where the query isn't the source itself.
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Referrer",
        id="ENT-003",
        intent="create",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    await add_relationship_tool(storage, "ENT-003", "relates_to", "ENT-001")

    result = await read_element(storage, "ENT-001")
    entry = result["relationships"]["relates_to"][0]
    assert entry["suspect"] is False
    assert result["has_suspect_relationships"] is False

    related = await find_related(storage, "ENT-003")
    source_entry = next(r for r in related["related"] if r["id"] == "ENT-001")
    assert source_entry["has_suspect_relationships"] is False
    assert source_entry["relationships"]["relates_to"][0]["suspect"] is False

    # Editing the target's content (title) must flip suspect for ENT-001's
    # relates_to link — no re-confirmation happened.
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target renamed",
        id="ENT-002",
        intent="update",
    )

    result = await read_element(storage, "ENT-001")
    entry = result["relationships"]["relates_to"][0]
    assert entry["suspect"] is True
    assert entry["changed_side"] == "target"
    assert result["has_suspect_relationships"] is True

    related = await find_related(storage, "ENT-003")
    source_entry = next(r for r in related["related"] if r["id"] == "ENT-001")
    assert source_entry["has_suspect_relationships"] is True
    assert source_entry["relationships"]["relates_to"][0]["suspect"] is True


async def test_confirm_relationship_clears_suspect_and_records_confirmation(
    tmp_path: Path,
):
    """FIE-027 acceptance: confirming a suspect relationship refreshes
    linked_at and both snapshots, records confirmed_by/confirmed_at, and
    suspect reads false again — until either side changes once more.
    """
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    original_linked_at = (
        storage.read_element("ENT-001").relationships["relates_to"][0].linked_at
    )

    # Change the target, making the link suspect.
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target renamed",
        id="ENT-002",
        intent="update",
    )
    result = await read_element(storage, "ENT-001")
    assert result["relationships"]["relates_to"][0]["suspect"] is True

    confirm_result = await confirm_relationship_tool(
        storage, "ENT-001", "relates_to", "ENT-002", confirmed_by="alice"
    )
    assert confirm_result["status"] == "ok"

    entry = storage.read_element("ENT-001").relationships["relates_to"][0]
    assert entry.confirmed_by == "alice"
    assert entry.confirmed_at is not None
    assert entry.linked_at is not None
    assert entry.linked_at != original_linked_at
    assert entry.source_version is not None
    assert entry.target_version is not None

    result = await read_element(storage, "ENT-001")
    assert result["relationships"]["relates_to"][0]["suspect"] is False

    # Changing a side again must flip suspect back to true.
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target renamed again",
        id="ENT-002",
        intent="update",
    )
    result = await read_element(storage, "ENT-001")
    entry = result["relationships"]["relates_to"][0]
    assert entry["suspect"] is True
    assert entry["changed_side"] == "target"


async def test_confirm_relationship_missing_target_leaves_state_unchanged(
    tmp_path: Path, monkeypatch
):
    """Confirming against a target that fails to read must fail without
    touching the relationship entry (no partial confirmed_by/linked_at)."""
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    before = storage.read_element("ENT-001").relationships["relates_to"][0].model_copy()

    original_read = storage.read_element

    def _read_missing_target(element_id):
        if element_id == "ENT-002":
            raise KeyError(element_id)
        return original_read(element_id)

    monkeypatch.setattr(storage, "read_element", _read_missing_target)

    result = await confirm_relationship_tool(
        storage, "ENT-001", "relates_to", "ENT-002", confirmed_by="alice"
    )
    assert result["status"] == "error"

    monkeypatch.undo()
    after = storage.read_element("ENT-001").relationships["relates_to"][0]
    assert after == before


async def test_confirm_relationship_write_failure_leaves_state_unchanged(
    tmp_path: Path, monkeypatch
):
    """If persisting the confirmation fails partway, the in-memory entry is
    rolled back and nothing suggests the confirmation went through."""
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")
    before = storage.read_element("ENT-001").relationships["relates_to"][0].model_copy()

    def _boom(element):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "write_element", _boom)

    result = await confirm_relationship_tool(
        storage, "ENT-001", "relates_to", "ENT-002", confirmed_by="alice"
    )
    assert result["status"] == "error"

    monkeypatch.undo()
    after = storage.read_element("ENT-001").relationships["relates_to"][0]
    assert after == before


async def test_read_element_never_mutates_a_missing_snapshot(tmp_path: Path):
    """FIE-033/REQ-010 acceptance: a relationship created before linked_at/
    source_version/target_version existed reads with an explicit
    has_snapshot=False marker, is never suspect, never errors — and
    reading it leaves storage untouched. Backfilling those fields is a
    one-off, explicit, journaled migration (spec-editor migrate), never an
    implicit side effect of a read (REQ-010's own named exception).
    """
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )
    await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")

    # Simulate a link created before these fields existed: strip the
    # snapshot fields from the on-disk frontmatter, as production data
    # looks today (observation on FIE-033).
    path = storage._resolve_path("ENT-001")
    text = path.read_text(encoding="utf-8")
    for field in ("linked_at", "source_version", "target_version"):
        text = "\n".join(line for line in text.splitlines() if f"{field}:" not in line)
    path.write_text(text, encoding="utf-8")
    text_before_read = path.read_text(encoding="utf-8")

    entry = storage.read_element("ENT-001").relationships["relates_to"][0]
    assert entry.linked_at is None
    assert entry.source_version is None
    assert entry.target_version is None

    result = await read_element(storage, "ENT-001")
    entry_out = result["relationships"]["relates_to"][0]
    assert entry_out["has_snapshot"] is False
    assert entry_out["suspect"] is False

    # Reading must not write anything back — no implicit migration.
    assert path.read_text(encoding="utf-8") == text_before_read
    persisted = storage.read_element("ENT-001").relationships["relates_to"][0]
    assert persisted.linked_at is None
    assert persisted.source_version is None
    assert persisted.target_version is None


def test_relationship_without_snapshot_fields_annotates_with_explicit_marker():
    """FIE-033 acceptance: a relationship with no snapshot yet (before any
    lazy initialization has run, e.g. a bulk list/find_related read that
    only joins against the summary cache) is annotated with an explicit
    has_snapshot=False marker, is never suspect, and never errors.
    """
    from src.storage.relationships import annotate_relationships, build_version_map

    fm = {
        "aspect": "data_entities",
        "element_type": "entity",
        "id": "ENT-001",
        "title": "Source",
        "relationships": {
            "relates_to": [{"role": "relates_to", "target": "ENT-002"}],
        },
    }
    element = frontmatter_to_element(fm, content="")
    annotated = annotate_relationships(
        element, version_map=build_version_map(_StubStorage())
    )
    entry = annotated["relates_to"][0]
    assert entry["has_snapshot"] is False
    assert entry["suspect"] is False


class _StubStorage:
    def list_all(self):
        return []


def test_relationship_without_snapshot_fields_reads_back_as_none():
    """Relationships stored before these fields existed (no linked_at /
    source_version / target_version / confirmed_by / confirmed_at keys in
    the file) must still load without error, e.g. ENT-002's own
    aspects/data_entities/ENT-002.md consists_of/relates_to links today.
    """
    fm = {
        "aspect": "data_entities",
        "element_type": "entity",
        "id": "ENT-002",
        "title": "Relationship",
        "relationships": {
            "consists_of": [{"role": "consists_of", "target": "FIE-010"}],
        },
    }
    element = frontmatter_to_element(fm, content="")
    entry = element.relationships["consists_of"][0]
    assert entry.target == "FIE-010"
    assert entry.linked_at is None
    assert entry.source_version is None
    assert entry.target_version is None
    assert entry.confirmed_by is None
    assert entry.confirmed_at is None


@verifies("COM-616", "COM-1463", note="an attributed status write keeps other fields.")
async def test_write_element_partial_status_keeps_other_fields(tmp_path: Path):
    """"""
    storage, methodology = _make_project(tmp_path)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Source",
        id="ENT-001",
        provenance_source="SRC-1",
        intent="create",
    )
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Target",
        id="ENT-002",
        intent="create",
    )
    linked = await add_relationship_tool(storage, "ENT-001", "depends_on", "ENT-002")
    assert linked["status"] == "ok", linked
    path = storage._resolve_path("ENT-001")
    before = storage.read_element("ENT-001")
    assert "depends_on" in before.relationships
    result = await write_element_tool(
        storage,
        methodology,
        id="ENT-001",
        status="deprecated",
        intent="update",
        from_actor="human:operator",
    )
    assert result["status"] == "ok", result
    after = storage.read_element("ENT-001")
    assert after.status.value == "deprecated"
    assert after.provenance == before.provenance
    assert after.attributes == before.attributes
    assert after.relationships == before.relationships
    assert path.exists()


def test_relationship_entry_coerces_yaml_datetime_and_date_timestamps():
    """RelationshipEntry validates and serializes unquoted YAML datetime/date values."""
    from datetime import UTC, date, datetime

    from src.storage.models import RelationshipEntry

    entry = RelationshipEntry(
        role="violates",
        target="COM-031",
        linked_at=datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
        confirmed_at=date(2026, 12, 18),
        resolved_at=datetime(2026, 12, 18, 11, 0, tzinfo=UTC),
    )
    assert entry.linked_at == "2026-12-18T10:00:00+00:00"
    assert entry.confirmed_at == "2026-12-18"
    assert entry.resolved_at == "2026-12-18T11:00:00+00:00"


def test_unquoted_yaml_linked_at_loads_as_str_via_parser_and_filesystem_summary(
    tmp_path: Path, recwarn
):
    """Unquoted YAML ISO timestamps load cleanly as str in both read_element and list_all."""
    (tmp_path / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    elem_dir = tmp_path / "aspects" / "data_entities"
    elem_dir.mkdir(parents=True)
    elem_file = elem_dir / "ENT-001.md"
    elem_file.write_text(
        "---\n"
        "id: ENT-001\n"
        "aspect: data_entities\n"
        "element_type: entity\n"
        "title: Unquoted Timestamp\n"
        "relationships:\n"
        "  violates:\n"
        "    - role: violates\n"
        "      target: COM-031\n"
        "      linked_at: 2026-12-18T10:00:00+00:00\n"
        "      confirmed_at: 2026-12-18\n"
        "      resolved_at: 2026-12-18T11:00:00+00:00\n"
        "---\n"
        "Body text.\n",
        encoding="utf-8",
    )

    storage = FilesystemStorage(tmp_path)
    element = storage.read_element("ENT-001")
    entry = element.relationships["violates"][0]
    assert isinstance(entry.linked_at, str)
    assert entry.linked_at == "2026-12-18T10:00:00+00:00"
    assert entry.confirmed_at == "2026-12-18"
    assert entry.resolved_at == "2026-12-18T11:00:00+00:00"

    # Re-validate / serialize round-trip (as RemoteStorage does)
    dumped = element.model_dump()
    assert (
        dumped["relationships"]["violates"][0]["linked_at"]
        == "2026-12-18T10:00:00+00:00"
    )

    summaries = storage.list_all()
    summary = next(s for s in summaries if s.id == "ENT-001")
    summary_entry = summary.relationships["violates"][0]
    assert isinstance(summary_entry.linked_at, str)
    assert summary_entry.linked_at == "2026-12-18T10:00:00+00:00"
    assert summary_entry.confirmed_at == "2026-12-18"
    assert summary_entry.resolved_at == "2026-12-18T11:00:00+00:00"
    assert not [
        w for w in recwarn if "PydanticSerializationUnexpectedValue" in str(w.message)
    ]
