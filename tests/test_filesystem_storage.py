"""Tests for FilesystemStorage adapter (CA-002)."""

import os
import threading
import time
from pathlib import Path

import pytest

from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

pytestmark = pytest.mark.usefixtures("bound_project")

from src.storage.filesystem import FilesystemStorage
from src.storage.models import (
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementPathConflictError,
    ElementStatus,
    RelationshipEntry,
    content_fingerprint,
)


class TestFilesystemStorageInit:
    """Initialization and index rebuild."""

    def test_init_does_not_create_aspects_dir(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert not (tmp_path / "aspects").is_dir()

    def test_init_empty_project(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.count_all() == 0
        assert store.list_all() == []

    def test_init_loads_existing_files(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Existing",
                status=ElementStatus.DRAFT,
            )
        )

        store2 = FilesystemStorage(tmp_path)
        assert store2.count_all() == 1
        assert store2.exists("MOD-001") is True
        assert store2.read_element("MOD-001").title == "Existing"


class TestFilesystemStorageCRUD:
    """Basic create, read, update, delete operations."""

    def test_write_and_read_element(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Test Module",
            status=ElementStatus.DRAFT,
            content="Some content",
        )
        store.write_element(el)

        loaded = store.read_element("MOD-001")
        assert loaded.id == "MOD-001"
        assert loaded.title == "Test Module"
        assert loaded.content == "Some content"
        assert loaded.status == ElementStatus.DRAFT

    def test_read_missing_element_raises_keyerror(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        with pytest.raises(KeyError, match="NONEXISTENT"):
            store.read_element("NONEXISTENT")

    @verifies("WID-136", note="get_element_paths stats from any working directory.")
    def test_element_paths_resolve_for_nested_elements(self, tmp_path: Path) -> None:
        """"""
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="COM-028",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        paths = store.get_element_paths()
        assert paths["COM-028"].endswith("MOD-001/COM-028.md")
        assert os.stat(paths["COM-028"]).st_mtime > 0

    def test_write_creates_md_file(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test",
                status=ElementStatus.DRAFT,
            )
        )
        md_file = tmp_path / "aspects" / "modules" / "MOD-001.md"
        assert md_file.is_file()
        content = md_file.read_text(encoding="utf-8")
        assert "id: MOD-001" in content
        assert "aspect: modules" in content

    def test_delete_element(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="To Delete",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.exists("MOD-001") is True

        store.delete_element("MOD-001")
        assert store.exists("MOD-001") is False
        assert not (tmp_path / "aspects" / "modules" / "MOD-001.md").exists()

    def test_delete_missing_element_raises_keyerror(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        with pytest.raises(KeyError):
            store.delete_element("NONEXISTENT")

    def test_delete_removes_from_cache(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test",
                status=ElementStatus.DRAFT,
            )
        )
        store.delete_element("MOD-001")
        assert store.count_all() == 0
        assert store.list_all() == []

    def test_exists(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.exists("NONEXISTENT") is False
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.exists("MOD-001") is True

    def test_count_all(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.count_all() == 0
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="A",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.count_all() == 1
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="B",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.count_all() == 2

    def test_count_aspect(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.count_aspect("modules") == 0
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="A",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.count_aspect("modules") == 1
        assert store.count_aspect("scenarios") == 0


class TestFilesystemStorageMergeOnWrite:
    """Merge-on-write preserves existing data."""

    def test_update_preserves_relationships(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Module",
            status=ElementStatus.DRAFT,
            relationships={
                "depends_on": [RelationshipEntry(role="depends_on", target="MOD-002")],
            },
        )
        store.write_element(el)
        # Preserve existing relationships by using model_construct with None
        store.write_element(
            Element.model_construct(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.CONFIRMED,
                relationships=None,
            ),
            actor="test",
        )
        loaded = store.read_element("MOD-001")
        assert loaded.status == ElementStatus.CONFIRMED
        assert "depends_on" in loaded.relationships

    def test_update_preserves_children(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Parent",
            status=ElementStatus.DRAFT,
            children=["MOD-002"],
        )
        store.write_element(el)
        store.write_element(
            Element.model_construct(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.REVIEWED,
                children=None,
            ),
            actor="test",
        )
        loaded = store.read_element("MOD-001")
        assert loaded.children == ["MOD-002"]

    def test_update_preserves_parent(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        store.write_element(
            Element.model_construct(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.CONFIRMED,
                parent=None,
            ),
            actor="test",
        )
        loaded = store.read_element("MOD-002")
        assert loaded.parent == "MOD-001"

    def test_new_content_overrides_when_longer(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Module",
            status=ElementStatus.DRAFT,
            content="Short",
        )
        store.write_element(el)

        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
                content="Longer content that replaces",
            )
        )
        loaded = store.read_element("MOD-001")
        assert loaded.content == "Longer content that replaces"


def _mod(content: str, *, id_: str = "MOD-001", title: str = "Module"):
    """A new element to create (full fields)."""
    return Element(
        id=id_,
        aspect="modules",
        element_type="module",
        title=title,
        status=ElementStatus.DRAFT,
        content=content,
    )


def _upd(content: str, *, id_: str = "MOD-001", title: str = "Module"):
    """An update that leaves relationships/children/parent unset (None)."""
    return Element.model_construct(
        id=id_,
        aspect="modules",
        element_type="module",
        title=title,
        status=ElementStatus.DRAFT,
        content=content,
        attributes={},
        relationships=None,
        children=None,
        parent=None,
    )


@verifies("COM-793", note="intent=update replaces content with any")
class TestUpdateContentReplace:
    """
    non-empty incoming text; empty keeps the stored text; a stub guard only
    refuses (ContentShrinkRefusedError); keep-the-longer lives only on the
    create-by-title merge."""

    LONG = "A long and rich description of the module. " * 5

    def test_update_shorter_content_replaces_stored(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(_mod(self.LONG), intent="create")
        result = store.write_element(_mod("Short"), intent="update")
        assert store.read_element("MOD-001").content.strip() == "Short"
        assert "content" not in result.kept_fields

    def test_update_longer_content_replaces_stored(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(_mod("Short"), intent="create")
        store.write_element(_mod(self.LONG), intent="update")
        assert store.read_element("MOD-001").content.strip() == self.LONG.strip()

    def test_update_empty_content_keeps_stored(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(_mod(self.LONG), intent="create")
        result = store.write_element(_mod(""), intent="update")
        assert store.read_element("MOD-001").content.strip() == self.LONG.strip()
        assert "content" in result.kept_fields

    def test_update_content_shrink_refused_writes_nothing(self, tmp_path: Path) -> None:
        from src.storage.models import ContentShrinkRefusedError

        store = FilesystemStorage(tmp_path)
        store.write_element(_mod(self.LONG), intent="create")
        stored_len = len(store.read_element("MOD-001").content)
        with pytest.raises(ContentShrinkRefusedError) as exc:
            store.write_element(_mod("Stub"), intent="update", refuse_shrink=True)
        assert exc.value.stored_len == stored_len
        assert exc.value.incoming_len == len("Stub")
        assert store.read_element("MOD-001").content.strip() == self.LONG.strip()

    def test_create_title_merge_keeps_longer_content(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(_mod(self.LONG), intent="create")
        result = store.write_element(_mod("Short", id_="MOD-002"), intent="create")
        assert result.merged is True and result.element_id == "MOD-001"
        assert store.read_element("MOD-001").content.strip() == self.LONG.strip()


@verifies("COM-794", note="WriteResult names every field kept from the")
class TestWriteResultKeptFields:
    """
    stored element; empty when the write replaced everything."""

    def test_write_result_kept_fields_lists_preserved(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
                content="Stored text",
                children=["MOD-003"],
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-001")
                    ]
                },
            )
        )
        result = store.write_element(
            _upd("", id_="MOD-002", title="Child"), intent="update"
        )
        assert set(result.kept_fields) == {
            "content",
            "relationships",
            "children",
            "parent",
        }

    def test_write_result_kept_fields_empty_on_full_replace(
        self, tmp_path: Path
    ) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(_mod("Old text"), intent="create")
        result = store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
                content="New",
                relationships={},
                children=[],
            ),
            intent="update",
        )
        assert result.kept_fields == []


class TestFilesystemStorageDedup:
    """Deduplication: same title in same aspect merges."""

    def test_dedup_merge_emits_warning_and_journal_event(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # Spy on the module's structlog logger directly rather than via
        # caplog/capsys: structlog's *destination* (stdout vs. stdlib
        # logging vs. stderr) is process-global and mutable by other code
        # under test (e.g. src/cli/commands.py's _quiet_logging), so
        # asserting on a captured stream would be order-dependent across
        # the suite. Patching the bound method is destination-agnostic.
        import src.storage.filesystem as fs_module
        from src.journal.reader import JournalReader

        warnings: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            fs_module.logger,
            "warning",
            lambda event, **kw: warnings.append((event, kw)),
        )

        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Same Title",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Same Title",
                status=ElementStatus.DRAFT,
            )
        )

        assert any(event == "dedup_merged" for event, _ in warnings)

        events = list(JournalReader(tmp_path).iter_events(kinds=["element/changed"]))
        merged = [e for e in events if e.payload.get("action") == "merged"]
        assert len(merged) == 1
        assert merged[0].payload["element_id"] == "MOD-001"
        assert merged[0].payload["attempted_id"] == "MOD-002"
        assert merged[0].elements == ["MOD-001"]

    def test_dedup_merges_by_title(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el1 = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Same Title",
            status=ElementStatus.DRAFT,
            content="First version",
        )
        store.write_element(el1)

        el2 = Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Same Title",
            status=ElementStatus.DRAFT,
            content="Second version (longer content)",
        )
        store.write_element(el2)

        assert store.exists("MOD-001") is True
        assert store.exists("MOD-002") is False
        loaded = store.read_element("MOD-001")
        assert loaded.content == "Second version (longer content)"

    def test_dedup_merges_relationships(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el1 = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Same Title",
            status=ElementStatus.DRAFT,
            relationships={
                "depends_on": [RelationshipEntry(role="depends_on", target="LIB-001")],
            },
        )
        store.write_element(el1)

        el2 = Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Same Title",
            status=ElementStatus.DRAFT,
            relationships={
                "depends_on": [RelationshipEntry(role="depends_on", target="LIB-002")],
            },
        )
        store.write_element(el2)

        loaded = store.read_element("MOD-001")
        targets = {r.target for r in loaded.relationships["depends_on"]}
        assert targets == {"LIB-001", "LIB-002"}

    def test_dedup_merges_children(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el1 = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Same Title",
            status=ElementStatus.DRAFT,
            children=["CHILD-001"],
        )
        store.write_element(el1)

        el2 = Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Same Title",
            status=ElementStatus.DRAFT,
            children=["CHILD-002"],
        )
        store.write_element(el2)

        loaded = store.read_element("MOD-001")
        assert "CHILD-001" in loaded.children
        assert "CHILD-002" in loaded.children

    def test_dedup_case_insensitive(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el1 = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Same Title",
            status=ElementStatus.DRAFT,
        )
        store.write_element(el1)

        el2 = Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="same title",
            status=ElementStatus.DRAFT,
        )
        store.write_element(el2)

        assert store.exists("MOD-001") is True
        assert store.exists("MOD-002") is False

    def test_dedup_different_aspect_no_merge(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Same Title",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="UC-001",
                aspect="user_scenarios",
                element_type="use_case",
                title="Same Title",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.exists("MOD-001") is True
        assert store.exists("UC-001") is True

    def test_dedupe_by_title_false_creates_second_element(self, tmp_path: Path) -> None:
        """System-created elements with their own unique ids (deployments,
        incidents, ...) must not be silently merged away on a title
        collision — dedupe_by_title=False creates both as separate
        elements on disk."""
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="DEP-001",
                aspect="implementation",
                element_type="deployment",
                title="Same Title",
                status=ElementStatus.REVIEWED,
            ),
            dedupe_by_title=False,
        )
        store.write_element(
            Element(
                id="DEP-002",
                aspect="implementation",
                element_type="deployment",
                title="Same Title",
                status=ElementStatus.REVIEWED,
            ),
            dedupe_by_title=False,
        )

        assert store.exists("DEP-001") is True
        assert store.exists("DEP-002") is True
        assert len(store.list_all()) == 2

    def test_dedupe_by_title_false_still_updates_existing_id(
        self, tmp_path: Path
    ) -> None:
        """dedupe_by_title only affects the title-collision merge for a NEW
        id — an update to an EXISTING id still updates in place either way."""
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="DEP-001",
                aspect="implementation",
                element_type="deployment",
                title="Same Title",
                status=ElementStatus.REVIEWED,
                content="first",
            ),
            dedupe_by_title=False,
        )
        store.write_element(
            Element(
                id="DEP-001",
                aspect="implementation",
                element_type="deployment",
                title="Same Title",
                status=ElementStatus.CONFIRMED,
                content="second",
            ),
            dedupe_by_title=False,
            actor="test",
        )

        assert len(store.list_all()) == 1
        assert store.read_element("DEP-001").content == "second"


class TestFilesystemStorageListAndSearch:
    """List and search operations."""

    def test_list_all(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="A",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="UC-001",
                aspect="user_scenarios",
                element_type="use_case",
                title="B",
                status=ElementStatus.DRAFT,
            )
        )
        all_els = store.list_all()
        assert len(all_els) == 2
        ids = {e.id for e in all_els}
        assert ids == {"MOD-001", "UC-001"}

    def test_list_all_offset_limit(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        for i in range(5):
            store.write_element(
                Element(
                    id=f"EL-{i:03d}",
                    aspect="modules",
                    element_type="module",
                    title=f"Element {i}",
                    status=ElementStatus.DRAFT,
                )
            )
        assert len(store.list_all(offset=2)) == 3
        assert len(store.list_all(limit=2)) == 2
        assert len(store.list_all(offset=1, limit=2)) == 2

    def test_list_aspect(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="M1",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="UC-001",
                aspect="user_scenarios",
                element_type="use_case",
                title="UC1",
                status=ElementStatus.DRAFT,
            )
        )
        modules = store.list_aspect("modules")
        assert len(modules) == 1
        assert modules[0].id == "MOD-001"

    def test_list_aspect_unknown(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.list_aspect("nonexistent") == []

    def test_list_aspect_offset_limit(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        for i in range(5):
            store.write_element(
                Element(
                    id=f"MOD-{i:03d}",
                    aspect="modules",
                    element_type="module",
                    title=f"M{i}",
                    status=ElementStatus.DRAFT,
                )
            )
        assert len(store.list_aspect("modules", offset=2)) == 3

    def test_list_aspect_returns_summaries(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test",
                status=ElementStatus.DRAFT,
                content="Should not be in summary",
            )
        )
        modules = store.list_aspect("modules")
        assert len(modules) == 1
        assert not hasattr(modules[0], "content") or modules[0].content is None

    def test_search_by_id(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
            )
        )
        results = store.search("MOD-001")
        assert len(results) == 1
        assert results[0].id == "MOD-001"

    def test_search_by_title(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Important Module",
                status=ElementStatus.DRAFT,
            )
        )
        results = store.search("Important")
        assert len(results) == 1

    def test_search_by_content(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
                content="This is a special searchable text",
            )
        )
        results = store.search("special searchable")
        assert len(results) == 1

    def test_search_case_insensitive(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module X",
                status=ElementStatus.DRAFT,
            )
        )
        results = store.search("module x")
        assert len(results) == 1

    def test_search_no_match(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.search("zzzznothing") == []

    def test_search_empty_query(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.search("") == []

    def test_search_offset_limit(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        for i in range(5):
            store.write_element(
                Element(
                    id=f"MOD-{i:03d}",
                    aspect="modules",
                    element_type="module",
                    title=f"Module {i}",
                    status=ElementStatus.DRAFT,
                )
            )
        results = store.search("Module", offset=2)
        assert len(results) == 3
        results = store.search("Module", limit=2)
        assert len(results) == 2


class TestFilesystemStorageRelationships:
    """Relationship traversal and validation."""

    def test_find_related_parent(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        related = store.find_related("MOD-002")
        assert any(r.id == "MOD-001" for r in related)

    def test_find_related_children(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        related = store.find_related("MOD-001")
        assert any(r.id == "MOD-002" for r in related)

    def test_find_related_relationships(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Source",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Target",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-003",
                aspect="modules",
                element_type="module",
                title="Linker",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-001")
                    ],
                },
            )
        )
        related = store.find_related("MOD-003")
        assert any(r.id == "MOD-001" for r in related)

    def test_find_related_missing_element(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.find_related("NONEXISTENT") == []

    def test_find_related_derived_from(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="SRC-001",
                aspect="sources",
                element_type="source",
                title="Source Req",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Derived",
                status=ElementStatus.DRAFT,
                derived_from=["SRC-001"],
            )
        )
        related = store.find_related("MOD-001")
        assert any(r.id == "SRC-001" for r in related)

    def test_find_related_covered_by(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="TC-001",
                aspect="implementation",
                element_type="test_case",
                title="Test",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Covered",
                status=ElementStatus.DRAFT,
                covered_by=["TC-001"],
            )
        )
        related = store.find_related("MOD-001")
        assert any(r.id == "TC-001" for r in related)

    def test_find_related_broken_link_skipped(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MISSING-ID")
                    ],
                },
            )
        )
        related = store.find_related("MOD-001")
        assert all(r.id != "MISSING-ID" for r in related)


class TestFilesystemStorageFindRelatedFacade:
    """COM-568: find_related is a facade over the graph index — reading
    relationships gives the same result whether backed by the graph index
    or (when it is unavailable) the file-derived fallback."""

    def _build_store(self, tmp_path: Path) -> FilesystemStorage:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-003")
                    ],
                },
            )
        )
        store.write_element(
            Element(
                id="MOD-003",
                aspect="modules",
                element_type="module",
                title="Dependency",
                status=ElementStatus.DRAFT,
            )
        )
        return store

    def test_find_related_follows_links(self, tmp_path: Path) -> None:
        store = self._build_store(tmp_path)

        assert {r.id for r in store.find_related("MOD-002")} == {"MOD-001", "MOD-003"}


class TestFilesystemStorageParentSync:
    """Parent-child synchronization."""

    def test_write_adds_child_to_parent(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        parent = store.read_element("MOD-001")
        assert "MOD-002" in parent.children

    def test_delete_removes_child_from_parent(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        store.delete_element("MOD-002")
        parent = store.read_element("MOD-001")
        assert "MOD-002" not in parent.children

    def test_reparent_updates_both_parents(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent A",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Parent B",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-003",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        store.write_element(
            Element(
                id="MOD-003",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-002",
            )
        )
        parent_a = store.read_element("MOD-001")
        assert "MOD-003" not in parent_a.children
        parent_b = store.read_element("MOD-002")
        assert "MOD-003" in parent_b.children


class TestFilesystemStorageCycleDetection:
    """Cycle detection in parent chain."""

    def test_direct_self_cycle_raises(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test",
                status=ElementStatus.DRAFT,
            )
        )
        with pytest.raises(ValueError, match="self"):
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Test",
                    status=ElementStatus.DRAFT,
                    parent="MOD-001",
                )
            )

    def test_indirect_cycle_raises(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="A",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="B",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        with pytest.raises(ValueError, match="cycle"):
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="A",
                    status=ElementStatus.DRAFT,
                    parent="MOD-002",
                )
            )

    def test_no_cycle_for_valid_parent(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Child",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        store.write_element(
            Element(
                id="MOD-003",
                aspect="modules",
                element_type="module",
                title="Grandchild",
                status=ElementStatus.DRAFT,
                parent="MOD-002",
            )
        )
        assert store.read_element("MOD-003").parent == "MOD-002"


