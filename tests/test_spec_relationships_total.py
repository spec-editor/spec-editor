"""GAU-002 AC-1: spec_relationships_total reports the relationship count per
rel_type for a small fixture model.


"""

from __future__ import annotations

from src.mcp.metrics import compute_metrics
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import implements_module

implements_module("GAU-002")


def _el(eid, aspect, element_type, relationships=None):
    return Element(
        id=eid,
        aspect=aspect,
        element_type=element_type,
        title=eid,
        status=ElementStatus.REVIEWED,
        relationships=relationships or {},
    )


def _rel(rel_type, *targets):
    return [RelationshipEntry(role=rel_type, target=t) for t in targets]


def test_spec_relationships_total_counts_per_rel_type(tmp_path):
    store = FilesystemStorage(tmp_path)
    store.write_element(
        _el(
            "REQ-900",
            "requirements",
            "requirement",
            {
                "implements": _rel("implements", "HLS-900"),
                "depends_on": _rel("depends_on", "REQ-901", "MOD-900"),
            },
        )
    )
    store.write_element(
        _el(
            "REQ-901",
            "requirements",
            "requirement",
            {"depends_on": _rel("depends_on", "MOD-900")},
        )
    )
    store.write_element(
        _el(
            "MOD-900",
            "modules",
            "module",
            {"implements": _rel("implements", "REQ-900", "REQ-901")},
        )
    )
    store.write_element(_el("HLS-900", "user_scenarios", "high_level_scenario"))

    first = compute_metrics(store)
    assert first.relationships_by_type == {"implements": 3, "depends_on": 3}
    # Deterministic: the same model yields the same counts.
    assert compute_metrics(store).relationships_by_type == first.relationships_by_type


def test_spec_relationships_total_empty_model(tmp_path):
    assert compute_metrics(FilesystemStorage(tmp_path)).relationships_by_type == {}
