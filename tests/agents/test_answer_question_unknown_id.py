""""""

import asyncio

from src.agents.questions import QuestionList
from src.agents.tools_questions import answer_question_tool
from src.tracing import implements_module

implements_module(
    "COM-1948", note="answer_question refuses an id that names no question."
)


def test_unknown_id_is_refused(bound_project):
    ql = QuestionList(bound_project)
    ql.ask("agent", "Proceed?", audience="owner", options=["yes", "no"])
    before = [(q.id, q.status) for q in ql._all()]
    result = asyncio.run(answer_question_tool(str(bound_project), "Q-NOPE", "yes"))
    assert [(q.id, q.status) for q in ql._all()] == before
    assert result["status"] == "error"
    assert "Q-NOPE" in result["message"]
    assert "no question" in result["message"].lower()
    assert "answered and removed" not in result["message"]


def test_existing_question_is_answered(bound_project):
    ql = QuestionList(bound_project)
    q = ql.ask("agent", "Proceed?", audience="owner", options=["yes", "no"])
    result = asyncio.run(answer_question_tool(str(bound_project), q.id, "yes"))
    assert result["status"] == "ok"
    assert "answered" in result["message"]
