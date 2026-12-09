""""""

import json

import pytest

from src.agents.questions import QuestionList
from src.agents.tools_questions import answer_question_tool
from src.journal.context import run_context
from src.journal.reader import JournalReader
from src.storage.filesystem import FilesystemStorage, shared_storage
from src.storage.models import Element, ElementStatus
from src.tracing import drain_op_events, implements_module

implements_module(
    "COM-1850", note="a human decision closes the source with their actor."
)


@pytest.fixture
def decision(bound_project):
    storage = shared_storage(bound_project)
    source = Element(
        id="SRC-1",
        aspect="sources",
        element_type="source",
        title="Needs a human decision",
        content="Keep the original source content.",
    )
    storage.write_element(source, intent="create")
    questions = QuestionList(bound_project)
    question = questions.ask(
        "analysis-coordinator",
        "Please decide how to proceed.",
        source=source.id,
        options=["analyze", "not_a_bug"],
        audience="owner",
        context={"kind": "source_needs_decision", "source_id": source.id},
    )
    with run_context(project_path=bound_project, agent=""):
        yield bound_project, storage, source, questions, question


def transitions(project, source):
    drain_op_events()
    return list(
        JournalReader(project).iter_events(
            kinds=["status/transition"], element=source.id
        )
    )


@pytest.fixture
def mcp_decision(decision, monkeypatch):
    from src.mcp.server import MCPHandler

    project, *_ = decision
    (project / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n"
        "  - name: sources\n    title: Sources\n    element_types:\n"
        "      - name: source\n        title: Source\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SPEC_EDITOR_MCP_PROJECT_KEY", "t")
    monkeypatch.setenv("SPEC_EDITOR_MCP_ROLE", "")
    monkeypatch.setenv("SPEC_EDITOR_MCP_RUN_ID", "human-answer-run")
    return MCPHandler(project_path=project, project_key="t")


@pytest.mark.parametrize(
    "answer_args,expected_actor",
    [
        ({}, "human:operator"),
        ({"actor": "reviewer"}, "human:reviewer"),
        ({"actor": "human:reviewer"}, "human:reviewer"),
    ],
)
def test_close_source_not_a_bug_mcp_persists_answering_actor(
    decision, mcp_decision, answer_args, expected_actor
):
    project, _, source, _, question = decision
    response = mcp_decision.handle_request(
        "tools/call",
        {
            "name": "answer_question",
            "arguments": {
                "question_id": question.id,
                "answer": "not_a_bug",
                **answer_args,
            },
        },
    )
    assert not response.get("isError"), response
    result = json.loads(response["content"][0]["text"])
    assert result["status"] == "ok", result
    assert result["source_deprecated"] == source.id

    # Reopen both stores so the assertion covers durable state, not a cache.
    stored = FilesystemStorage(project).read_element(source.id)
    assert stored.status == ElementStatus.DEPRECATED
    assert stored.content == source.content
    answered = QuestionList(project).get(question.id)
    assert answered.status == "answered"
    assert answered.answer == "not_a_bug"
    events = transitions(project, source)
    assert len(events) == 1
    transition = events[0].payload
    assert transition["element_id"] == source.id
    assert transition["old_status"] == "draft"
    assert transition["new_status"] == "deprecated"
    assert transition["by"] == expected_actor
    assert transition["run_id"] == "human-answer-run"


@pytest.mark.parametrize("actor", ["reviewer", "human:reviewer"])
async def test_close_source_not_a_bug_human_deprecates_with_answering_actor(
    decision, actor
):
    project, storage, source, questions, question = decision

    result = await answer_question_tool(
        str(project), question.id, "not_a_bug", actor=actor
    )

    assert result["status"] == "ok", result
    assert result["source_deprecated"] == source.id
    stored = storage.read_element(source.id)
    assert stored.status == ElementStatus.DEPRECATED
    assert stored.content == source.content
    assert questions.get(question.id).status == "answered"
    events = transitions(project, source)
    assert len(events) == 1
    assert events[0].payload["new_status"] == "deprecated"
    assert events[0].payload["by"] == "human:reviewer"


@pytest.mark.parametrize(
    "actor,agent", [("agent:coding", ""), ("human:reviewer", "agent:coding")]
)
async def test_close_source_not_a_bug_agent_leaves_source_and_question_pending(
    decision, actor, agent
):
    project, storage, source, questions, question = decision

    with run_context(agent=agent):
        result = await answer_question_tool(
            str(project), question.id, "not_a_bug", actor=actor
        )

    assert result["status"] == "error", result
    assert result["question_status"] == "open"
    assert storage.read_element(source.id).status == ElementStatus.DRAFT
    assert questions.get(question.id).status == "open"
    assert transitions(project, source) == []


async def test_close_source_not_a_bug_other_human_answer_keeps_source_open(decision):
    project, storage, source, questions, question = decision

    result = await answer_question_tool(
        str(project), question.id, "analyze", actor="human:reviewer"
    )

    assert result["status"] == "ok", result
    assert storage.read_element(source.id).status == ElementStatus.DRAFT
    assert questions.get(question.id).status == "answered"
    assert transitions(project, source) == []