class TestFilesystemStorageReferenceValidation:
    """Reference validation for relationships, parent, etc."""

    def test_strict_refs_raises_on_broken_parent(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Module",
            status=ElementStatus.DRAFT,
            parent="MISSING-PARENT",
        )
        with pytest.raises(ValueError, match="MISSING-PARENT"):
            store.write_element(el, strict_refs=True)

    def test_strict_refs_raises_on_broken_relationship(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Module",
            status=ElementStatus.DRAFT,
            relationships={
                "depends_on": [RelationshipEntry(role="depends_on", target="MISSING")],
            },
        )
        with pytest.raises(ValueError, match="MISSING"):
            store.write_element(el, strict_refs=True)

    def test_non_strict_refs_does_not_raise(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Module",
            status=ElementStatus.DRAFT,
            parent="MISSING-PARENT",
        )
        store.write_element(el, strict_refs=False)
        assert store.exists("MOD-001") is True


class TestFilesystemStorageDuplicateID:
    """Duplicate ID detection."""

    def test_update_same_id_no_error(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Original",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Updated",
                status=ElementStatus.CONFIRMED,
            ),
            actor="test",
        )
        assert store.read_element("MOD-001").title == "Updated"

    @verifies("COM-447")
    def test_create_element_under_occupied_id_raises_typed_error(
        self, tmp_path: Path
    ) -> None:
        """"""
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Original",
                status=ElementStatus.DRAFT,
            )
        )
        with pytest.raises(ElementIdConflictError):
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Different title, new element",
                    status=ElementStatus.DRAFT,
                ),
                intent="create",
            )
        # Rejected — no second file, existing element untouched.
        assert store.read_element("MOD-001").title == "Original"

    @verifies("COM-447")
    def test_create_element_under_occupied_id_rejected_even_under_other_parent(
        self, tmp_path: Path
    ) -> None:
        """Occupancy is checked against the id index, not by comparing file
        paths — a taken id is rejected even when the new element's
        canonical path would land under a different parent.


        """
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="PARENT-A",
                aspect="modules",
                element_type="module",
                title="Parent A",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="PARENT-B",
                aspect="modules",
                element_type="module",
                title="Parent B",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Existing child",
                status=ElementStatus.DRAFT,
                parent="PARENT-A",
            )
        )
        with pytest.raises(ElementIdConflictError):
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Conflicting child under a different parent",
                    status=ElementStatus.DRAFT,
                    parent="PARENT-B",
                ),
                intent="create",
            )
        assert store.read_element("MOD-001").parent == "PARENT-A"

    @verifies("COM-447")
    def test_occupied_id_two_storage_instances_stale_index_refused(
        self, bound_project, tmp_path: Path
    ) -> None:
        """An instance whose index was built before another instance created
        the element is refused when creating under that id: no second file,
        earlier content untouched.


        """
        store_a = FilesystemStorage(tmp_path)
        store_b = FilesystemStorage(tmp_path)  # index built before A writes
        store_a.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="First",
                status=ElementStatus.DRAFT,
            ),
            intent="create",
        )
        with pytest.raises(ElementIdConflictError):
            store_b.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Second",
                    status=ElementStatus.DRAFT,
                ),
                intent="create",
            )
        assert len(list(tmp_path.rglob("MOD-001*.md"))) == 1
        store_a.refresh_if_changed()
        assert store_a.read_element("MOD-001").title == "First"


class TestFilesystemStorageAllocateId:
    """Storage-assigned ids (id_prefix) — single issuance point, COM-446."""

    def test_write_element_with_id_prefix_assigns_id(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(
            id="",
            aspect="sources",
            element_type="source",
            title="Captured",
            status=ElementStatus.DRAFT,
        )
        store.write_element(el, id_prefix="SRC")
        assert el.id == "SRC-001"
        assert store.exists("SRC-001")

        el2 = Element(
            id="",
            aspect="sources",
            element_type="source",
            title="Captured again",
            status=ElementStatus.DRAFT,
        )
        store.write_element(el2, id_prefix="SRC")
        assert el2.id == "SRC-002"

    @verifies("COM-446")
    def test_element_id_allocation_concurrent_creation_gets_distinct_ids(
        self, tmp_path: Path
    ) -> None:
        """Two creations racing under id_prefix never collide."""
        import threading

        store = FilesystemStorage(tmp_path)
        n = 8
        results: list[str] = []
        barrier = threading.Barrier(n)

        def create(i: int) -> None:
            barrier.wait()
            el = Element(
                id="",
                aspect="sources",
                element_type="source",
                title=f"Concurrent {i}",
                status=ElementStatus.DRAFT,
            )
            store.write_element(el, id_prefix="SRC")
            results.append(el.id)

        threads = [threading.Thread(target=create, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(results) == n
        assert len(set(results)) == n, f"duplicate ids assigned: {results}"
        assert store.count_all() == n

    @verifies("COM-446")
    def test_id_allocation_two_storage_instances_get_distinct_ids(
        self, tmp_path: Path
    ) -> None:
        """Two separate ``FilesystemStorage`` instances on the same project —
        each with its own in-memory index built at construction time, as
        two analysis-manager task runs would have — never issue the same
        id when creating concurrently.


        """
        import threading

        store_a = FilesystemStorage(tmp_path)
        store_b = FilesystemStorage(tmp_path)
        results: list[str] = []
        barrier = threading.Barrier(2)

        def create(store: FilesystemStorage, i: int) -> None:
            barrier.wait()
            el = Element(
                id="",
                aspect="sources",
                element_type="source",
                title=f"Instance {i}",
                status=ElementStatus.DRAFT,
            )
            store.write_element(el, id_prefix="SRC")
            results.append(el.id)

        t1 = threading.Thread(target=create, args=(store_a, 1))
        t2 = threading.Thread(target=create, args=(store_b, 2))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert len(set(results)) == 2, f"duplicate ids assigned: {results}"
        store_a.refresh_if_changed()
        assert store_a.count_all() == 2

    @verifies("COM-446")
    def test_id_allocation_aspect_counter_is_per_prefix_and_caller_does_not_count(
        self, tmp_path: Path
    ) -> None:
        """``allocate_id`` hands back the next number for the named prefix
        from a single counter per aspect -- the caller never computes it --
        and two concurrent calls for the same prefix never collide.


        """
        import threading

        store = FilesystemStorage(tmp_path)
        assert store.allocate_id("SRC") == "SRC-001"
        assert store.allocate_id("SRC") == "SRC-002"
        # A different aspect's prefix has its own counter, unaffected by SRC.
        assert store.allocate_id("MOD") == "MOD-001"
        assert store.allocate_id("SRC") == "SRC-003"

        results: list[str] = []
        barrier = threading.Barrier(4)

        def call() -> None:
            barrier.wait()
            results.append(store.allocate_id("COM"))

        threads = [threading.Thread(target=call) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(set(results)) == 4, f"duplicate ids assigned: {results}"


class TestFilesystemStorageGetElementPath:
    """get_element_path functionality."""

    def test_get_element_path_returns_path(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test",
                status=ElementStatus.DRAFT,
            )
        )
        path = store.get_element_path("MOD-001")
        assert path is not None
        assert "modules" in path
        assert "MOD-001" in path

    def test_get_element_path_missing_returns_none(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        assert store.get_element_path("NONEXISTENT") is None


@verifies("COM-409", "COM-410")
class TestFilesystemStorageSubdirs:
    """Element files are nested under their parent's folder (COM-409/COM-410)."""

    @staticmethod
    def _parent_and_child(store: FilesystemStorage) -> None:
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="COM-711",
                aspect="modules",
                element_type="component",
                title="Child",
                parent="MOD-001",
                status=ElementStatus.DRAFT,
            )
        )

    def test_element_path_nested_under_parent(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        self._parent_and_child(store)
        nested = tmp_path / "aspects" / "modules" / "MOD-001" / "COM-711.md"
        assert nested.is_file()
        assert not (tmp_path / "aspects" / "modules" / "COM-711.md").exists()

    def test_nested_parent_chain_path_rewritten_in_place(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        self._parent_and_child(store)
        store.write_element(
            Element(
                id="COM-711",
                aspect="modules",
                element_type="component",
                title="Child v2",
                parent="MOD-001",
                status=ElementStatus.DRAFT,
            )
        )
        files = list((tmp_path / "aspects").rglob("COM-711.md"))
        assert files == [tmp_path / "aspects" / "modules" / "MOD-001" / "COM-711.md"]
        assert "Child v2" in files[0].read_text(encoding="utf-8")

    def test_existing_element_in_parent_folder_rewritten_in_place(
        self, tmp_path: Path
    ) -> None:
        """Regression for the 2026-09-28 incident: a model already stored by
        parent folders (aspects/modules/MOD-001/COM-172.md) accepts a write of
        that element into its existing file, with no refusal and no second copy.
        """
        nested = tmp_path / "aspects" / "modules" / "MOD-001" / "COM-172.md"
        nested.parent.mkdir(parents=True)
        nested.write_text(
            "---\nid: COM-172\naspect: modules\nelement_type: component\n"
            "title: Before\nstatus: draft\nparent: MOD-001\n---\n",
            encoding="utf-8",
        )
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="COM-172",
                aspect="modules",
                element_type="component",
                title="After",
                parent="MOD-001",
                status=ElementStatus.DRAFT,
            )
        )
        assert list((tmp_path / "aspects").rglob("COM-172.md")) == [nested]
        assert "After" in nested.read_text(encoding="utf-8")
        store._rebuild_index()
        assert [eid for eid in store._index if eid == "COM-172"] == ["COM-172"]
        assert store.read_element("COM-172").title == "After"

    def test_write_element_idempotent_single_file(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        self._parent_and_child(store)
        for i in range(3):
            store.write_element(
                Element(
                    id="COM-711",
                    aspect="modules",
                    element_type="component",
                    title=f"Child v{i}",
                    parent="MOD-001",
                    status=ElementStatus.DRAFT,
                )
            )
        files = list((tmp_path / "aspects").rglob("*.md"))
        assert len(files) == 2
        assert list((tmp_path / "aspects").rglob("COM-711.md")) == [
            tmp_path / "aspects" / "modules" / "MOD-001" / "COM-711.md"
        ]
        store._rebuild_index()
        assert store.count_all() == 2

    @verifies("COM-2131")
    def test_nested_parent_chain_path_parent_change_moves_subtree(
        self, tmp_path: Path
    ) -> None:
        """"""
        self.test_nested_parent_chain_path_parent_change_moves_file_and_subtree(
            tmp_path
        )

    @verifies("COM-409")
    def test_nested_parent_chain_path_parent_change_moves_file_and_subtree(
        self, tmp_path: Path
    ) -> None:
        """"""
        store = FilesystemStorage(tmp_path)
        self._parent_and_child(store)
        store.write_element(
            Element(
                id="COM-712",
                aspect="modules",
                element_type="component",
                title="Grandchild",
                parent="COM-711",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="New parent",
                status=ElementStatus.DRAFT,
            )
        )
        modules = tmp_path / "aspects" / "modules"
        assert (modules / "MOD-001" / "COM-711" / "COM-712.md").is_file()
        store.write_element(
            Element(
                id="COM-711",
                aspect="modules",
                element_type="component",
                title="Child",
                parent="MOD-002",
                status=ElementStatus.DRAFT,
            )
        )
        assert list(modules.rglob("COM-711.md")) == [modules / "MOD-002" / "COM-711.md"]
        assert list(modules.rglob("COM-712.md")) == [
            modules / "MOD-002" / "COM-711" / "COM-712.md"
        ]
        assert store.get_element_path("COM-712") == (
            "modules/MOD-002/COM-711/COM-712.md"
        )

    @verifies("COM-409")
    def test_element_path_nested_under_parent_chain_widget(
        self, tmp_path: Path
    ) -> None:
        """WID-009 under SEC-001/SCR-008 lies at aspects/user_interface/SEC-001/SCR-008/WID-009.md."""
        store = FilesystemStorage(tmp_path)
        for eid, etype, parent in (
            ("SEC-001", "section", None),
            ("SCR-008", "screen", "SEC-001"),
            ("WID-009", "widget", "SCR-008"),
        ):
            store.write_element(
                Element(
                    id=eid,
                    aspect="user_interface",
                    element_type=etype,
                    title=eid,
                    parent=parent,
                    status=ElementStatus.DRAFT,
                )
            )
        ui = tmp_path / "aspects" / "user_interface"
        assert (ui / "SEC-001" / "SCR-008" / "WID-009.md").is_file()
        assert list((tmp_path / "aspects").rglob("WID-009.md")) == [
            ui / "SEC-001" / "SCR-008" / "WID-009.md"
        ]

    def test_element_without_parent_in_aspect_root(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Standalone",
                status=ElementStatus.DRAFT,
            )
        )
        md_file = tmp_path / "aspects" / "modules" / "MOD-001.md"
        assert md_file.is_file()


@verifies("COM-410", "COM-2131")
class TestElementParentMove:
    """Exercise parent moves through the real filesystem and run journal."""

    @staticmethod
    def _tree(tmp_path: Path) -> FilesystemStorage:
        store = FilesystemStorage(tmp_path)
        for eid, parent in [
            ("MOD-001", None),
            ("MOD-003", None),
            ("MOD-002", "MOD-003"),
            ("COM-711", "MOD-001"),
            ("COM-712", "COM-711"),
            ("COM-713", "COM-712"),
        ]:
            store.write_element(
                Element(
                    id=eid,
                    aspect="modules",
                    element_type="module",
                    title=eid,
                    parent=parent,
                    content=f"Body of {eid}",
                )
            )
        return store

    @pytest.mark.parametrize("misplaced", [False, True])
    @verifies("COM-2131")
    def test_parent_move_replaces_parents_first_and_journals_each_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, misplaced: bool
    ) -> None:
        """"""
        from src.journal.store import load_events
        from src.storage import filesystem

        filesystem.flush_path_conflicts()
        store = self._tree(tmp_path)
        aspects = tmp_path / "aspects"
        old = aspects / store._index["COM-711"]
        if misplaced:
            stray = aspects / "non_functional" / "legacy" / "nested" / old.name
            stray.parent.mkdir(parents=True)
            os.replace(old, stray)
            os.replace(old.with_suffix(""), stray.with_suffix(""))
            old = stray
            store._rebuild_index()

        ids = ["COM-711", "COM-712", "COM-713"]
        sources = [aspects / store._index[eid] for eid in ids]
        bodies = [store.read_element(eid).content for eid in ids]
        element = store.read_element("COM-711")
        element.parent = "MOD-002"
        element.content = "Updated while moving"
        target = store._make_path(element)
        destinations = [
            target,
            target.with_suffix("") / "COM-712.md",
            target.with_suffix("") / "COM-712" / "COM-713.md",
        ]
        replacements = []
        replace = os.replace

        def record_replace(src, dst):
            if Path(src) in sources:
                replacements.append((Path(src), Path(dst)))
            return replace(src, dst)

        before_move = {e.seq for e in load_events(tmp_path)}
        monkeypatch.setattr(filesystem.os, "replace", record_replace)
        result = store.write_element(element, intent="update", run_id="run-move")
        filesystem.flush_path_conflicts()

        assert result.element_id == element.id
        assert replacements == list(zip(sources, destinations))
        assert not old.parent.exists()
        assert not old.with_suffix("").exists()
        assert all(not path.exists() for path in sources)
        assert all(path.is_file() for path in destinations)
        assert store.read_element("COM-711").content == "Updated while moving"
        for eid, body in zip(ids[1:], bodies[1:]):
            assert store.read_element(eid).content == body
        assert "COM-711" not in store.read_element("MOD-001").children
        assert "COM-711" in store.read_element("MOD-002").children
        # Only this move's own events: the start-of-test flush can journal a
        # conflict another test left pending in the module-level fold buffer.
        events = [
            e
            for e in load_events(
                tmp_path,
                kinds=[
                    "element/moved",
                    "element/path_conflict",
                    "element/path_conflict_incident",
                ],
            )
            if e.seq not in before_move
        ]
        assert [e.kind for e in events] == ["element/moved"] * 3
        assert [e.payload["element_id"] for e in events] == ids
        assert [(e.payload["from_path"], e.payload["to_path"]) for e in events] == [
            (str(src.relative_to(aspects)), str(dst.relative_to(aspects)))
            for src, dst in zip(sources, destinations)
        ]
        assert events[0].payload["old_parent"] == "MOD-001"
        assert events[0].payload["new_parent"] == "MOD-002"
        store._rebuild_index()
        assert store.count_all() == 6
        assert not store._duplicate_paths
        assert [aspects / store._index[eid] for eid in ids] == destinations

    @pytest.mark.parametrize("occupied", ["element", "descendant"])
    @verifies("COM-2131")
    def test_parent_move_occupied_target_changes_nothing(
        self, tmp_path: Path, occupied: str
    ) -> None:
        """"""
        from src.journal.store import load_events
        from src.storage import filesystem

        filesystem.flush_path_conflicts()
        store = self._tree(tmp_path)
        element = store.read_element("COM-711")
        element.parent = "MOD-002"
        element.content = "Must not be written"
        target = store._make_path(element)
        blocker = (
            target if occupied == "element" else target.with_suffix("") / "COM-712.md"
        )
        blocker.parent.mkdir(parents=True, exist_ok=True)
        blocker.write_text("Reserved target\n", encoding="utf-8")
        store.refresh_if_changed()
        before_index = dict(store._index)
        aspects = tmp_path / "aspects"

        def snapshot():
            return {
                p: (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in aspects.rglob("*")
            }

        before = snapshot()
        with pytest.raises(ElementPathConflictError) as exc:
            store.write_element(element, intent="update", run_id="run-move-conflict")
        filesystem.flush_path_conflicts()

        assert str(blocker) in exc.value.paths
        assert snapshot() == before
        assert dict(store._index) == before_index
        assert store.read_element("COM-711").parent == "MOD-001"
        events = load_events(
            tmp_path,
            kinds=[
                "element/moved",
                "element/path_conflict",
                "element/path_conflict_incident",
            ],
        )
        assert any(e.kind == "element/path_conflict_incident" for e in events)
        incident = next(e for e in events if e.kind == "element/path_conflict_incident")
        assert str(blocker) in incident.payload["paths"]

    @verifies("COM-410")
    def test_omitted_parent_at_make_path_emits_no_conflict(
        self, tmp_path: Path
    ) -> None:
        """"""
        from src.journal.store import load_events
        from src.storage import filesystem

        filesystem.flush_path_conflicts()
        store = self._tree(tmp_path)
        old_path = store._index["COM-711"]
        store.write_element(
            Element.model_construct(
                id="COM-711",
                aspect="modules",
                element_type="module",
                title="Updated",
                parent=None,
                children=None,
            ),
            intent="update",
            run_id="run-omitted-parent",
        )
        filesystem.flush_path_conflicts()

        assert store._index["COM-711"] == old_path
        assert store.read_element("COM-711").parent == "MOD-001"
        assert (
            load_events(
                tmp_path,
                kinds=[
                    "element/moved",
                    "element/path_conflict",
                    "element/path_conflict_incident",
                ],
            )
            == []
        )


@verifies("COM-409")
class TestFilesystemStorageIdempotentWrite:
    """Re-writing the same element overwrites the same file."""

    def test_rewrite_does_not_increase_file_count(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        for _ in range(3):
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Parent",
                    status=ElementStatus.DRAFT,
                )
            )
        md_files = list((tmp_path / "aspects").rglob("MOD-001.md"))
        assert len(md_files) == 1

    def test_rebuilt_index_has_one_entry_per_id(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        for _ in range(3):
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Parent",
                    status=ElementStatus.DRAFT,
                )
            )
        store._rebuild_index()
        assert store.count_all() == 1
        assert len([eid for eid in store._index if eid == "MOD-001"]) == 1


