""""""

import inspect

import pytest
import yaml

from src.storage import filesystem
from src.storage.filesystem import _fast_parse_file
from src.storage.parser import ParseSchema, frontmatter_to_element
from src.tracing import implements_module, verifies

implements_module(
    "COM-508", note="index fast path and full parser classify frontmatter identically."
)


def _write(tmp_path):
    fm = {
        "id": "MOD-001",
        "aspect": "modules",
        "element_type": "module",
        "title": "Mod",
        "status": "draft",
        "priority": 3,
        "owner": {"team": "core"},
        "depends_on": ["MOD-002"],
    }
    d = tmp_path / "modules"
    d.mkdir()
    f = d / "MOD-001.md"
    f.write_text(f"---\n{yaml.safe_dump(fm)}---\nbody\n", encoding="utf-8")
    return fm, f


def test_fast_path_and_parser_agree(tmp_path):
    fm, f = _write(tmp_path)
    element = frontmatter_to_element(fm, "body")
    summary = _fast_parse_file(f)[4]

    assert summary.attributes == element.attributes
    assert summary.attributes == {"priority": 3, "owner": {"team": "core"}}
    fast = summary.relationships["depends_on"][0]
    full = element.relationships["depends_on"][0]
    assert (
        (fast.role, fast.target)
        == (full.role, full.target)
        == ("depends_on", "MOD-002")
    )


def test_str_and_dict_shorthand_agree(tmp_path):
    fm = {
        "id": "COM-001",
        "aspect": "modules",
        "element_type": "component",
        "title": "Com",
        "status": "draft",
        "implements": "MOD-001",
        "realizes": {"target": "MOD-003"},
    }
    d = tmp_path / "modules"
    d.mkdir()
    f = d / "COM-001.md"
    f.write_text(f"---\n{yaml.safe_dump(fm)}---\nbody\n", encoding="utf-8")
    schema = ParseSchema(
        relationship_types=frozenset({"implements", "realizes"}), attributes_by_type={}
    )
    element = frontmatter_to_element(fm, "body", schema=schema)
    summary = _fast_parse_file(f, schema=schema)[4]

    assert summary.attributes == element.attributes == {}
    for rel_type, target in (("implements", "MOD-001"), ("realizes", "MOD-003")):
        fast = summary.relationships[rel_type][0]
        full = element.relationships[rel_type][0]
        assert (
            (fast.role, fast.target) == (full.role, full.target) == (rel_type, target)
        )


def test_fast_path_holds_no_key_list():
    src = inspect.getsource(filesystem._fast_parse_file)
    assert "classify_frontmatter_keys" in src
    assert "_FRONTMATTER_FIELDS" not in src
    assert "_KNOWN_KEYS" not in src


def _summary_view(s):
    return {
        "attributes": s.attributes,
        "relationships": sorted(
            (t, r.target) for t, rs in s.relationships.items() for r in rs
        ),
        "derived_from": getattr(s, "derived_from", None),
        "covered_by": getattr(s, "covered_by", None),
        "tags": getattr(s, "tags", None),
        "status": s.status,
        "parent": getattr(s, "parent", None),
    }


@verifies(
    "COM-508",
    note="list_all at start-up == read_element == list_all after a no-op write.",
)
def test_startup_list_equals_read_element_and_unchanged_write(tmp_path):
    """"""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus
    from tests.test_storage_v1_fields import _project_with_methodology

    _project_with_methodology(tmp_path)
    FilesystemStorage(tmp_path).write_element(
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Prod",
            status=ElementStatus.REVIEWED,
            tags=["a", "b"],
            attributes={"kind": "prod"},
        )
    )
    # a fresh store builds its list from disk at start-up
    store = FilesystemStorage(tmp_path)
    listed = {s.id: s for s in store.list_all()}["HOST-001"]
    element = store.read_element("HOST-001")
    assert _summary_view(listed) == _summary_view(element)

    store.write_element(element, intent="update", actor="test")
    after = {s.id: s for s in FilesystemStorage(tmp_path).list_all()}["HOST-001"]
    assert _summary_view(after) == _summary_view(listed)


@verifies(
    "COM-508",
    note="derived_from in the start-up list equals read_element and survives a no-op write.",
)
def test_startup_list_derived_from_matches_read_element(tmp_path):
    """"""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus
    from tests.test_storage_v1_fields import _project_with_methodology

    _project_with_methodology(tmp_path)
    FilesystemStorage(tmp_path).write_element(
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Prod",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-001", "SRC-002"],
            attributes={"kind": "prod"},
        )
    )
    store = FilesystemStorage(tmp_path)
    listed = {s.id: s for s in store.list_all()}["HOST-001"]
    element = store.read_element("HOST-001")
    assert list(element.derived_from) == ["SRC-001", "SRC-002"]
    assert list(listed.derived_from) == list(element.derived_from)

    store.write_element(element, intent="update", actor="test")
    after = {s.id: s for s in FilesystemStorage(tmp_path).list_all()}["HOST-001"]
    assert list(after.derived_from) == list(element.derived_from)


