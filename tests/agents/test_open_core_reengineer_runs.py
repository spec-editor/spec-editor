"""The core-only reengineer run: cancelled and repeated runs keep the model."""

import asyncio
import shutil
from pathlib import Path

from src.agents.open_core_analysis import run_open_core_reengineer
from src.agents.tools import system_caller
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies

implements_module("COM-2822", "COM-2780", "COM-2787")


METHODOLOGY = Path(__file__).resolve().parents[2] / "data" / "methodology.yaml"


@verifies("COM-2822.keep_model_across_runs", "COM-2822")
def test_cancelled_and_repeated_runs_keep_elements(tmp_path):
    """"""
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    for number in range(4):  # two prompt batches
        (code / f"m{number}.py").write_text("x = 1\n" * 4000, encoding="utf-8")

    def run(*titles):
        """Answer one element per title; ``None`` cancels the run there."""
        answers = iter(titles)

        async def analyst(name, context):
            title = next(answers)
            if title is None:
                raise asyncio.CancelledError  # what Ctrl-C raises in the call
            sources = [
                line[4:].strip()
                for line in context["source_text"].splitlines()
                if line.startswith("--- ")
            ]
            element = {"aspect": "modules", "element_type": "module"}
            return {
                "elements": [
                    {
                        **element,
                        "title": title,
                        "content": title,
                        "provenance_sources": sources,
                    }
                ]
            }

        with system_caller(tmp_path):
            return asyncio.run(
                run_open_core_reengineer(
                    FilesystemStorage(tmp_path),
                    methodology,
                    code,
                    analyst,
                    str(tmp_path),
                    ("structure",),
                )
            )

    def model():
        storage = FilesystemStorage(tmp_path)
        return {
            storage.read_element(s.id).title: s.id
            for s in storage.list_all()
            if s.aspect != "sources"
        }

    try:
        run("Catalogue", None)
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("the cancelled run did not end as cancelled")
    interrupted = model()
    assert set(interrupted) == {"Catalogue"}

    result = run("Catalogue", "Orders")
    assert result["status"] == "ok", result
    assert result["merged"] == [interrupted["Catalogue"]]
    first = model()
    assert set(first) == {"Catalogue", "Orders"}

    assert run("Payments", "Delivery")["status"] == "ok"
    second = model()
    assert set(second) == {"Catalogue", "Orders", "Payments", "Delivery"}
    assert first.items() <= second.items()


@verifies("COM-2780", "COM-2780.keep_element_titles", "COM-2787")
def test_open_core_reengineer_retires_removed_code_and_preserves_confirmed(tmp_path):
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    (code / "catalogue.py").write_text("x = 1\n", encoding="utf-8")
    (code / "orders.py").write_text("y = 2\n", encoding="utf-8")

    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Catalogue",
            status=ElementStatus.CONFIRMED,
            content="Catalogue module",
            provenance={"source": "catalogue.py:1", "confidence": 1.0},
        )
    )
    storage.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="LegacyWorkflow",
            status=ElementStatus.CONFIRMED,
            content="Legacy workflow",
            provenance={"source": "removed.py:1", "confidence": 1.0},
        )
    )

    async def analyst(name, context):
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Catalogue",
                    "content": "Catalogue module",
                    "provenance_source": "catalogue.py:1",
                },
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Orders",
                    "content": "Orders module",
                    "status": "confirmed",
                    "provenance_source": "orders.py:1",
                },
            ]
        }

    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage, methodology, code, analyst, str(tmp_path), ("structure",)
            )
        )

    assert result["status"] == "ok", result
    assert result["retired"] == ["MOD-002"]

    retired_el = storage.read_element("MOD-002")
    assert retired_el.status == ElementStatus.DEPRECATED
    assert retired_el.title == "LegacyWorkflow"
    assert "removed.py" in retired_el.content
    assert "removed" in retired_el.content.lower()

    kept = storage.read_element("MOD-001")
    assert kept.status == ElementStatus.CONFIRMED

    orders = [
        storage.read_element(s.id) for s in storage.list_all() if s.title == "Orders"
    ]
    assert len(orders) == 1
    assert orders[0].status == ElementStatus.REVIEWED


@verifies("COM-2780", "COM-2780.keep_element_titles", "COM-2787")
def test_open_core_reengineer_guards_tool_changes_and_records_evidence(tmp_path):
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    (code / "payments.py").write_text("def pay_async():\n    pass\n", encoding="utf-8")

    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Payments",
            status=ElementStatus.CONFIRMED,
            content="Processes payments synchronously",
            provenance={"source": "payments.py:1", "confidence": 1.0},
        )
    )

    tool_results: list[dict] = []

    async def analyst(name, context):
        call_tool = context["call_tool"]
        tool_results.append(
            await call_tool(
                "write_element",
                {
                    "id": "MOD-001",
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Payments",
                    "status": "reviewed",
                    "provenance_source": "payments.py:1",
                },
            )
        )
        tool_results.append(
            await call_tool(
                "write_element",
                {
                    "id": "MOD-001",
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Payments",
                    "status": "reviewed",
                    "content": "Processes payments asynchronously",
                    "provenance_source": "payments.py:1",
                    "change_reason": "Code uses pay_async(), contradicting sync spec",
                    "change_evidence": "payments.py:1",
                },
            )
        )
        return {}

    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage, methodology, code, analyst, str(tmp_path), ("structure",)
            )
        )

    assert result["status"] == "ok", result
    assert tool_results[0]["status"] == "error"
    assert tool_results[1]["status"] == "ok"

    updated = storage.read_element("MOD-001")
    assert updated.status == ElementStatus.REVIEWED
    assert "Code uses pay_async(), contradicting sync spec" in updated.content
    assert "payments.py:1" in updated.content
