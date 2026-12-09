"""COM-780: run_validate reports derived_from/violates rings among non-sources."""

from src.mcp.validator import ValidationReport, _check_lineage_rings
from src.storage.models import Element


def _el(eid, aspect="requirements", derived_from=()):
    return Element(
        aspect=aspect,
        element_type="x",
        id=eid,
        title="t",
        derived_from=list(derived_from),
    )


def _msgs(elements):
    report = ValidationReport()
    _check_lineage_rings(report, elements)
    return [e.message for e in report.errors]


def test_ring_among_non_sources_is_reported():
    msgs = _msgs(
        [_el("COM-1", derived_from=["COM-2"]), _el("COM-2", derived_from=["COM-1"])]
    )
    assert len(msgs) == 1 and "derivation_ring" in msgs[0] and "COM-1" in msgs[0]


def test_source_never_part_of_ring():
    msgs = _msgs(
        [
            _el("SRC-1", "sources", derived_from=["COM-1"]),
            _el("COM-1", derived_from=["SRC-1"]),
        ]
    )
    assert msgs == []
