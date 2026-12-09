"""Tests for write_element_tool's attribute validation/coercion, and for
run_validate's attribute_undeclared / attribute_type warnings.

Exercises the `attributes` parameter added to `write_element_tool`
(src/agents/tools.py — validated + coerced against the methodology's
declared `AttributeDef` list for the element's `(aspect, element_type)`)
end to end against a real `FilesystemStorage`, plus the read-only attribute
checks `run_validate` (src/mcp/validator.py) reports as warnings, never
errors, so that old/foreign data never fails validation outright.
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("identified_tool_caller")

from src.agents.tools import run_validate_tool, write_element_tool
from src.config.methodology import Methodology, load_methodology
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus

_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: implementation
    title: Implementation
    element_types:
      - name: host
        title: Host
        attributes:
          - name: kind
            type: string
            title: Kind
          - name: base_url
            type: string
            title: Base URL
          - name: max_conns
            type: number
            title: Max connections
"""


def _make_project(tmp_path: Path) -> tuple[FilesystemStorage, Methodology]:
    methodology_path = tmp_path / "methodology.yaml"
    methodology_path.write_text(_METHODOLOGY_YAML, encoding="utf-8")
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(methodology_path)
    return storage, methodology


class TestWriteElementToolAttributes:
    """write_element_tool(..., attributes=...) validation + coercion."""

    async def test_valid_attributes_persist_and_are_read_back(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        result = await write_element_tool(
            storage,
            methodology,
            aspect="implementation",
            element_type="host",
            id="HOST-001",
            title="Production",
            intent="create",
            derived_from=[],
            attributes={"kind": "prod", "base_url": "https://x"},
        )
        assert result["status"] == "ok"

        loaded = storage.read_element("HOST-001")
        assert loaded.attributes["kind"] == "prod"
        assert loaded.attributes["base_url"] == "https://x"

    async def test_unknown_attribute_returns_error_listing_declared_names(
        self, tmp_path: Path
    ):
        storage, methodology = _make_project(tmp_path)
        result = await write_element_tool(
            storage,
            methodology,
            aspect="implementation",
            element_type="host",
            id="HOST-002",
            title="Staging",
            intent="create",
            derived_from=[],
            attributes={"bogus": "x"},
        )
        assert result["status"] == "error"
        assert "bogus" in result["message"]
        for name in ("kind", "base_url", "max_conns"):
            assert name in result["message"]
        assert not storage.exists("HOST-002")

    async def test_number_attribute_coerced_from_string(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        result = await write_element_tool(
            storage,
            methodology,
            aspect="implementation",
            element_type="host",
            id="HOST-003",
            title="QA",
            intent="create",
            derived_from=[],
            attributes={"kind": "test", "max_conns": "42"},
        )
        assert result["status"] == "ok"

        loaded = storage.read_element("HOST-003")
        assert loaded.attributes["max_conns"] == 42

    async def test_type_mismatch_returns_error(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        result = await write_element_tool(
            storage,
            methodology,
            aspect="implementation",
            element_type="host",
            id="HOST-004",
            title="Bad",
            intent="create",
            derived_from=[],
            attributes={"kind": "test", "max_conns": "not-a-number"},
        )
        assert result["status"] == "error"
        assert "max_conns" in result["message"]
        assert not storage.exists("HOST-004")


class TestRunValidateAttributeWarnings:
    """run_validate reports attribute problems as warnings, not errors."""

    async def test_undeclared_and_type_mismatch_are_warnings_not_errors(
        self, tmp_path: Path
    ):
        storage, methodology = _make_project(tmp_path)
        # Bypass write_element_tool's own validation/coercion — write
        # directly to storage so run_validate is the one catching these.
        # A non-string, non-list-of-string value is used so the key
        # unambiguously classifies as an *attribute* (not a legacy
        # relationship shorthand) even though it isn't declared in the
        # methodology — see src/storage/parser.py:_is_attribute_key.
        storage.write_element(
            Element(
                id="HOST-010",
                aspect="implementation",
                element_type="host",
                title="Undeclared attr",
                status=ElementStatus.REVIEWED,
                attributes={"priority_score": 5},
            )
        )
        storage.write_element(
            Element(
                id="HOST-011",
                aspect="implementation",
                element_type="host",
                title="Bad type",
                status=ElementStatus.REVIEWED,
                attributes={"kind": "test", "max_conns": "not-a-number"},
            )
        )

        report = await run_validate_tool(storage, methodology)

        assert report["errors"] == []
        warning_messages = [w["message"] for w in report["warnings"]]
        assert any(m.startswith("attribute_undeclared") for m in warning_messages)
        assert any(m.startswith("attribute_type") for m in warning_messages)
