"""CON-058: compute_metrics pins exact avg_inner_links / avg_outer_links per
aspect and for all aspects on a fixture with known links.


"""

from __future__ import annotations

from src.mcp.metrics import compute_metrics
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import implements_module, verifies

implements_module("CON-058")


def _el(eid, aspect, targets=(), status=ElementStatus.REVIEWED):
    return Element(
        id=eid,
        aspect=aspect,
        element_type="requirement",
        title=eid,
        status=status,
        relationships={
            "relates_to": [
                RelationshipEntry(role="relates_to", target=t) for t in targets
            ]
        }
        if targets
        else {},
    )


@verifies("CON-058")
def test_avg_inner_links_and_avg_outer_links_exact(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    for el in (
        # A1 -> A2 (inner), A1 -> B1 (outer)
        _el("REQ-001", "requirements", ["REQ-002", "MOD-001"]),
        # A2 -> A1 (inner, counted at its own source), A2 -> deprecated (excluded)
        _el("REQ-002", "requirements", ["REQ-001", "REQ-003"]),
        # deprecated: out of the denominator, its own link is not counted
        _el("REQ-003", "requirements", ["REQ-001"], ElementStatus.DEPRECATED),
        # B1 -> A1 (outer)
        _el("MOD-001", "modules", ["REQ-001"]),
    ):
        store.write_element(el)

    m = compute_metrics(store)

    assert m.avg_inner_links == 0.6667  # 2 / 3
    assert m.avg_outer_links == 0.6667  # 2 / 3
    by_aspect = {c.aspect_id: c for c in m.coverage_by_aspect}
    assert by_aspect["requirements"].avg_inner_links == 1.0  # 2 / 2
    assert by_aspect["requirements"].avg_outer_links == 0.5  # 1 / 2
    assert by_aspect["modules"].avg_inner_links == 0.0  # 0 / 1
    assert by_aspect["modules"].avg_outer_links == 1.0  # 1 / 1


@verifies("CON-032", "REQ-105", note="a host with no operations is n/a.")
def test_run_figures_per_aspect_and_whole_model(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("REQ-001", "requirements", [], ElementStatus.REVIEWED))
    store.write_element(_el("REQ-002", "requirements", [], ElementStatus.DRAFT))

    # COM-1294 logs writes against their subject element. Those local write
    # events do not belong to the host whose run coverage is being measured.
    m = compute_metrics(store, host="HOST-test")

    req = {c.aspect_id: c for c in m.coverage_by_aspect}["requirements"]
    assert req.requirements == 2
    assert req.reviewed_ratio == 0.5
    assert req.verified_run_na is True
    assert req.verified_run_ratio is None
    assert req.verified_run_unverified_since is None
    assert m.all_aspects.requirements == 2
    assert m.all_aspects.reviewed_ratio == 0.5
