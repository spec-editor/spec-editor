"""Tests for element/changed's before_hash/after_hash/path payload (Phase 6.1b).

See ``src/storage/filesystem.py`` (write_element/delete_element) and
``src/storage/content_store.py``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.journal.reader import JournalReader
from src.storage.content_store import ContentStore
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH


@pytest.fixture
def project(tmp_path: Path) -> Path:
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "source").mkdir(exist_ok=True)
    return tmp_path


@pytest.fixture
def storage(project: Path) -> FilesystemStorage:
    return FilesystemStorage(project)


def _changed_events(project: Path) -> list[dict]:
    reader = JournalReader(project)
    return [e.payload for e in reader.iter_events(kinds=["element/changed"])]


class TestCreate:
    def test_created_has_before_hash_none_and_after_hash_set(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
            )
        )
        events = _changed_events(project)
        assert len(events) == 1
        payload = events[0]
        assert payload["action"] == "created"
        assert payload["before_hash"] is None
        assert payload["after_hash"] is not None
        assert payload["path"] == "modules/MOD-001.md"

        blobs = ContentStore(project, subdir="blobs")
        after_text = blobs.get(payload["after_hash"])
        assert after_text is not None
        assert "id: MOD-001" in after_text


class TestUpdate:
    def test_updated_before_hash_matches_prior_after_hash(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
            )
        )
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.REVIEWED,
            ),
            actor="test",
        )
        events = _changed_events(project)
        assert len(events) == 2
        created, updated = events
        assert updated["action"] == "updated"
        assert updated["before_hash"] == created["after_hash"]
        assert updated["after_hash"] != updated["before_hash"]
        assert updated["path"] == "modules/MOD-001.md"

    def test_identical_rewrite_dedups_to_the_same_blob(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Foo",
            status=ElementStatus.DRAFT,
        )
        storage.write_element(el)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
            )
        )
        events = _changed_events(project)
        created, updated = events
        assert updated["before_hash"] == created["after_hash"] == updated["after_hash"]

        blob_dir = project / "journal" / "blobs"
        assert len(list(blob_dir.rglob("*.md"))) == 1


class TestDelete:
    def test_deleted_has_after_hash_none(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
            )
        )
        storage.delete_element("MOD-001")

        events = _changed_events(project)
        created, deleted = events
        assert deleted["action"] == "deleted"
        assert deleted["after_hash"] is None
        assert deleted["before_hash"] == created["after_hash"]
        assert deleted["path"] == "modules/MOD-001.md"

        blobs = ContentStore(project, subdir="blobs")
        assert blobs.get(deleted["before_hash"]) is not None  # blob survives delete


class TestMerge:
    def test_title_dedup_merge_has_both_hashes(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Same Title",
                status=ElementStatus.DRAFT,
            )
        )
        # A second write with a *different* id but the same (aspect, title)
        # merges into MOD-001 instead of creating MOD-002 (dedupe_by_title
        # defaults to True) — see FilesystemStorage.write_element.
        storage.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Same Title",
                status=ElementStatus.DRAFT,
                content="extra body text",
            )
        )

        events = _changed_events(project)
        assert len(events) == 2
        created, merged = events
        assert merged["action"] == "merged"
        assert merged["element_id"] == "MOD-001"
        assert merged["attempted_id"] == "MOD-002"
        assert merged["before_hash"] == created["after_hash"]
        assert merged["after_hash"] is not None
        assert merged["after_hash"] != merged["before_hash"]

        blobs = ContentStore(project, subdir="blobs")
        after_text = blobs.get(merged["after_hash"])
        assert "extra body text" in after_text


class TestBackwardCompatibility:
    def test_old_style_payload_without_hashes_still_parses(self, project: Path) -> None:
        """An element/changed event written before Phase 6.1b (no hash keys
        at all) must still validate as a JournalEvent — the new fields are
        optional, never required."""
        from src.journal.writer import JournalWriter

        writer = JournalWriter(project)
        event = writer.append(
            "element/changed",
            {
                "element_id": "MOD-999",
                "action": "created",
                "aspect": "modules",
                "element_type": "module",
                "status": "draft",
            },
            elements=["MOD-999"],
        )
        assert "before_hash" not in event.payload
        assert "after_hash" not in event.payload

        reloaded = list(JournalReader(project).iter_events(kinds=["element/changed"]))
        assert len(reloaded) == 1
        assert reloaded[0].payload["element_id"] == "MOD-999"