class TestFilesystemStoragePathConflict:
    """Pre-migration rule (COM-409): a single existing off-place file IS the
    element's place — the write updates it in place instead of being
    refused.
    """

    def test_write_updates_single_off_place_file_in_place(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        stray_dir = tmp_path / "aspects" / "modules" / "MOD-999"
        stray_dir.mkdir(parents=True)
        stray_file = stray_dir / "MOD-001.md"
        stray_file.write_text(
            "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
            "title: Stray\nstatus: draft\n---\n",
            encoding="utf-8",
        )
        store._rebuild_index()

        canonical_file = tmp_path / "aspects" / "modules" / "MOD-001.md"
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Updated",
                status=ElementStatus.DRAFT,
            )
        )

        assert stray_file.is_file()
        assert not canonical_file.exists()
        assert store.read_element("MOD-001").title == "Updated"


class TestFilesystemStorageCleanup:
    """Cleanup of empty directories after delete."""

    def test_delete_cleans_empty_dir_left_by_stray_layout(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="MOD-001-C1",
                aspect="modules",
                element_type="component",
                title="Component",
                status=ElementStatus.DRAFT,
                parent="MOD-001",
            )
        )
        md_file = tmp_path / "aspects" / "modules" / "MOD-001" / "MOD-001-C1.md"
        assert md_file.is_file()
        store.delete_element("MOD-001-C1")
        assert not md_file.exists()


class TestFilesystemStorageEdgeCases:
    """Edge cases and error handling."""

    def test_write_empty_title(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.exists("MOD-001") is True

    def test_write_minimal_element(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        el = Element(id="X-001", aspect="test", element_type="test", title="Minimal")
        store.write_element(el)
        loaded = store.read_element("X-001")
        assert loaded.id == "X-001"
        assert loaded.status == ElementStatus.DRAFT
        assert loaded.children == []
        assert loaded.relationships == {}

    def test_write_and_read_multiple_aspects(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="UC-001",
                aspect="user_scenarios",
                element_type="use_case",
                title="Use Case",
                status=ElementStatus.DRAFT,
            )
        )
        store.write_element(
            Element(
                id="ENT-001",
                aspect="data_entities",
                element_type="entity",
                title="Entity",
                status=ElementStatus.DRAFT,
            )
        )
        assert store.count_all() == 3
        assert store.count_aspect("modules") == 1
        assert store.count_aspect("user_scenarios") == 1
        assert store.count_aspect("data_entities") == 1

    def test_different_project_paths_isolated(self, tmp_path: Path) -> None:
        p1 = tmp_path / "proj1"
        p2 = tmp_path / "proj2"
        s1 = FilesystemStorage(p1)
        s2 = FilesystemStorage(p2)

        s1.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Project 1",
                status=ElementStatus.DRAFT,
            )
        )
        s2.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Project 2",
                status=ElementStatus.DRAFT,
            )
        )

        assert s1.read_element("MOD-001").title == "Project 1"
        assert s2.read_element("MOD-001").title == "Project 2"

    def test_rebuild_index_after_external_write(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Original",
                status=ElementStatus.DRAFT,
            )
        )

        store2 = FilesystemStorage(tmp_path)
        assert store2.exists("MOD-001") is True
        assert store2.read_element("MOD-001").title == "Original"

    def test_write_with_tags(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Tagged",
                status=ElementStatus.DRAFT,
                tags=["important", "security"],
            )
        )
        loaded = store.read_element("MOD-001")
        assert "important" in loaded.tags
        assert "security" in loaded.tags

    def test_roundtrip_provenance(self, tmp_path: Path) -> None:
        from src.storage.models import Provenance

        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="With Provenance",
                status=ElementStatus.DRAFT,
                provenance=Provenance(source="doc.txt", confidence=0.85),
            )
        )
        loaded = store.read_element("MOD-001")
        assert loaded.provenance is not None
        assert loaded.provenance.source == "doc.txt"
        assert loaded.provenance.confidence == 0.85

    @verifies("COM-3260")
    def test_roundtrip_and_merge_origin_provenance(self, tmp_path: Path) -> None:
        from src.storage.models import Provenance, merge_provenance
        from src.storage.parser import parse_md_text

        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="SRC-001",
                aspect="sources",
                element_type="source",
                title="Bridged Release Import",
                status=ElementStatus.DRAFT,
                provenance=Provenance(
                    source="sample-prod:REL-2.3.0",
                    origin_project="sample-prod",
                    origin_event="REL-2.3.0",
                    confidence=0.9,
                ),
                attributes={"author_kind": "import"},
                content="Imported release event",
            )
        )

        md_path = tmp_path / "aspects" / "sources" / "SRC-001.md"
        raw_md = md_path.read_text(encoding="utf-8")
        assert "origin_project: sample-prod" in raw_md
        assert "origin_event: REL-2.3.0" in raw_md

        reloaded_store = FilesystemStorage(tmp_path)
        loaded = reloaded_store.read_element("SRC-001")
        assert loaded.provenance is not None
        assert loaded.provenance.origin_project == "sample-prod"
        assert loaded.provenance.origin_event == "REL-2.3.0"
        assert loaded.provenance.source == "sample-prod:REL-2.3.0"

        # Empty origin fields stay absent from serialized frontmatter and YAML nulls normalize to "".
        store.write_element(
            Element(
                id="MOD-010",
                aspect="modules",
                element_type="module",
                title="Plain Provenance",
                status=ElementStatus.DRAFT,
                provenance=Provenance(source="doc.txt"),
            )
        )
        plain_md = (tmp_path / "aspects" / "modules" / "MOD-010.md").read_text(
            encoding="utf-8"
        )
        assert "origin_project" not in plain_md
        assert "origin_event" not in plain_md

        parsed_null = parse_md_text(
            "---\n"
            "aspect: sources\n"
            "element_type: source\n"
            "id: SRC-002\n"
            "title: Null Origin\n"
            "status: draft\n"
            "provenance:\n"
            "  source: sample:evt\n"
            "  origin_project: null\n"
            "  origin_event: null\n"
            "---\n"
            "Body\n"
        )
        assert parsed_null.provenance is not None
        assert parsed_null.provenance.origin_project == ""
        assert parsed_null.provenance.origin_event == ""

        # merge_provenance preserves origin_project and origin_event from existing or incoming.
        merged_from_existing = merge_provenance(
            loaded.provenance,
            Provenance(source="notes/extra.md", confidence=0.95),
        )
        assert merged_from_existing is not None
        assert merged_from_existing.origin_project == "sample-prod"
        assert merged_from_existing.origin_event == "REL-2.3.0"
        assert merged_from_existing.confidence == 0.95

        merged_from_incoming = merge_provenance(
            Provenance(source="notes/base.md", confidence=0.7),
            Provenance(
                source="sample-ops:CVE-2026-0001",
                origin_project="sample-ops",
                origin_event="CVE-2026-0001",
                confidence=1.0,
            ),
        )
        assert merged_from_incoming is not None
        assert merged_from_incoming.origin_project == "sample-ops"
        assert merged_from_incoming.origin_event == "CVE-2026-0001"

        # Update write on storage preserves existing origin provenance when incoming omits it.
        reloaded_store.write_element(
            Element(
                id="SRC-001",
                aspect="sources",
                element_type="source",
                title="Bridged Release Import",
                status=ElementStatus.DRAFT,
                provenance=Provenance(source="notes/followup.md", confidence=1.0),
                content="Updated imported release event",
            ),
            intent="update",
        )
        updated = FilesystemStorage(tmp_path).read_element("SRC-001")
        assert updated.provenance is not None
        assert updated.provenance.origin_project == "sample-prod"
        assert updated.provenance.origin_event == "REL-2.3.0"
        assert "notes/followup.md" in updated.provenance.sources

    def test_roundtrip_derived_from_covered_by(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
                derived_from=["SRC-001", "SRC-002"],
                covered_by=["TC-001"],
            )
        )
        loaded = store.read_element("MOD-001")
        assert "SRC-001" in loaded.derived_from
        assert "TC-001" in loaded.covered_by

    def test_relationship_entry_roundtrip(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="LIB-001"),
                    ],
                    "applies_to": [
                        RelationshipEntry(role="applies_to", target="REQ-001"),
                    ],
                },
            )
        )
        loaded = store.read_element("MOD-001")
        assert "depends_on" in loaded.relationships
        assert loaded.relationships["depends_on"][0].target == "LIB-001"
        assert "applies_to" in loaded.relationships
        assert loaded.relationships["applies_to"][0].target == "REQ-001"


class TestRefreshIfChanged:
    """refresh_if_changed(): cheap fingerprint-gated index refresh.

    Rebuilds only when the on-disk aspects tree (file count + max mtime)
    differs from the fingerprint recorded by the last full rebuild —
    see FilesystemStorage._fingerprint_aspects / _rebuild_index.
    """

    def test_no_change_returns_false(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
            )
        )
        # Sync the fingerprint to the current on-disk state (as a fresh
        # process opening this project would do), then confirm a refresh
        # with nothing further changed is a no-op.
        store._rebuild_index()
        assert store.refresh_if_changed() is False

    def test_new_external_file_becomes_visible(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module",
                status=ElementStatus.DRAFT,
            )
        )
        store._rebuild_index()
        assert store.refresh_if_changed() is False

        # Bypass storage entirely: write a new .md file directly to disk,
        # as an external tool (e.g. the reengineer CLI) would.
        new_file = tmp_path / "aspects" / "modules" / "MOD-002.md"
        new_file.write_text(
            "---\nid: MOD-002\naspect: modules\nelement_type: module\n"
            "title: External\nstatus: draft\n---\nBody text\n",
            encoding="utf-8",
        )

        assert store.refresh_if_changed() is True
        assert store.exists("MOD-002") is True
        assert store.read_element("MOD-002").title == "External"

    def test_touched_file_newer_mtime_triggers_refresh(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Original",
                status=ElementStatus.DRAFT,
            )
        )
        store._rebuild_index()
        assert store.refresh_if_changed() is False

        path = tmp_path / "aspects" / "modules" / "MOD-001.md"
        text = path.read_text(encoding="utf-8")
        # Rewrite content directly (bypassing storage) and force a mtime
        # that is unambiguously newer, regardless of filesystem mtime
        # resolution granularity.
        future = time.time() + 5
        path.write_text(text.replace("Original", "Touched"), encoding="utf-8")
        os.utime(path, (future, future))

        assert store.refresh_if_changed() is True
        assert store.read_element("MOD-001").title == "Touched"

    def test_fingerprint_cost_on_1000_files(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        for i in range(1000):
            store.write_element(
                Element(
                    id=f"MOD-{i + 1:04d}",
                    aspect="modules",
                    element_type="module",
                    title=f"Module {i + 1}",
                    status=ElementStatus.DRAFT,
                )
            )
        store._rebuild_index()

        start = time.perf_counter()
        changed = store.refresh_if_changed()
        elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"\nrefresh_if_changed fingerprint cost, 1000 files: {elapsed_ms:.2f}ms")
        assert changed is False
        assert elapsed_ms < 200, f"fingerprint took {elapsed_ms:.2f}ms (limit 200ms)"


class TestElementPathIndependentOfParent:
    """COM-409: file path is the parent-id subfolder of the aspect, for reads and writes."""

    def test_write_element_idempotent_same_path(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-parent",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        el = Element(
            id="MOD-child",
            aspect="modules",
            element_type="module",
            title="Child",
            status=ElementStatus.DRAFT,
            parent="MOD-parent",
        )
        store.write_element(el)
        path = tmp_path / "aspects" / "modules" / "MOD-parent" / "MOD-child.md"
        assert path.is_file()
        assert not (tmp_path / "aspects" / "modules" / "MOD-child.md").exists()

        before_files = sorted(p for p in tmp_path.rglob("*.md"))

        store.write_element(el)

        after_files = sorted(p for p in tmp_path.rglob("*.md"))
        assert before_files == after_files
        assert path.is_file()

        store2 = FilesystemStorage(tmp_path)
        assert store2.count_all() == 2


