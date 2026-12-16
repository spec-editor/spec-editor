"""COM-3018: StorageAdapter operations parity across backends and boundary-clean callers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config.layered_settings import (
    installation_host_path,
    load_installation_host_facts,
)
from src.mcp.runtime_tools import _subtree_ids
from src.storage import filesystem as fs
from src.storage import remote
from src.storage.adapter import StorageAdapter
from src.storage.dry_run import DryRunStorage
from src.storage.filesystem import FilesystemStorage
from src.storage.graph_storage import GraphStorage
from src.storage.models import Element, ElementStatus
from src.storage.remote import RemoteStorage
from src.tracing import verifies
from tests.architecture.storage_boundary import ROOT, violations_in_source


def _seed_elements() -> list[Element]:
    return [
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Core Module",
            status=ElementStatus.DRAFT,
        ),
        Element(
            id="COM-001",
            aspect="modules",
            element_type="component",
            title="Child Component",
            parent="MOD-001",
            status=ElementStatus.DRAFT,
        ),
        Element(
            id="COM-002",
            aspect="modules",
            element_type="component",
            title="Grandchild Component",
            parent="COM-001",
            status=ElementStatus.DRAFT,
        ),
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Installation Host",
            status=ElementStatus.DRAFT,
            attributes={
                "kind": "prod",
                "installation": True,
                "queue_url": "redis://host-001",
            },
        ),
        Element(
            id="HOST-002",
            aspect="implementation",
            element_type="host",
            title="Stand Host",
            status=ElementStatus.DRAFT,
            attributes={"kind": "stand"},
        ),
    ]


@verifies("COM-3018")
def test_storage_adapter_operations_and_callers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify model_revision, list_by_type, subtree_ids, and element_location parity
    across FilesystemStorage, GraphStorage, RemoteStorage, and DryRunStorage, plus
    StorageAdapter-based callers outside src/storage."""
    required_ops = {
        "model_revision",
        "list_by_type",
        "subtree_ids",
        "element_location",
    }
    abstract = getattr(StorageAdapter, "__abstractmethods__", frozenset())
    assert required_ops <= abstract
    for cls in (FilesystemStorage, GraphStorage, RemoteStorage, DryRunStorage):
        assert required_ops <= set(cls.__dict__)

    fs_dir = tmp_path / "fs_project"
    fs_dir.mkdir()
    fs_store = FilesystemStorage(fs_dir)

    graph_dir = tmp_path / "graph_project"
    graph_dir.mkdir()
    graph_store = GraphStorage(graph_dir, db_path=":memory:")

    dry_out = tmp_path / "dry_out"
    dry_out.mkdir()

    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    fs.mark_storage_owner(fs_dir)

    def fake_post(port: int, body: bytes, timeout: float) -> dict:
        arguments = json.loads(body)["params"]["arguments"]
        return remote.handle_storage_call(fs_dir, arguments, fs_store)

    monkeypatch.setattr(remote, "_post", fake_post)
    remote_store = RemoteStorage(fs_dir, port=1, retry_s=0)

    try:
        for elem in _seed_elements():
            fs_store.write_element(elem.model_copy(deep=True), intent="create")
            graph_store.write_element(elem.model_copy(deep=True), intent="create")

        # Register fs_store as shared storage for fs_dir so DryRunStorage reads from it.
        monkeypatch.setitem(fs._shared_storage_cache, str(fs_dir.resolve()), fs_store)
        dry_store = DryRunStorage(fs_dir, dry_out)

        # 1. list_by_type parity across all four backends
        for store in (fs_store, graph_store, remote_store, dry_store):
            assert [s.id for s in store.list_by_type("implementation", "host")] == [
                "HOST-001",
                "HOST-002",
            ]
            assert [s.id for s in store.list_by_type("modules", "component")] == [
                "COM-001",
                "COM-002",
            ]
            assert store.list_by_type("modules", "nonexistent") == []

        # 2. subtree_ids parity across all four backends
        for store in (fs_store, graph_store, remote_store, dry_store):
            assert store.subtree_ids("MOD-001") == {"MOD-001", "COM-001", "COM-002"}
            assert store.subtree_ids({"COM-001"}) == {"COM-001", "COM-002"}
            assert store.subtree_ids({"UNKNOWN-1"}) == {"UNKNOWN-1"}
            assert store.subtree_ids(set()) == set()

        # 3. element_location across all four backends
        fs_loc = fs_store.element_location("HOST-001")
        assert fs_loc is not None and Path(fs_loc).is_file()
        assert Path(fs_loc).name == "HOST-001.md"
        assert fs_store.element_location("MISSING-1") is None
        assert remote_store.element_location("HOST-001") == fs_loc
        assert remote_store.element_location("MISSING-1") is None
        assert dry_store.element_location("HOST-001") == fs_loc
        assert dry_store.element_location("MISSING-1") is None
        assert graph_store.element_location("HOST-001") is None

        # 4. model_revision changes on writes and RemoteStorage matches FilesystemStorage
        fs_rev_before = fs_store.model_revision()
        graph_rev_before = graph_store.model_revision()
        dry_rev_before = dry_store.model_revision()
        assert fs_rev_before and remote_store.model_revision() == fs_rev_before
        assert graph_rev_before and dry_rev_before

        new_child = Element(
            id="COM-003",
            aspect="modules",
            element_type="component",
            title="DryRun Child",
            parent="COM-001",
            status=ElementStatus.DRAFT,
        )
        dry_store.write_element(new_child, intent="create")
        assert dry_store.model_revision() != dry_rev_before
        assert dry_store.subtree_ids("MOD-001") == {
            "MOD-001",
            "COM-001",
            "COM-002",
            "COM-003",
        }
        dry_child_loc = dry_store.element_location("COM-003")
        assert dry_child_loc is not None and str(dry_out) in dry_child_loc
        assert [s.id for s in dry_store.list_by_type("modules", "component")] == [
            "COM-001",
            "COM-002",
            "COM-003",
        ]

        graph_store.write_element(new_child.model_copy(deep=True), intent="create")
        assert graph_store.model_revision() != graph_rev_before
        assert graph_store.subtree_ids("MOD-001") == {
            "MOD-001",
            "COM-001",
            "COM-002",
            "COM-003",
        }

        remote_store.write_element(new_child.model_copy(deep=True), intent="create")
        assert fs_store.model_revision() != fs_rev_before
        assert remote_store.model_revision() == fs_store.model_revision()
        assert remote_store.subtree_ids("MOD-001") == {
            "MOD-001",
            "COM-001",
            "COM-002",
            "COM-003",
        }

        # 5. Callers outside src/storage use StorageAdapter without globbing aspects
        def _forbid_glob(self: Path, pattern: str):
            raise AssertionError(f"unexpected Path.glob({pattern!r}) on {self}")

        monkeypatch.setattr(Path, "glob", _forbid_glob)
        assert installation_host_path(fs_dir) == Path(fs_loc)
        assert load_installation_host_facts(fs_dir) == {"queue_url": "redis://host-001"}

        # _subtree_ids uses cached_shared_storage + StorageAdapter.subtree_ids
        assert _subtree_ids(fs_dir, {"MOD-001"}) == {
            "MOD-001",
            "COM-001",
            "COM-002",
            "COM-003",
        }
        uncached_dir = tmp_path / "uncached_project"
        uncached_dir.mkdir()
        assert _subtree_ids(uncached_dir, {"MOD-001"}) == {"MOD-001"}

        # Boundary scanner confirms both callers have zero storage-boundary violations.
        for rel in (
            "src/config/layered_settings.py",
            "src/mcp/runtime_tools.py",
        ):
            src_text = (ROOT / rel).read_text(encoding="utf-8")
            assert not violations_in_source(src_text), f"{rel} still has violations"
    finally:
        graph_store.close()
