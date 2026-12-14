"""REQ-214: compact reads, wire-size bounds and lossless transcript chunks."""

import json
from types import SimpleNamespace

import pytest

from src.journal.writer import JournalWriter
from src.mcp.journal_tools import journal_query
from src.mcp.runtime_tools import _transcript_chunk
from src.tracing import verifies


def wire_size(result):
    return len(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"content": [{"type": "text", "text": json.dumps(result)}]},
            }
        ).encode()
    )


def test_journal_summary_omits_bulk_but_keeps_capsule_fields(bound_project):
    writer = JournalWriter(bound_project)
    for n in range(8):
        writer.append(
            "run/start",
            {"label": f"Task {n}", "session_id": "coder", "details": "x" * 250_000},
            run_id=f"r{n}",
            agent="coder",
            elements=["REQ-214"],
        )
    result = journal_query(bound_project, fields="summary", limit=500)
    assert result["count"] == 8
    assert wire_size(result) < 1_000_000
    assert result["events"][0]["payload"] == {"label": "Task 7", "session_id": "coder"}
    assert result["events"][0]["elements"] == ["REQ-214"]


@verifies("WID-037")
def test_journal_summary_keeps_abort_reason_and_loop_pid_liveness(
    bound_project, monkeypatch
):
    import os

    from src.mcp import loop_down

    monkeypatch.setattr(loop_down, "_pid_alive", lambda pid: pid == os.getpid())
    writer = JournalWriter(bound_project)
    writer.append(
        "run/start",
        {"label": "Dead loop", "task_id": "T1", "loop_pid": 999999},
        run_id="r-dead",
        agent="coding",
    )
    writer.append(
        "run/aborted",
        {
            "task_id": "T2",
            "reason": "loop_down",
            "outcome": "failed",
            "loop_pid": 999999,
        },
        run_id="r-aborted",
        agent="devops",
    )
    writer.append(
        "loop/stopped",
        {"pid": 999999, "reason": "signal"},
    )
    result = journal_query(bound_project, fields="summary", order="asc", limit=50)
    payloads = {e["kind"]: e["payload"] for e in result["events"]}
    assert payloads["run/start"] == {
        "label": "Dead loop",
        "task_id": "T1",
        "loop_pid": 999999,
        "loop_alive": False,
    }
    assert payloads["run/aborted"] == {
        "task_id": "T2",
        "reason": "loop_down",
        "outcome": "failed",
        "loop_pid": 999999,
    }
    assert payloads["loop/stopped"] == {"pid": 999999, "reason": "signal"}


def test_summary_budget_counts_unicode_and_mcp_escaping(bound_project):
    writer = JournalWriter(bound_project)
    for n in range(10):
        writer.append(
            "run/start",
            {"label": '😃"\\' * 1000},
            run_id=f"r{n}",
            elements=["REQ-" + "\u0416" * 10_000],
        )
    result = journal_query(bound_project, fields="summary", limit=500)
    assert result["truncated"]
    assert result["count"] > 0
    assert wire_size(result) < 1_000_000


def test_transcript_chunks_preserve_a_prompt_larger_than_one_megabyte():
    original = {"records": [{"prompt": {"system": '😃"\\' * 200_000}}]}
    offset = 0
    chunks = []
    while offset is not None:
        page = _transcript_chunk(original, offset)
        assert wire_size(page) < 1_000_000
        chunks.append(page["chunk"])
        offset = page["next_offset"]
    assert json.loads("".join(chunks)) == original


@pytest.mark.asyncio
@verifies("REQ-376", note="reuse the supplied summaries in the current API.")
async def test_tree_pages_preserve_all_rows_below_wire_budget(monkeypatch):
    from src.agents import tools
    from src.storage.models import Element, ElementStatus

    elements = [
        Element(
            id=f"REQ-{n}",
            title="\u0416" * 1000,
            aspect="requirements",
            element_type="requirement",
            status=ElementStatus.DRAFT,
        )
        for n in range(200)
    ]
    storage = SimpleNamespace(
        refresh_if_changed=lambda: None,
        list_all=lambda offset=0, limit=0: elements[
            offset : offset + limit if limit else None
        ],
        count_all=lambda: len(elements),
    )

    monkeypatch.setattr(tools, "get_unlinked_ids", lambda _storage, _summaries: [])
    monkeypatch.setattr(tools, "get_suspect_ids", lambda _storage, _summaries: [])
    offset = 0
    ids = []
    while offset is not None:
        page = await tools.list_all_elements(storage, fields="tree", offset=offset)
        assert wire_size(page) < 1_000_000
        ids.extend(row["id"] for row in page["elements"])
        offset = page.get("next_offset")
    assert ids == [el.id for el in elements]


def test_timeline_registry_skips_route_resolution_and_health(monkeypatch):
    from src.agents.registry import AgentSpec, RegistryConfig
    from src.mcp import registry_tools

    config = RegistryConfig(
        agents={
            "coder": AgentSpec(key="coder", name="Coder", role="coder", team="project")
        }
    )
    monkeypatch.setattr(
        registry_tools.AgentRegistry,
        "load",
        lambda _, *, routing: SimpleNamespace(config=config),
    )
    monkeypatch.setattr(
        registry_tools,
        "_resolved_llm",
        lambda *_: pytest.fail("expensive route resolution"),
    )
    result = registry_tools.registry_get(".", fields="timeline")
    assert result["agents"][0]["team"] == "project"
    assert wire_size(result) < 1_000_000