class TestElementPathConflict:
    """COM-410: update a single file in place; report and refuse multiple copies."""

    @verifies("COM-410")
    def test_write_element_at_make_path_emits_no_path_conflict(
        self, tmp_path: Path
    ) -> None:
        """"""
        from src.journal.store import load_events
        from src.storage import filesystem

        filesystem.flush_path_conflicts()
        journal_seq = max((e.seq for e in load_events(tmp_path)), default=0)
        store = FilesystemStorage(tmp_path)
        element = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Original",
            status=ElementStatus.DRAFT,
        )
        store.write_element(element, intent="create")
        canonical_file = store._make_path(element)
        before = canonical_file.read_bytes()

        element.title = "Updated"
        result = store.write_element(
            element, intent="update", actor="tester", run_id="run-canonical"
        )
        filesystem.flush_path_conflicts()

        assert result.element_id == element.id
        assert result.merged is False
        assert canonical_file.read_bytes() != before
        assert list((tmp_path / "aspects").rglob("*.md")) == [canonical_file]
        assert (
            load_events(
                tmp_path,
                min_seq=journal_seq + 1,
                kinds=["element/path_conflict", "element/path_conflict_incident"],
            )
            == []
        )
        store._rebuild_index()
        assert store._index == {
            element.id: canonical_file.relative_to(tmp_path / "aspects")
        }
        assert [e.id for e in store.list_all()] == [element.id]
        assert store.read_element(element.id).title == "Updated"

    def test_duplicate_element_file_raises_typed_error(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Original",
                status=ElementStatus.DRAFT,
            )
        )

        canonical_path = tmp_path / "aspects" / "modules" / "MOD-001.md"
        stray_dir = tmp_path / "aspects" / "modules" / "MOD-parent"
        stray_dir.mkdir(parents=True)
        stray_path = stray_dir / "MOD-001.md"
        stray_path.write_text(
            canonical_path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        # canonical_path stays in place — now two files claim the same id.

        store2 = FilesystemStorage(tmp_path)

        with pytest.raises(ElementPathConflictError) as exc_info:
            store2.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Updated",
                    status=ElementStatus.DRAFT,
                )
            )

        err = exc_info.value
        assert str(stray_path) in str(err)
        assert str(canonical_path) in str(err)
        assert canonical_path.exists()
        assert stray_path.exists()

    @verifies("COM-410")
    def test_relocate_misplaced_moves_child_onto_parent_chain(
        self, tmp_path: Path
    ) -> None:
        """validate --fix: a child file beside its parent's folder moves into it."""
        mods = tmp_path / "aspects" / "modules"
        mods.mkdir(parents=True)
        (mods / "MOD-001.md").write_text(
            "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
            "title: Parent\nstatus: draft\n---\n",
            encoding="utf-8",
        )
        (mods / "MOD-002.md").write_text(
            "---\nid: MOD-002\naspect: modules\nelement_type: module\n"
            "title: Child\nstatus: draft\nparent: MOD-001\n---\n",
            encoding="utf-8",
        )
        store = FilesystemStorage(tmp_path)

        assert store.relocate_misplaced(aspect="other") == []
        moved = store.relocate_misplaced(aspect="modules")

        assert [m[0] for m in moved] == ["MOD-002"]
        assert (mods / "MOD-001" / "MOD-002.md").is_file()
        assert not (mods / "MOD-002.md").exists()
        assert store.get_element_path("MOD-002") == "modules/MOD-001/MOD-002.md"
        assert store.relocate_misplaced() == []

    @pytest.mark.parametrize("intent", [None, "update"])
    @verifies("COM-410")
    def test_element_path_conflict_logged_not_raised(
        self, tmp_path: Path, intent: str | None
    ) -> None:
        """"""
        self.test_nested_parent_chain_path_single_misplaced_file_overwritten_in_place(
            tmp_path, intent
        )

    @pytest.mark.parametrize("intent", [None, "update"])
    @verifies("COM-410")
    def test_nested_parent_chain_path_single_misplaced_file_overwritten_in_place(
        self, tmp_path: Path, intent: str | None
    ) -> None:
        """COM-410: one file outside the _make_path location is the element's
        place — overwritten in place, no second file, one path_conflict event.


        """
        from src.journal.store import load_events
        from src.storage import filesystem

        filesystem.flush_path_conflicts()  # drop conflicts folded by earlier tests
        journal_seq = max((e.seq for e in load_events(tmp_path)), default=0)
        store = FilesystemStorage(tmp_path)

        # The file arrives after the index was built; write_element must find it.
        misplaced_dir = tmp_path / "aspects" / "modules" / "MOD-parent" / "MOD-main"
        misplaced_dir.mkdir(parents=True)
        misplaced_file = misplaced_dir / "MOD-001.md"
        misplaced_file.write_text(
            "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
            "title: Misplaced\nstatus: draft\n---\n",
            encoding="utf-8",
        )
        element = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Updated",
            status=ElementStatus.DRAFT,
        )
        canonical_file = store._make_path(element)
        assert canonical_file != misplaced_file

        result = store.write_element(
            element, intent=intent, actor="tester", run_id="run-misplaced"
        )
        filesystem.flush_path_conflicts()  # folded per run (COM-1295)

        assert result.element_id == element.id
        assert result.merged is False
        assert misplaced_file.is_file()
        assert "Updated" in misplaced_file.read_text(encoding="utf-8")
        assert not canonical_file.exists()
        assert list((tmp_path / "aspects").rglob("MOD-001.md")) == [misplaced_file]

        conflicts = load_events(
            tmp_path,
            min_seq=journal_seq + 1,
            kinds=["element/path_conflict", "element/path_conflict_incident"],
        )
        assert len(conflicts) == 1
        event = conflicts[0]
        assert event.kind == "element/path_conflict"
        assert event.run_id == "run-misplaced"
        assert event.elements == [element.id]
        payload = event.payload
        aspects = tmp_path / "aspects"
        assert payload["element_id"] == "MOD-001"
        assert payload["found_path"] == str(misplaced_file.relative_to(aspects))
        assert payload["canonical_path"] == str(canonical_file.relative_to(aspects))
        assert payload["count"] == 1

        store._rebuild_index()
        assert store._index == {element.id: misplaced_file.relative_to(aspects)}
        assert [e.id for e in store.list_all()] == [element.id]
        assert store.count_all() == 1
        assert store.read_element("MOD-001").title == "Updated"

    @verifies("COM-410")
    def test_write_element_single_misplaced_file_parent_unchanged(
        self, tmp_path: Path
    ) -> None:
        """COM-410: a child whose lone file lies beside its parent's folder is
        written with the same parent — overwritten in place, nothing moves,
        one path_conflict event, no element/moved.


        """
        from src.journal.store import load_events
        from src.storage import filesystem

        filesystem.flush_path_conflicts()  # drop conflicts folded by earlier tests
        journal_seq = max((e.seq for e in load_events(tmp_path)), default=0)
        mods = tmp_path / "aspects" / "modules"
        mods.mkdir(parents=True)
        (mods / "MOD-001.md").write_text(
            "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
            "title: Parent\nstatus: draft\n---\n",
            encoding="utf-8",
        )
        misplaced_file = mods / "MOD-002.md"
        misplaced_file.write_text(
            "---\nid: MOD-002\naspect: modules\nelement_type: module\n"
            "title: Child\nstatus: draft\nparent: MOD-001\n---\n",
            encoding="utf-8",
        )
        store = FilesystemStorage(tmp_path)
        element = Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Updated",
            status=ElementStatus.DRAFT,
            parent="MOD-001",
        )
        canonical_file = store._make_path(element)
        assert canonical_file == mods / "MOD-001" / "MOD-002.md"

        store.write_element(element, actor="tester", run_id="run-same-parent")
        filesystem.flush_path_conflicts()

        assert "Updated" in misplaced_file.read_text(encoding="utf-8")
        assert not canonical_file.exists()
        assert list((tmp_path / "aspects").rglob("MOD-002.md")) == [misplaced_file]
        events = load_events(
            tmp_path,
            min_seq=journal_seq + 1,
            kinds=[
                "element/path_conflict",
                "element/path_conflict_incident",
                "element/moved",
            ],
        )
        assert [e.kind for e in events] == ["element/path_conflict"]
        aspects = tmp_path / "aspects"
        assert events[0].payload["found_path"] == str(
            misplaced_file.relative_to(aspects)
        )
        assert events[0].payload["canonical_path"] == str(
            canonical_file.relative_to(aspects)
        )
        store._rebuild_index()
        assert sorted(store._index) == ["MOD-001", "MOD-002"]

    @verifies("COM-1295")
    def test_write_element_path_conflict_once_per_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """MOD-004.write_element: two writes of one misplaced element in one run
        give one element/path_conflict with count 2, both applied in place; a
        write in a second run gives one more.


        """
        from src.storage import filesystem

        calls: list[tuple[str, dict, dict]] = []
        monkeypatch.setattr(
            filesystem,
            "_emit_event",
            lambda kind, payload=None, **kw: calls.append((kind, payload or {}, kw)),
        )
        misplaced_dir = tmp_path / "aspects" / "modules" / "MOD-parent"
        misplaced_dir.mkdir(parents=True)
        misplaced_file = misplaced_dir / "MOD-001.md"
        misplaced_file.write_text(
            "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
            "title: Misplaced\nstatus: draft\n---\n",
            encoding="utf-8",
        )
        store = FilesystemStorage(tmp_path)

        def write(title: str, run_id: str) -> None:
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title=title,
                    status=ElementStatus.DRAFT,
                ),
                actor="analyst-manager",
                run_id=run_id,
            )

        def conflicts() -> list[tuple[dict, dict]]:
            return [(p, kw) for k, p, kw in calls if k == "element/path_conflict"]

        write("First", "run-a")
        write("Second", "run-a")
        assert "Second" in misplaced_file.read_text(encoding="utf-8")
        assert list((tmp_path / "aspects").rglob("MOD-001.md")) == [misplaced_file]
        assert filesystem.flush_path_conflicts() == 1
        write("Third", "run-a")  # its run's record is already journaled
        filesystem.flush_path_conflicts()
        assert [(p["count"], kw["run_id"]) for p, kw in conflicts()] == [(2, "run-a")]

        write("Fourth", "run-b")
        filesystem.flush_path_conflicts()
        assert [(p["count"], kw["run_id"]) for p, kw in conflicts()] == [
            (2, "run-a"),
            (1, "run-b"),
        ]
        assert "Fourth" in misplaced_file.read_text(encoding="utf-8")

    @verifies("COM-1296")
    def test_write_element_concurrent_latency(
        self, bound_project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """MOD-004.write_element: 40 writes from 4 concurrent writers on a
        3 000-element model — none over 2 s, a concurrent reader not blocked,
        each write synced to the graph index through sync_element (COM-565),
        the index updated incrementally, never rebuilt. The p90 bound is
        test_write_element_p90_3000_elements.


        """
        from concurrent.futures import ThreadPoolExecutor

        (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
        modules = tmp_path / "aspects" / "modules"
        modules.mkdir(parents=True, exist_ok=True)
        for i in range(3000):
            (modules / f"COM-{i:04d}.md").write_text(
                f"---\nid: COM-{i:04d}\naspect: modules\nelement_type: component\n"
                f"title: Seed {i}\nstatus: draft\n---\n",
                encoding="utf-8",
            )
        shared = FilesystemStorage(tmp_path)  # the process's one storage (COM-1357)
        writers = [shared] * 4
        rebuilds: list[int] = []
        original = shared._rebuild_index

        def counted() -> None:
            rebuilds.append(1)
            original()

        shared._rebuild_index = counted  # type: ignore[method-assign]

        reader = FilesystemStorage(tmp_path)
        for store in (reader, *writers):
            store.refresh_if_changed()  # warm index: the cold parse is not a write
        for n, writer in enumerate(writers):  # first write opens the graph store
            writer.write_element(
                Element(
                    id=f"COM-8{n}00",
                    aspect="modules",
                    element_type="component",
                    title=f"Warm {n}",
                )
            )
        stop = threading.Event()
        read_times: list[float] = []

        def read_loop() -> None:
            while not stop.is_set():
                start = time.monotonic()
                reader.read_element("COM-0001")
                read_times.append(time.monotonic() - start)
                time.sleep(0.01)

        def run(n: int) -> list[float]:
            writer = writers[n]
            durations = []
            for i in range(10):
                start = time.monotonic()
                writer.write_element(
                    Element(
                        id=f"COM-9{n}{i:02d}",
                        aspect="modules",
                        element_type="component",
                        title=f"W{n} {i}",
                    )
                )
                durations.append(time.monotonic() - start)
            return durations

        rebuilds.clear()
        reader_thread = threading.Thread(target=read_loop)
        reader_thread.start()
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                durations = [d for ds in pool.map(run, range(4)) for d in ds]
        finally:
            stop.set()
            reader_thread.join()

        assert len(durations) == 40
        assert max(durations) < 2.0
        assert read_times and max(read_times) < 2.0  # reader not blocked by a parse
        assert rebuilds == []
        shared.refresh_if_changed()
        assert shared.count_all() == 3044
        reader.refresh_if_changed()
        assert reader.count_all() == 3044
        assert rebuilds == []

    @pytest.mark.parametrize(
        "copy_locations",
        [
            pytest.param(
                ("modules/MOD-001.md", "modules/MOD-parent/MOD-001.md"),
                id="two-with-canonical",
            ),
            pytest.param(
                (
                    "modules/MOD-parent/MOD-main/MOD-001.md",
                    "non_functional/REQ-parent/MOD-001.md",
                ),
                id="two-across-aspects-without-canonical",
            ),
            pytest.param(
                (
                    "modules/MOD-001.md",
                    "modules/MOD-parent/MOD-001.md",
                    "non_functional/REQ-parent/MOD-001.md",
                ),
                id="three-across-aspects",
            ),
        ],
    )
    @pytest.mark.parametrize("intent", [None, "update"])
    @pytest.mark.parametrize("stale_index", [False, True])
    @verifies("COM-410")
    def test_write_element_nested_parent_chain_duplicate_files_raise_path_conflict(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        copy_locations: tuple[str, ...],
        intent: str | None,
        stale_index: bool,
    ) -> None:
        """COM-410: two or more files for one id — ElementPathConflictError with
        every path and one incident naming them; no file created, overwritten
        or deleted.


        """
        from src.journal.store import load_events
        from src.storage import filesystem

        aspects = tmp_path / "aspects"
        copies = [aspects / relative_path for relative_path in copy_locations]
        store = FilesystemStorage(tmp_path)
        for i, path in enumerate(copies):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
                f"title: Copy {i}\nstatus: draft\n---\n",
                encoding="utf-8",
            )
        if stale_index:
            monkeypatch.setattr(store, "refresh_if_changed", lambda: False)
        else:
            store._rebuild_index()
        before = {
            p: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in aspects.rglob("*")
            if p.is_file()
        }
        incidents: list[tuple[str, str, dict, dict]] = []
        emit_op_event = filesystem.emit_op_event

        def record_emit(kind, level, message, payload=None, **fields):
            if kind == "element/path_conflict_incident":
                incidents.append((level, message, payload, fields))
                assert {
                    p: (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in aspects.rglob("*")
                    if p.is_file()
                } == before
            return emit_op_event(kind, level, message, payload, **fields)

        monkeypatch.setattr(filesystem, "emit_op_event", record_emit)

        with pytest.raises(ElementPathConflictError) as exc_info:
            store.write_element(
                Element(
                    id="MOD-001",
                    aspect="modules",
                    element_type="module",
                    title="Updated",
                    status=ElementStatus.DRAFT,
                ),
                intent=intent,
            )

        err = exc_info.value
        assert err.element_id == "MOD-001"
        assert sorted(err.paths) == sorted(str(p) for p in copies)
        assert all(str(p) in str(err) for p in copies)
        assert len(incidents) == 1
        level, message, payload, fields = incidents[0]
        assert level == "error"
        assert "MOD-001" in message
        assert all(str(p) in message for p in copies)
        assert payload["element_id"] == "MOD-001"
        assert sorted(payload["paths"]) == sorted(str(p) for p in copies)
        assert fields["operation"] == "write_element"
        assert fields["elements"] == ["MOD-001"]
        assert fields["project_path"] == tmp_path
        assert fields["delivery"] is True
        # The incident must be readable as soon as the write raises, without
        # flushing the timer used for single-file path conflicts.
        events = load_events(
            tmp_path,
            kinds=[
                "element/path_conflict_incident",
                "element/path_conflict",
                "element/changed",
            ],
        )
        assert len(events) == 1
        assert events[0].kind == "element/path_conflict_incident"
        assert events[0].elements == ["MOD-001"]
        assert events[0].payload["element_id"] == payload["element_id"]
        assert events[0].payload["paths"] == payload["paths"]
        after = {
            p: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in aspects.rglob("*")
            if p.is_file()
        }
        assert after == before


class TestDuplicateIdReportAndReissue:
    """REQ-053/REQ-054: detecting an id backed by 2+ files, and splitting
    them apart into distinct ids without losing content or links."""

    def _make_duplicate(self, tmp_path: Path) -> tuple[FilesystemStorage, Path, Path]:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Original",
                status=ElementStatus.DRAFT,
            )
        )
        canonical_path = tmp_path / "aspects" / "modules" / "MOD-001.md"
        stray_dir = tmp_path / "aspects" / "modules" / "MOD-parent"
        stray_dir.mkdir(parents=True)
        stray_path = stray_dir / "MOD-001.md"
        stray_text = canonical_path.read_text(encoding="utf-8").replace(
            "Original", "Stray copy"
        )
        stray_path.write_text(stray_text, encoding="utf-8")
        store2 = FilesystemStorage(tmp_path)
        return store2, canonical_path, stray_path

    def test_duplicate_id_report_lists_every_path_title_and_created_at(
        self, tmp_path: Path
    ) -> None:
        store, canonical_path, stray_path = self._make_duplicate(tmp_path)

        report = store.duplicate_id_report()

        assert set(report.keys()) == {"MOD-001"}
        entries = report["MOD-001"]
        assert len(entries) == 2
        paths = {e["path"] for e in entries}
        assert paths == {str(canonical_path), str(stray_path)}
        titles = {e["path"]: e["title"] for e in entries}
        assert titles[str(canonical_path)] == "Original"
        assert titles[str(stray_path)] == "Stray copy"
        assert all(e["created_at"] for e in entries)

    def test_reissue_splits_duplicate_into_distinct_ids(self, tmp_path: Path) -> None:
        store, canonical_path, stray_path = self._make_duplicate(tmp_path)

        # A third element that links to the id which is about to be split —
        # its reference must follow the stray copy to its new id.
        store.write_element(
            Element(
                id="MOD-linker",
                aspect="modules",
                element_type="module",
                title="Linker",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(target="MOD-001", role="depends_on")
                    ]
                },
            )
        )

        remap = store.reissue_duplicate_ids()

        assert "MOD-001" in remap
        new_ids = list(remap["MOD-001"].values())
        assert len(new_ids) == 1
        new_id = new_ids[0]
        assert new_id != "MOD-001"

        assert store.duplicate_id_report() == {}

        original = store.read_element("MOD-001")
        reissued = store.read_element(new_id)
        assert {original.title, reissued.title} == {"Original", "Stray copy"}

        linker = store.read_element("MOD-linker")
        targets = {e.target for e in linker.relationships["depends_on"]}
        # linker's link carries no target_version fingerprint (created
        # before that field existed), so there is no way to tell the two
        # copies apart; it keeps pointing at whichever copy stayed under
        # "MOD-001", unrewritten.
        assert targets == {"MOD-001"}

    def test_duplicate_element_id_detected_and_split(self, tmp_path: Path) -> None:
        """COM-448 AC-2: integrity check finds an id backed by two
        elements, reports both, and splits them apart — content, parent,
        relationships, status and acceptance criteria preserved, and a
        link that (by its target_version fingerprint) meant the re-issued
        copy specifically is rewritten to follow it to its new id."""
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Original",
                status=ElementStatus.DRAFT,
                attributes={"acceptance": [{"id": "AC-1", "expected": "kept"}]},
            )
        )
        canonical_path = tmp_path / "aspects" / "modules" / "MOD-001.md"
        stray_dir = tmp_path / "aspects" / "modules" / "MOD-parent"
        stray_dir.mkdir(parents=True)
        stray_path = stray_dir / "MOD-001.md"
        stray_element = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Stray copy",
            status=ElementStatus.REVIEWED,
            parent="MOD-parent",
            attributes={"acceptance": [{"id": "AC-1", "expected": "stray"}]},
        )
        stray_fingerprint = content_fingerprint(stray_element)
        from src.storage.parser import write_md_file

        write_md_file(stray_path, stray_element, schema=store._schema)
        store = FilesystemStorage(tmp_path)

        # A link explicitly captured against the stray copy's content —
        # this is what tells the split which physical file it meant.
        store.write_element(
            Element(
                id="MOD-linker",
                aspect="modules",
                element_type="module",
                title="Linker",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(
                            target="MOD-001",
                            role="depends_on",
                            target_version=stray_fingerprint,
                        )
                    ]
                },
            )
        )

        report = store.duplicate_id_report()
        assert set(report.keys()) == {"MOD-001"}
        assert {e["path"] for e in report["MOD-001"]} == {
            str(canonical_path),
            str(stray_path),
        }
        assert all(e["title"] and e["created_at"] for e in report["MOD-001"])

        remap = store.reissue_duplicate_ids()
        assert "MOD-001" in remap
        new_id = list(remap["MOD-001"].values())[0]
        assert store.duplicate_id_report() == {}

        kept = store.read_element("MOD-001")
        reissued = store.read_element(new_id)
        assert {kept.title, reissued.title} == {"Original", "Stray copy"}
        # whichever copy is the stray one (by title) keeps its own content
        # (parent/status/acceptance) intact under its new id.
        stray_now = reissued if reissued.title == "Stray copy" else kept
        assert stray_now.parent == "MOD-parent"
        assert stray_now.status == ElementStatus.REVIEWED
        assert stray_now.attributes["acceptance"] == [
            {"id": "AC-1", "expected": "stray", "needs_vision": False}
        ]

        # the link, captured against the "Stray copy" content specifically,
        # follows that content to wherever it ended up (its new id if it
        # was the one re-issued, its unchanged id if it was the one kept).
        stray_now_id = new_id if reissued.title == "Stray copy" else "MOD-001"
        linker = store.read_element("MOD-linker")
        targets = {e.target for e in linker.relationships["depends_on"]}
        assert targets == {stray_now_id}


class TestFilesystemStorageJournalEmit:
    """Element writes journal through COM-511 ``emit`` only."""

    @verifies("COM-511")
    def test_write_element_journal_events_via_emit(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """"""
        import src.storage.filesystem as fs_module

        calls: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            fs_module,
            "_emit_event",
            lambda kind, payload, **kw: calls.append((kind, payload)),
        )

        store = FilesystemStorage(tmp_path)
        el = Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Journaled",
            status=ElementStatus.DRAFT,
        )
        store.write_element(el)
        el.status = ElementStatus.REVIEWED
        store.write_element(el, actor="test", run_id="run-1")

        calls = [c for c in calls if c[0] != "index_rebuilt"]
        assert [k for k, _ in calls] == [
            "element/changed",
            "status/transition",
            "element/changed",
        ]
        assert set(calls[0][1]) == {
            "element_id",
            "action",
            "aspect",
            "element_type",
            "status",
            "before_hash",
            "after_hash",
            "path",
        }
        assert calls[0][1]["action"] == "created"
        assert set(calls[1][1]) == {
            "element_id",
            "old_status",
            "new_status",
            "by",
            "run_id",
        }
        assert calls[2][1]["action"] == "updated"


@verifies("COM-702")
def test_write_element_status_without_actor_is_refused(tmp_path, monkeypatch):
    """"""
    import src.storage.filesystem as fs_module
    from src.storage.models import StatusChangeActorMissingError

    store = FilesystemStorage(tmp_path)
    el = Element(
        id="MOD-001",
        aspect="modules",
        element_type="module",
        title="T",
        status=ElementStatus.DRAFT,
    )
    store.write_element(el)
    el.status = ElementStatus.REVIEWED
    with pytest.raises(StatusChangeActorMissingError):
        store.write_element(el)
    assert store.read_element("MOD-001").status == ElementStatus.DRAFT

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        fs_module,
        "_emit_event",
        lambda kind, payload, **kw: calls.append((kind, payload)),
    )
    store.write_element(el, actor="tester", run_id="run-7")
    assert store.read_element("MOD-001").status == ElementStatus.REVIEWED
    transition = [p for k, p in calls if k == "status/transition"][0]
    assert transition["by"] == "tester" and transition["run_id"] == "run-7"


@verifies("COM-702", note="deprecating a source without an actor is refused.")
def test_write_element_status_without_actor_source_is_refused(tmp_path):
    """"""
    from src.storage.models import StatusChangeActorMissingError

    store = FilesystemStorage(tmp_path)
    el = Element(
        id="SRC-001",
        aspect="sources",
        element_type="source",
        title="S",
        status=ElementStatus.CONFIRMED,
    )
    store.write_element(el)
    el.status = ElementStatus.DEPRECATED
    with pytest.raises(StatusChangeActorMissingError):
        store.write_element(el)
    assert store.read_element("SRC-001").status == ElementStatus.CONFIRMED


@verifies("COM-702", note="element/changed carries actor and run_id.")
def test_write_element_status_actor_run_or_rule_journaled(tmp_path, monkeypatch):
    """"""
    import src.storage.filesystem as fs_module

    store = FilesystemStorage(tmp_path)
    el = Element(
        id="MOD-001",
        aspect="modules",
        element_type="module",
        title="T",
        status=ElementStatus.DRAFT,
    )
    store.write_element(el)
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        fs_module,
        "_emit_event",
        lambda kind, payload, **kw: calls.append((kind, payload)),
    )
    el.status = ElementStatus.REVIEWED
    store.write_element(el, actor="rule:R-1", run_id="run-9")
    changed = [p for k, p in calls if k == "element/changed"][0]
    assert changed["by"] == "rule:R-1" and changed["run_id"] == "run-9"


@verifies("REQ-004", note="partial updates keep stored data.")
def test_merge_on_write_preserves_existing_data(tmp_path: Path) -> None:
    """TC_CR_007"""
    store = FilesystemStorage(tmp_path)
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Keeper",
            content="existing long content",
            status=ElementStatus.DRAFT,
            attributes={"acceptance": [{"id": "AC-1", "expected": "kept"}]},
        )
    )
    # Partial update from a second writer: no title/content, one new attr.
    store2 = FilesystemStorage(tmp_path)
    store2.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="",
            content="",
            status=ElementStatus.DRAFT,
            attributes={},
        )
    )
    got = FilesystemStorage(tmp_path).read_element("MOD-001")
    assert got.title == "Keeper"
    assert got.content == "existing long content"
    assert got.attributes["acceptance"][0]["id"] == "AC-1"


