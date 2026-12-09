"""Two gaps found by the web editor (task 9.6, 2026-09-19):

* ``get_methodology`` did not serialize the declared attributes/parents, so a
  form could not know which fields an element type has;
* ``write_element`` on update wiped ``attributes`` when the caller omitted
  them (tags/content/children were inherited, attributes were not).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from src.agents.tools import (
    build_read_only_handlers,
    get_methodology_tool,
    write_element_tool,
)
from src.config.engine import MethodologyEngine
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage

# Tool writes are refused without an identified caller (SRC-BUG-796).
pytestmark = pytest.mark.usefixtures("identified_tool_caller")


_TEMPLATE = (
    Path(__file__).resolve().parents[1] / "data" / "methodologies" / "waterfall.yaml"
)


def _project(tmp_path: Path) -> tuple[FilesystemStorage, object]:
    (tmp_path / "methodology.yaml").write_text(
        _TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "aspects").mkdir()
    return FilesystemStorage(tmp_path), load_methodology(tmp_path / "methodology.yaml")


def test_get_methodology_serializes_attributes_parent_and_roles(tmp_path: Path) -> None:
    _, methodology = _project(tmp_path)
    doc = asyncio.run(get_methodology_tool(methodology))
    sources = next(a for a in doc["aspects"] if a["name"] == "sources")
    source = next(e for e in sources["element_types"] if e["name"] == "source")
    names = {a["name"] for a in source["attributes"]}
    assert {"priority", "environment", "signature"} <= names
    assert all({"name", "type", "title"} <= set(a) for a in source["attributes"])
    assert "parent" in source
    assert doc["roles"] and {"name", "skills", "aspects", "analysis"} <= set(
        doc["roles"][0]
    )


def test_get_methodology_over_server_handler_reports_roles(tmp_path: Path) -> None:
    """Regression: the live MCP server never calls ``get_methodology_tool``
    with a bare ``Methodology`` — ``src/mcp/server.py``'s ``_init_state_for``
    wraps it in a ``MethodologyEngine`` and hands that to
    ``build_read_only_handlers``/``build_all_handlers`` (src/agents/tools.py),
    whose ``"get_methodology"`` handler closes over it. ``MethodologyEngine``
    proxied ``name``/``aspects``/``skills`` etc. but had no ``roles``
    property, so ``getattr(engine, "roles", None)`` in ``get_methodology_tool``
    silently fell through to ``None`` and the live tool call returned
    ``roles: []`` even though ``registry_get`` (which loads the YAML
    directly) reported roles fine. Covers the same handler-dict code path
    the server uses, not just the bare-``Methodology`` call above.
    """
    (tmp_path / "methodology.yaml").write_text(
        _TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "aspects").mkdir()
    storage = FilesystemStorage(tmp_path)
    engine = MethodologyEngine.from_path(tmp_path / "methodology.yaml")

    handlers = build_read_only_handlers(storage, engine, str(tmp_path / "source"))
    doc = asyncio.run(handlers["get_methodology"]())

    assert doc["roles"], "expected non-empty roles from the server's handler code path"
    assert len(doc["roles"]) == len(engine.methodology.roles) >= 5
    assert doc["roles"][0]["name"] == "analyst"
    assert {"name", "title", "skills", "aspects", "analysis"} <= set(doc["roles"][0])


def test_update_without_attributes_keeps_declared_attributes(tmp_path: Path) -> None:
    storage, methodology = _project(tmp_path)
    created = asyncio.run(
        write_element_tool(
            storage,
            methodology,
            aspect="sources",
            element_type="source",
            title="Bug from prod",
            id="SRC-001",
            content="first",
            attributes={"priority": "high", "environment": "HOST-prod"},
            intent="create",
        )
    )
    assert created.get("status") != "error", created
    assert storage.read_element("SRC-001").attributes["priority"] == "high"

    # Update the title only — attributes must survive.
    updated = asyncio.run(
        write_element_tool(
            storage,
            methodology,
            aspect="sources",
            element_type="source",
            title="Bug from prod (renamed)",
            id="SRC-001",
            intent="update",
        )
    )
    assert updated.get("status") != "error", updated
    el = storage.read_element("SRC-001")
    assert el.title == "Bug from prod (renamed)"
    assert el.attributes.get("priority") == "high"
    assert el.attributes.get("environment") == "HOST-prod"

    # Note: an explicit empty mapping does NOT clear them either — the
    # storage layer's own update-merge keeps existing attributes when the
    # incoming element carries none (same protection as for relationships).
    kept = asyncio.run(
        write_element_tool(
            storage,
            methodology,
            aspect="sources",
            element_type="source",
            title="Bug from prod (renamed)",
            id="SRC-001",
            attributes={},
            intent="update",
        )
    )
    assert kept.get("status") != "error", kept
    assert storage.read_element("SRC-001").attributes.get("priority") == "high"
