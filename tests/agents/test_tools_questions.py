"""Tests for list_questions_tool's non-mutating retrieval path (REQ-059,
REQ-060).



"""

import pytest

from src.agents.questions import QuestionList
from src.agents.tools_questions import list_questions_tool
from src.tracing import implements_module

implements_module("REQ-059", "REQ-060")


@pytest.mark.asyncio
async def test_list_questions_tool_never_closes_a_stale_question(bound_project):
    """REQ-059: listing never sweeps or mutates -- a question naming a
    source that no longer exists in the model stays open until the
    engine's separate hygiene step runs."""
    tmp = bound_project
    ql = QuestionList(tmp)
    stale = ql.ask(
        "a",
        "What about SRC-BUG-999?",
        source="SRC-BUG-999",
        audience="team",
        options=["Keep", "Remove"],
    )

    result = await list_questions_tool(tmp, status="open")

    assert result["count"] == 1
    assert result["questions"][0]["id"] == stale.id
    assert ql.get(stale.id).status == "open"


@pytest.mark.asyncio
async def test_list_questions_tool_keeps_question_with_no_source(bound_project):
    """A question naming no element id is never closed by listing."""
    tmp = bound_project
    ql = QuestionList(tmp)
    live = ql.ask(
        "a", "Should signup allow guests?", audience="team", options=["Keep", "Remove"]
    )

    result = await list_questions_tool(tmp, status="open")

    assert result["count"] == 1
    assert result["questions"][0]["id"] == live.id
    assert ql.get(live.id).status == "open"


@pytest.mark.asyncio
async def test_list_questions_tool_status_all_includes_closed(bound_project):
    tmp = bound_project
    ql = QuestionList(tmp)
    obsolete = ql.ask(
        "a",
        "What about SRC-BUG-999?",
        source="SRC-BUG-999",
        audience="team",
        options=["Keep", "Remove"],
    )
    ql.close_obsolete(obsolete.id, "named element no longer exists (REQ-030)")
    ql.ask(
        "a", "Should signup allow guests?", audience="team", options=["Keep", "Remove"]
    )

    result = await list_questions_tool(tmp, status="all")

    assert result["count"] == 2
    statuses = {q["id"]: q["status"] for q in result["questions"]}
    assert statuses["Q-0001"] == "obsolete"
    assert statuses["Q-0002"] == "open"


@pytest.mark.asyncio
async def test_list_questions_tool_does_not_mutate_across_repeated_reads(bound_project):
    """REQ-059 AC-1: two consecutive reads yield the same set of questions
    in the same statuses, with no closures in between."""
    tmp = bound_project
    ql = QuestionList(tmp)
    ql.ask(
        "a",
        "What about SRC-BUG-999?",
        source="SRC-BUG-999",
        audience="team",
        options=["Keep", "Remove"],
    )
    ql.ask(
        "a", "Should signup allow guests?", audience="team", options=["Keep", "Remove"]
    )

    first = await list_questions_tool(tmp, status="all")
    second = await list_questions_tool(tmp, status="all")

    assert first == second