@verifies("DSC-022", "COM-409", "COM-410")
class TestReengineerIncidentRegression:
    """Reengineer incident: MOD-alembic landed under MOD-backend/MOD-main."""

    def _el(self, eid: str, parent: str | None = None) -> Element:
        return Element(
            id=eid,
            aspect="modules",
            element_type="module",
            title=eid,
            status=ElementStatus.DRAFT,
            parent=parent,
        )

    def test_path_ignores_ancestor_chain(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(self._el("MOD-main"))
        store.write_element(self._el("MOD-backend", "MOD-main"))
        store.write_element(self._el("MOD-alembic", "MOD-backend"))
        root = tmp_path / "aspects" / "modules"
        assert (root / "MOD-main" / "MOD-backend" / "MOD-alembic.md").is_file()
        assert not (root / "MOD-alembic.md").exists()

    def test_duplicate_id_files_raise_typed_error_naming_both(
        self, tmp_path: Path
    ) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(self._el("MOD-alembic"))
        root = tmp_path / "aspects" / "modules"
        stray = root / "MOD-backend" / "MOD-alembic.md"
        stray.parent.mkdir()
        stray.write_text(
            (root / "MOD-alembic.md").read_text(encoding="utf-8"), encoding="utf-8"
        )
        store._rebuild_index()
        with pytest.raises(ElementPathConflictError) as exc:
            store.write_element(self._el("MOD-alembic"))
        assert len(exc.value.paths) == 2
        assert all("MOD-alembic.md" in p for p in exc.value.paths)


def _com519_el(eid: str, title: str) -> Element:
    return Element(
        id=eid,
        aspect="modules",
        element_type="module",
        title=title,
        status=ElementStatus.DRAFT,
    )


def _com519_actions(tmp_path: Path) -> list[tuple[str, str]]:
    from src.journal.reader import JournalReader

    return [
        (e.payload["element_id"], e.payload["action"])
        for e in JournalReader(tmp_path).iter_events(kinds=["element/changed"])
    ]


@verifies("COM-519")
def test_com519_create_with_occupied_id_is_rejected(tmp_path: Path) -> None:
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_com519_el("MOD-001", "First"), intent="create")
    with pytest.raises(ElementIdConflictError):
        store.write_element(_com519_el("MOD-001", "Other"), intent="create")
    assert store.read_element("MOD-001").title == "First"


@verifies("COM-519")
def test_com519_update_of_missing_id_is_rejected_without_create(
    tmp_path: Path,
) -> None:
    """"""
    store = FilesystemStorage(tmp_path)
    with pytest.raises(ElementNotFoundForUpdateError):
        store.write_element(_com519_el("MOD-009", "Ghost"), intent="update")
    assert store.exists("MOD-009") is False
    assert store.count_all() == 0


@verifies("COM-519")
def test_com519_changed_event_action_matches_intent(tmp_path: Path) -> None:
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_com519_el("MOD-001", "One"), intent="create")
    store.write_element(_com519_el("MOD-001", "One"), intent="update")
    assert _com519_actions(tmp_path) == [
        ("MOD-001", "created"),
        ("MOD-001", "updated"),
    ]


@verifies("COM-521")
def test_com521_dedupe_merge_returns_existing_id(tmp_path: Path) -> None:
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_com519_el("MOD-001", "Same Title"), intent="create")
    result = store.write_element(
        _com519_el("MOD-002", "Same Title"), intent="create", dedupe_by_title=True
    )
    assert result.merged is True
    assert result.element_id == "MOD-001"
    assert store.read_element(result.element_id).title == "Same Title"
    assert store.exists("MOD-002") is False
    assert ("MOD-002", "created") not in _com519_actions(tmp_path)


@verifies("COM-1014")
def test_write_element_atomic_keeps_siblings(tmp_path: Path) -> None:
    """COM-1014: rewriting children never hides a sibling from a lister."""
    import threading

    store = FilesystemStorage(tmp_path)
    parent = Element(
        id="MOD-001",
        aspect="modules",
        element_type="module",
        title="Parent",
        status=ElementStatus.DRAFT,
    )
    store.write_element(parent)
    kids = []
    for i in range(2, 7):
        kid = Element(
            id=f"COM-{i:03d}",
            aspect="modules",
            element_type="component",
            title=f"Kid {i}",
            status=ElementStatus.DRAFT,
            parent="MOD-001",
        )
        store.write_element(kid)
        kids.append(kid)
    aspect_dir = tmp_path / "aspects" / "modules"
    expected = {p.name for p in aspect_dir.rglob("*.md")}
    folder = store._make_path(kids[0]).parent
    assert folder.is_dir()

    stop = threading.Event()
    problems: list[str] = []

    def lister() -> None:
        while not stop.is_set():
            if not folder.is_dir():
                problems.append("folder vanished")
            names = {p.name for p in aspect_dir.rglob("*.md")}
            if not expected <= names:
                problems.append(f"missing {expected - names}")

    t = threading.Thread(target=lister)
    t.start()
    try:
        for n in range(30):
            for kid in kids:
                kid.content = f"rev {n}"
                store.write_element(kid)
    finally:
        stop.set()
        t.join()
    assert problems == []


@verifies("COM-1014")
def test_write_never_moves_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """COM-1014: writes touch no folder."""
    import shutil

    folder_ops: list[str] = []

    monkeypatch.setattr(os, "rmdir", lambda *a, **k: folder_ops.append("rmdir"))
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: folder_ops.append("rmtree"))
    monkeypatch.setattr(os, "rename", lambda *a, **k: folder_ops.append("rename"))

    store = FilesystemStorage(tmp_path)
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Parent",
            status=ElementStatus.DRAFT,
        )
    )
    kids = [
        Element(
            id=f"COM-{i:03d}",
            aspect="modules",
            element_type="component",
            title=f"Kid {i}",
            status=ElementStatus.DRAFT,
            parent="MOD-001",
        )
        for i in (2, 3)
    ]
    for kid in kids:
        store.write_element(kid)
    nested = tmp_path / "aspects" / "modules" / "MOD-001"
    assert {p.name for p in nested.glob("*.md")} == {"COM-002.md", "COM-003.md"}
    for kid in kids:
        kid.content = "rewritten"
        store.write_element(kid)
    assert folder_ops == []
    assert nested.is_dir()


@verifies("COM-1136")
def test_status_write_on_stale_index_refreshes_and_updates(
    bound_project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write on a stale index calls refresh_if_changed, applies the changed
    file incrementally (no full rebuild), journals index_rebuilt and updates;
    with an unchanged file set nothing is parsed or journaled.


    """
    from src.storage import filesystem as fs_module

    reported: list[str] = []
    payloads: list[dict] = []
    real_emit = fs_module._emit_event

    def _recording_emit(kind, payload=None, **fields):
        reported.append(kind)
        if kind == "index_rebuilt":
            payloads.append(payload)
        return real_emit(kind, payload, **fields)

    class _Counting(FilesystemStorage):
        refreshes = 0
        rebuilds = 0

        def refresh_if_changed(self) -> bool:
            type(self).refreshes += 1
            return super().refresh_if_changed()

        def _rebuild_index(self, *args, **kwargs):
            type(self).rebuilds += 1
            return super()._rebuild_index(*args, **kwargs)

    stale = _Counting(tmp_path)  # index built before the other process writes
    other = FilesystemStorage(tmp_path)
    other.write_element(_com519_el("MOD-001", "First"), intent="create")
    element = other.read_element("MOD-001")
    element.status = ElementStatus.REVIEWED

    monkeypatch.setattr(fs_module, "_emit_event", _recording_emit)
    _Counting.refreshes = _Counting.rebuilds = 0
    stale.write_element(element, intent="update", actor="agent:project-manager")
    assert _Counting.refreshes >= 1
    assert _Counting.rebuilds == 0
    assert "index_rebuilt" in reported
    # At most the one changed file (0 when the process-wide parse cache
    # already holds it — COM-631).
    assert payloads[0]["files_parsed"] <= 1
    assert "duration_ms" in payloads[0] and "entry" in payloads[0]
    assert len(list(tmp_path.rglob("MOD-001*.md"))) == 1
    assert (
        FilesystemStorage(tmp_path).read_element("MOD-001").status
        == ElementStatus.REVIEWED
    )

    # Unchanged file set: no rebuild, nothing reported.
    stale.refresh_if_changed()
    reported.clear()
    _Counting.rebuilds = 0
    element.title = "Renamed"
    stale.write_element(element, intent="update", actor="agent:project-manager")
    assert _Counting.rebuilds == 0
    assert "index_rebuilt" not in reported


@verifies("COM-565")
def test_warm_index_per_process_shared_and_kept_current(tmp_path: Path) -> None:
    """One storage per project per process; writes show up without a rebuild."""
    from src.storage.filesystem import shared_storage

    first = shared_storage(tmp_path)
    second = shared_storage(tmp_path)
    assert first is second

    calls: list[int] = []
    original = first._rebuild_index
    first._rebuild_index = lambda: (calls.append(1), original())[1]  # type: ignore[method-assign]
    shared_storage(tmp_path)
    assert calls == []


def test_storage_registry_per_process_project(tmp_path):
    from src.storage.filesystem import shared_storage

    first_project = tmp_path / "a"
    second_project = tmp_path / "b"
    first_project.mkdir()
    second_project.mkdir()
    first = shared_storage(first_project)
    second = shared_storage(second_project)
    assert first is not second
    assert shared_storage(first_project) is first
    assert shared_storage(second_project) is second


@verifies("COM-1357")
def test_storage_registry_one_per_process(tmp_path: Path) -> None:
    """shared_storage returns one storage per resolved project path."""
    from src.storage.filesystem import shared_storage

    other = tmp_path / "other"
    other.mkdir()
    first = shared_storage(tmp_path)
    assert shared_storage(str(tmp_path)) is first
    assert shared_storage(tmp_path / "." / "") is first
    assert shared_storage(other) is not first


@verifies("COM-1357")
def test_storage_registry_single_index_rebuilt_and_incremental_writes(
    bound_project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated shared_storage calls and own writes cause no further
    index_rebuilt and no full rebuild; the warm index stays current.


    """
    from src.storage import filesystem as fs_module

    reported: list[str] = []
    real_emit = fs_module._emit_event
    monkeypatch.setattr(
        fs_module,
        "_emit_event",
        lambda kind, payload=None, **f: (
            reported.append(kind),
            real_emit(kind, payload, **f),
        )[1],
    )
    first = fs_module.shared_storage(tmp_path)
    rebuilds: list[int] = []
    original = first._rebuild_index
    monkeypatch.setattr(
        first,
        "_rebuild_index",
        lambda *a, **k: (rebuilds.append(1), original(*a, **k))[1],
    )
    first.write_element(
        _numbered_mod(0), intent="create"
    )  # first use builds the index once
    fs_module.shared_storage(tmp_path)
    reported.clear()

    for i in range(1, 4):
        storage = fs_module.shared_storage(tmp_path)
        assert storage is first
        storage.write_element(_numbered_mod(i), intent="create")
        assert first.read_element(f"MOD-{i:04d}").title == f"Module {i}"

    assert rebuilds == []
    assert reported.count("index_rebuilt") == 0


@verifies("COM-1357")
def test_no_direct_filesystem_storage_construction_outside_registry() -> None:
    """Production code obtains storage from shared_storage, never by calling
    FilesystemStorage(...) itself.


    """
    import ast

    root = Path(__file__).resolve().parent.parent
    offenders: list[str] = []
    for base in (root / "src", root / "plugins"):
        for path in base.rglob("*.py"):
            parts = path.relative_to(root).parts
            if "tests" in parts or "native_core_kit" in parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    name = (
                        func.id
                        if isinstance(func, ast.Name)
                        else getattr(func, "attr", "")
                    )
                    if name == "FilesystemStorage":
                        offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    # The registry itself is the only constructor.
    assert [o for o in offenders if not o.startswith("src/storage/filesystem.py")] == []
    assert len([o for o in offenders if o.startswith("src/storage/filesystem.py")]) == 1


def _numbered_mod(i: int) -> Element:
    return Element(
        id=f"MOD-{i:04d}",
        aspect="modules",
        element_type="module",
        title=f"Module {i}",
        status=ElementStatus.DRAFT,
    )


@verifies("COM-1136")
def test_refresh_incremental_outside_lock(
    bound_project, tmp_path: Path, monkeypatch
) -> None:
    """COM-1136: on a 3 000-element tree, one externally changed file is parsed
    once outside the lock, journals index_rebuilt, and retries outside the lock
    when the fingerprint changes before lock acquisition."""
    from contextlib import contextmanager

    import src.storage.filesystem as fs

    modules_dir = tmp_path / "aspects" / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 3001):
        (modules_dir / f"MOD-{i:04d}.md").write_text(
            f"---\nid: MOD-{i:04d}\naspect: modules\nelement_type: module\n"
            f"title: Module {i}\nstatus: draft\n---\nBody {i}\n",
            encoding="utf-8",
        )

    store = FilesystemStorage(tmp_path)
    assert len(store._index) == 3000

    changed_file = modules_dir / "MOD-1500.md"
    changed_file.write_text(
        "---\nid: MOD-1500\naspect: modules\nelement_type: module\n"
        "title: External 1500\nstatus: draft\n---\nUpdated body 1500\n",
        encoding="utf-8",
    )
    st = changed_file.stat()
    os.utime(changed_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))

    parsed_under_lock: list[bool] = []
    parsed_paths: list[Path] = []
    rebuilt_events: list[dict] = []
    holding = {"lock": False}
    real_parse = fs._fast_parse_file_with_base
    real_lock = store._interprocess_lock
    real_emit = fs._emit_event

    @contextmanager
    def tracked_lock():
        with real_lock():
            holding["lock"] = True
            try:
                yield
            finally:
                holding["lock"] = False

    def spy_parse(arg, schema=None):
        if Path(arg[1]).resolve() == store._aspects_path.resolve():
            parsed_under_lock.append(holding["lock"])
            parsed_paths.append(Path(arg[0]))
        return real_parse(arg, schema=schema)

    def spy_emit(kind, payload=None, **fields):
        if kind == "index_rebuilt" and payload is not None:
            rebuilt_events.append(dict(payload))
        return real_emit(kind, payload, **fields)

    monkeypatch.setattr(store, "_interprocess_lock", tracked_lock)
    monkeypatch.setattr(fs, "_fast_parse_file_with_base", spy_parse)
    monkeypatch.setattr(fs, "_emit_event", spy_emit)

    store._last_walk = None
    store._last_index_rebuilt_emit = None
    store.close_watcher()

    store.write_element(_numbered_mod(3001))
    assert parsed_paths == [changed_file]
    assert parsed_under_lock == [False]
    assert store.read_element("MOD-1500").title == "External 1500"
    assert len(rebuilt_events) == 1
    assert rebuilt_events[0]["files_parsed"] == 1
    assert isinstance(rebuilt_events[0]["duration_ms"], (int, float))
    assert rebuilt_events[0]["entry"]

    # Simulate another process changing a file right after refresh_if_changed()
    # finishes and before _interprocess_lock() is acquired: the write must
    # release the lock, parse the changed file outside the lock, and retry.
    parsed_paths.clear()
    parsed_under_lock.clear()
    rebuilt_events.clear()
    store._last_index_rebuilt_emit = None
    lock_entries = 0
    raced_file = modules_dir / "MOD-1501.md"

    @contextmanager
    def racing_lock():
        nonlocal lock_entries
        lock_entries += 1
        if lock_entries == 1:
            raced_file.write_text(
                "---\nid: MOD-1501\naspect: modules\nelement_type: module\n"
                "title: Raced 1501\nstatus: draft\n---\nRaced body\n",
                encoding="utf-8",
            )
            rst = raced_file.stat()
            os.utime(raced_file, ns=(rst.st_atime_ns, rst.st_mtime_ns + 4_000_000))
            store.close_watcher()
        with real_lock():
            holding["lock"] = True
            try:
                yield
            finally:
                holding["lock"] = False

    monkeypatch.setattr(store, "_interprocess_lock", racing_lock)
    store.write_element(_numbered_mod(3002))
    assert lock_entries == 2
    assert parsed_paths == [raced_file]
    assert parsed_under_lock == [False]
    assert store.read_element("MOD-1501").title == "Raced 1501"
    assert store.exists("MOD-3002")


def _concurrent_writes(
    store: FilesystemStorage, ids: list[int], writers: int = 4
) -> list[float]:
    """Write ``_numbered_mod(i)`` for every id from ``writers`` threads; per-write ms."""
    times: list[float] = []
    errors: list[BaseException] = []
    times_lock = threading.Lock()

    def writer(chunk: list[int]) -> None:
        for i in chunk:
            start = time.perf_counter()
            try:
                store.write_element(_numbered_mod(i))
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)
                return
            with times_lock:
                times.append((time.perf_counter() - start) * 1000)

    threads = [
        threading.Thread(target=writer, args=(ids[k::writers],)) for k in range(writers)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not errors, errors
    assert all(not t.is_alive() for t in threads)
    return times


@pytest.mark.perf
@verifies("COM-1296", note="3 000-element model, 50 writes from 4 threads,")
def test_write_element_p90_3000_elements(
    bound_project, tmp_path: Path, monkeypatch
) -> None:
    """
    p90 under 200 ms; index_rebuilt records parse at most one file per
    changed file."""
    import src.storage.filesystem as fs

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    store = FilesystemStorage(tmp_path)
    with store.batch_write():
        for i in range(1, 3001):
            store.write_element(_numbered_mod(i))
    store._rebuild_index()
    store.write_element(_numbered_mod(5000))  # first write opens the graph store

    parsed_counts: list[int] = []
    real_emit = fs._emit_event

    def emit_spy(kind, payload=None, **fields):
        if kind == "index_rebuilt":
            parsed_counts.append((payload or {}).get("files_parsed", 0))
        return real_emit(kind, payload, **fields)

    monkeypatch.setattr(fs, "_emit_event", emit_spy)
    ids = list(range(3001, 3051))
    times = _concurrent_writes(store, ids)

    assert len(times) == 50
    times.sort()
    assert times[int(len(times) * 0.9)] < 200, times
    assert sum(parsed_counts) <= len(ids)


def test_parse_cache_shared_csafeloader(bound_project, tmp_path: Path) -> None:
    """COM-631: storages share the parse cache; CSafeLoader when available."""
    import yaml

    import src.storage.filesystem as fs

    assert fs._YAML_LOADER is getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    first = FilesystemStorage(tmp_path)
    first.write_element(_numbered_mod(1))
    first._rebuild_index()
    second = FilesystemStorage(tmp_path)
    second._rebuild_index()
    assert second._files_parsed == 0
    assert second.exists("MOD-0001")


@verifies("COM-631", note="rebuild_index reuses the process-wide parse cache")
def test_rebuild_index_reuse_process_parse_cache(
    bound_project, tmp_path: Path, monkeypatch
) -> None:
    """
    keyed by (path, mtime_ns, size, schema version) across storage instances."""
    import src.storage.filesystem as fs

    first = FilesystemStorage(tmp_path)
    for i in range(1, 4):
        first.write_element(_numbered_mod(i))
    first._rebuild_index()

    parsed: list[Path] = []
    real_parse = fs._fast_parse_file_with_base

    def spy(arg, schema=None):
        parsed.append(arg[0])
        return real_parse(arg, schema=schema)

    monkeypatch.setattr(fs, "_fast_parse_file_with_base", spy)

    # Another instance on the same tree (its constructor rebuilds) parses nothing.
    second = FilesystemStorage(tmp_path)
    second._rebuild_index()
    assert parsed == []
    assert {"MOD-0001", "MOD-0002", "MOD-0003"} <= set(second._index)

    # Only the file whose size/mtime changed is re-parsed.
    path = second._aspects_path / second._index["MOD-0002"]
    path.write_text(path.read_text(encoding="utf-8") + "\nmore\n", encoding="utf-8")
    FilesystemStorage(tmp_path)._rebuild_index()
    assert parsed == [path]

    # A different schema version invalidates every cached entry.
    parsed.clear()
    monkeypatch.setattr(fs, "_schema_token", lambda schema: "other-schema")
    FilesystemStorage(tmp_path)._rebuild_index()
    assert len(parsed) == 3


@verifies("COM-631", note="an incremental rebuild (one write, one delete, one")
def test_rebuild_index_reuse_matches_full_rebuild(
    bound_project, tmp_path: Path
) -> None:
    """
    external file) yields the same index as a full rebuild."""
    import src.storage.filesystem as fs

    store = FilesystemStorage(tmp_path)
    for i in range(1, 5):
        store.write_element(_numbered_mod(i))
    store._rebuild_index()
    store.write_element(_numbered_mod(5))
    (tmp_path / "aspects" / "modules" / "MOD-0003.md").unlink()
    (tmp_path / "aspects" / "modules" / "MOD-0100.md").write_text(
        "---\nid: MOD-0100\naspect: modules\nelement_type: module\n"
        "title: External\nstatus: draft\n---\nBody\n",
        encoding="utf-8",
    )
    store._rebuild_index()
    incremental = (
        dict(store._index),
        dict(store._summary_cache),
        dict(store._search_cache),
    )
    assert "MOD-0003" not in store._index

    fs._PARSE_CACHE.pop(str(store._aspects_path.resolve()), None)
    full = FilesystemStorage(tmp_path)
    assert full._files_parsed == len(full._index)
    assert incremental == (
        dict(full._index),
        dict(full._summary_cache),
        dict(full._search_cache),
    )


@verifies("COM-1296", note="readers do not take the inter-process lock, and")
def test_reader_not_blocked_by_write_parse(
    bound_project, tmp_path: Path, monkeypatch
) -> None:
    """
    while a writer thread parses a changed tree, read_element in another
    thread returns without waiting for that parse."""
    import src.storage.filesystem as fs

    store = FilesystemStorage(tmp_path)
    store.write_element(_numbered_mod(1))
    with store._interprocess_lock():
        start = time.perf_counter()
        assert store.exists("MOD-0001")
        assert store.list_all()
        assert time.perf_counter() - start < 1

    store._rebuild_index()
    external = tmp_path / "aspects" / "modules" / "MOD-0100.md"
    external.write_text(
        "---\nid: MOD-0100\naspect: modules\nelement_type: module\n"
        "title: External\nstatus: draft\n---\nBody\n",
        encoding="utf-8",
    )
    parsing = threading.Event()
    release = threading.Event()
    real_parse = fs._fast_parse_file_with_base

    def slow_parse(arg, schema=None):
        if Path(arg[0]) == external:
            parsing.set()
            release.wait(timeout=10)
        return real_parse(arg, schema=schema)

    monkeypatch.setattr(fs, "_fast_parse_file_with_base", slow_parse)
    errors: list[BaseException] = []

    def write() -> None:
        try:
            store.write_element(_numbered_mod(2))
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert parsing.wait(timeout=10), "writer never parsed the changed file"
        start = time.perf_counter()
        assert store.read_element("MOD-0001").title == "Module 1"
        elapsed = time.perf_counter() - start
    finally:
        release.set()
        writer.join(timeout=30)
    assert elapsed < 1
    assert not errors, errors
    assert store.exists("MOD-0002") and store.exists("MOD-0100")


@verifies("COM-1602")
def test_side_effect_element_changed(tmp_path: Path, monkeypatch) -> None:
    """"""
    import src.storage.filesystem as fs_module

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        fs_module,
        "_emit_event",
        lambda kind, payload, **kw: calls.append((kind, payload)),
    )
    from src import tracing

    tracing.bind_process_project(tmp_path)
    store = FilesystemStorage(tmp_path)
    store.write_element(
        Element(id="MOD-001", aspect="modules", element_type="module", title="P")
    )
    store.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="C",
            parent="MOD-001",
        )
    )
    store.delete_element("MOD-002")

    side = [p for k, p in calls if k == "element/changed" and p.get("reason")]
    assert [p["reason"] for p in side] == ["children-sync", "children-sync"]
    assert all(p["action"] == "updated" and p["caused_by"] == "MOD-002" for p in side)
    chain = [
        p for k, p in calls if k == "element/changed" and p["element_id"] == "MOD-001"
    ]
    for prev, cur in zip(chain, chain[1:]):
        assert cur["before_hash"] == prev["after_hash"]
    assert len(chain) == 3


