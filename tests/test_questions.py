"""Tests for src/agents/questions.py (QuestionList).

Regression coverage for a real id-collision bug found while building task
9.4's Questions tab: every call site constructs a NEW `QuestionList` per
operation (`system_tools.py`, `tools_questions.py`), and the id counter
used to start at 0 on every fresh instance regardless of what was already
in `questions.jsonl` — so two independent `.ask()` calls against the same
project (e.g. one from a gate approval request, one from an agent's own
question) could both mint `"Q-0001"`, silently colliding.
"""

from __future__ import annotations

from pathlib import Path

from src.agents.questions import QuestionList


def test_ask_assigns_sequential_ids(tmp_path: Path) -> None:
    ql = QuestionList(tmp_path)
    q1 = ql.ask(agent="a", question="first?", options=["yes", "no"], audience="team")
    q2 = ql.ask(agent="a", question="second?", options=["yes", "no"], audience="team")
    assert q1.id == "Q-0001"
    assert (
        q2.id == "Q-0001" or q2.id == "Q-0002"
    )  # same-instance counter always increments
    assert q2.id == "Q-0002"


def test_fresh_instance_does_not_collide_with_existing_questions(
    tmp_path: Path,
) -> None:
    """The bug: a second, independently-constructed QuestionList must NOT
    hand out an id that's already on disk."""
    first = QuestionList(tmp_path)
    q1 = first.ask(
        agent="gatekeeper",
        question="approve X?",
        options=["yes", "no"],
        audience="team",
    )
    assert q1.id == "Q-0001"

    second = QuestionList(tmp_path)  # fresh instance, same project
    q2 = second.ask(
        agent="coder-1",
        question="should signup allow guests?",
        options=["yes", "no"],
        audience="team",
    )
    assert q2.id != q1.id
    assert q2.id == "Q-0002"

    # Both are independently answerable by their own real id.
    assert second.answer(q1.id, "approve").id == q1.id
    third = QuestionList(tmp_path)
    assert third.answer(q2.id, "yes").id == q2.id


def test_counter_seeds_from_max_existing_id_not_count(tmp_path: Path) -> None:
    """Seeds from the highest existing numeric suffix, not from how many
    questions currently exist — matters once some have been answered
    (`_all()` still returns them; count() would under-seed)."""
    ql = QuestionList(tmp_path)
    q1 = ql.ask(agent="a", question="q1", options=["yes", "no"], audience="team")
    ql.answer(q1.id, "done")  # still on disk, just status=answered

    fresh = QuestionList(tmp_path)
    q2 = fresh.ask(agent="a", question="q2", options=["yes", "no"], audience="team")
    assert q2.id == "Q-0002"


def test_no_existing_file_starts_at_one(tmp_path: Path) -> None:
    ql = QuestionList(tmp_path)
    q = ql.ask(agent="a", question="q", options=["yes", "no"], audience="team")
    assert q.id == "Q-0001"


def test_list_open_and_answer(tmp_path: Path) -> None:
    ql = QuestionList(tmp_path)
    q = ql.ask(agent="a", question="q?", options=["yes", "no"], audience="team")
    assert [x.id for x in ql.list_open()] == [q.id]

    answered = ql.answer(q.id, "yes")
    assert answered is not None
    assert answered.status == "answered"
    assert answered.answer == "yes"
    assert ql.list_open() == []


def test_answer_unknown_id_returns_none(tmp_path: Path) -> None:
    ql = QuestionList(tmp_path)
    ql.ask(agent="a", question="q?", options=["yes", "no"], audience="team")
    assert ql.answer("Q-9999", "yes") is None


def test_question_names_rule_and_boundary(tmp_path: Path) -> None:
    ql = QuestionList(tmp_path)
    q = ql.ask(
        agent="a", question="x?", audience="owner", rule="R-1", boundary="needs owner"
    )
    got = ql.get(q.id)
    assert got.rule == "R-1" and got.boundary == "needs owner"


def test_question_always_for_this_case_records_standing_decision(
    tmp_path: Path,
) -> None:
    ql = QuestionList(tmp_path)
    q = ql.ask(agent="a", question="x?", audience="owner", rule="R-1", source="S")
    ql.answer(q.id, "always for this case")
    again = ql.ask(agent="a", question="y?", audience="owner", rule="R-1", source="S")
    assert again.status == "answered" and not ql.list_open()
    other = ql.ask(agent="a", question="y?", audience="owner", rule="R-1", source="T")
    assert other.status == "open"
