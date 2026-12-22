"""Tests for the spec-only diff-backed MCP tools: changeset_get,
element_at, element_versions (src/mcp/diff_tools.py, wired into
src/mcp/server.py). code_at and changeset_get's include_code (Phase 7.4)
are plugin-owned — see the plugin's own test suite.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.mcp.server import MCPHandler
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


# ── Phase 7.4: a project that's also its own default git code repo ──


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result


@pytest.fixture
def git_project(project: Path) -> Path:
    (project / "src").mkdir(exist_ok=True)
    (project / ".gitignore").write_text("/journal/\n/aspects/\n")
    _git(project, "init", "-q")
    _git(project, "config", "user.email", "test@example.com")
    _git(project, "config", "user.name", "Test")
    (project / "src" / "foo.py").write_text("print(1)\n")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "init")
    return project


def _call(handler: MCPHandler, name: str, arguments: dict) -> dict:
    result = handler.handle_request(
        "tools/call", {"name": name, "arguments": arguments}
    )
    assert "isError" not in result, result
    return json.loads(result["content"][0]["text"])


def _call_error(handler: MCPHandler, name: str, arguments: dict) -> dict:
    """A refused call: an ``isError`` tool result carrying the error payload."""
    result = handler.handle_request(
        "tools/call", {"name": name, "arguments": arguments}
    )
    assert result.get("isError") is True, result
    return json.loads(result["content"][0]["text"])


# ======================================================================
# Tool registration: RO + RW mode
# ======================================================================


class TestToolRegistration:
    def test_tools_listed_in_rw_mode(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        handler = MCPHandler(project_path=project, writable=True)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"changeset_get", "element_at", "element_versions"} <= names

    def test_tools_listed_in_ro_mode(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        handler = MCPHandler(project_path=project, writable=False)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"changeset_get", "element_at", "element_versions"} <= names
        assert "write_element" not in names


# ======================================================================
# changeset_get
# ======================================================================


class TestChangesetGet:
    def test_element_scope_created(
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
        handler = MCPHandler(project_path=project, writable=False)
        data = _call(
            handler,
            "changeset_get",
            {
                "project_path": str(project),
                "scope_kind": "element",
                "scope_id": "MOD-001",
            },
        )
        assert data["scope"] == {
            "kind": "element",
            "id": "MOD-001",
            "since_ts": None,
            "until_ts": None,
            "agent": None,
        }
        assert len(data["deltas"]) == 1
        assert data["deltas"][0]["action"] == "created"
        assert data["stats"]["created"] == 1

    def test_invalid_scope_kind_is_error(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        handler = MCPHandler(project_path=project, writable=False)
        data = _call_error(
            handler,
            "changeset_get",
            {"project_path": str(project), "scope_kind": "bogus"},
        )
        assert "error" in data

    def test_missing_scope_id_is_error_not_exception(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        handler = MCPHandler(project_path=project, writable=False)
        data = _call_error(
            handler,
            "changeset_get",
            {"project_path": str(project), "scope_kind": "element"},
        )
        assert "error" in data

    def test_include_content_toggles_body_diff(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
                content="line one",
            )
        )
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
                content="line two",
            )
        )
        handler = MCPHandler(project_path=project, writable=False)

        without_content = _call(
            handler,
            "changeset_get",
            {
                "project_path": str(project),
                "scope_kind": "element",
                "scope_id": "MOD-001",
            },
        )
        assert without_content["deltas"][0]["content_diff"] == []

        with_content = _call(
            handler,
            "changeset_get",
            {
                "project_path": str(project),
                "scope_kind": "element",
                "scope_id": "MOD-001",
                "include_content": True,
            },
        )
        assert with_content["deltas"][0]["content_diff"] != []


class TestChangesetGetSnapshot:
    """A JSON snapshot of changeset_get's output shape (DoD 6.1f)."""

    def test_output_shape_is_stable(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
                tags=["x"],
            )
        )
        handler = MCPHandler(project_path=project, writable=False)
        data = _call(
            handler,
            "changeset_get",
            {
                "project_path": str(project),
                "scope_kind": "element",
                "scope_id": "MOD-001",
            },
        )

        assert set(data.keys()) == {"scope", "deltas", "stats"}
        assert set(data["scope"].keys()) == {
            "kind",
            "id",
            "since_ts",
            "until_ts",
            "agent",
        }
        assert set(data["stats"].keys()) == {
            "created",
            "updated",
            "deleted",
            "merged",
            "agents",
            "runs",
            # Phase 7.4 code-delta counters (always present; zero when no
            # code deltas were unioned in):
            "code_files",
            "code_added",
            "code_deleted",
            "code_truncated",
        }
        delta = data["deltas"][0]
        assert set(delta.keys()) == {
            "kind",
            "id",
            "action",
            "aspect",
            "element_type",
            "title",
            "fields_changed",
            "attributes_changed",
            "relationships_added",
            "relationships_removed",
            "content_diff",
            "before_hash",
            "after_hash",
            # Phase 7.4: linked_elements/linked_files (empty here — no code
            # repo/journal events in this scope):
            "linked_elements",
            "linked_files",
        }
        assert delta["kind"] == "element"
        for field_change in delta["fields_changed"].values():
            assert set(field_change.keys()) == {"before", "after"}


# ======================================================================
# element_versions
# ======================================================================


class TestElementVersions:
    def test_returns_versions_and_current_hash(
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
        handler = MCPHandler(project_path=project, writable=False)
        data = _call(
            handler,
            "element_versions",
            {"project_path": str(project), "element_id": "MOD-001"},
        )
        assert data["element_id"] == "MOD-001"
        assert len(data["versions"]) == 1
        assert data["current_hash"] == data["versions"][0]["after_hash"]

    def test_unknown_element_returns_empty_not_error(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        handler = MCPHandler(project_path=project, writable=False)
        data = _call(
            handler,
            "element_versions",
            {"project_path": str(project), "element_id": "MOD-NOPE"},
        )
        assert data == {"element_id": "MOD-NOPE", "versions": [], "current_hash": None}


# ======================================================================
# element_at
# ======================================================================


class TestElementAt:
    def test_returns_parsed_element_and_raw_text(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Foo",
                status=ElementStatus.DRAFT,
                content="body text",
            )
        )
        handler = MCPHandler(project_path=project, writable=False)
        versions = _call(
            handler,
            "element_versions",
            {"project_path": str(project), "element_id": "MOD-001"},
        )
        the_hash = versions["versions"][0]["after_hash"]

        data = _call(
            handler,
            "element_at",
            {"project_path": str(project), "element_id": "MOD-001", "hash": the_hash},
        )
        assert data["element"]["id"] == "MOD-001"
        assert data["element"]["title"] == "Foo"
        assert "body text" in data["text"]

    def test_unknown_hash_is_error(
        self, project: Path, storage: FilesystemStorage
    ) -> None:
        handler = MCPHandler(project_path=project, writable=False)
        data = _call_error(
            handler,
            "element_at",
            {"project_path": str(project), "element_id": "MOD-001", "hash": "0" * 64},
        )
        assert "error" in data