@verifies("COM-1602", note="no direct element text write outside the one path.")
def test_direct_aspects_write_lint() -> None:
    """"""
    import re

    allowed = {"_write_element_locked", "write_element_side_effect"}
    offenders = []
    for path in sorted((Path(__file__).parent.parent / "src").rglob("*.py")):
        if path.name == "parser.py" and path.parent.name == "storage":
            continue
        current = None
        for line in path.read_text().splitlines():
            m = re.match(r"\s*(?:async )?def (\w+)\(", line)
            if m:
                current = m.group(1)
            if re.search(r"\bwrite_md_file\(", line) and current not in allowed:
                offenders.append((path.name, current, line.strip()))
    assert offenders == []


@verifies("COM-1603")
def test_chain_breaks_kpi() -> None:
    """"""
    from src.storage.version_chain import chain_breaks_kpi

    def ev(seq, before, after, **extra):
        payload = {"element_id": "MOD-001", "before_hash": before, "after_hash": after}
        return {"kind": "element/changed", "seq": seq, "payload": {**payload, **extra}}

    ok = [ev(1, None, "a"), ev(2, "a", "b", reason="status", caused_by="run-1")]
    assert chain_breaks_kpi(ok)["value"] == 0
    broken = ok + [ev(3, "x", "c", reason="children-sync", caused_by="MOD-002")]
    kpi = chain_breaks_kpi(broken)
    assert kpi["value"] == 1 and kpi["incidents"][0]["writer"] == "MOD-002"
    foreign = ok + [ev(3, "x", "c", foreign=True)]
    assert chain_breaks_kpi(foreign)["value"] == 0


@verifies("COM-1602", note="helper front-matter writes carry their reason.")
def test_side_effect_element_changed_helper_reason(tmp_path: Path, monkeypatch) -> None:
    """"""
    import src.storage.filesystem as fs_module

    calls: list[dict] = []
    monkeypatch.setattr(
        fs_module,
        "_emit_event",
        lambda kind, payload, **kw: (
            calls.append(payload) if kind == "element/changed" else None
        ),
    )
    store = FilesystemStorage(tmp_path)
    el = Element(id="MOD-001", aspect="modules", element_type="module", title="P")
    store.write_element(el)
    el = store.read_element("MOD-001")
    el.attributes = {**(el.attributes or {}), "deployed_at": "2026-10-19"}
    fs_module.write_element_with_reason(store, el, "deploy-record", "PLAN-1")
    el = store.read_element("MOD-001")
    el.status = ElementStatus.REVIEWED
    store.write_element(el, actor="agent:x", run_id="run-1")
    assert "reason" not in calls[0]
    assert (calls[1]["reason"], calls[1]["caused_by"]) == ("deploy-record", "PLAN-1")
    assert (calls[2]["reason"], calls[2]["caused_by"]) == ("status", "run-1")
    assert calls[2]["before_hash"] == calls[1]["after_hash"]
    with pytest.raises(ValueError):
        store.write_element(el, reason="bogus")


@verifies("COM-1842.bound_model_fingerprint")
def test_fingerprint_one_walk_per_interval(tmp_path: Path, monkeypatch) -> None:
    """COM-1842.bound_model_fingerprint: 100 journal events emitted in one second
    cause at most one tree walk; callers within the interval reuse that walk, and
    a change is picked up by the first walk after the interval ends."""
    import queue

    from src import tracing

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "60000")
    (tmp_path / "project.yaml").write_text("key: test-project\n")
    store = FilesystemStorage(tmp_path)
    store.write_element(_mod("Body"), intent="create")
    walks = []
    real = FilesystemStorage._fingerprint_aspects

    def counting(self, *a, **kw):
        walks.append(1)
        return real(self, *a, **kw)

    monkeypatch.setattr(FilesystemStorage, "_fingerprint_aspects", counting)
    queued = queue.Queue()
    monkeypatch.setattr(tracing, "_op_event_queue", queued)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)

    def emit(i: int) -> None:
        tracing.emit_op_event(
            "op/test",
            "warn",  # admitted at the default trace level, via the trace-level lookup
            f"event {i}",
            project_path=str(tmp_path),
            element_id="MOD-001",
            operation="op",
            element_in_model=True,
        )

    emit(-1)  # first resolution of the element and one-time plugin discovery
    walks.clear()
    store._last_walk = None
    first = store.bound_model_fingerprint()
    assert len(walks) == 1
    started = time.monotonic()
    for i in range(100):
        emit(i)
    assert time.monotonic() - started < 1.0
    assert queued.qsize() >= 101
    for _ in range(5):
        assert store.bound_model_fingerprint() == first
    store.refresh_if_changed()
    assert len(walks) == 1
    el = store.read_element("MOD-001")
    el.title = "Changed"
    store.write_element(el)
    store._last_walk = (time.monotonic_ns() - 120_000 * 1_000_000, first, {})
    store.bound_model_fingerprint()
    assert len(walks) == 2


@verifies("COM-1842.bound_model_fingerprint")
def test_fingerprint_concurrent_one_walk(tmp_path: Path, monkeypatch) -> None:
    """COM-1842.bound_model_fingerprint: six concurrent refresh_if_changed calls
    on an unchanged model run at most one tree walk; callers arriving while the
    walk runs wait for it and share its result, even when the walk outlasts the
    reuse interval.
    """
    import threading

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "1")
    store = FilesystemStorage(tmp_path)
    store.write_element(_mod("Body"), intent="create")
    store.refresh_if_changed()
    known = store._last_fingerprint
    store._last_walk = None
    walks = []
    inside = threading.Event()
    release = threading.Event()
    real = store._fingerprint_aspects

    def slow(**kw):
        walks.append(1)
        inside.set()
        release.wait(5)
        time.sleep(0.05)  # the walk outlasts the 1 ms reuse interval
        return real(**kw)

    monkeypatch.setattr(store, "_fingerprint_aspects", slow)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(store.refresh_if_changed()))
        for _ in range(6)
    ]
    threads[0].start()
    assert inside.wait(5)
    for t in threads[1:]:
        t.start()
    time.sleep(0.2)
    release.set()
    for t in threads:
        t.join(10)
    assert len(walks) == 1
    assert results == [False] * 6
    assert store._last_fingerprint == known


@verifies("COM-515", note="a parent keeps every child written concurrently.")
class TestConcurrentChildWrites:
    """"""

    def test_parallel_child_writes_all_listed_on_parent(self, tmp_path: Path) -> None:
        from concurrent.futures import ThreadPoolExecutor

        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-1",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.DRAFT,
            )
        )
        ids = [f"PERF-{i}" for i in range(200)]

        def write(i: str) -> None:
            store.write_element(
                Element(
                    id=i,
                    aspect="modules",
                    element_type="module",
                    title=i,
                    status=ElementStatus.DRAFT,
                    parent="MOD-1",
                )
            )

        with ThreadPoolExecutor(16) as pool:
            list(pool.map(write, ids))
        assert set(store.read_element("MOD-1").children) == set(ids)


@verifies("COM-702", note="engine source deprecation needs the rule id.")
def test_engine_deprecates_source_only_via_close_released_source(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    el = Element(
        id="SRC-BUG-001",
        aspect="sources",
        element_type="source",
        title="S",
        status=ElementStatus.CONFIRMED,
    )
    store.write_element(el)
    el.status = ElementStatus.DEPRECATED
    with pytest.raises(ValueError, match="close_released_source"):
        store.write_element(el, actor="engine", run_id="r1")
    assert store.read_element("SRC-BUG-001").status == ElementStatus.CONFIRMED
    store.write_element(
        el,
        actor="engine",
        run_id="r1",
        reason="status",
        caused_by="close_released_source",
    )
    assert store.read_element("SRC-BUG-001").status == ElementStatus.DEPRECATED


@verifies("COM-1446", note="in an isolated temporary project carrying the")
def test_write_element_ci_strict_product_mark(tmp_path, monkeypatch, caplog):
    """
    product's key, with CI set and a model lacking COM-511, write_element
    succeeds and both event stores hold its events (SRC-BUG-1167)."""
    import re
    import sqlite3

    from src import tracing
    from src.journal import store as journal_store

    product = tmp_path / "product"
    (product / "aspects" / "modules").mkdir(parents=True)
    (product / "project.yaml").write_text("key: product-model\n", encoding="utf-8")
    # The product's own model holds its marks: any @implements ID under src/
    # that write_element or its transitive helpers check in strict CI mode.
    src_root = Path(__file__).resolve().parents[1] / "src"
    element_ids = {"COM-511", "MOD-004", "MOD-005"}
    for py in src_root.rglob("*.py"):
        txt = py.read_text(encoding="utf-8", errors="ignore")
        for match in re.finditer(r"(?:implements|implements_module)\(([^)]*)\)", txt):
            element_ids.update(
                re.findall(r"""["']([A-Z]+-\d+)(?:\.[^"']*)?["']""", match.group(1))
            )
    for element_id in sorted(element_ids):
        (product / "aspects" / "modules" / f"{element_id}.md").write_text(
            f"---\nid: {element_id}\n---\n", encoding="utf-8"
        )
    monkeypatch.setattr(tracing, "__file__", str(product / "src" / "tracing.py"))
    project = tmp_path  # bound by the bound_project fixture
    (project / "project.yaml").write_text("key: product-model\n", encoding="utf-8")
    monkeypatch.setenv("CI", "1")
    monkeypatch.delenv("SPEC_EDITOR_IMPLEMENTS_MODE", raising=False)
    assert tracing._implements_mode() == "strict"

    storage = FilesystemStorage(project)
    storage.write_element(
        Element(id="MOD-001", aspect="modules", element_type="module", title="M")
    )
    result = storage.write_element(
        Element(id="COM-5001", aspect="modules", element_type="component", title="T")
    )

    assert result.element_id == "COM-5001"
    assert not list((project / "aspects").rglob("COM-511.md"))
    assert tracing._model_has_element("COM-511", product_mark=True) is True
    tracing.drain_op_events(timeout=5)
    changed = journal_store.load_events(project, kinds=["element/changed"])
    assert "COM-5001" in [event.payload["element_id"] for event in changed]
    with sqlite3.connect(journal_store.op_db_path(project)) as connection:
        rows = connection.execute(
            "SELECT element_id, operation FROM op_events "
            "WHERE event = 'op/write_element'"
        ).fetchall()
    assert ("COM-5001", "write_element") in rows
    assert "journal event dropped" not in caplog.text


def _confirmed_source(store, content):
    el = Element(
        id="SRC-001",
        aspect="sources",
        element_type="source",
        title="S",
        content=content,
        status=ElementStatus.CONFIRMED,
    )
    store.write_element(el)
    return el


@verifies("COM-2088", note="added points to a confirmed source are refused.")
def test_refuse_points_on_confirmed_source(tmp_path):
    """"""
    from src.storage.models import PointsOnConfirmedSourceRefusedError

    store = FilesystemStorage(tmp_path)
    _confirmed_source(store, "one\ntwo")
    new = Element(
        id="SRC-001",
        aspect="sources",
        element_type="source",
        title="S",
        content="one\ntwo\nthree",
        status=ElementStatus.CONFIRMED,
    )
    with pytest.raises(PointsOnConfirmedSourceRefusedError, match="new source"):
        store.write_element(new)
    stored = store.read_element("SRC-001")
    assert stored.content.strip() == "one\ntwo"
    assert stored.status == ElementStatus.CONFIRMED


@verifies("COM-2088", note="no added points, or another status, is as before.")
def test_refuse_points_on_confirmed_source_unaffected_cases(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    _confirmed_source(store, "one\ntwo")
    same = Element(
        id="SRC-001",
        aspect="sources",
        element_type="source",
        title="S2",
        content="one",
        status=ElementStatus.CONFIRMED,
    )
    store.write_element(same)
    draft = Element(
        id="SRC-002",
        aspect="sources",
        element_type="source",
        title="D",
        content="one",
        status=ElementStatus.DRAFT,
    )
    store.write_element(draft)
    draft.content = "one\ntwo"
    store.write_element(draft)
    assert store.read_element("SRC-002").content.strip() == "one\ntwo"


@verifies(
    "COM-1296", note="a write that took over 30 s is named; a faster write is not."
)
def test_write_over_30s_invariant(tmp_path: Path) -> None:
    """"""
    from datetime import UTC, datetime

    from src.journal.store import append_op_events
    from src.mcp.invariants import check_write_over_30s

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n", encoding="utf-8")
    now = datetime.now(UTC)
    append_op_events(
        tmp_path,
        [
            {
                "ts": now.isoformat(),
                "element_id": eid,
                "operation": "write_element",
                "event": "op/write_element",
                "level": "info",
                "message": "w",
                "duration_ms": ms,
            }
            for eid, ms in (("COM-1", 31_000), ("COM-2", 29_000), ("COM-3", 400_000))
        ],
    )
    assert check_write_over_30s(tmp_path, [], now) == ["COM-1", "COM-3"]


@verifies("COM-2145")
def test_parent_update_lock_order(tmp_path: Path) -> None:
    """COM-2145: a parent update and a child creation never wait for each other."""
    store = FilesystemStorage(tmp_path)
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Parent",
            status=ElementStatus.DRAFT,
        )
    )
    errors: list[BaseException] = []

    def create_children() -> None:
        try:
            for n in range(2, 8):
                store.write_element(
                    Element(
                        id=f"MOD-{n:03d}",
                        aspect="modules",
                        element_type="component",
                        title=f"Child {n}",
                        status=ElementStatus.DRAFT,
                        parent="MOD-001",
                    )
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def update_parent() -> None:
        try:
            for _ in range(6):
                with store.parent_update_lock():
                    parent = store.read_element("MOD-001")
                    store.write_element(parent)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=create_children, daemon=True),
        threading.Thread(target=update_parent, daemon=True),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "lock-order deadlock"
    assert not errors
    assert {"MOD-002", "MOD-007"} <= set(store.read_element("MOD-001").children)


