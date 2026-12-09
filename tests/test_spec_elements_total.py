"""GAU-001 AC-1: spec_elements_total is a counter with the single label
`aspect`; it counts element creations per aspect for a small fixture model.


"""

from __future__ import annotations

from src.mcp.metrics import compute_metrics
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module

implements_module("GAU-001")


def _el(eid, aspect, element_type):
    return Element(
        id=eid,
        aspect=aspect,
        element_type=element_type,
        title=eid,
        status=ElementStatus.REVIEWED,
    )


def test_spec_elements_total_counts_creations_per_aspect(tmp_path):
    store = FilesystemStorage(tmp_path)
    assert compute_metrics(store).aspects == {}

    store.write_element(_el("REQ-900", "requirements", "requirement"))
    store.write_element(_el("REQ-901", "requirements", "requirement"))
    store.write_element(_el("MOD-900", "modules", "module"))

    first = compute_metrics(store)
    assert first.aspects == {"requirements": 2, "modules": 1}
    # Label set is exactly {aspect}: one dimension keyed by aspect id.
    assert all(isinstance(k, str) for k in first.aspects)
    assert first.total_elements == sum(first.aspects.values())
    # Deterministic: the same model yields the same counts.
    assert compute_metrics(store).aspects == first.aspects


def test_spec_elements_total_only_grows_on_creation(tmp_path):
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("REQ-900", "requirements", "requirement"))
    before = compute_metrics(store).aspects["requirements"]

    # Re-writing an existing element is not a creation; a new id is.
    store.write_element(_el("REQ-900", "requirements", "requirement"))
    assert compute_metrics(store).aspects["requirements"] == before
    store.write_element(_el("REQ-901", "requirements", "requirement"))
    assert compute_metrics(store).aspects["requirements"] == before + 1
