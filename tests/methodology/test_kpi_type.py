""""""

from src.config._data_path import data_path
from src.config.methodology import check_kernel, load_methodology
from src.mcp.kpi import lint_kpi_formula, propose_starting_kpis
from src.storage.models import Element
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1156")


def _kpi(formula: str) -> Element:
    return Element(
        aspect="metrics",
        element_type="kpi",
        id="KPI-001",
        title="t",
        attributes={"formula": formula},
    )


def test_waterfall_declares_kpi():
    m = load_methodology(SAMPLE_METHODOLOGY_PATH)
    assert any(
        et.name == "kpi"
        for a in m.aspects
        if a.name == "metrics"
        for et in a.element_types
    )
    assert not [x for x in check_kernel(m) if "kpi" in x or "metrics" in x]


def test_lint_flags_undeclared_measure():
    assert lint_kpi_formula(_kpi("ratio(count(a, b), count(c, d)) over 7d")) == []
    assert lint_kpi_formula(_kpi("mean(foo(x)) over 7d"))


def test_templates_carry_provenance():
    proposals = propose_starting_kpis(load_methodology(SAMPLE_METHODOLOGY_PATH))
    assert proposals and all(p.attributes["template"] for p in proposals)
    assert not [p for e in proposals for p in lint_kpi_formula(e)]