@verifies("COM-410")
class TestValidateFixRelocate:
    """"""

    @staticmethod
    def _seed(tmp_path: Path) -> Path:
        mods = tmp_path / "aspects" / "modules"
        mods.mkdir(parents=True)
        (mods / "MOD-001.md").write_text(
            "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
            "title: Parent\nstatus: draft\n---\n",
            encoding="utf-8",
        )
        (mods / "MOD-002.md").write_text(
            "---\nid: MOD-002\naspect: modules\nelement_type: module\n"
            "title: Child\nstatus: draft\nparent: MOD-001\n---\n",
            encoding="utf-8",
        )
        return mods

    def test_summary_has_undo_and_is_idempotent(self, tmp_path: Path) -> None:
        from src.storage.filesystem import relocate_summary

        mods = self._seed(tmp_path)
        store = FilesystemStorage(tmp_path)
        dry = relocate_summary(store, dry_run=True)
        assert [m["id"] for m in dry["moved"]] == ["MOD-002"]
        assert (mods / "MOD-002.md").is_file()

        out = relocate_summary(store, aspect="modules")
        assert out["moved"] == [
            {
                "id": "MOD-002",
                "from": "modules/MOD-002.md",
                "to": "modules/MOD-001/MOD-002.md",
            }
        ]
        assert out["undo"] == [
            {"from": "modules/MOD-001/MOD-002.md", "to": "modules/MOD-002.md"}
        ]
        assert out["skipped"] == []
        again = relocate_summary(store)
        assert again["moved"] == [] and again["undo"] == []

    def test_occupied_target_is_skipped_not_overwritten(self, tmp_path: Path) -> None:
        mods = self._seed(tmp_path)
        (mods / "MOD-001").mkdir()
        store = FilesystemStorage(tmp_path)
        (mods / "MOD-001" / "MOD-002.md").write_text("other", encoding="utf-8")
        skipped: list[tuple[str, str]] = []
        moved = store.relocate_misplaced(skipped=skipped)
        assert moved == []
        assert skipped and skipped[0][0] == "MOD-002"
        assert (mods / "MOD-001" / "MOD-002.md").read_text() == "other"

    def test_validate_fix_cli_moves_and_prints_undo(self, tmp_path: Path) -> None:
        from click.testing import CliRunner

        from src.cli.commands import cli

        mods = self._seed(tmp_path)
        (tmp_path / "methodology.yaml").write_text(
            SAMPLE_METHODOLOGY_PATH.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        res = CliRunner().invoke(
            cli, ["validate", "-p", str(tmp_path), "--fix", "--aspect", "modules"]
        )
        assert "moved" in res.output and "Undo" in res.output, res.output
        assert (mods / "MOD-001" / "MOD-002.md").is_file()
        bad = CliRunner().invoke(
            cli, ["validate", "-p", str(tmp_path), "--aspect", "x"]
        )
        assert bad.exit_code != 0

    @verifies("COM-2132", note="fix_element_paths: parents first, journaled,")
    def test_validate_fix_moves_to_parent_chain(self, tmp_path: Path) -> None:
        """
        summary with an undo list, content unchanged, second run moves nothing."""
        from src.journal.store import load_events
        from src.storage.filesystem import relocate_summary

        mods = self._seed(tmp_path)
        grandchild = (
            "---\nid: COM-003\naspect: modules\nelement_type: component\n"
            "title: Grandchild\nstatus: draft\nparent: MOD-002\n---\nBody\n"
        )
        (mods / "COM-003.md").write_text(grandchild, encoding="utf-8")
        store = FilesystemStorage(tmp_path)

        out = relocate_summary(store)
        assert out["moved"] == [
            {
                "id": "MOD-002",
                "from": "modules/MOD-002.md",
                "to": "modules/MOD-001/MOD-002.md",
            },
            {
                "id": "COM-003",
                "from": "modules/COM-003.md",
                "to": "modules/MOD-001/MOD-002/COM-003.md",
            },
        ]
        assert out["undo"] == [
            {"from": "modules/MOD-001/MOD-002/COM-003.md", "to": "modules/COM-003.md"},
            {"from": "modules/MOD-001/MOD-002.md", "to": "modules/MOD-002.md"},
        ]
        assert out["skipped"] == []
        moved_file = mods / "MOD-001" / "MOD-002" / "COM-003.md"
        assert moved_file.read_text(encoding="utf-8") == grandchild
        assert not (mods / "MOD-002.md").exists()
        assert not (mods / "COM-003.md").exists()

        events = load_events(tmp_path, kinds=["element/moved"])
        assert [
            (e.payload["element_id"], e.payload["from_path"], e.payload["to_path"])
            for e in events
        ] == [(m["id"], m["from"], m["to"]) for m in out["moved"]]

        again = relocate_summary(store)
        assert again["moved"] == [] and again["undo"] == []


@verifies("COM-1286", note="migrate_command_steps: no relayout option, and")
def test_migrate_has_no_relayout_option(tmp_path: Path) -> None:
    """
    neither --dry-run nor a real run lists or moves a nested element file."""
    from click.testing import CliRunner

    from src.cli.commands import cli

    modules = tmp_path / "aspects" / "modules"
    (modules / "MOD-001").mkdir(parents=True)
    (modules / "MOD-001.md").write_text(
        "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
        "title: Parent\nstatus: draft\n---\n",
        encoding="utf-8",
    )
    (modules / "MOD-001" / "COM-172.md").write_text(
        "---\nid: COM-172\naspect: modules\nelement_type: component\n"
        "title: Child\nstatus: draft\nparent: MOD-001\n---\n",
        encoding="utf-8",
    )
    before = sorted(
        (p.relative_to(tmp_path), p.read_bytes())
        for p in (tmp_path / "aspects").rglob("*.md")
    )
    runner = CliRunner()

    help_out = runner.invoke(cli, ["migrate", "--help"]).output
    assert "--relayout" not in help_out.lower()
    flagged = runner.invoke(
        cli, ["migrate", "-p", str(tmp_path), "--dry-run", "--relayout-elements"]
    )
    assert flagged.exit_code != 0

    dry = runner.invoke(cli, ["migrate", "-p", str(tmp_path), "--dry-run"])
    assert "COM-172" not in dry.output and "element paths" not in dry.output
    runner.invoke(cli, ["migrate", "-p", str(tmp_path), "--yes"])
    after = sorted(
        (p.relative_to(tmp_path), p.read_bytes())
        for p in (tmp_path / "aspects").rglob("*.md")
    )
    assert after == before


def _two_registered_projects(tmp_path: Path) -> tuple[Path, Path]:
    """Projects A (key aaa) and B (key bbb), both in the isolated registry."""
    from src.config.project_registry import register_project, registry_home

    roots = []
    for name, key in (("A", "aaa"), ("B", "bbb")):
        root = tmp_path / "projects" / name
        (root / "aspects").mkdir(parents=True)
        (root / "project.yaml").write_text(f"key: {key}\n", encoding="utf-8")
        register_project(registry_home(), key, root)
        roots.append(root.resolve())
    return roots[0], roots[1]


def _project_files(root: Path) -> list[tuple[str, bytes]]:
    return sorted(
        (str(p.relative_to(root)), p.read_bytes())
        for p in (root / "aspects").rglob("*")
        if p.is_file()
    )


async def _write_source(storage, root: Path, **identity) -> dict:
    from src.agents import tools
    from src.config.methodology import load_methodology

    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    caller = tools._tool_caller.set("owner")
    project = tools._tool_project_path.set(str(root))
    try:
        return await tools.write_element_tool(
            storage,
            methodology,
            aspect="sources",
            element_type="source",
            title="Captured Copilot prompt",
            content="Add a Matomo link",
            tags=["copilot-chat", "auto-captured"],
            intent="create",
            **identity,
        )
    finally:
        tools._tool_project_path.reset(project)
        tools._tool_caller.reset(caller)


@verifies("COM-1626.guard_write_project", note="a keyless write_element whose")
async def test_guard_write_project_foreign_path_keyless(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    project_path is another project's path is refused naming that path, and
    nothing is written (COM-1626#AC-9)."""
    from src.mcp.server import MCPHandler

    monkeypatch.setattr(MCPHandler, "_get_state", lambda self, p: {})
    a_root, b_root = _two_registered_projects(tmp_path)
    store_a = FilesystemStorage(a_root)
    before = _project_files(a_root)

    r = await _write_source(store_a, a_root, project_path=str(b_root))

    assert r["status"] == "error" and r["error"] == "project/mismatch", r
    assert str(b_root) in r["message"] and "aaa" in r["message"]
    assert store_a.list_all() == []
    assert _project_files(a_root) == before
    assert _project_files(b_root) == []

    engine = MCPHandler(project_path=a_root, project_key="aaa")
    refusal = engine.guard_write_project("write_element", None, str(b_root))
    assert refusal["error"] == "project/mismatch"
    assert refusal["caller"] == {"key": "", "path": str(b_root)}


@verifies("COM-2144.route_chat_capture", note="in an isolated home with two")
async def test_chat_capture_isolated_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    registered projects, a capture addressed to B lands in B with an
    element/changed journal record and leaves A unchanged (COM-2144#AC-4)."""
    from src import tracing
    from src.config.project_identity import caller_identity
    from src.journal.reader import JournalReader

    a_root, b_root = _two_registered_projects(tmp_path)
    # The write runs in B's engine, a process bound to project B.
    monkeypatch.setattr(tracing, "_process_project", None)
    tracing.bind_process_project(b_root)
    store_a = FilesystemStorage(a_root)
    store_b = FilesystemStorage(b_root)
    a_before = _project_files(a_root)

    r = await _write_source(store_b, b_root, **caller_identity(b_root))
    assert r["status"] == "ok", r
    src_id = r["element_id"]
    tracing.drain_op_events()

    written = store_b.read_element(src_id)
    assert written.aspect == "sources"
    assert {"copilot-chat", "auto-captured"} <= set(written.tags)
    changed = [
        e.payload["element_id"]
        for e in JournalReader(b_root).iter_events(kinds=["element/changed"])
    ]
    assert src_id in changed

    store_a._rebuild_index()
    assert store_a.list_all() == []
    assert _project_files(a_root) == a_before
    assert list(JournalReader(a_root).iter_events(kinds=["element/changed"])) == []


@verifies("COM-521")
def test_dedupe_scope_parent_type(tmp_path: Path) -> None:
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_com519_el("MOD-001", "Parent A"), intent="create")
    store.write_element(_com519_el("MOD-002", "Parent B"), intent="create")
    first = _com519_el("MOD-003", "Field")
    first.parent = "MOD-001"
    store.write_element(first, intent="create")

    # Same parent, type and aspect: merged into the kept element.
    same = _com519_el("MOD-004", "Field")
    same.parent = "MOD-001"
    result = store.write_element(same, intent="create", dedupe_by_title=True)
    assert result.merged is True and result.element_id == "MOD-003"
    assert store.exists("MOD-004") is False
    assert ("MOD-004", "created") not in _com519_actions(tmp_path)

    # Another parent: created, not merged.
    other_parent = _com519_el("MOD-005", "Field")
    other_parent.parent = "MOD-002"
    result = store.write_element(other_parent, intent="create", dedupe_by_title=True)
    assert result.merged is False and result.element_id == "MOD-005"
    assert store.exists("MOD-005") is True

    # Another element type: created, not merged.
    other_type = _com519_el("MOD-006", "Field")
    other_type.parent = "MOD-001"
    other_type.element_type = "component"
    result = store.write_element(other_type, intent="create", dedupe_by_title=True)
    assert result.merged is False and result.element_id == "MOD-006"
    assert store.exists("MOD-006") is True


@verifies("COM-2039")
def test_deprecate_with_live_children(tmp_path: Path) -> None:
    """
    @implements pytest -q tests/test_filesystem_storage.py -k deprecate_with_live_children
    """
    from src.storage.models import DeprecateWithLiveChildrenError

    store = FilesystemStorage(tmp_path)
    store.write_element(_com519_el("MOD-001", "Parent"), intent="create")
    child = _com519_el("MOD-002", "Child")
    child.parent = "MOD-001"
    store.write_element(child, intent="create")

    parent = store.read_element("MOD-001")
    parent.status = ElementStatus.DEPRECATED
    with pytest.raises(DeprecateWithLiveChildrenError):
        store.write_element(parent, actor="t")
    assert store.read_element("MOD-001").status != ElementStatus.DEPRECATED

    child = store.read_element("MOD-002")
    child.status = ElementStatus.DEPRECATED
    store.write_element(child, actor="t")
    store.write_element(parent, actor="t")
    assert store.read_element("MOD-001").status == ElementStatus.DEPRECATED


@verifies("COM-744", note="tested_at is written and read back as an attribute only.")
def test_tested_at_attribute_roundtrip(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    el = _com519_el("MOD-001", "Verified")
    el.attributes["tested_at"] = "2026-11-16T10:12:39.765Z"
    store.write_element(el, intent="create")
    back = store.read_element("MOD-001")
    assert back.attributes["tested_at"] == "2026-11-16T10:12:39.765Z"
    assert "tested_at" not in back.relationships


@verifies(
    "COM-744",
    note="a legacy tested_at relationship record loads as the attribute.",
)
def test_tested_at_legacy_relationship_loads():
    """"""
    from src.storage.parser import frontmatter_to_element

    el = frontmatter_to_element(
        {
            "aspect": "modules",
            "element_type": "module",
            "id": "MOD-001",
            "title": "Verified",
            "status": "tested",
            "relationships": {
                "tested_at": [
                    {"role": "tested_at", "target": "2026-11-16T10:12:39.765Z"}
                ]
            },
        },
        "body",
    )
    assert el.attributes["tested_at"] == "2026-11-16T10:12:39.765Z"
    assert "tested_at" not in el.relationships


def _violates_store(
    tmp_path, source_status=ElementStatus.DRAFT, target_status=ElementStatus.DRAFT
):
    from src.storage.models import RelationshipEntry

    store = FilesystemStorage(tmp_path)
    target = _com519_el("MOD-002", "Target")
    target.status = target_status
    store.write_element(target, intent="create")
    source = _com519_el("MOD-001", "Source")
    source.status = source_status
    source.relationships["violates"] = [
        RelationshipEntry(role="violates", target="MOD-002")
    ]
    store.write_element(source, intent="create")
    return store


@verifies(
    "COM-2458",
    note="a violates self-link is refused across every write path while other relationship types stay unaffected.",
)
def test_refuse_self_violates(tmp_path):
    """"""
    import asyncio

    from src.agents.tools import (
        add_relationship_tool,
        system_caller,
        write_element_tool,
    )
    from src.config.methodology import load_methodology
    from src.journal.reader import JournalReader
    from src.storage.models import RelationshipEntry, SelfViolatesRefusedError

    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    store = FilesystemStorage(tmp_path)
    store.write_element(_com519_el("CON-112", "Self"), intent="create")
    store.write_element(_com519_el("MOD-002", "Other"), intent="create")

    # 1. add_relationship_tool refuses self-violates and writes nothing.
    before = JournalReader(tmp_path).last_seq()
    result = asyncio.run(add_relationship_tool(store, "CON-112", "violates", "CON-112"))
    assert result["status"] == "error"
    assert "CON-112" in result["message"]
    assert "violates" not in store.read_element("CON-112").relationships
    assert JournalReader(tmp_path).last_seq() == before

    # 2. FilesystemStorage.write_element refuses self-violates and writes nothing.
    el = store.read_element("CON-112")
    el.relationships["violates"] = [
        RelationshipEntry(role="violates", target="CON-112")
    ]
    with pytest.raises(SelfViolatesRefusedError, match="CON-112"):
        store.write_element(el)
    assert "violates" not in store.read_element("CON-112").relationships
    assert JournalReader(tmp_path).last_seq() == before

    # 3. write_element_tool refuses self-violates and writes nothing.
    with system_caller(str(tmp_path)):
        tool_res = asyncio.run(
            write_element_tool(
                store,
                methodology,
                aspect="modules",
                element_type="module",
                id="CON-112",
                title="Self",
                intent="update",
                relationships={"violates": [{"role": "violates", "target": "CON-112"}]},
            )
        )
    assert tool_res["status"] == "error"
    assert "CON-112" in tool_res["message"]
    assert "violates" not in store.read_element("CON-112").relationships
    assert JournalReader(tmp_path).last_seq() == before

    # Other relationship types and non-self violates links remain unaffected.
    ok_other_type = asyncio.run(
        add_relationship_tool(store, "CON-112", "relates_to", "CON-112")
    )
    assert ok_other_type["status"] == "ok"
    assert [
        e.target for e in store.read_element("CON-112").relationships["relates_to"]
    ] == ["CON-112"]

    ok_non_self = asyncio.run(
        add_relationship_tool(store, "CON-112", "violates", "MOD-002")
    )
    assert ok_non_self["status"] == "ok"
    assert [
        e.target for e in store.read_element("CON-112").relationships["violates"]
    ] == ["MOD-002"]


@verifies(
    "COM-1808", note="resolved_at and the plan are set once; open links stay open."
)
def test_resolve_violates_links(tmp_path):
    """"""
    from src.storage.violates import resolve_violates_links

    store = _violates_store(tmp_path)
    assert resolve_violates_links(store, "PLAN-1") == []

    store = _violates_store(tmp_path / "a", source_status=ElementStatus.CONFIRMED)
    assert resolve_violates_links(store, "PLAN-1") == ["MOD-001->MOD-002"]
    link = store.read_element("MOD-001").relationships["violates"][0]
    assert link.resolved_at and link.resolved_by == "PLAN-1"
    assert resolve_violates_links(store, "PLAN-2") == []
    assert (
        store.read_element("MOD-001").relationships["violates"][0].resolved_by
        == "PLAN-1"
    )

    store = _violates_store(tmp_path / "b", target_status=ElementStatus.DEPRECATED)
    assert resolve_violates_links(store, "v1.4.0", element_id="MOD-002") == [
        "MOD-001->MOD-002"
    ]


@verifies("COM-2694", "COM-2694.serve_fingerprint_waiters", note="with three threads")
def test_fingerprint_waiter_two_walks(tmp_path: Path, monkeypatch) -> None:
    """
    re-fingerprinting in a loop, a fourth caller gets a fingerprint within two
    walk durations (A1)."""
    import threading
    import time

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")
    store = FilesystemStorage(tmp_path)
    store.write_element(_mod("Body"), intent="create")
    walk_s = 0.1
    real = store._fingerprint_aspects

    def slow(*a, **k):
        time.sleep(walk_s)
        return real(*a, **k)

    monkeypatch.setattr(store, "_fingerprint_aspects", slow)
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            store.bound_model_fingerprint()

    threads = [threading.Thread(target=loop) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        time.sleep(walk_s * 2)
        for _ in range(3):
            walks_before = store._walks_done
            t0 = time.monotonic()
            fingerprint = store.bound_model_fingerprint()
            waited = time.monotonic() - t0
            assert isinstance(fingerprint, tuple) and len(fingerprint) == 2
            assert store._walks_done - walks_before <= 2
            assert waited <= walk_s * 2 + 0.15
    finally:
        stop.set()
        for t in threads:
            t.join()


@verifies("COM-1842.bound_model_fingerprint")
def test_fingerprint_silent(tmp_path: Path, monkeypatch) -> None:
    """COM-1842.bound_model_fingerprint: 1000 calls emit no info operation event."""
    from src import tracing

    assert FilesystemStorage.bound_model_fingerprint.__emits_op_events__ is False
    assert FilesystemStorage._coalesced_fingerprint.__emits_op_events__ is False
    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")
    store = FilesystemStorage(tmp_path)
    store.write_element(_mod("Body"), intent="create")
    emitted = []
    monkeypatch.setattr(
        tracing, "emit_op_event", lambda *a, **k: emitted.append((a, k))
    )
    for _ in range(1000):
        store.bound_model_fingerprint()

    def own(event) -> bool:
        args, kwargs = event
        names = " ".join(
            str(v)
            for v in (
                kwargs.get("element_id"),
                kwargs.get("operation"),
                kwargs.get("address"),
                *args[:1],
            )
        )
        return "COM-1842" in names or "fingerprint" in names

    assert [e for e in emitted if own(e)] == []


@verifies("COM-2553", note="drop_removed_attribute")
def test_write_drops_removed_attribute(tmp_path: Path) -> None:
    """COM-2553.drop_removed_attribute: an update of an element whose file
    carries live_signal succeeds and the written file has no live_signal key."""
    import frontmatter

    store = FilesystemStorage(tmp_path)
    store.write_element(_mod("Body"), intent="create")
    path = next((tmp_path / "aspects").rglob("MOD-001.md"))
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("\n---", "\nlive_signal:\n  kind: invariant\n  name: x\n---", 1),
        encoding="utf-8",
    )
    assert "live_signal" in frontmatter.load(path).metadata

    store.write_element(_mod("Updated"), intent="update")

    assert "live_signal" not in frontmatter.load(path).metadata
    assert "live_signal" not in store.read_element("MOD-001").attributes
    assert store.read_element("MOD-001").content.strip() == "Updated"


@verifies("COM-2685", note="refuse_non_element_id")
def test_refuse_non_element_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """COM-2685.refuse_non_element_id: read_element refuses a criterion id
    (AC-5) and a run id with a typed error, before any index lookup -- the
    index is not refreshed and no file is read; a well-formed absent id
    still reads as before (KeyError)."""
    from src.storage import filesystem as fs_mod
    from src.storage.models import NonElementIdError

    store = FilesystemStorage(tmp_path)
    store.write_element(_mod("Body"), intent="create")

    touched: list[str] = []
    real_refresh = store.refresh_if_changed
    real_resolve = store._resolve_path
    real_parse = fs_mod.parse_md_file

    def refresh(*a, **k):
        touched.append("refresh")
        return real_refresh(*a, **k)

    def resolve(*a, **k):
        touched.append("resolve")
        return real_resolve(*a, **k)

    def parse(*a, **k):
        touched.append("parse")
        return real_parse(*a, **k)

    monkeypatch.setattr(store, "refresh_if_changed", refresh)
    monkeypatch.setattr(store, "_resolve_path", resolve)
    monkeypatch.setattr(fs_mod, "parse_md_file", parse)

    for bad in ("AC-5", "MOD-001#AC-5", "coder-3fa2b1c4d5e6", "3fa2b1c4d5e6"):
        with pytest.raises(NonElementIdError) as info:
            store.read_element(bad)
        assert info.value.element_id == bad
        assert bad in str(info.value)
    assert touched == []

    # A well-formed id behaves as before: present reads, absent is KeyError.
    assert store.read_element("MOD-001").content.strip() == "Body"
    assert "resolve" in touched
    with pytest.raises(KeyError) as missing:
        store.read_element("MOD-999")
    assert not isinstance(missing.value, NonElementIdError)


@verifies(
    "COM-2458",
    note="existing violates self-links (like CON-112) are removed through remove_relationship_tool and journalled.",
)
def test_remove_self_violates_links(tmp_path, monkeypatch):
    """"""
    import src.agents.tools as agent_tools
    from src.journal.reader import JournalReader
    from src.storage.models import RelationshipEntry
    from src.storage.parser import write_md_file
    from src.storage.violates import remove_self_violates

    store = FilesystemStorage(tmp_path)
    store.write_element(_com519_el("CON-112", "Self"), intent="create")
    store.write_element(_com519_el("REQ-001", "Target"), intent="create")

    # Plant an existing violates self-link on disk (like legacy CON-112) alongside
    # a non-self violates link and another relationship type.
    legacy = store.read_element("CON-112")
    legacy.relationships["violates"] = [
        RelationshipEntry(role="violates", target="CON-112"),
        RelationshipEntry(role="violates", target="REQ-001"),
    ]
    legacy.relationships["relates_to"] = [
        RelationshipEntry(role="relates_to", target="REQ-001")
    ]
    md_path = tmp_path / "aspects" / store._index["CON-112"]
    write_md_file(md_path, legacy)
    store = FilesystemStorage(tmp_path)

    calls: list[tuple[str, str, str]] = []
    real_remove = agent_tools.remove_relationship_tool

    async def _spy_remove(storage, source_id, rel_type, target_id):
        calls.append((source_id, rel_type, target_id))
        return await real_remove(storage, source_id, rel_type, target_id)

    monkeypatch.setattr(agent_tools, "remove_relationship_tool", _spy_remove)

    before = JournalReader(tmp_path).last_seq()
    assert remove_self_violates(store) == ["CON-112"]
    assert calls == [("CON-112", "violates", "CON-112")]

    # No element has a violates link to itself afterwards; non-self links stay.
    for summary in store.list_all():
        el = store.read_element(summary.id)
        assert all(e.target != el.id for e in el.relationships.get("violates", []))
    after_el = store.read_element("CON-112")
    assert [e.target for e in after_el.relationships.get("violates", [])] == ["REQ-001"]
    assert [e.target for e in after_el.relationships.get("relates_to", [])] == [
        "REQ-001"
    ]

    # Removal was journalled as an element/changed event on CON-112.
    assert JournalReader(tmp_path).last_seq() > before
    events = [
        e
        for e in JournalReader(tmp_path).iter_events(
            kinds=["element/changed"], min_seq=before + 1
        )
        if e.payload.get("element_id") == "CON-112"
    ]
    assert events

    # Idempotent once cleared.
    assert remove_self_violates(store) == []


@verifies(
    "COM-3020",
    "COM-3020.shared_storage",
    "COM-3020.refresh_if_changed",
    "COM-3020.refresh_in_background",
)
def test_hundred_shared_storage_calls_in_sweep_no_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from src.storage import filesystem as fs

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "60000")
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})

    # Seed one element on disk before opening the server-owned shared storage.
    seed = FilesystemStorage(tmp_path)
    seed.write_element(_com519_el("MOD-001", "Initial"), intent="create")

    fs.mark_storage_owner(tmp_path)
    store = fs.shared_storage(tmp_path)
    assert isinstance(store, FilesystemStorage)

    main_tid = threading.get_ident()
    walk_threads: list[tuple[int, str]] = []
    real_walk = store._fingerprint_aspects

    def spy_walk(*args, **kwargs):
        walk_threads.append((threading.get_ident(), threading.current_thread().name))
        return real_walk(*args, **kwargs)

    monkeypatch.setattr(store, "_fingerprint_aspects", spy_walk)

    # 1. 100 calls to shared_storage and refresh_if_changed inside a sweep on an
    # unchanged model within the reuse interval perform zero walks.
    for _ in range(100):
        assert fs.shared_storage(tmp_path) is store
        assert store.refresh_if_changed() is False
    assert walk_threads == []

    # 2. Once the reuse interval expires, foreign-change detection runs only on
    # a background thread; 100 foreground calls return immediately without
    # waiting for the blocked background walk and without walking synchronously.
    walking = threading.Event()
    release = threading.Event()
    bg_done = threading.Event()

    def blocked_walk(*args, **kwargs):
        walk_threads.append((threading.get_ident(), threading.current_thread().name))
        walking.set()
        assert release.wait(10)
        try:
            return real_walk(*args, **kwargs)
        finally:
            bg_done.set()

    monkeypatch.setattr(store, "_fingerprint_aspects", blocked_walk)
    store._last_walk = (
        time.monotonic_ns() - 120_000 * 1_000_000,
        store._last_fingerprint,
        {},
    )

    try:
        for _ in range(100):
            assert fs.shared_storage(tmp_path) is store
            assert store.refresh_if_changed() is False
        assert walking.wait(5)
        assert not release.is_set()
        assert len(walk_threads) == 1
        assert walk_threads[0][0] != main_tid
        assert walk_threads[0][1] == "model-refresh"
    finally:
        release.set()

    assert bg_done.wait(5)
    # Wait for the background thread to release _background_refresh.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if store._background_refresh.acquire(blocking=False):
            store._background_refresh.release()
            break
        time.sleep(0.01)

    # 3. Further refresh_in_background calls within the reuse interval do not walk again.
    monkeypatch.setattr(store, "_fingerprint_aspects", spy_walk)
    for _ in range(10):
        store.refresh_in_background()
    assert len(walk_threads) == 1

    # 4. After the reuse interval expires, refresh_in_background picks up a foreign
    # file on disk in one background walk; still zero synchronous walks.
    foreign = tmp_path / "aspects" / "modules" / "MOD-002.md"
    foreign.write_text(
        "---\nid: MOD-002\naspect: modules\nelement_type: module\n"
        "title: Foreign\nstatus: draft\n---\nBody\n",
        encoding="utf-8",
    )
    store._last_walk = (
        time.monotonic_ns() - 120_000 * 1_000_000,
        store._last_fingerprint,
        {},
    )
    store.refresh_in_background()

    deadline = time.monotonic() + 5
    while not store.exists("MOD-002") and time.monotonic() < deadline:
        time.sleep(0.02)
    assert store.exists("MOD-002")
    assert store.read_element("MOD-002").title == "Foreign"
    assert len(walk_threads) == 2
    assert all(tid != main_tid for tid, _ in walk_threads)


@verifies(
    "COM-3020",
    "COM-3020.shared_storage",
    "COM-3020.refresh_if_changed",
)
def test_engine_read_path_1000_reads_concurrent_writes_no_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import threading
    from typing import Any

    from src.storage import filesystem as fs

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "60000")
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})

    # Seed initial elements before opening the server-owned shared storage.
    seed = FilesystemStorage(tmp_path)
    base_ids = [f"MOD-{i:03d}" for i in range(1, 11)]
    for eid in base_ids:
        seed.write_element(_com519_el(eid, f"Initial {eid}"), intent="create")
    seed.close_watcher()

    fs._shared_storage_cache.clear()
    fs.mark_storage_owner(tmp_path)
    store = fs.shared_storage(tmp_path)
    assert isinstance(store, FilesystemStorage)

    try:
        reader_tid = threading.get_ident()
        reader_fingerprint_calls: list[int] = []
        fingerprint_scandir_calls: list[str] = []
        in_fingerprint = threading.local()

        real_fingerprint = store._fingerprint_aspects
        real_scandir = os.scandir

        def spy_fingerprint(*args, **kwargs):
            if threading.get_ident() == reader_tid:
                reader_fingerprint_calls.append(threading.get_ident())
            in_fingerprint.active = True
            try:
                return real_fingerprint(*args, **kwargs)
            finally:
                in_fingerprint.active = False

        def spy_scandir(path="."):
            if getattr(in_fingerprint, "active", False):
                fingerprint_scandir_calls.append(str(path))
            return real_scandir(path)

        monkeypatch.setattr(store, "_fingerprint_aspects", spy_fingerprint)
        monkeypatch.setattr(fs.os, "scandir", spy_scandir)

        read_cache: dict[str, tuple[tuple[int, int], Any]] = {}

        def cached_read(storage: FilesystemStorage, element_id: str) -> Any:
            try:
                resolved = Path(storage._resolve_path(element_id))
                st = resolved.stat()
                path_key, stamp = str(resolved), (st.st_mtime_ns, st.st_size)
            except Exception:
                path_key, stamp = "", None
            hit = read_cache.get(path_key) if stamp is not None else None
            if hit is not None and hit[0] == stamp:
                return hit[1].model_copy(deep=True)
            el = storage.read_element(element_id)
            if stamp is not None:
                read_cache[path_key] = (stamp, el.model_copy(deep=True))
            return el

        writer_started = threading.Event()
        stop_writer = threading.Event()
        writer_errors: list[BaseException] = []
        created_ids: list[str] = []
        writes_completed = 0

        def writer_loop() -> None:
            nonlocal writes_completed
            writer_started.set()
            try:
                for step in range(30):
                    if stop_writer.is_set() and step >= 10:
                        break
                    target_id = base_ids[step % len(base_ids)]
                    store.write_element(
                        _com519_el(target_id, f"Updated {target_id} v{step}"),
                        intent="update",
                    )
                    writes_completed += 1
                    if step < 10:
                        new_id = f"MOD-{101 + step:03d}"
                        store.write_element(
                            _com519_el(new_id, f"Created {new_id}"),
                            intent="create",
                        )
                        created_ids.append(new_id)
                        writes_completed += 1
            except BaseException as exc:
                writer_errors.append(exc)

        writer = threading.Thread(target=writer_loop, name="concurrent-writer")
        writer.start()
        assert writer_started.wait(5)

        reads_done = 0
        for i in range(1000):
            s = fs.shared_storage(tmp_path, refresh=(i % 2 == 0))
            assert s is store
            assert store.refresh_if_changed() is False
            eid = base_ids[i % len(base_ids)]
            el = cached_read(store, eid)
            assert el.id == eid
            reads_done += 1
            if i % 100 == 0:
                with pytest.raises(KeyError):
                    store._resolve_path("MOD-9999")

        stop_writer.set()
        writer.join(timeout=15)
        assert not writer.is_alive()
        assert writer_errors == []
        assert reads_done == 1000
        assert writes_completed >= 20

        # The held index learned all in-process writes without any full walk.
        for new_id in created_ids:
            assert store.exists(new_id)
            assert cached_read(store, new_id).title == f"Created {new_id}"

        assert reader_fingerprint_calls == []
        assert fingerprint_scandir_calls == []
    finally:
        store.close_watcher()


