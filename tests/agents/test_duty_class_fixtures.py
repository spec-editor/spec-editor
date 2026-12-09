"""Duty answer classes: class fixtures, unknown class, per-class agreement, one-time unappliable report."""

import json

import pytest

from src.agents import operator_on_duty as duty
from src.agents.questions import Question, QuestionList
from src.tracing import implements_module, verifies

implements_module("COM-1571", "COM-2100")


CLASS_FIXTURES = [
    ("3a", "Task T-1 failed: ECONNREFUSED 127.0.0.1:8080"),
    ("3a", "promotion failed: login-probe timeout"),
    ("3b", "criterion_selects_nothing on T-1"),
    ("3c0", "Analysis of SRC-1 refused by cross-validation: no findings."),
    ("3c", "Analysis of SRC-1 refused by cross-validation: 2 remarks."),
    ("3d", "Task T-2 is out of attempts"),
    ("3g", "Task T-3 refused as no_edits"),
    ("3f", "[SRC-1] which elements does this source affect?"),
    ("3e", "The proposal is stale"),
]


@pytest.mark.parametrize(("cls", "text"), CLASS_FIXTURES)
def test_class_fixture_is_classified(cls, text):
    assert duty.classify_escalation(Question(question=text)) == cls
    assert cls in duty.FIXED_CLASSES


def test_text_outside_every_class_has_no_class():
    assert (
        duty.classify_escalation(Question(question="what colour is the logo?")) is None
    )


def test_unknown_class_name_is_recorded_as_other():
    assert duty.fixed_class("3z") == "other"
    assert duty.fixed_class(None) == "other"
    assert duty.fixed_class("3b") == "3b"
    assert duty.fixed_class("other") == "other"


def _events(monkeypatch):
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda event, level, msg, payload=None, **kw: events.append((event, payload)),
    )
    return events


def _ask(
    ql, text="Task T-1 failed: ECONNREFUSED", options=("retry", "dismiss", "close")
):
    return ql.ask(
        "pm", text, options=list(options), audience="team", category="technical"
    )


def _reply(cls, decision="retry"):
    return json.dumps(
        {"class": cls, "decision": decision, "risk": "low", "reason": "r"}
    )


def test_agent_class_outside_the_list_is_proposed_as_other(tmp_path, monkeypatch):
    _events(monkeypatch)
    ql = QuestionList(tmp_path)
    q = _ask(ql)
    proposal = duty.propose_from_duty_agent(ql, q.id, lambda _q: (_reply("3z"), 0.0))
    assert proposal["class"] == "other"


def test_agreement_is_counted_per_fixed_class(tmp_path, monkeypatch):
    _events(monkeypatch)
    ql = QuestionList(tmp_path)
    q1, q2, q3 = (_ask(ql, f"Task T-{i} failed: ECONNREFUSED") for i in (1, 2, 3))
    duty.propose_from_duty_agent(ql, q1.id, lambda _q: (_reply("3a"), 0.0))
    duty.propose_from_duty_agent(ql, q2.id, lambda _q: (_reply("3a"), 0.0))
    duty.propose_from_duty_agent(ql, q3.id, lambda _q: (_reply("made-up"), 0.0))
    ql.answer(q1.id, "retry")
    ql.answer(q2.id, "dismiss")
    ql.answer(q3.id, "retry")
    assert duty.class_agreements(ql) == {"3a": [True, False], "other": [True]}


