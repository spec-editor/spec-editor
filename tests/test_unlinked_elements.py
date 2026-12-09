"""Tests for the unlinked-element selector (WID-061)."""

import json
from pathlib import Path

import pytest

from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.storage.queries import compute_link_flags, get_unlinked_ids
from src.tracing import implements_module, verifies

implements_module("WID-061")


class TestComputeLinkFlags:
    """compute_link_flags / get_unlinked_ids over the four relationship cases."""

    def test_no_relationships(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Lonely",
                status=ElementStatus.DRAFT,
            )
        )
        flags = compute_link_flags(store)
        assert flags["MOD-001"] == (False, False)
        assert get_unlinked_ids(store) == ["MOD-001"]

    def test_only_outgoing(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Source",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-002")
                    ],
                },
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Untouched",
                status=ElementStatus.DRAFT,
            )
        )
        flags = compute_link_flags(store)
        assert flags["MOD-001"] == (False, True)
        assert "MOD-001" not in get_unlinked_ids(store)

    def test_only_incoming(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Source",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-002")
                    ],
                },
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
        flags = compute_link_flags(store)
        assert flags["MOD-002"] == (True, False)
        assert "MOD-002" not in get_unlinked_ids(store)

    def test_both_incoming_and_outgoing(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Upstream",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-002")
                    ],
                },
            )
        )
        store.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="module",
                title="Middle",
                status=ElementStatus.DRAFT,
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
                title="Downstream",
                status=ElementStatus.DRAFT,
            )
        )
        flags = compute_link_flags(store)
        assert flags["MOD-002"] == (True, True)
        assert "MOD-002" not in get_unlinked_ids(store)

    def test_unlinked_mixed_with_linked(self, tmp_path: Path) -> None:
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Source",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-002")
                    ],
                },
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
                title="Lonely",
                status=ElementStatus.DRAFT,
            )
        )
        assert get_unlinked_ids(store) == ["MOD-003"]


class TestListAllElementsUnlinkedFilter:
    """MCP list_all_elements: unlinked_only filter + unlinked_count."""

    @pytest.fixture
    def project_path(self, tmp_path: Path) -> Path:
        p = tmp_path / "mcp_project"
        p.mkdir(parents=True, exist_ok=True)
        (p / "methodology.yaml").write_text(
            "name: test\nversion: '1.0'\naspects:\n  - name: modules\n"
            "    title: Modules\n    element_types:\n      - name: module\n"
            "        title: Module\n",
            encoding="utf-8",
        )
        (p / "source").mkdir(exist_ok=True)
        store = FilesystemStorage(p)
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Source",
                status=ElementStatus.DRAFT,
                relationships={
                    "depends_on": [
                        RelationshipEntry(role="depends_on", target="MOD-002")
                    ],
                },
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
                title="Lonely",
                status=ElementStatus.DRAFT,
            )
        )
        return p

    def test_unlinked_count_reported_by_default(self, project_path: Path) -> None:
        from src.mcp.server import MCPHandler

        handler = MCPHandler(project_path=project_path, writable=True)
        result = handler.handle_request(
            "tools/call",
            {"name": "list_all_elements", "arguments": {}},
        )
        assert "isError" not in result
        data = json.loads(result["content"][0]["text"])
        assert data["total"] == 3
        assert data["unlinked_count"] == 1

    @verifies("REQ-038")
    def test_is_unlinked_flag_on_every_element_of_the_default_list(
        self, project_path: Path
    ) -> None:
        """

        The web UI's "no relations" filter and the Orphan Elements report
        read this flag off the page load's single (unfiltered)
        list_all_elements response instead of each making a second,
        unlinked_only call.
        """
        from src.mcp.server import MCPHandler

        handler = MCPHandler(project_path=project_path, writable=True)
        result = handler.handle_request(
            "tools/call",
            {"name": "list_all_elements", "arguments": {}},
        )
        assert "isError" not in result
        data = json.loads(result["content"][0]["text"])
        flags = {e["id"]: e["is_unlinked"] for e in data["elements"]}
        assert flags == {"MOD-001": False, "MOD-002": False, "MOD-003": True}
        # The flag agrees with the aggregate the badge is drawn from.
        assert sum(flags.values()) == data["unlinked_count"]

    def test_unlinked_only_filters_elements(self, project_path: Path) -> None:
        from src.mcp.server import MCPHandler

        handler = MCPHandler(project_path=project_path, writable=True)
        result = handler.handle_request(
            "tools/call",
            {"name": "list_all_elements", "arguments": {"unlinked_only": True}},
        )
        assert "isError" not in result
        data = json.loads(result["content"][0]["text"])
        assert data["total"] == 1
        assert data["unlinked_count"] == 1
        assert [e["id"] for e in data["elements"]] == ["MOD-003"]