def _record(s):
    """Every field of a list_all record named by COM-508."""
    return {
        "id": s.id,
        "aspect": s.aspect,
        "element_type": s.element_type,
        "title": s.title,
        "status": s.status,
        "parent": s.parent,
        "derived_from": list(s.derived_from),
        "covered_by": list(s.covered_by),
        "tags": list(s.tags),
        "attributes": s.attributes,
        "relationships": sorted(
            (t, r.target) for t, rs in s.relationships.items() for r in rs
        ),
    }


@verifies("COM-508", note="each start-up list_all record equals read_element")
def test_startup_record_equals_record_after_unchanged_write(tmp_path):
    """
    and the record after one unchanged write, field by field."""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, RelationshipEntry
    from tests.test_storage_v1_fields import _project_with_methodology

    _project_with_methodology(tmp_path)
    seed = FilesystemStorage(tmp_path)
    seed.write_element(
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Prod",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-001"],
            tags=["prod"],
            attributes={"kind": "prod", "base_url": "https://prod.example"},
        )
    )
    seed.write_element(
        Element(
            id="HOST-002",
            aspect="implementation",
            element_type="host",
            title="Stage",
            status=ElementStatus.DRAFT,
            parent="HOST-001",
            relationships={
                "depends_on": [RelationshipEntry(role="depends_on", target="HOST-001")]
            },
            derived_from=["SRC-001", "SRC-002"],
            covered_by=["TST-001"],
            tags=["a", "b"],
            attributes={"kind": "stage"},
        )
    )

    # a fresh store builds its list from disk at start-up
    store = FilesystemStorage(tmp_path)
    startup = {s.id: _record(s) for s in store.list_all()}
    assert set(startup) >= {"HOST-001", "HOST-002"}
    assert startup["HOST-002"]["parent"] == "HOST-001"
    assert startup["HOST-002"]["derived_from"] == ["SRC-001", "SRC-002"]
    assert startup["HOST-002"]["covered_by"] == ["TST-001"]
    assert startup["HOST-002"]["relationships"] == [("depends_on", "HOST-001")]

    for eid in ("HOST-001", "HOST-002"):
        element = store.read_element(eid)
        assert startup[eid] == _record(element)
        store.write_element(element, intent="update", actor="test")

    after_same = {s.id: _record(s) for s in store.list_all()}
    after_restart = {s.id: _record(s) for s in FilesystemStorage(tmp_path).list_all()}
    for eid in ("HOST-001", "HOST-002"):
        assert after_same[eid] == startup[eid]
        assert after_restart[eid] == startup[eid]


@verifies(
    "COM-508", note="a derived_from reader uses list_all, never the element files."
)
def test_lineage_reader_takes_derived_from_from_list_all(tmp_path, monkeypatch):
    """"""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.lineage import build_lineage
    from src.storage.models import Element, ElementStatus
    from tests.test_storage_v1_fields import _project_with_methodology

    _project_with_methodology(tmp_path)
    FilesystemStorage(tmp_path).write_element(
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Prod",
            status=ElementStatus.REVIEWED,
            derived_from=["HOST-002"],
            attributes={"kind": "prod"},
        )
    )
    FilesystemStorage(tmp_path).write_element(
        Element(
            id="HOST-002",
            aspect="implementation",
            element_type="host",
            title="Stage",
            status=ElementStatus.REVIEWED,
            attributes={"kind": "stage"},
        )
    )
    store = FilesystemStorage(tmp_path)

    def _no_file_reads(*_a, **_k):
        raise AssertionError("derived_from reader must not read element files")

    monkeypatch.setattr(store, "read_element", _no_file_reads)
    lineage = build_lineage(store, "HOST-001")
    assert [n["id"] for n in lineage["up"]["derived_from"]] == ["HOST-002"]


def _req_900_file(path, title):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\nid: REQ-900\naspect: non_functional\nelement_type: requirement\n"
        f"title: {title}\nstatus: draft\n---\nOriginal requirement body.\n",
        encoding="utf-8",
    )


def _req_900(title="Updated"):
    from src.storage.models import Element, ElementStatus

    return Element(
        id="REQ-900",
        aspect="non_functional",
        element_type="requirement",
        title=title,
        status=ElementStatus.DRAFT,
        content="Updated requirement body.",
    )


