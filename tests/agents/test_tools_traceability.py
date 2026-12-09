"""Open-core verify_traceability / verify_implements (COM-1950, COM-1951)."""

import asyncio

from src.agents.tools import get_tool_definitions
from src.agents.tools_traceability import (
    verify_implements_tool,
    verify_traceability_tool,
)
from src.storage.models import ElementSummary, RelationshipEntry


class _Storage:
    def __init__(self, items):
        self._items = items

    def refresh_if_changed(self):
        return False

    def list_all(self):
        return self._items


def _rel(*targets):
    return [RelationshipEntry(role="implements", target=t) for t in targets]


def _storage():
    return _Storage(
        [
            ElementSummary(
                aspect="sources", element_type="source", id="SRC-1", title="s"
            ),
            ElementSummary(
                aspect="modules",
                element_type="module",
                id="MOD-1",
                title="m",
                derived_from=["SRC-1"],
            ),
            ElementSummary(
                aspect="modules", element_type="module", id="MOD-2", title="n"
            ),
            ElementSummary(
                aspect="implementation",
                element_type="code",
                id="IMP-1",
                title="i",
                relationships={"implements": _rel("MOD-1", "MOD-9")},
            ),
        ]
    )


def test_traceability_reports_gaps_and_broken_links():
    r = asyncio.run(verify_traceability_tool(_storage()))
    kinds = {(g["kind"], g["element_id"]) for g in r["gaps"]}
    assert ("no_source", "MOD-2") in kinds
    assert ("broken_link", "IMP-1") in kinds
    assert r["passed"] is False


def test_implements_checks_links():
    r = asyncio.run(verify_implements_tool(_storage(), element_id="IMP-1"))
    assert r["implemented"] == 1
    assert r["gaps"][0]["target"] == "MOD-9"
    assert "error" in asyncio.run(verify_implements_tool(_storage(), element_id="X"))


def test_tools_listed():
    names = {t.name for t in get_tool_definitions(writable=False)}
    assert {"verify_traceability", "verify_implements"} <= names
