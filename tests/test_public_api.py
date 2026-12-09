"""Tests for the public REST API's key auth and per-project scoping."""

from pathlib import Path

import pytest
import yaml

from src.mcp.public_api import (
    PublicApiAccessDeniedError,
    authorize_public_api_request,
    load_public_api_keys,
)
from src.mcp.server import MCPHandler
from src.tracing import implements_module, verifies

implements_module("COM-563")


def _make_project(tmp_path: Path, name: str, element_id: str) -> Path:
    project = tmp_path / name
    project.mkdir()
    (project / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    aspects_dir = project / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    (aspects_dir / f"{element_id}.md").write_text(
        f"""---
id: {element_id}
element_type: module
status: draft
---

# {element_id}

Body text.
""",
        encoding="utf-8",
    )
    (project / "source").mkdir(exist_ok=True)
    return project


@pytest.fixture
def two_projects(tmp_path: Path) -> tuple[Path, Path]:
    proj_a = _make_project(tmp_path, "proj-a", "MOD-A01")
    proj_b = _make_project(tmp_path, "proj-b", "MOD-B01")
    return proj_a, proj_b


class TestLoadPublicApiKeys:
    def test_missing_file_yields_no_keys(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv(
            "SPEC_EDITOR_PUBLIC_API_KEYS", str(tmp_path / "does-not-exist.yaml")
        )
        assert load_public_api_keys() == {}

    def test_reads_key_to_project_mapping(self, tmp_path: Path, monkeypatch):
        keys_file = tmp_path / "keys.yaml"
        keys_file.write_text(
            yaml.safe_dump({"keys": {"secret-a": "/projects/a"}}), encoding="utf-8"
        )
        monkeypatch.setenv("SPEC_EDITOR_PUBLIC_API_KEYS", str(keys_file))
        assert load_public_api_keys() == {"secret-a": "/projects/a"}


class TestAuthorizePublicApiRequest:
    def test_missing_key_denied(self):
        with pytest.raises(PublicApiAccessDeniedError):
            authorize_public_api_request(None, keys={"secret-a": "/projects/a"})

    def test_unknown_key_denied(self):
        with pytest.raises(PublicApiAccessDeniedError):
            authorize_public_api_request("wrong-key", keys={"secret-a": "/projects/a"})

    def test_known_key_resolves_project(self):
        project = authorize_public_api_request(
            "secret-a", keys={"secret-a": "/projects/a"}
        )
        assert project == "/projects/a"


@verifies("COM-563", note="AC-1")
class TestPublicApiKeyProjectScope:
    """"""

    def test_public_api_key_project_scope_no_key_denied(self, two_projects):
        proj_a, proj_b = two_projects
        handler = MCPHandler()
        result = handler.handle_public_api_read_element(None, "MOD-A01")
        assert result["status"] == 401
        assert result["error"] == "access_denied"

    def test_public_api_key_project_scope_unknown_key_denied(self, two_projects):
        proj_a, proj_b = two_projects
        handler = MCPHandler()
        result = handler.handle_public_api_read_element("no-such-key", "MOD-A01")
        assert result["status"] == 401
        assert result["error"] == "access_denied"

    def test_public_api_key_project_scope_sees_own_project(
        self, two_projects, monkeypatch, tmp_path
    ):
        proj_a, proj_b = two_projects
        keys_file = tmp_path / "keys.yaml"
        keys_file.write_text(
            yaml.safe_dump({"keys": {"key-a": str(proj_a)}}), encoding="utf-8"
        )
        monkeypatch.setenv("SPEC_EDITOR_PUBLIC_API_KEYS", str(keys_file))

        handler = MCPHandler()
        result = handler.handle_public_api_read_element("key-a", "MOD-A01")
        assert result["status"] == 200
        assert result["element"]["id"] == "MOD-A01"

    def test_public_api_key_project_scope_hides_other_project_element(
        self, two_projects, monkeypatch, tmp_path
    ):
        proj_a, proj_b = two_projects
        keys_file = tmp_path / "keys.yaml"
        keys_file.write_text(
            yaml.safe_dump({"keys": {"key-a": str(proj_a)}}), encoding="utf-8"
        )
        monkeypatch.setenv("SPEC_EDITOR_PUBLIC_API_KEYS", str(keys_file))

        handler = MCPHandler()
        result = handler.handle_public_api_read_element("key-a", "MOD-B01")
        assert result["status"] == 404
        assert result["error"] == "not_found"