@pytest.mark.parametrize(
    ("intent", "stale_index"),
    [(None, False), (None, True), ("update", False), ("update", True)],
)
@verifies("COM-410")
def test_write_element_file_under_other_aspect_dir(
    tmp_path, monkeypatch, intent, stale_index
):
    """COM-410.write_element: a non_functional element whose only file lies
    under aspects/modules/MOD-011/ is found (also when the index misses it),
    overwritten in place, no file under aspects/non_functional/, one
    element/path_conflict event with both paths.


    """
    from src.journal.store import load_events
    from src.storage.filesystem import FilesystemStorage

    filesystem.flush_path_conflicts()
    store = FilesystemStorage(tmp_path)
    store.refresh_if_changed()
    aspects = tmp_path / "aspects"
    misplaced_file = aspects / "modules" / "MOD-011" / "REQ-900.md"
    _req_900_file(misplaced_file, "Misplaced")
    if stale_index:
        # The index does not see the file: write_element must search aspects/.
        monkeypatch.setattr(store, "refresh_if_changed", lambda: False)
    element = _req_900()
    canonical_file = store._make_path(element)
    assert canonical_file == aspects / "non_functional" / "REQ-900.md"

    result = store.write_element(
        element, intent=intent, actor="tester", run_id="run-994"
    )
    filesystem.flush_path_conflicts()

    assert result.element_id == "REQ-900"
    assert result.merged is False
    assert "Updated" in misplaced_file.read_text(encoding="utf-8")
    assert not canonical_file.exists()
    assert not (aspects / "non_functional").exists()
    assert list(aspects.rglob("REQ-900.md")) == [misplaced_file]
    conflicts = load_events(
        tmp_path, kinds=["element/path_conflict", "element/path_conflict_incident"]
    )
    assert [e.kind for e in conflicts] == ["element/path_conflict"]
    event = conflicts[0]
    assert event.run_id == "run-994"
    assert event.elements == ["REQ-900"]
    assert event.payload["element_id"] == "REQ-900"
    assert event.payload["found_path"] == str(misplaced_file.relative_to(aspects))
    assert event.payload["canonical_path"] == str(canonical_file.relative_to(aspects))
    store._rebuild_index()
    assert store._index == {"REQ-900": misplaced_file.relative_to(aspects)}
    reloaded = store.read_element("REQ-900")
    assert (reloaded.title, reloaded.aspect) == ("Updated", "non_functional")
    assert reloaded.content == "Updated requirement body."


@pytest.mark.parametrize("intent", [None, "update"])
@verifies("COM-410")
def test_write_element_duplicate_files_incident(tmp_path, intent):
    """COM-410.write_element: REQ-900 with one file under aspects/modules/MOD-011/
    and one under aspects/non_functional/ raises ElementPathConflictError with
    both paths and journals one incident naming both at once (no flush); no
    file is created, overwritten or deleted.


    """
    from src.journal.store import load_events
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import ElementPathConflictError

    aspects = tmp_path / "aspects"
    copies = [
        aspects / "modules" / "MOD-011" / "REQ-900.md",
        aspects / "non_functional" / "REQ-900.md",
    ]
    for i, path in enumerate(copies):
        _req_900_file(path, f"Copy {i}")
    store = FilesystemStorage(tmp_path)
    before = {
        p: (p.read_bytes(), p.stat().st_mtime_ns)
        for p in aspects.rglob("*")
        if p.is_file()
    }

    with pytest.raises(ElementPathConflictError) as exc_info:
        store.write_element(_req_900(), intent=intent, actor="tester", run_id="run-994")

    expected = sorted(str(p) for p in copies)
    assert exc_info.value.element_id == "REQ-900"
    assert sorted(exc_info.value.paths) == expected
    events = load_events(
        tmp_path,
        kinds=[
            "element/path_conflict_incident",
            "element/path_conflict",
            "element/changed",
        ],
    )
    assert [e.kind for e in events] == ["element/path_conflict_incident"]
    assert events[0].elements == ["REQ-900"]
    assert events[0].payload["element_id"] == "REQ-900"
    assert sorted(events[0].payload["paths"]) == expected
    assert {
        p: (p.read_bytes(), p.stat().st_mtime_ns)
        for p in aspects.rglob("*")
        if p.is_file()
    } == before


@verifies("COM-2348", note="null children/derived_from/tags read as empty lists.")
def test_null_list_keys():
    """"""
    fm = {
        "id": "MOD-001",
        "aspect": "modules",
        "element_type": "module",
        "title": "Mod",
        "children": None,
        "derived_from": None,
        "tags": None,
    }
    element = frontmatter_to_element(fm, "body")
    assert element.children == []
    assert element.derived_from == []
    assert element.tags == []