@verifies("COM-1136")
def test_stale_index(
    bound_project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write on a stale index refreshes incrementally outside the lock,
    journals index_rebuilt, retries if the fingerprint changes before the lock,
    and skips parsing/journaling when the aspects tree is unchanged."""
    from contextlib import contextmanager

    from src.storage import filesystem as fs_mod

    events: list[tuple[str, dict]] = []
    parsed_under_lock: list[bool] = []
    holding = {"lock": False}
    real_emit = fs_mod._emit_event
    real_parse = fs_mod._fast_parse_file_with_base

    def spy_emit(kind, payload=None, **fields):
        if kind == "index_rebuilt":
            events.append((kind, dict(payload or {})))
        return real_emit(kind, payload, **fields)

    def spy_parse(arg, schema=None):
        parsed_under_lock.append(holding["lock"])
        return real_parse(arg, schema=schema)

    stale = FilesystemStorage(tmp_path)
    mod1_path = tmp_path / "aspects" / "modules" / "MOD-001.md"
    mod1_path.parent.mkdir(parents=True, exist_ok=True)
    mod1_path.write_text(
        "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
        "title: Created Elsewhere\nstatus: draft\n---\nExternal body\n",
        encoding="utf-8",
    )
    assert "MOD-001" not in stale._index

    real_lock = stale._interprocess_lock

    @contextmanager
    def tracked_lock():
        with real_lock():
            holding["lock"] = True
            try:
                yield
            finally:
                holding["lock"] = False

    monkeypatch.setattr(stale, "_interprocess_lock", tracked_lock)
    monkeypatch.setattr(fs_mod, "_emit_event", spy_emit)
    monkeypatch.setattr(fs_mod, "_fast_parse_file_with_base", spy_parse)

    stale._last_walk = None
    stale._last_index_rebuilt_emit = None
    stale.close_watcher()

    updated = _com519_el("MOD-001", "Updated On Stale Index")
    updated.status = ElementStatus.REVIEWED
    stale.write_element(updated, intent="update", actor="agent:tester")

    assert stale.read_element("MOD-001").title == "Updated On Stale Index"
    assert stale.read_element("MOD-001").status == ElementStatus.REVIEWED
    assert len(events) == 1
    assert events[0][1]["files_parsed"] == 1
    assert "duration_ms" in events[0][1] and "entry" in events[0][1]
    assert parsed_under_lock == [False]

    # Unchanged tree: no files parsed and no index_rebuilt event emitted.
    events.clear()
    parsed_under_lock.clear()
    stale._last_index_rebuilt_emit = None
    updated.title = "Second Update Without External Changes"
    stale.write_element(updated, intent="update", actor="agent:tester")
    assert events == []
    assert parsed_under_lock == []
    assert (
        stale.read_element("MOD-001").title == "Second Update Without External Changes"
    )
    stale.close_watcher()


@verifies("COM-1136")
def test_slim_model_index_no_duplicate_parse_or_content_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_rebuild_index, refresh_if_changed, and _cache_element retain no full
    element content in _search_cache and no duplicate parsed payloads in
    _PARSE_CACHE across rebuilds or discarded instances, while search matches
    ID, title, and content on demand accurately."""
    import gc
    import importlib.util
    import sys

    from src.storage import filesystem as fs_mod

    proj = tmp_path / "main"
    store = FilesystemStorage(proj)
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Alpha Storage Index",
            status=ElementStatus.DRAFT,
            content="UNIQUE_ALPHA_BODY_MARKER with details.",
        ),
        intent="create",
    )
    store.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Beta Worker Bridge",
            status=ElementStatus.DRAFT,
            content="UNIQUE_BETA_BODY_MARKER for on-demand scan.",
        ),
        intent="create",
    )

    cache_key = str(store._aspects_path.resolve())

    def assert_slim_caches(s: FilesystemStorage) -> None:
        assert dict(s._search_cache) == {}
        assert len(s._search_cache) == 0
        for entry in fs_mod._PARSE_CACHE.values():
            assert len(entry) == 0
            assert list(entry.values()) == []
            assert list(entry.items()) == []

    # Slim after _cache_element writes
    assert_slim_caches(store)
    store._search_cache["MOD-001"] = "eager content should not stick"
    assert_slim_caches(store)

    # Slim after full _rebuild_index
    store._rebuild_index()
    assert_slim_caches(store)

    # Second live instance reuses parsed summaries without re-parsing unchanged
    # files and still leaves zero duplicate payloads in _PARSE_CACHE.
    second = FilesystemStorage(proj)
    assert second._files_parsed == 0
    assert_slim_caches(second)
    second.close_watcher()
    del second
    gc.collect()

    # Slim after external edit + refresh_if_changed()
    ext_path = proj / "aspects" / "modules" / "MOD-003.md"
    ext_path.write_text(
        "---\nid: MOD-003\naspect: modules\nelement_type: module\n"
        "title: Gamma External Element\nstatus: draft\n---\n"
        "UNIQUE_GAMMA_BODY_MARKER added on disk.\n",
        encoding="utf-8",
    )
    st = ext_path.stat()
    os.utime(ext_path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
    store.close_watcher()
    store._last_walk = None
    assert store.refresh_if_changed() is True
    assert store._files_parsed == 1
    assert_slim_caches(store)

    # Search preserves case-insensitive ID, title, and on-demand content matching:
    content_reads: list[Path] = []
    real_read_content = fs_mod._read_element_content

    def spy_read_content(md_file: Path) -> str:
        content_reads.append(md_file)
        return real_read_content(md_file)

    monkeypatch.setattr(fs_mod, "_read_element_content", spy_read_content)

    # ID match (MOD-001 matched via _summary_cache without reading MOD-001.md)
    id_hits = store.search("mod-001")
    assert [s.id for s in id_hits] == ["MOD-001"]
    assert all(p.name != "MOD-001.md" for p in content_reads)

    # Title match (MOD-002 matched via _summary_cache without reading MOD-002.md)
    content_reads.clear()
    title_hits = store.search("worker bridge")
    assert [s.id for s in title_hits] == ["MOD-002"]
    assert all(p.name != "MOD-002.md" for p in content_reads)

    # Content match (scanned on demand from disk, case-insensitive)
    content_reads.clear()
    body_hits = store.search("unique_gamma_body_marker")
    assert [s.id for s in body_hits] == ["MOD-003"]
    assert any(p.name == "MOD-003.md" for p in content_reads)

    # Frontmatter keys do not falsely match when absent from ID, title, and body
    assert store.search("element_type") == []
    assert store.search("") == []

    # Pagination and updates/deletes stay accurate
    all_mod = store.search("mod-00", offset=1, limit=1)
    assert len(all_mod) == 1
    mod2 = store.read_element("MOD-002")
    mod2.content = "REPLACED_DELTA_CONTENT_TOKEN"
    store.write_element(mod2, intent="update")
    assert store.search("unique_beta_body_marker") == []
    assert [s.id for s in store.search("replaced_delta_content_token")] == ["MOD-002"]
    store.delete_element("MOD-003")
    assert store.search("unique_gamma_body_marker") == []
    assert_slim_caches(store)

    # Discarded storage instances retain nothing in _PARSE_CACHE
    ephemeral_dir = tmp_path / "ephemeral"
    ephemeral = FilesystemStorage(ephemeral_dir)
    ephemeral.write_element(
        Element(
            id="MOD-900",
            aspect="modules",
            element_type="module",
            title="Ephemeral",
            status=ElementStatus.DRAFT,
            content="Ephemeral content",
        ),
        intent="create",
    )
    ephemeral._rebuild_index()
    ephemeral_key = str(ephemeral._aspects_path.resolve())
    assert ephemeral_key in fs_mod._PARSE_CACHE
    ephemeral.close_watcher()
    del ephemeral
    gc.collect()
    assert ephemeral_key not in fs_mod._PARSE_CACHE

    # Core bridge StoreView('search') parity when native core is available
    if importlib.util.find_spec("spec_editor_core") is not None:
        bridge_dir = (
            Path(__file__).resolve().parents[1]
            / "crates/se-core-py/python/spec_editor_core_bridge"
        )
        pkg_name = "_bridge_slim_search_test"
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            bridge_dir / "__init__.py",
            submodule_search_locations=[str(bridge_dir)],
        )
        assert spec is not None and spec.loader is not None
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = pkg
        try:
            spec.loader.exec_module(pkg)
            bridge_model = importlib.import_module(f"{pkg_name}.model")
            bridge_model._rebuild_index(store)
            assert isinstance(store._search_cache, bridge_model.StoreView)
            assert len(store._search_cache) == 0
            assert dict(store._search_cache) == {}
            assert [s.id for s in store.search("unique_alpha_body_marker")] == [
                "MOD-001"
            ]
        finally:
            bridge_model.close_watcher(proj)
            for name in [
                k
                for k in list(sys.modules)
                if k == pkg_name or k.startswith(f"{pkg_name}.")
            ]:
                sys.modules.pop(name, None)

    store.close_watcher()
    del store
    gc.collect()
    assert cache_key not in fs_mod._PARSE_CACHE
