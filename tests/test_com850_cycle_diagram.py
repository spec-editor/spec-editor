"""COM-850: the cycle diagram draws the operations log, not logs/{id}/structured.jsonl."""

from src.tracing import implements_module
from src.view.renderer import MermaidRenderer

implements_module("COM-850")


def _elements() -> list[dict]:
    return [
        {"id": "MOD-001", "title": "Core", "relationships": {}},
        {
            "id": "COM-001",
            "title": "Writer",
            "relationships": {"implements": [{"target": "MOD-001"}]},
        },
        {
            "id": "SRC-BUG-001",
            "title": "Broken",
            "relationships": {"affects": [{"target": "MOD-001"}]},
        },
    ]


def test_cycle_diagram_has_no_structured_jsonl_node() -> None:
    elements = _elements()
    el_by_id = {e["id"]: e for e in elements}
    renderer = MermaidRenderer()
    overview = renderer._build_cycle(elements, el_by_id, None)
    bug_chain = renderer._build_cycle(elements, el_by_id, "SRC-BUG-001")

    for diagram in (overview, bug_chain):
        assert "structured.jsonl" not in diagram
        assert "StructuredLogEmitter" not in diagram
        assert '-->|"emit_op_event"|' in diagram
        assert "Operations log" in diagram
    assert '-->|"implements"|' in bug_chain
    assert '-->|"LogAnalyzer"|' in bug_chain
