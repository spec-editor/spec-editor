"""Duty answer classes: class fixtures, unknown class, per-class agreement, one-time unappliable report."""

import json

import pytest

from src.agents import operator_on_duty as duty
from src.agents.questions import Question, QuestionList
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies

implements_module("COM-1571", "COM-2100", "COM-2925")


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


@verifies("COM-2925")
def test_duty_no_replan_for_live_plan(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    jw = JournalWriter(tmp_path)
    ql = QuestionList(tmp_path)

    def _ask_plan(plan_id: str, *, include_ctx_plan: bool = True) -> Question:
        ctx = {"plan_id": plan_id} if include_ctx_plan else {}
        return ql.ask(
            "pm",
            f"Plan {plan_id} had a task failure; decide next step.",
            options=["replan", "acknowledge"],
            audience="team",
            category="technical",
            context=ctx,
        )

    # 1. Claimed task blocks replan, but non-replan decision ("acknowledge") is allowed.
    jw.append("task/queued", {"task_id": "PLAN-CLAIMED::T1", "role": "coding"})
    jw.append("task/claimed", {"task_id": "PLAN-CLAIMED::T1", "role": "coding"})
    q_claimed = _ask_plan("PLAN-CLAIMED")
    assert duty.guard_live_plan_replan(tmp_path, "PLAN-CLAIMED", decision="replan")
    assert (
        duty.propose_from_duty_agent(
            ql, q_claimed.id, lambda _q: (_reply("3a", "replan"), 0.0)
        )
        is None
    )
    assert not [p for e, p in events if e == "duty/decision"]
    reloaded = next(x for x in ql.list_open() if x.id == q_claimed.id)
    assert "proposal" not in (reloaded.context or {})

    ack = duty.propose_from_duty_agent(
        ql, q_claimed.id, lambda _q: (_reply("3a", "acknowledge"), 0.0)
    )
    assert ack is not None and ack["answer"] == "acknowledge"

    # 2. Running task (run/start without run/end) blocks replan; once run/end lands, replan is allowed.
    jw.append(
        "run/start",
        {"plan_id": "PLAN-RUNNING", "task_id": "T1"},
        run_id="run-live-1",
    )
    q_running = _ask_plan("PLAN-RUNNING", include_ctx_plan=False)
    assert (
        duty.propose_from_duty_agent(
            ql, q_running.id, lambda _q: (_reply("3a", "replan"), 0.0)
        )
        is None
    )
    jw.append("run/end", {}, run_id="run-live-1")
    allowed_after_end = duty.propose_from_duty_agent(
        ql, q_running.id, lambda _q: (_reply("3a", "replan"), 0.0)
    )
    assert allowed_after_end is not None and allowed_after_end["answer"] == "replan"

    # 3. Queued task blocks replan.
    jw.append("task/queued", {"task_id": "PLAN-QUEUED::T2", "role": "coding"})
    q_queued = _ask_plan("PLAN-QUEUED")
    assert (
        duty.propose_from_duty_agent(
            ql, q_queued.id, lambda _q: (_reply("3a", "replan"), 0.0)
        )
        is None
    )

    # 4. Queued test deployment blocks replan even if an earlier coding task failed.
    jw.append("task/queued", {"task_id": "PLAN-DEPLOY::T1", "role": "coding"})
    jw.append("task/failed", {"task_id": "PLAN-DEPLOY::T1", "role": "coding"})
    jw.append("task/queued", {"task_id": "PLAN-DEPLOY::deploy-test", "role": "devops"})
    q_deploy = _ask_plan("PLAN-DEPLOY")
    reason = duty.guard_live_plan_replan(tmp_path, "PLAN-DEPLOY", decision="replan")
    assert reason is not None and "deploy-test=queued" in reason
    assert (
        duty.propose_from_duty_agent(
            ql, q_deploy.id, lambda _q: (_reply("3a", "replan"), 0.0)
        )
        is None
    )

    # 5. Plan with only settled tasks (done/failed) allows replan.
    jw.append("task/queued", {"task_id": "PLAN-IDLE::T1", "role": "coding"})
    jw.append("task/done", {"task_id": "PLAN-IDLE::T1", "role": "coding"})
    jw.append("task/queued", {"task_id": "PLAN-IDLE::T2", "role": "coding"})
    jw.append("task/failed", {"task_id": "PLAN-IDLE::T2", "role": "coding"})
    q_idle = _ask_plan("PLAN-IDLE")
    assert duty.guard_live_plan_replan(tmp_path, "PLAN-IDLE", decision="replan") is None
    proposal = duty.propose_from_duty_agent(
        ql, q_idle.id, lambda _q: (_reply("3a", "replan"), 0.0)
    )
    assert proposal is not None and proposal["answer"] == "replan"


@pytest.mark.parametrize(
    ("expected_cls", "text", "options"),
    [
        (
            "3f",
            "[team:analysis][SRC-1] The previous answer named no existing model elements -- please give the ids of the elements this source affects.",
            ["analyze", "not_a_bug", "duplicate"],
        ),
        (
            "acknowledge_notice",
            "Delivery coordinator fails on every run: environment HOST-sn1 timeout",
            ["acknowledge"],
        ),
        (
            "acknowledge_notice",
            "Task T1 of plan PLAN-X is out of attempts; it will not be re-queued.",
            ["acknowledge"],
        ),
        (
            "duty_limit_pause",
            "re-dispatch: hourly ceiling of 30 applied duty actions reached; raise duty.action_ceiling_per_hour or leave the class paused?",
            ["leave unchanged", "handle manually"],
        ),
        (
            "confirmed_element_change",
            "[team:analysis][SRC-BUG-2003][COM-1588] Applying the analysis of SRC-BUG-2003 would change the confirmed COM-1588.",
            [
                "apply (the new statement holds)",
                "keep (the confirmed element holds; the analyst revises)",
                "both (split into two elements)",
            ],
        ),
        (
            "acceptance_failure",
            "[team:delivery][COM-2968] acceptance keeps failing: plan PLAN-COM-2967, attempt 4",
            ["retry", "refine", "close"],
        ),
        (
            "failed_plan_no_remedy",
            "Plan PLAN-COM-2111 failed and reconciliation posted no task or plan as a remedy.",
            ["replan", "acknowledge"],
        ),
        (
            "promotion_remedy",
            "2 consecutive blue promotions failed: native_core_benchmark_failed",
            ["apply remedy", "hand to operator"],
        ),
        (
            "idle_plan_resumed",
            "Element COM-786 was resumed 3 times with the same result and intake did nothing: no plan or task came of it (idle_plan).",
            ["replan", "park"],
        ),
    ],
)
def test_other_subtypes_and_3f_followup_classify(expected_cls, text, options):
    assert expected_cls in duty.FIXED_CLASSES
    q = Question(question=text, options=options)
    assert duty.classify_escalation(q) == expected_cls


def test_historical_other_proposals_partitioned_per_subtype(tmp_path, monkeypatch):
    _events(monkeypatch)
    ql = QuestionList(tmp_path)

    for i in range(20):
        q_ack = _ask(ql, f"Notice {i}", options=("acknowledge",))
        duty.propose_from_duty_agent(
            ql, q_ack.id, lambda _q: (_reply("other", "acknowledge"), 0.0)
        )
        ql.answer(q_ack.id, "acknowledge")

        q_rem = _ask(
            ql,
            f"Plan PLAN-F-{i} failed and reconciliation posted no task or plan as a remedy.",
            options=("replan", "acknowledge"),
        )
        duty.propose_from_duty_agent(
            ql, q_rem.id, lambda _q: (_reply("other", "replan"), 0.0)
        )
        ql.answer(q_rem.id, "acknowledge")

    # Unknown class on an ECONNREFUSED question must still stay in "other".
    q_unk = _ask(ql, "Task T-9 failed: ECONNREFUSED")
    duty.propose_from_duty_agent(
        ql, q_unk.id, lambda _q: (_reply("made-up", "retry"), 0.0)
    )
    ql.answer(q_unk.id, "retry")

    agreements = duty.class_agreements(ql)
    assert agreements["acknowledge_notice"] == [True] * 20
    assert agreements["failed_plan_no_remedy"] == [False] * 20
    assert agreements["other"] == [True]

    enabled = duty.class_enabled_map(ql)
    assert enabled["acknowledge_notice"] is True
    assert enabled["failed_plan_no_remedy"] is False


def test_duty_prompt_lists_fixed_classes_and_suggestion():
    q = Question(
        id="Q-10",
        question="[team:analysis][SRC-BUG-2003][COM-1588] Applying the analysis would change the confirmed COM-1588.",
        options=[
            "apply (the new statement holds)",
            "keep (the confirmed element holds; the analyst revises)",
            "both (split into two elements)",
        ],
        context={"element_id": "COM-1588"},
    )
    prompt = duty.duty_prompt(q, budget_tokens=2000)
    assert "Suggested class: confirmed_element_change" in prompt
    for cls in duty.OTHER_SUBTYPE_CLASSES:
        assert cls in prompt
    assert len(prompt) / 4 <= 2000
