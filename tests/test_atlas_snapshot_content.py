""""""

import gzip
import json
import time

import pytest

from src import tracing
from src.config.engine import MethodologyEngine
from src.mcp import atlas_snapshot
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element
from src.tracing import implements_module, verifies

implements_module(
    "COM-1522", note="build_snapshot_content; COM-1521 -- per-revision cache."
)


@pytest.fixture
def parts(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    (tmp_path / "methodology.yaml").write_text(
        "name: m\naspects:\n  - name: modules\n    title: M\n    element_types:\n"
        "      - {name: module, title: Mod}\n",
        encoding="utf-8",
    )
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(aspect="modules", element_type="module", id="MOD-1", title="One")
    )
    return (
        storage,
        MethodologyEngine.from_path(tmp_path / "methodology.yaml").methodology,
        tmp_path,
    )


def test_atlas_snapshot_schema_valid(parts):
    content = atlas_snapshot.build_snapshot_content(*parts)
    atlas_snapshot.validate_snapshot(content)
    assert content["elements"][0]["id"] == "MOD-1"
    assert content["revision"] == parts[0].current_revision()


def test_atlas_snapshot_etag_304_cache_per_revision(parts):
    storage, methodology, path = parts
    atlas_snapshot._CACHE.clear()
    rev, body = atlas_snapshot.snapshot_bytes(storage, methodology, path)
    assert json.loads(gzip.decompress(body))["revision"] == rev
    assert atlas_snapshot.snapshot_bytes(storage, methodology, path)[1] is body
    storage.write_element(
        Element(aspect="modules", element_type="module", id="MOD-2", title="Two")
    )
    assert atlas_snapshot.snapshot_bytes(storage, methodology, path)[0] != rev


@pytest.mark.perf
def test_atlas_snapshot_performance_cached_under_50ms(parts):
    atlas_snapshot.snapshot_bytes(*parts)
    start = time.perf_counter()
    atlas_snapshot.snapshot_bytes(*parts)
    assert time.perf_counter() - start < 0.05


def test_atlas_snapshot_element_detail(parts):
    detail = atlas_snapshot.build_element_detail(parts[0], "MOD-1")
    assert detail["id"] == "MOD-1"
    assert {"attributes", "frontMatter", "provenance", "text"} <= set(detail)
    assert detail["frontMatter"]["title"] == "One"
    with pytest.raises(KeyError):
        atlas_snapshot.build_element_detail(parts[0], "NOPE-1")


@verifies("WID-131", note="repo-relative bindings must reach the trace score.")
def test_binding_availability_uses_the_configured_repository_root(
    tmp_path, monkeypatch
):
    """"""
    from types import SimpleNamespace

    from src.code_index.bindings import Binding

    repo = tmp_path / "checkout-repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_checkout.py").write_text("# @implements MOD-1\n")
    state = SimpleNamespace(
        roots={"checkout": str(repo)},
        index={
            "MOD-1": [
                Binding(
                    "MOD-1", "tests/test_checkout.py", 1, "", repo_label="checkout"
                ),
                Binding("MOD-1", "missing.py", 1, "", repo_label="checkout"),
            ]
        },
    )
    monkeypatch.setattr(atlas_snapshot, "has_extension", lambda name: True)
    monkeypatch.setattr(
        atlas_snapshot,
        "get_extension",
        lambda name: SimpleNamespace(code_bindings_index=lambda project: state),
    )
    locations = atlas_snapshot._code_locations(tmp_path, {"MOD-1"})
    assert [location["availability"] for location in locations] == [
        "present",
        "missing",
    ]


@verifies("WID-130", note="the column badge receives confirmed-link drift.")
def test_snapshot_preserves_suspect_link_state(parts):
    """"""
    from src.storage.models import RelationshipEntry
    from src.storage.relationships import refresh_snapshot

    storage, methodology, project = parts
    source = Element(
        id="SRC-1", aspect="sources", element_type="source", title="Original"
    )
    target = storage.read_element("MOD-1")
    link = RelationshipEntry(role="violates", target=target.id)
    refresh_snapshot(link, source, target)
    source.relationships = {"violates": [link]}
    storage.write_element(source)
    before = atlas_snapshot.build_snapshot_content(storage, methodology, project)
    assert not before["relationships"][0].get("metadata", {}).get("suspect")
    target.title = "Changed target"
    storage.write_element(target)
    after = atlas_snapshot.build_snapshot_content(storage, methodology, project)
    assert after["relationships"][0]["metadata"] == {
        "suspect": True,
        "changed_side": "target",
        "changed_at": None,
    }


@pytest.mark.parametrize("project_bound", [True, False])
@verifies(
    "COM-897",
    "COM-1513",
    note="a write elsewhere does not refuse; a touched change does.",
)
def test_atlas_stale_revision_unrelated_write(tmp_path, monkeypatch, project_bound):
    """"""
    from src.storage.models import StaleRevisionError

    if not project_bound:
        monkeypatch.setattr(tracing, "_process_project", None)

    def mod(eid, title):
        return Element(aspect="modules", element_type="module", id=eid, title=title)

    storage = FilesystemStorage(tmp_path)
    storage.write_element(mod("MOD-1", "One"))
    storage.write_element(mod("MOD-2", "Two"))
    seen = storage.current_revision()
    time.sleep(0.02)
    storage.write_element(mod("MOD-2", "Deux"))
    assert storage.current_revision() != seen

    _, rev = storage.apply_with_revision(seen, mod("MOD-1", "Uno"), "update")
    assert storage.read_element("MOD-1").title == "Uno"
    assert storage.read_element("MOD-2").title == "Deux"

    time.sleep(0.02)
    storage.write_element(mod("MOD-1", "Other"))
    current = storage.current_revision()
    with pytest.raises(StaleRevisionError) as exc:
        storage.apply_with_revision(rev, mod("MOD-1", "X"), "update")
    assert exc.value.current == current
    assert exc.value.changed == ["MOD-1"]
    assert storage.read_element("MOD-1").title == "Other"
    assert storage.current_revision() == current
