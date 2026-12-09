""""""

import asyncio
from pathlib import Path

import pytest

from src.agents.tools import get_methodology_tool
from src.config.methodology import AspectDef, Methodology, load_methodology
from src.tracing import implements_module

implements_module("COM-1104", note="optional aspect ``visual.graph`` hint.")


_DIR = Path(__file__).resolve().parents[1] / "data" / "methodologies"


@pytest.mark.parametrize("name", ["waterfall", "waterfall-ru"])
def test_aspect_visual_declared_and_emitted(name: str) -> None:
    doc = asyncio.run(get_methodology_tool(load_methodology(_DIR / f"{name}.yaml")))
    aspects = {a["name"]: a for a in doc["aspects"]}
    assert aspects["user_scenarios"]["visual"]["graph"] == {
        "nodes": ["step"],
        "flow": "next_step",
        "lanes": "interacts_with",
        "layout": "flow",
    }
    assert aspects["data_entities"]["visual"]["graph"] == {
        "nodes": ["entity"],
        "embed": {"child": "field", "rows": ["data_type", "required", "unique"]},
        "edges": [{"rel": "references", "label": "cardinality"}],
        "layout": "er",
    }
    assert "visual" not in aspects["sources"]


def test_aspect_visual_absent_loads_as_before() -> None:
    assert AspectDef(name="plain", title="Plain").visual is None
    methodology = load_methodology(_DIR / "waterfall.yaml")
    plain = methodology.model_dump()
    for aspect in plain["aspects"]:
        aspect.pop("visual", None)
    loaded = Methodology.model_validate(plain)
    assert all(a.visual is None for a in loaded.aspects)
    doc = asyncio.run(get_methodology_tool(loaded))
    assert all("visual" not in a for a in doc["aspects"])
