"""The core-only reengineer run: cancelled and repeated runs keep the model."""

import asyncio
import shutil
from pathlib import Path

from src.agents.open_core_analysis import run_open_core_reengineer
from src.agents.tools import system_caller
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies

implements_module("COM-2822")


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
