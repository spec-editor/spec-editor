"""COM-559: the methodology kernel declares the optional requirement
attributes `risk_level` and `verification_method` with an enum of values."""

from pathlib import Path

import yaml

from src.agents.tools import run_validate_tool
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus

_KERNEL = (
    Path(__file__).resolve().parents[2] / "data" / "methodologies" / "_kernel.yaml"
)

_METHODOLOGY_YAML = """
name: test
version: "1.0"
common_attributes:
  - {name: risk_level, type: string, title: r, values: [low, medium, high, critical]}
  - {name: verification_method, type: string, title: v, values: [analysis, inspection, demonstration, test]}
aspects:
  - name: requirements
    title: Requirements
    element_types:
      - name: requirement
        title: Requirement
"""


def _kernel_attrs() -> dict:
    data = yaml.safe_load(_KERNEL.read_text(encoding="utf-8"))
    return {a["name"]: a for a in data["common_attributes"]}


def _req(eid: str, attrs: dict) -> Element:
    return Element(
        id=eid,
        aspect="requirements",
        element_type="requirement",
        title=eid,
        status=ElementStatus.REVIEWED,
        attributes=attrs,
    )


async def _validate(tmp_path: Path, elements: list[Element]) -> list[str]:
    path = tmp_path / "methodology.yaml"
    path.write_text(_METHODOLOGY_YAML, encoding="utf-8")
    storage = FilesystemStorage(tmp_path)
    for e in elements:
        storage.write_element(e)
    report = await run_validate_tool(storage, load_methodology(path))
    return [
        w["message"]
        for w in report["warnings"]
        if w["message"].startswith("attribute_")
    ]


def test_methodology_kernel_declares_risk_level_and_verification_method():
    attrs = _kernel_attrs()
    assert attrs["risk_level"]["values"] == ["low", "medium", "high", "critical"]
    assert attrs["verification_method"]["values"] == [
        "analysis",
        "inspection",
        "demonstration",
        "test",
    ]


async def test_methodology_requirement_without_risk_level_verification_method_is_valid(
    tmp_path,
):
    assert await _validate(tmp_path, [_req("REQ-001", {})]) == []


async def test_methodology_risk_level_verification_method_value_outside_enum_is_defect(
    tmp_path,
):
    msgs = await _validate(
        tmp_path,
        [
            _req("REQ-001", {"risk_level": "high", "verification_method": "test"}),
            _req("REQ-002", {"risk_level": "extreme", "verification_method": "guess"}),
        ],
    )
    assert len(msgs) == 2
    assert all("REQ-002" in m for m in msgs)
    assert any("risk_level" in m for m in msgs)
    assert any("verification_method" in m for m in msgs)
