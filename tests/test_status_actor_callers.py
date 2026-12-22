"""COM-702 callers: the MCP ``write_element`` tool and the CLI ingest
deprecate path name the actor on every status write; without one the
storage refuses the write and the refusal reaches the tool's caller.


"""

from types import SimpleNamespace

import pytest

import src.storage.filesystem as fs_module
import src.tracing as tracing
from src.agents.tools import write_element_tool
from src.cli.commands import (
    cli as _cli,  # noqa: F401 -- load the CLI root first: commands_ingest alone is a circular import
)
from src.cli.commands_ingest import _analyze_content
from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.journal.context import run_context
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-702")


# Tool writes are refused without an identified caller (SRC-BUG-796).
pytestmark = pytest.mark.usefixtures("identified_tool_caller")


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    (tmp_path / "aspects").mkdir()
    return FilesystemStorage(tmp_path)


@pytest.fixture
def transitions(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        fs_module,
        "_emit_event",
        lambda kind, payload, **kw: (
            calls.append(payload) if kind == "status/transition" else None
        ),
    )
    return calls


def _seed(
    storage: FilesystemStorage,
    el_id: str,
    aspect: str,
    element_type: str,
    status: ElementStatus,
) -> None:
    storage.write_element(
        Element(
            id=el_id,
            aspect=aspect,
            element_type=element_type,
            title=el_id,
            status=status,
        )
    )


@verifies("COM-702", note="src/agents/tools.py write_element names agent:<role>.")
async def test_actor_mcp_write_element_status_change_names_agent(storage, transitions):
    """"""
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    _seed(storage, "MOD-001", "modules", "module", ElementStatus.DRAFT)

    with run_context(agent="agent:analyst", run_id="run-42"):
        r = await write_element_tool(
            storage, methodology, id="MOD-001", status="reviewed", intent="update"
        )

    assert r["status"] == "ok", r
    assert storage.read_element("MOD-001").status == ElementStatus.REVIEWED
    assert transitions and transitions[-1]["by"] == "agent:analyst"
    assert transitions[-1]["run_id"] == "run-42"


@verifies("COM-702", note="no actor -> storage refusal reaches the tool caller.")
async def test_actor_mcp_write_element_status_without_actor_refused(
    storage, transitions
):
    """"""
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    _seed(storage, "MOD-001", "modules", "module", ElementStatus.DRAFT)

    r = await write_element_tool(
        storage, methodology, id="MOD-001", status="reviewed", intent="update"
    )

    assert r["status"] == "error"
    assert r["error_type"] == "StatusChangeActorMissingError"
    assert "MOD-001" in r["message"]
    assert storage.read_element("MOD-001").status == ElementStatus.DRAFT
    assert transitions == []


@verifies("COM-702", note="src/cli/commands_ingest.py deprecates as human:cli.")
def test_actor_cli_ingest_deprecate_names_human_cli(storage, transitions):
    """"""
    _seed(storage, "SRC-001", "sources", "source", ElementStatus.CONFIRMED)
    extractor = SimpleNamespace(
        extract=lambda content: SimpleNamespace(title="New", description="d")
    )
    diff_engine = SimpleNamespace(
        analyze=lambda title, description: SimpleNamespace(
            is_duplicate=True,
            conflicts=["changed"],
            matched_id="SRC-001",
            matched_title="SRC-001",
        )
    )

    _analyze_content(storage, extractor, diff_engine, "inline", "text")

    assert storage.read_element("SRC-001").status == ElementStatus.DEPRECATED
    deprecation = [t for t in transitions if t["element_id"] == "SRC-001"]
    assert deprecation and deprecation[0]["by"] == "human:cli"
    assert (deprecation[0]["run_id"] or "").startswith("cli-")


@verifies("COM-702", note="src/ingestion/manager.py deprecate_from_file as human:cli.")
async def test_actor_cli_element_deprecate_names_human_cli(
    storage, transitions, monkeypatch, tmp_path
):
    """"""
    import src.llm.gateway as gateway
    from src.ingestion.manager import deprecate_from_file

    _seed(storage, "SRC-002", "sources", "source", ElementStatus.CONFIRMED)

    async def fake_complete(*args, **kwargs):
        return SimpleNamespace(content='["SRC-002"]')

    monkeypatch.setattr(gateway, "gateway_complete", fake_complete)
    f = tmp_path / "remove.txt"
    f.write_text("drop it", encoding="utf-8")

    r = await deprecate_from_file(storage, SimpleNamespace(), f, dry_run=False)

    assert [d["id"] for d in r["deprecated"]] == ["SRC-002"], r
    assert storage.read_element("SRC-002").status == ElementStatus.DEPRECATED
    t = [t for t in transitions if t["element_id"] == "SRC-002"]
    assert t and t[0]["by"] == "human:cli"
    assert (t[0]["run_id"] or "").startswith("cli-")


@verifies("COM-702", note="src/ingestion/manager.py restore_elements as human:cli.")
def test_actor_cli_element_restore_names_human_cli(storage, transitions):
    """"""
    from src.ingestion.manager import restore_elements

    _seed(storage, "SRC-003", "sources", "source", ElementStatus.DEPRECATED)

    r = restore_elements(storage, ["SRC-003"])

    assert [x["id"] for x in r["restored"]] == ["SRC-003"], r
    assert storage.read_element("SRC-003").status == ElementStatus.DRAFT
    t = [t for t in transitions if t["element_id"] == "SRC-003"]
    assert t and t[0]["by"] == "human:cli"
    assert (t[0]["run_id"] or "").startswith("cli-")


@verifies("REQ-464", note="every src/cli module imports first and alone.")
def test_cli_modules_import_alone():
    """"""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    modules = sorted(
        f"src.cli.{p.stem}"
        for p in (root / "src" / "cli").glob("*.py")
        if p.stem != "__init__"
    )
    assert modules
    failures = []
    for name in modules:
        r = subprocess.run(
            [sys.executable, "-c", f"import {name}"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if r.returncode != 0:
            failures.append(f"{name}: {r.stderr.strip().splitlines()[-1:]}")
    assert not failures, failures