def test_unappliable_proposal_is_reported_once_with_question_id(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    ql = QuestionList(tmp_path)
    q = _ask(ql)
    # a "close" decision is never automatic, so answer mode cannot apply it
    for _ in range(2):
        duty.propose_from_duty_agent(
            ql, q.id, lambda _q: (_reply("3a", "close"), 0.0), mode="answer"
        )
    reports = [p for e, p in events if e == "duty/unappliable"]
    assert len(reports) == 1
    assert reports[0]["question_id"] == q.id
    assert reports[0]["reason"] == "never-automatic"
    assert any(x.id == q.id for x in ql.list_open())


def test_class_off_proposal_is_reported_once(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    ql = QuestionList(tmp_path)
    q = _ask(ql)
    assert duty.report_unappliable_proposal(ql, q.id, "3a", "class-off") is True
    assert duty.report_unappliable_proposal(ql, q.id, "3a", "class-off") is False
    assert [p["question_id"] for e, p in events if e == "duty/unappliable"] == [q.id]


@verifies("COM-2100")
def test_duty_class_off_reported_once_names_setting(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    ql = QuestionList(tmp_path)
    q1 = ql.ask(
        "pm",
        "Analysis of SRC-1 refused by cross-validation: 2 remarks.",
        options=["retry", "accept", "close"],
        audience="team",
        category="technical",
        source="SRC-1",
    )
    # Repeated cycles over the same open question emit only one report & notification.
    for _ in range(2):
        duty.propose_from_duty_agent(
            ql,
            q1.id,
            lambda _q: (_reply("3c", "retry"), 0.0),
            evidence=[{"c": 1}],
            mode="answer",
        )
    # A new question in a later cycle for the same subject and switched-off class adds none.
    ql_next_cycle = QuestionList(tmp_path)
    q1_repeat = ql_next_cycle.ask(
        "pm",
        "Analysis of SRC-1 refused again by cross-validation: 3 remarks.",
        options=["retry", "accept", "close"],
        audience="team",
        category="technical",
        source="SRC-1",
    )
    assert (
        duty.report_unappliable_proposal(
            ql_next_cycle, q1_repeat.id, "3c", "class-off", "retry"
        )
        is False
    )

    reports = [p for e, p in events if e == "duty/unappliable"]
    notes = [p for e, p in events if e == "operator/notification"]
    assert len(reports) == 1
    assert len(notes) == 1
    assert reports[0]["question_id"] == q1.id
    assert reports[0]["subject"] == "SRC-1"
    assert reports[0]["setting"] == "duty.apply_classes.3c"
    assert "duty.apply_classes" in notes[0]["summary"]
    assert "3c" in notes[0]["summary"]
    assert q1.id in notes[0]["summary"]
    assert "retry" in notes[0]["summary"]

    # A different subject gets its own single report naming duty.apply_classes.
    q2 = ql_next_cycle.ask(
        "pm",
        "Analysis of SRC-2 refused by cross-validation: 1 remark.",
        options=["retry", "accept", "close"],
        audience="team",
        category="technical",
        source="SRC-2",
    )
    assert (
        duty.report_unappliable_proposal(
            ql_next_cycle, q2.id, "3c", "class-off", "retry"
        )
        is True
    )
    assert (
        duty.report_unappliable_proposal(
            ql_next_cycle, q2.id, "3c", "class-off", "retry"
        )
        is False
    )
    reports = [p for e, p in events if e == "duty/unappliable"]
    assert [r["subject"] for r in reports] == ["SRC-1", "SRC-2"]
    assert all(r["setting"] == "duty.apply_classes.3c" for r in reports)


@verifies("COM-2100")
def test_class_off_notifies_operator_with_question_and_answer(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    ql = QuestionList(tmp_path)
    q = _ask(ql, "Analysis of SRC-9 refused by cross-validation: 1 remark.")
    for _ in range(2):
        duty.propose_from_duty_agent(
            ql,
            q.id,
            lambda _q: (_reply("3c", "retry"), 0.0),
            evidence=[{"c": 1}],
            mode="answer",
        )
    notes = [p for e, p in events if e == "operator/notification"]
    assert len(notes) == 1
    assert notes[0]["to"] == "operator"
    assert notes[0]["question_id"] == q.id
    assert notes[0]["answer"] == "retry"
    assert q.id in notes[0]["summary"]
    assert "retry" in notes[0]["summary"]
    assert "duty.apply_classes" in notes[0]["summary"]


@verifies("COM-2100")
def test_duty_failure_and_round_limit_notify_operator(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    ql_fail = QuestionList(tmp_path / "fail")
    q_fail = _ask(ql_fail)

    def boom(_q):
        raise RuntimeError("duty agent down")

    assert duty.propose_from_duty_agent(ql_fail, q_fail.id, boom, mode="answer") is None

    ql_limit = QuestionList(tmp_path / "limit")
    q_limit = _ask(ql_limit)
    assert (
        duty.propose_from_duty_agent(
            ql_limit,
            q_limit.id,
            lambda _q: (_reply("3a", "retry"), 0.0),
            mode="answer",
            forbid_retry=True,
        )
        is None
    )

    notes = {p["question_id"]: p for e, p in events if e == "operator/notification"}
    assert set(notes) == {q_fail.id, q_limit.id}
    assert q_fail.id in notes[q_fail.id]["summary"]
    assert "setting" not in notes[q_fail.id]
    assert q_limit.id in notes[q_limit.id]["summary"]
    assert notes[q_limit.id]["answer"] == "retry"
    assert "setting" not in notes[q_limit.id]
