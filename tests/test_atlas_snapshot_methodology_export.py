""""""

from pathlib import Path

from src.config.methodology import export_effective_methodology, load_methodology
from src.tracing import implements_module

implements_module("COM-1156", note="export_effective_methodology.")


def _load(tmp_path: Path):
    path = tmp_path / "methodology.yaml"
    path.write_text(
        "name: m\naspects:\n"
        "  - name: requirements\n    title: R\n    element_types:\n"
        "      - name: requirement\n        title: Req\n        attributes:\n"
        "          - {name: kind, title: Kind, values: [a, b], required: true}\n",
        encoding="utf-8",
    )
    return load_methodology(path)


def test_atlas_snapshot_methodology_export_lists_attributes(tmp_path):
    out = export_effective_methodology(_load(tmp_path))
    asp = next(a for a in out["aspects"] if a["name"] == "requirements")
    et = next(e for e in asp["elementTypes"] if e["name"] == "requirement")
    attr = next(a for a in et["attributes"] if a["name"] == "kind")
    assert attr == {
        "name": "kind",
        "title": "Kind",
        "values": ["a", "b"],
        "required": True,
        "type": "string",
    }
    assert "relationshipTypes" in asp and "commonAttributes" in out


def test_atlas_snapshot_methodology_export_marks_kernel_added(tmp_path):
    out = export_effective_methodology(_load(tmp_path))
    marked = [a for a in out["aspects"] if a["kernelAdded"]] or out["kernelAdded"]
    assert marked
