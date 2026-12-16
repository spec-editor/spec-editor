"""Duty answer classes: class fixtures, unknown class, per-class agreement, one-time unappliable report."""

import json

import pytest

from src.agents import (
    duty_service,  # noqa: F401 - bind real emit_op_event before monkeypatching
)
from src.agents import operator_on_duty as duty
from src.agents.questions import Question, QuestionList
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies

implements_module(
    "COM-1571",
    "COM-1572",
    "COM-1971",
    "COM-2100",
    "COM-2925",
    "COM-3028",
    "COM-3030",
    "COM-3031",
    "COM-3032",
    "COM-3034",
    "COM-3036",
    "COM-3037",
)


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
        "[team:delivery][COM-1] Acceptance keeps failing on COM-1 after 3 rounds.",
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        source="SRC-1",
    )
    # Repeated cycles over the same open question emit only one report & notification.
    for _ in range(2):
        duty.propose_from_duty_agent(
            ql,
            q1.id,
            lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
            mode="answer",
        )
    # A new question in a later cycle for the same subject and switched-off class adds none.
    ql_next_cycle = QuestionList(tmp_path)
    q1_repeat = ql_next_cycle.ask(
        "pm",
        "[team:delivery][COM-1] Acceptance keeps failing on COM-1 after 4 rounds.",
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        source="SRC-1",
    )
    assert (
        duty.report_unappliable_proposal(
            ql_next_cycle, q1_repeat.id, "acceptance_failure", "class-off", "retry"
        )
        is False
    )

    reports = [p for e, p in events if e == "duty/unappliable"]
    notes = [p for e, p in events if e == "operator/notification"]
    assert len(reports) == 1
    assert len(notes) == 1
    assert reports[0]["question_id"] == q1.id
    assert reports[0]["subject"] == "SRC-1"
    assert reports[0]["setting"] == "duty.apply_classes.acceptance_failure"
    assert "duty.apply_classes" in notes[0]["summary"]
    assert "acceptance_failure" in notes[0]["summary"]
    assert q1.id in notes[0]["summary"]
    assert "retry" in notes[0]["summary"]

    # A different subject gets its own single report naming duty.apply_classes.
    q2 = ql_next_cycle.ask(
        "pm",
        "[team:delivery][COM-2] Acceptance keeps failing on COM-2 after 3 rounds.",
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        source="SRC-2",
    )
    assert (
        duty.report_unappliable_proposal(
            ql_next_cycle, q2.id, "acceptance_failure", "class-off", "retry"
        )
        is True
    )
    assert (
        duty.report_unappliable_proposal(
            ql_next_cycle, q2.id, "acceptance_failure", "class-off", "retry"
        )
        is False
    )
    reports = [p for e, p in events if e == "duty/unappliable"]
    assert [r["subject"] for r in reports] == ["SRC-1", "SRC-2"]
    assert all(r["setting"] == "duty.apply_classes.acceptance_failure" for r in reports)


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
    assert "duty.apply_classes" not in notes[0]["summary"]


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


@verifies("COM-3028")
def test_acknowledge_notice_consumed(tmp_path, monkeypatch):
    _events(monkeypatch)
    assert "acknowledge_notice" in duty.ACTIONABLE_QUESTION_CLASSES

    ql = QuestionList(tmp_path)
    q_notice = ql.ask(
        "engine",
        "Task T1 of plan PLAN-X is out of attempts; it will not be re-queued.",
        options=["acknowledge"],
        audience="team",
        category="technical",
    )
    proposal = {
        "question_id": q_notice.id,
        "class": "acknowledge_notice",
        "answer": "acknowledge",
        "cost_usd": 0.0,
        "reason": "terminal notice",
    }
    assert duty.answer_as_operator(ql, q_notice.id, proposal) == proposal
    assert all(q.id != q_notice.id for q in ql.list_open())
    assert all(q.id != q_notice.id for q in ql.list_answered())
    stored = ql._store.get(q_notice.id)
    assert stored is not None
    assert stored["status"] == "consumed"
    assert stored["answer"] == "acknowledge"

    # Auto-answering via propose_from_duty_agent when acknowledge_notice is enabled
    # also marks the notice consumed immediately.
    (tmp_path / "duty_classes.json").write_text(
        json.dumps({"acknowledge_notice": True}), encoding="utf-8"
    )
    q_ops = ql.ask(
        "ops",
        "Delivery coordinator fails on every run: environment HOST-sample timeout",
        options=["acknowledge"],
        audience="team",
        category="technical",
    )
    auto = duty.propose_from_duty_agent(
        ql,
        q_ops.id,
        lambda _q: (_reply("acknowledge_notice", "acknowledge"), 0.0),
        mode="answer",
    )
    assert auto is not None and auto["answer"] == "acknowledge"
    assert all(q.id != q_ops.id for q in ql.list_open())
    assert all(q.id != q_ops.id for q in ql.list_answered())
    stored_ops = ql._store.get(q_ops.id)
    assert stored_ops is not None and stored_ops["status"] == "consumed"

    # Non-acknowledge_notice questions remain in list_answered() for downstream consumers.
    q_retry = _ask(ql, "Task T-9 failed: ECONNREFUSED")
    retry_proposal = {
        "question_id": q_retry.id,
        "class": "3a",
        "answer": "retry",
        "cost_usd": 0.0,
        "reason": "transient error",
    }
    assert duty.answer_as_operator(ql, q_retry.id, retry_proposal) == retry_proposal
    assert any(q.id == q_retry.id for q in ql.list_answered())

    q_remedy = _ask(
        ql,
        "Plan PLAN-F-1 failed and reconciliation posted no task or plan as a remedy.",
        options=("replan", "acknowledge"),
    )
    remedy_proposal = {
        "question_id": q_remedy.id,
        "class": "failed_plan_no_remedy",
        "answer": "acknowledge",
        "cost_usd": 0.0,
        "reason": "acknowledged",
    }
    assert duty.answer_as_operator(ql, q_remedy.id, remedy_proposal) == remedy_proposal
    assert any(q.id == q_remedy.id for q in ql.list_answered())


@verifies("COM-3030")
def test_acceptance_failure_policy_and_bounds(tmp_path, monkeypatch):
    from src.agents import duty_runtime, duty_service
    from src.journal.reader import JournalReader

    assert "acceptance_failure" in duty.ACTIONABLE_QUESTION_CLASSES
    assert "acceptance_failure" in duty_runtime.ACTION_CLASSES
    assert "close" in duty._NEVER_DECISIONS

    def _ask_acceptance(
        ql_inst: QuestionList,
        elem_id: str,
        plan_id: str,
        failure_class: str,
        attempt: int = 4,
    ) -> Question:
        text = (
            f"[team:delivery][{elem_id}] acceptance keeps failing: plan {plan_id}, "
            f"attempt {attempt}: criteria failed\n"
            f"- {elem_id}#AC-1: detail\n"
            f"Failure class: {failure_class}\n"
            f"retry: run the acceptance criteria of plan {plan_id} again on the current code.\n"
            f"refine: refine the criteria or requirements and re-plan {plan_id}.\n"
            f"close: close plan {plan_id} without running the remaining acceptance."
        )
        return ql_inst.ask(
            "delivery-coordinator",
            text,
            options=["retry", "refine", "close"],
            audience="team",
            category="technical",
            source=elem_id,
            context={"element_ids": [elem_id], "plan_id": plan_id},
        )

    # Prompt guides acceptance_failure decisions and keeps close non-automatic.
    sample_q = Question(
        id="Q-AF",
        question="[team:delivery][COM-10] acceptance keeps failing: plan PLAN-1, attempt 4\nFailure class: environment error",
        options=["retry", "refine", "close"],
        context={"element_ids": ["COM-10"], "plan_id": "PLAN-1"},
    )
    prompt = duty.duty_prompt(sample_q, budget_tokens=2000)
    assert "Suggested class: acceptance_failure" in prompt
    assert "retry" in prompt and "environment error" in prompt
    assert "judge without evidence" in prompt
    assert "refine" in prompt and "assertion" in prompt
    assert "close" in prompt

    # Disabled by default: class-off leaves question open and reports setting.
    proj_off = tmp_path / "off"
    proj_off.mkdir()
    ql_off = QuestionList(proj_off)
    q_off = _ask_acceptance(ql_off, "COM-10", "PLAN-1", "environment error")
    events = _events(monkeypatch)
    duty.propose_from_duty_agent(
        ql_off,
        q_off.id,
        lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_off.id for x in ql_off.list_open())
    unappliable = [p for e, p in events if e == "duty/unappliable"]
    assert len(unappliable) == 1
    assert unappliable[0]["reason"] == "class-off"
    assert unappliable[0]["setting"] == "duty.apply_classes.acceptance_failure"
    monkeypatch.undo()

    # Enabled via local.yaml duty.apply_classes with hourly ceiling=3 and per-element limit=2.
    proj = tmp_path / "enabled"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: duty-af-test\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  apply_classes:\n"
        "    acceptance_failure: true\n"
        "  action_ceiling_per_hour: 3\n"
        "  action_limit_per_element: 2\n",
        encoding="utf-8",
    )
    assert duty_service._enabled_classes(proj) == {"acceptance_failure": True}
    ql = QuestionList(proj)

    # 1. "retry" for environment error applies.
    q1 = _ask_acceptance(ql, "COM-10", "PLAN-1", "environment error", attempt=4)
    p1 = duty.propose_from_duty_agent(
        ql,
        q1.id,
        lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
        mode="answer",
    )
    assert p1 is not None and p1["answer"] == "retry"
    assert any(x.id == q1.id and x.answer == "retry" for x in ql.list_answered())

    # 2. "refine" for assertion failure applies (2nd action on COM-10).
    q2 = _ask_acceptance(ql, "COM-10", "PLAN-2", "assertion failure", attempt=4)
    p2 = duty.propose_from_duty_agent(
        ql,
        q2.id,
        lambda _q: (_reply("acceptance_failure", "refine"), 0.0),
        mode="answer",
    )
    assert p2 is not None and p2["answer"] == "refine"
    assert any(x.id == q2.id and x.answer == "refine" for x in ql.list_answered())

    # 3. "close" is permanently forbidden by _NEVER_DECISIONS even when class is enabled.
    q_close = _ask_acceptance(ql, "COM-20", "PLAN-3", "assertion failure", attempt=4)
    duty.propose_from_duty_agent(
        ql,
        q_close.id,
        lambda _q: (_reply("acceptance_failure", "close"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_close.id for x in ql.list_open())
    assert all(x.id != q_close.id for x in ql.list_answered())

    # 4. Per-element limit (2) blocks a 3rd action on COM-10.
    q3_elem_cap = _ask_acceptance(
        ql, "COM-10", "PLAN-4", "judge without evidence", attempt=5
    )
    duty.propose_from_duty_agent(
        ql,
        q3_elem_cap.id,
        lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
        mode="answer",
    )
    assert any(x.id == q3_elem_cap.id for x in ql.list_open())

    # 5. Another element (COM-30) still applies (3rd action in the hour -> hits ceiling).
    q4_other_elem = _ask_acceptance(
        ql, "COM-30", "PLAN-5", "judge without evidence", attempt=4
    )
    duty.propose_from_duty_agent(
        ql,
        q4_other_elem.id,
        lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q4_other_elem.id and x.answer == "retry" for x in ql.list_answered()
    )

    # 6. Hourly ceiling (3) blocks a 4th action even on a fresh element (COM-40).
    q5_hour_cap = _ask_acceptance(
        ql, "COM-40", "PLAN-6", "environment error", attempt=4
    )
    duty.propose_from_duty_agent(
        ql,
        q5_hour_cap.id,
        lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
        mode="answer",
    )
    assert any(x.id == q5_hour_cap.id for x in ql.list_open())

    actions = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == "acceptance_failure"
    ]
    assert len(actions) == 3

    # Also verify enabling via duty_classes.json when local.yaml omits apply_classes.
    proj_json = tmp_path / "json_enabled"
    proj_json.mkdir()
    (proj_json / "project.yaml").write_text("key: duty-af-json\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj_json)
    (proj_json / "duty_classes.json").write_text(
        json.dumps({"acceptance_failure": True}), encoding="utf-8"
    )
    ql_json = QuestionList(proj_json)
    q_json = _ask_acceptance(ql_json, "COM-50", "PLAN-7", "environment error")
    duty.propose_from_duty_agent(
        ql_json,
        q_json.id,
        lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q_json.id and x.answer == "retry" for x in ql_json.list_answered()
    )


@verifies("COM-3030")
def test_acceptance_failure_e10_conveyor_contract(tmp_path, monkeypatch):
    import asyncio
    import shutil

    from src.config._data_path import data_path
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus
    from tests.needs_plugin import plugin_or_skip

    DeliveryEngine = plugin_or_skip("pipeline.engine", "DeliveryEngine")
    ProjectManager = plugin_or_skip("delivery.manager", "ProjectManager")
    GateService = plugin_or_skip("gates.service", "GateService")
    FileTaskQueue = plugin_or_skip("task_queue", "FileTaskQueue")

    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
    shutil.copy(
        data_path("methodologies/waterfall.yaml"), tmp_path / "methodology.yaml"
    )
    (tmp_path / "project.yaml").write_text("key: duty-af-e10\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  apply_classes:\n    acceptance_failure: true\n",
        encoding="utf-8",
    )

    storage = FilesystemStorage(tmp_path)
    ql = QuestionList(tmp_path)
    jw = JournalWriter(tmp_path)
    manager = ProjectManager(
        tmp_path,
        storage,
        gates=GateService(tmp_path, storage),
        registry=None,
        queue=FileTaskQueue(f"file://{tmp_path / 'tasks'}"),
        provider_factory=None,
        allow_model_calls=False,
        attempts_coding=3,
        questions=ql,
    )

    def _produce_acceptance_question(
        elem_id: str,
        plan_id: str,
        *,
        acceptance_entry: dict,
        error: str,
    ) -> Question:
        ac_ref = f"{elem_id}#AC-1"
        storage.write_element(
            Element(
                id=elem_id,
                aspect="modules",
                element_type="module",
                title=f"Component {elem_id}",
                status=ElementStatus.REVIEWED,
                attributes={
                    "acceptance": [
                        {
                            "id": "AC-1",
                            "kind": "deterministic",
                            "command": "false",
                            "expected": "exits 0",
                        }
                    ]
                },
            ),
            dedupe_by_title=False,
        )
        jw.append(
            "plan/applied",
            {
                "plan_id": plan_id,
                "batch_id": elem_id,
                "element_ids": [elem_id],
                "tasks": [
                    {
                        "id": "T1",
                        "goal": f"Implement {elem_id}",
                        "path": "app.py",
                        "skills": ["coding_agent"],
                        "depends_on": [],
                        "acceptance": [ac_ref],
                        "ac_ref": ac_ref,
                    }
                ],
                "by": "agent:delivery-coordinator",
                "coding_mode": "fresh_session",
                "revision": 1,
                "fix_rounds": 3,
                "ac_fail_streak": {ac_ref: 3},
            },
            elements=[elem_id],
        )
        jw.append(
            "evaluation/run",
            {
                "element_id": elem_id,
                "plan_id": plan_id,
                "acceptance_results": [{"ref": ac_ref, **acceptance_entry}],
            },
            elements=[elem_id],
        )
        outcome = asyncio.run(
            manager._handle_tester_verify_failed(plan_id, [elem_id], error)
        )
        assert outcome.status == "escalated"
        assert outcome.question_id is not None
        produced = ql.get(outcome.question_id)
        assert produced is not None
        assert produced.question.startswith(f"[team:delivery][{elem_id}] ")
        assert produced.options == ["retry", "refine", "close"]
        assert duty.classify_escalation(produced) == "acceptance_failure"
        return produced

    q_retry = _produce_acceptance_question(
        "COM-2968",
        "PLAN-COM-2968",
        acceptance_entry={
            "kind": "deterministic",
            "passed": False,
            "status": "fail",
            "reason_class": "environment",
            "detail": "connection refused on test host",
        },
        error="test environment unavailable",
    )
    q_refine = _produce_acceptance_question(
        "COM-2969",
        "PLAN-COM-2969",
        acceptance_entry={
            "kind": "deterministic",
            "passed": False,
            "status": "fail",
            "detail": "AssertionError: expected status 200, got 201",
        },
        error="assertion failed",
    )
    q_close = _produce_acceptance_question(
        "COM-2970",
        "PLAN-COM-2970",
        acceptance_entry={
            "kind": "deterministic",
            "passed": False,
            "status": "fail",
            "detail": "AssertionError: output mismatch",
        },
        error="assertion failed",
    )
    assert "Failure class: environment error" in q_retry.question
    assert "Failure class: assertion failure" in q_refine.question

    duty.propose_from_duty_agent(
        ql,
        q_retry.id,
        lambda _q: (_reply("acceptance_failure", "retry"), 0.0),
        mode="answer",
    )
    duty.propose_from_duty_agent(
        ql,
        q_refine.id,
        lambda _q: (_reply("acceptance_failure", "refine"), 0.0),
        mode="answer",
    )
    duty.propose_from_duty_agent(
        ql,
        q_close.id,
        lambda _q: (_reply("acceptance_failure", "close"), 0.0),
        mode="answer",
    )

    answered = ql.list_answered()
    assert [q.id for q in answered] == [q_retry.id, q_refine.id]
    assert all(q.context.get("answered_by") == duty.ACTOR for q in answered)
    assert all(not q.context.get("auto_resolved") for q in answered)

    # Real E10 consumer consumes duty-answered questions into delivery-coordinator human_answer.
    engine = DeliveryEngine(tmp_path, storage)
    pushed: list[tuple[str, dict]] = []

    async def _fake_push(role: str, payload: dict, **_kw) -> str:
        pushed.append((role, payload))
        return f"task-{len(pushed)}"

    monkeypatch.setattr(engine, "_push_task", _fake_push)

    fired: list[dict] = []
    asyncio.run(engine._rule_e10({}, fired))

    assert pushed == [
        (
            "delivery-coordinator",
            {
                "action": "human_answer",
                "question_id": q_retry.id,
                "answer": "retry",
                "element_ids": ["COM-2968"],
            },
        ),
        (
            "delivery-coordinator",
            {
                "action": "human_answer",
                "question_id": q_refine.id,
                "answer": "refine",
                "element_ids": ["COM-2969"],
            },
        ),
    ]
    assert fired == [
        {"rule": "E10", "question_id": q_retry.id},
        {"rule": "E10", "question_id": q_refine.id},
    ]
    assert ql.list_answered() == []
    assert ql.get(q_retry.id).status == "consumed"
    assert ql.get(q_refine.id).status == "consumed"

    # The "close" proposal stayed open and never entered the E10 conveyor.
    assert [x.id for x in ql.list_open()] == [q_close.id]

    # Idempotent: a second E10 pass pushes nothing more.
    fired_again: list[dict] = []
    asyncio.run(engine._rule_e10({}, fired_again))
    assert len(pushed) == 2
    assert fired_again == []


@verifies("COM-3031")
def test_owner_only_classes_never_auto_answered(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    assert (
        frozenset({"duty_limit_pause", "confirmed_element_change"})
        == duty.OWNER_ONLY_CLASSES
    )
    assert duty.OWNER_ONLY_CLASSES.isdisjoint(duty.ACTIONABLE_QUESTION_CLASSES)

    # 1. guard_auto_answer blocks both owner-only classes even if audience="team" / category="technical".
    q_pause_team = Question(
        question="re-dispatch: hourly ceiling of 30 applied duty actions reached; raise duty.action_ceiling_per_hour or leave the class paused?",
        options=["replan", "park", "reset limit & retry"],
        audience="team",
        category="technical",
    )
    q_pause_owner = Question(
        question="COM-10: per-element limit of 3 re-dispatch actions reached (cause: zero-dispatch); what should be done?",
        options=["replan", "park", "reset limit & retry"],
        audience="owner",
        category="product",
    )
    q_conflict = Question(
        question="[team:analysis][SRC-BUG-2003][COM-1588] Applying the analysis of SRC-BUG-2003 would change the confirmed COM-1588.",
        options=[
            "apply (the new statement holds)",
            "keep (the confirmed element holds; the analyst revises)",
            "both (split into two elements)",
        ],
        audience="team",
        category="technical",
    )
    assert (
        duty.guard_auto_answer(
            q_pause_team, confidence=0.99, decision="leave unchanged"
        )
        == "owner-only-class"
    )
    assert duty.guard_auto_answer(
        q_pause_owner, confidence=0.99, decision="replan"
    ) in ("product", "owner")
    assert (
        duty.guard_auto_answer(
            q_conflict, confidence=0.99, decision="apply (the new statement holds)"
        )
        == "owner-only-class"
    )

    # 2. Even if duty_classes.json tries to enable them, propose_from_duty_agent never auto-answers them.
    ql = QuestionList(tmp_path)
    (tmp_path / "duty_classes.json").write_text(
        json.dumps({"duty_limit_pause": True, "confirmed_element_change": True}),
        encoding="utf-8",
    )
    assert "duty_limit_pause" not in duty.class_enabled_map(ql)
    assert "confirmed_element_change" not in duty.class_enabled_map(ql)

    stored_pause = ql.ask(
        duty.ACTOR,
        "COM-10: per-element limit of 3 re-dispatch actions reached (cause: zero-dispatch); what should be done?",
        options=["replan", "park", "reset limit & retry"],
        audience="owner",
        category="product",
        source="duty",
        context={
            "kind": "duty_limit_pause",
            "element_id": "COM-10",
            "plan_id": "PLAN-10",
            "remedy": "re-dispatch",
        },
    )
    stored_conflict = ql.ask(
        "analyst",
        "[team:analysis][SRC-BUG-2003][COM-1588] Applying the analysis of SRC-BUG-2003 would change the confirmed COM-1588.",
        options=[
            "apply (the new statement holds)",
            "keep (the confirmed element holds; the analyst revises)",
            "both (split into two elements)",
        ],
        audience="team",
        category="technical",
        source="SRC-BUG-2003",
    )

    duty.propose_from_duty_agent(
        ql,
        stored_pause.id,
        lambda _q: (_reply("duty_limit_pause", "leave unchanged"), 0.0),
        mode="answer",
    )
    duty.propose_from_duty_agent(
        ql,
        stored_conflict.id,
        lambda _q: (
            _reply("confirmed_element_change", "apply (the new statement holds)"),
            0.0,
        ),
        mode="answer",
    )

    assert ql.list_answered() == []
    open_by_id = {q.id: q for q in ql.list_open()}
    assert stored_pause.id in open_by_id
    assert stored_conflict.id in open_by_id
    # Advisory note may be attached on confirmed_element_change, never auto-applied.
    assert "note" in (open_by_id[stored_conflict.id].context or {})

    # 3. Direct report_unappliable_proposal with reason="class-off" never suggests duty.apply_classes for OWNER_ONLY_CLASSES.
    ql2 = QuestionList(tmp_path / "direct")
    q_direct_pause = ql2.ask(
        duty.ACTOR,
        "re-dispatch: hourly ceiling of 30 applied duty actions reached; raise duty.action_ceiling_per_hour or leave the class paused?",
        options=["replan", "park", "reset limit & retry"],
        audience="owner",
        category="product",
        source="duty",
    )
    q_direct_conflict = ql2.ask(
        "analyst",
        "[team:analysis][SRC-BUG-2004][COM-1589] Applying the analysis of SRC-BUG-2004 would change the confirmed COM-1589.",
        options=[
            "apply (the new statement holds)",
            "keep (the confirmed element holds; the analyst revises)",
        ],
        audience="team",
        category="technical",
        source="SRC-BUG-2004",
    )
    assert (
        duty.report_unappliable_proposal(
            ql2, q_direct_pause.id, "duty_limit_pause", "class-off", "replan"
        )
        is True
    )
    assert (
        duty.report_unappliable_proposal(
            ql2, q_direct_conflict.id, "confirmed_element_change", "class-off", "apply"
        )
        is True
    )

    reports = [p for e, p in events if e == "duty/unappliable"]
    notes = [p for e, p in events if e == "operator/notification"]
    assert reports and notes
    for r in reports:
        assert "setting" not in r
    for n in notes:
        assert "duty.apply_classes" not in n.get("summary", "")


@verifies("COM-3032")
def test_duty_limit_pause_actionable_options(tmp_path, monkeypatch):
    from src.agents.duty_service import run_resident_duty_pass

    now = 1_800_000_000.0

    class StubDelivery:
        def __init__(self) -> None:
            self.applied = 0
            self.state = {
                "ready": True,
                "queued": 0,
                "terminal": False,
                "element_id": "COM-42",
                "plan_id": "PLAN-42",
            }

        def duty_snapshot(self, _project):
            return {
                "queues": {},
                "rows": [],
                "findings": [{"check": "zero-dispatch", "subject": "PLAN-42"}],
                "remedies": [
                    {
                        "class": "re-dispatch",
                        "subject": "PLAN-42",
                        "element_id": "COM-42",
                        "plan_id": "PLAN-42",
                    }
                ],
            }

        def duty_subject_state(self, _project, _cls, _subject):
            return dict(self.state)

        def execute_duty_remedy(self, _project, _cls, _subject):
            self.applied += 1
            self.state["queued"] = 1

        def reset_for_next_pass(self):
            self.state["queued"] = 0

    delivery = StubDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    monkeypatch.setattr("src.agents.duty_service.has_extension", lambda _: True)
    monkeypatch.setattr("src.journal.seq_cache.SLOW_BUILD_S", 0.0)

    (tmp_path / "local.yaml").write_text(
        "duty:\n"
        "  action_limit_per_element: 1\n"
        "  apply_classes:\n"
        "    re-dispatch: true\n",
        encoding="utf-8",
    )

    run_resident_duty_pass(tmp_path, now=now)
    delivery.reset_for_next_pass()
    run_resident_duty_pass(tmp_path, now=now + 120)

    assert delivery.applied == 1
    duty_qs = [q for q in QuestionList(tmp_path).list_open() if q.source == "duty"]
    assert len(duty_qs) == 1
    q = duty_qs[0]
    assert q.audience == "owner"
    assert q.options == ["replan", "park", "reset limit & retry"]
    assert q.context["kind"] == "duty_limit_pause"
    assert q.context["element_id"] == "COM-42"
    assert q.context["plan_id"] == "PLAN-42"
    assert q.context["remedy"] == "re-dispatch"

    # reclassify_other_subtype recognizes both the actionable options and the limit-pause text markers.
    assert duty.reclassify_other_subtype(q) == "duty_limit_pause"
    assert (
        duty.reclassify_other_subtype(
            Question(
                question="Circuit breaker paused this remedy.",
                options=["replan", "park", "reset limit & retry"],
            )
        )
        == "duty_limit_pause"
    )
    assert (
        duty.reclassify_other_subtype(
            Question(
                question="re-dispatch: hourly ceiling of 30 applied duty actions reached; pause?",
                options=["other"],
            )
        )
        == "duty_limit_pause"
    )
    assert (
        duty.reclassify_other_subtype(
            Question(
                question="COM-42: per-element limit of 3 re-dispatch actions reached (cause: zero-dispatch); what should be done?",
                options=["other"],
            )
        )
        == "duty_limit_pause"
    )


@verifies("COM-3034")
def test_idle_plan_resumed_policy_and_bounds(tmp_path, monkeypatch):
    from src.agents import duty_runtime, duty_service
    from src.journal.reader import JournalReader

    assert "idle_plan_resumed" in duty.OTHER_SUBTYPE_CLASSES
    assert "idle_plan_resumed" in duty.ACTIONABLE_QUESTION_CLASSES
    assert "idle_plan_resumed" in duty_runtime.ACTION_CLASSES
    assert frozenset({"replan", "park"}) == duty.IDLE_PLAN_RESUMED_AUTO_ANSWERS

    def _ask_idle(
        ql_inst: QuestionList,
        elem_id: str,
        plan_id: str,
        *,
        options: tuple[str, ...] = ("replan", "park"),
    ) -> Question:
        text = (
            f"Element {elem_id} was resumed 3 times with the same result (idle_plan) "
            f"and intake did nothing: no plan or task came of it (idle_plan). "
            f"It is not resumed again until this is answered."
        )
        return ql_inst.ask(
            "delivery-coordinator",
            text,
            options=list(options),
            audience="team",
            category="technical",
            source=elem_id,
            context={
                "element_id": elem_id,
                "element_ids": [elem_id],
                "plan_id": plan_id,
            },
        )

    # Prompt guides idle_plan_resumed decisions strictly to ['replan', 'park'].
    sample_q = Question(
        id="Q-IDLE",
        question=(
            "Element COM-10 was resumed 3 times with the same result and intake did nothing: "
            "no plan or task came of it (idle_plan)."
        ),
        options=["replan", "park"],
        context={
            "element_id": "COM-10",
            "element_ids": ["COM-10"],
            "plan_id": "PLAN-1",
        },
    )
    prompt = duty.duty_prompt(sample_q, budget_tokens=2000)
    assert "Suggested class: idle_plan_resumed" in prompt
    assert "replan" in prompt and "park" in prompt

    # Disabled by default: class-off leaves question open and reports setting.
    proj_off = tmp_path / "off"
    proj_off.mkdir()
    ql_off = QuestionList(proj_off)
    q_off = _ask_idle(ql_off, "COM-10", "PLAN-1")
    events = _events(monkeypatch)
    duty.propose_from_duty_agent(
        ql_off,
        q_off.id,
        lambda _q: (_reply("idle_plan_resumed", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_off.id for x in ql_off.list_open())
    unappliable = [p for e, p in events if e == "duty/unappliable"]
    assert len(unappliable) == 1
    assert unappliable[0]["reason"] == "class-off"
    assert unappliable[0]["setting"] == "duty.apply_classes.idle_plan_resumed"
    monkeypatch.undo()

    # Enabled via local.yaml duty.apply_classes with hourly ceiling=3 and per-element limit=2.
    proj = tmp_path / "enabled"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: duty-idle-test\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  apply_classes:\n"
        "    idle_plan_resumed: true\n"
        "  action_ceiling_per_hour: 3\n"
        "  action_limit_per_element: 2\n",
        encoding="utf-8",
    )
    assert duty_service._enabled_classes(proj) == {"idle_plan_resumed": True}
    ql = QuestionList(proj)

    # 1. "replan" applies on COM-10 (1st action on COM-10).
    q1 = _ask_idle(ql, "COM-10", "PLAN-1")
    p1 = duty.propose_from_duty_agent(
        ql,
        q1.id,
        lambda _q: (_reply("idle_plan_resumed", "replan"), 0.0),
        mode="answer",
    )
    assert p1 is not None and p1["answer"] == "replan"
    assert any(x.id == q1.id and x.answer == "replan" for x in ql.list_answered())

    # 2. "park" applies on COM-10 (2nd action on COM-10).
    q2 = _ask_idle(ql, "COM-10", "PLAN-2")
    p2 = duty.propose_from_duty_agent(
        ql,
        q2.id,
        lambda _q: (_reply("idle_plan_resumed", "park"), 0.0),
        mode="answer",
    )
    assert p2 is not None and p2["answer"] == "park"
    assert any(x.id == q2.id and x.answer == "park" for x in ql.list_answered())

    # 3. Decisions outside ['replan', 'park'] (e.g., 'close' or 'retry') never auto-apply.
    q_close = _ask_idle(ql, "COM-20", "PLAN-3", options=("replan", "park", "close"))
    duty.propose_from_duty_agent(
        ql,
        q_close.id,
        lambda _q: (_reply("idle_plan_resumed", "close"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_close.id for x in ql.list_open())
    assert all(x.id != q_close.id for x in ql.list_answered())

    q_retry = _ask_idle(ql, "COM-21", "PLAN-3B", options=("replan", "park", "retry"))
    duty.propose_from_duty_agent(
        ql,
        q_retry.id,
        lambda _q: (_reply("idle_plan_resumed", "retry"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_retry.id for x in ql.list_open())
    assert all(x.id != q_retry.id for x in ql.list_answered())

    # 4. Per-element limit (2) blocks a 3rd action on COM-10.
    q3_elem_cap = _ask_idle(ql, "COM-10", "PLAN-4")
    duty.propose_from_duty_agent(
        ql,
        q3_elem_cap.id,
        lambda _q: (_reply("idle_plan_resumed", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q3_elem_cap.id for x in ql.list_open())

    # 5. Another element (COM-30) still applies (3rd action in the hour -> hits ceiling).
    q4_other_elem = _ask_idle(ql, "COM-30", "PLAN-5")
    duty.propose_from_duty_agent(
        ql,
        q4_other_elem.id,
        lambda _q: (_reply("idle_plan_resumed", "replan"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q4_other_elem.id and x.answer == "replan" for x in ql.list_answered()
    )

    # 6. Hourly ceiling (3) blocks a 4th action even on a fresh element (COM-40).
    q5_hour_cap = _ask_idle(ql, "COM-40", "PLAN-6")
    duty.propose_from_duty_agent(
        ql,
        q5_hour_cap.id,
        lambda _q: (_reply("idle_plan_resumed", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q5_hour_cap.id for x in ql.list_open())

    actions = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == "idle_plan_resumed"
    ]
    assert len(actions) == 3

    # Also verify enabling via duty_classes.json when local.yaml omits apply_classes.
    proj_json = tmp_path / "json_enabled"
    proj_json.mkdir()
    (proj_json / "project.yaml").write_text("key: duty-idle-json\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj_json)
    (proj_json / "duty_classes.json").write_text(
        json.dumps({"idle_plan_resumed": True}), encoding="utf-8"
    )
    ql_json = QuestionList(proj_json)
    q_json = _ask_idle(ql_json, "COM-50", "PLAN-7")
    duty.propose_from_duty_agent(
        ql_json,
        q_json.id,
        lambda _q: (_reply("idle_plan_resumed", "replan"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q_json.id and x.answer == "replan" for x in ql_json.list_answered()
    )


@verifies("COM-3036")
def test_failed_plan_no_remedy_policy_opt_in(tmp_path, monkeypatch):
    from src.agents import duty_runtime, duty_service
    from src.journal.reader import JournalReader

    assert "failed_plan_no_remedy" in duty.OTHER_SUBTYPE_CLASSES
    assert "failed_plan_no_remedy" in duty.ACTIONABLE_QUESTION_CLASSES
    assert "failed_plan_no_remedy" in duty_runtime.ACTION_CLASSES
    assert (
        frozenset({"replan", "acknowledge"}) == duty.FAILED_PLAN_NO_REMEDY_AUTO_ANSWERS
    )
    assert duty.FAILED_PLAN_NO_REMEDY_MAX_REPLANS_PER_PLAN == 1

    def _ask_failed_plan(
        ql_inst: QuestionList,
        elem_id: str,
        plan_id: str,
        *,
        options: tuple[str, ...] = ("replan", "acknowledge"),
    ) -> Question:
        text = (
            f"[team:delivery][{elem_id}] Plan {plan_id} failed and "
            "reconciliation posted no task or plan as a remedy."
        )
        return ql_inst.ask(
            "delivery-coordinator",
            text,
            options=list(options),
            audience="team",
            category="technical",
            source=elem_id,
            context={
                "element_id": elem_id,
                "element_ids": [elem_id],
                "plan_id": plan_id,
            },
        )

    sample_q = Question(
        id="Q-FPR",
        question=(
            "[team:delivery][COM-100] Plan PLAN-FAIL-1 failed and "
            "reconciliation posted no task or plan as a remedy."
        ),
        options=["replan", "acknowledge"],
        context={
            "element_id": "COM-100",
            "element_ids": ["COM-100"],
            "plan_id": "PLAN-FAIL-1",
        },
    )
    prompt = duty.duty_prompt(sample_q, budget_tokens=2000)
    assert "Suggested class: failed_plan_no_remedy" in prompt
    assert "replan" in prompt and "acknowledge" in prompt

    # Disabled by default: class-off leaves question open and names setting.
    proj_off = tmp_path / "off"
    proj_off.mkdir()
    ql_off = QuestionList(proj_off)
    q_off = _ask_failed_plan(ql_off, "COM-100", "PLAN-FAIL-1")
    events = _events(monkeypatch)
    duty.propose_from_duty_agent(
        ql_off,
        q_off.id,
        lambda _q: (_reply("failed_plan_no_remedy", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_off.id for x in ql_off.list_open())
    unappliable = [p for e, p in events if e == "duty/unappliable"]
    assert len(unappliable) == 1
    assert unappliable[0]["reason"] == "class-off"
    assert unappliable[0]["setting"] == "duty.apply_classes.failed_plan_no_remedy"
    monkeypatch.undo()

    # Enabled via local.yaml duty.apply_classes with hourly ceiling=3 and per-element limit=5.
    proj = tmp_path / "enabled"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: duty-fpr-test\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  apply_classes:\n"
        "    failed_plan_no_remedy: true\n"
        "  action_ceiling_per_hour: 3\n"
        "  action_limit_per_element: 5\n",
        encoding="utf-8",
    )
    assert duty_service._enabled_classes(proj) == {"failed_plan_no_remedy": True}
    ql = QuestionList(proj)

    # 1. First automatic "replan" for PLAN-FAIL-1 applies.
    q1 = _ask_failed_plan(ql, "COM-100", "PLAN-FAIL-1")
    p1 = duty.propose_from_duty_agent(
        ql,
        q1.id,
        lambda _q: (_reply("failed_plan_no_remedy", "replan"), 0.0),
        mode="answer",
    )
    assert p1 is not None and p1["answer"] == "replan"
    assert any(x.id == q1.id and x.answer == "replan" for x in ql.list_answered())

    # 2. Second automatic "replan" for the SAME PLAN-FAIL-1 is blocked (cap=1 per failed plan).
    q2_dup = _ask_failed_plan(ql, "COM-100", "PLAN-FAIL-1")
    duty.propose_from_duty_agent(
        ql,
        q2_dup.id,
        lambda _q: (_reply("failed_plan_no_remedy", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q2_dup.id for x in ql.list_open())
    assert all(x.id != q2_dup.id for x in ql.list_answered())

    # 3. "acknowledge" on PLAN-FAIL-1 is still allowed (only replan is capped at 1 per plan).
    q3_ack = _ask_failed_plan(ql, "COM-100", "PLAN-FAIL-1")
    duty.propose_from_duty_agent(
        ql,
        q3_ack.id,
        lambda _q: (_reply("failed_plan_no_remedy", "acknowledge"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q3_ack.id and x.answer == "acknowledge" for x in ql.list_answered()
    )

    # 4. A different failed plan PLAN-FAIL-2 gets its 1 automatic replan (3rd action -> hits ceiling).
    q4_other = _ask_failed_plan(ql, "COM-101", "PLAN-FAIL-2")
    duty.propose_from_duty_agent(
        ql,
        q4_other.id,
        lambda _q: (_reply("failed_plan_no_remedy", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q4_other.id and x.answer == "replan" for x in ql.list_answered())

    # 5. Hourly ceiling (3) blocks a 4th action even on a fresh plan PLAN-FAIL-3.
    q5_cap = _ask_failed_plan(ql, "COM-102", "PLAN-FAIL-3")
    duty.propose_from_duty_agent(
        ql,
        q5_cap.id,
        lambda _q: (_reply("failed_plan_no_remedy", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q5_cap.id for x in ql.list_open())

    # 6. Never-automatic decisions ("close") never apply.
    q_close = _ask_failed_plan(
        ql, "COM-103", "PLAN-FAIL-4", options=("replan", "acknowledge", "close")
    )
    duty.propose_from_duty_agent(
        ql,
        q_close.id,
        lambda _q: (_reply("failed_plan_no_remedy", "close"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_close.id for x in ql.list_open())

    actions = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == "failed_plan_no_remedy"
    ]
    assert len(actions) == 3

    # Also verify opt-in via duty_classes.json.
    proj_json = tmp_path / "json_enabled"
    proj_json.mkdir()
    (proj_json / "project.yaml").write_text("key: duty-fpr-json\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj_json)
    (proj_json / "duty_classes.json").write_text(
        json.dumps({"failed_plan_no_remedy": True}), encoding="utf-8"
    )
    ql_json = QuestionList(proj_json)
    q_json = _ask_failed_plan(ql_json, "COM-104", "PLAN-FAIL-5")
    duty.propose_from_duty_agent(
        ql_json,
        q_json.id,
        lambda _q: (_reply("failed_plan_no_remedy", "replan"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q_json.id and x.answer == "replan" for x in ql_json.list_answered()
    )


@verifies("COM-3037")
def test_promotion_remedy_policy_and_bounds(tmp_path, monkeypatch):
    from src.agents import duty_runtime, duty_service
    from src.journal.reader import JournalReader

    assert "promotion_remedy" in duty.OTHER_SUBTYPE_CLASSES
    assert "promotion_remedy" in duty.ACTIONABLE_QUESTION_CLASSES
    assert "promotion_remedy" in duty_runtime.ACTION_CLASSES
    assert (
        frozenset({"apply remedy", "hand to operator"})
        == duty.PROMOTION_REMEDY_AUTO_ANSWERS
    )
    assert "server_release_check_failed" in duty.DETERMINISTIC_PROMOTION_REASONS

    def _ask_promo(
        ql_inst: QuestionList,
        reason: str,
        signature: str,
        *,
        detail: str = "src/sample/app.py:42: ImportError: missing symbol",
        revision: str = "rev-001",
    ) -> Question:
        cause_key = f"promotion-failure::{reason}::{revision}"
        text = f"2 consecutive blue promotions failed: {reason}"
        return ql_inst.ask(
            "duty-coordinator",
            text,
            options=["apply remedy", "hand to operator"],
            audience="team",
            category="technical",
            source=cause_key,
            context={
                "kind": "cause_question",
                "cause_key": cause_key,
                "reason": reason,
                "signature": signature,
                "revision": revision,
                "last_detail": detail,
            },
        )

    sample_q = Question(
        id="Q-PROMO",
        question="2 consecutive blue promotions failed: server_release_check_failed",
        options=["apply remedy", "hand to operator"],
        context={
            "kind": "cause_question",
            "cause_key": "promotion-failure::server_release_check_failed::rev-001",
            "reason": "server_release_check_failed",
            "signature": "sig-001",
            "last_detail": "src/sample/app.py:42: ImportError: missing symbol",
        },
    )
    prompt = duty.duty_prompt(sample_q, budget_tokens=2000)
    assert "Suggested class: promotion_remedy" in prompt
    assert "apply remedy" in prompt and "hand to operator" in prompt
    assert "never edits code" in prompt

    # Disabled by default: class-off leaves question open and names setting.
    proj_off = tmp_path / "off"
    proj_off.mkdir()
    ql_off = QuestionList(proj_off)
    q_off = _ask_promo(ql_off, "server_release_check_failed", "sig-off")
    events = _events(monkeypatch)
    duty.propose_from_duty_agent(
        ql_off,
        q_off.id,
        lambda _q: (_reply("promotion_remedy", "apply remedy"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_off.id for x in ql_off.list_open())
    unappliable = [p for e, p in events if e == "duty/unappliable"]
    assert len(unappliable) == 1
    assert unappliable[0]["reason"] == "class-off"
    assert unappliable[0]["setting"] == "duty.apply_classes.promotion_remedy"
    monkeypatch.undo()

    # Enabled via local.yaml duty.apply_classes with hourly ceiling=3 and per-element limit=3.
    proj = tmp_path / "enabled"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: duty-promo-test\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  apply_classes:\n"
        "    promotion_remedy: true\n"
        "  action_ceiling_per_hour: 3\n"
        "  action_limit_per_element: 3\n",
        encoding="utf-8",
    )
    assert duty_service._enabled_classes(proj) == {"promotion_remedy": True}

    # Sentinel source file to confirm duty never edits code.
    sentinel_file = proj / "src_sample.py"
    sentinel_file.write_text("VALUE = 1\n", encoding="utf-8")

    ql = QuestionList(proj)

    # 1. Clear deterministic source-code defect allows "apply remedy".
    q_det = _ask_promo(ql, "server_release_check_failed", "sig-det-1")
    p_det = duty.propose_from_duty_agent(
        ql,
        q_det.id,
        lambda _q: (_reply("promotion_remedy", "apply remedy"), 0.0),
        mode="answer",
    )
    assert p_det is not None and p_det["answer"] == "apply remedy"
    assert any(
        x.id == q_det.id and x.answer == "apply remedy" for x in ql.list_answered()
    )
    assert sentinel_file.read_text(encoding="utf-8") == "VALUE = 1\n"

    # 2. Repeat "apply remedy" for the SAME failure signature is blocked (cap=1 per signature).
    q_det_dup = _ask_promo(ql, "server_release_check_failed", "sig-det-1")
    duty.propose_from_duty_agent(
        ql,
        q_det_dup.id,
        lambda _q: (_reply("promotion_remedy", "apply remedy"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_det_dup.id for x in ql.list_open())
    assert all(x.id != q_det_dup.id for x in ql.list_answered())

    # 3. Ambiguous failure cannot auto-apply "apply remedy" (remains open for operator).
    q_ambig_try = _ask_promo(
        ql, "ambiguous_flaky_timeout", "sig-ambig-1", detail="transient timeout"
    )
    duty.propose_from_duty_agent(
        ql,
        q_ambig_try.id,
        lambda _q: (_reply("promotion_remedy", "apply remedy"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_ambig_try.id for x in ql.list_open())
    assert all(x.id != q_ambig_try.id for x in ql.list_answered())

    # 4. Ambiguous failure answered "hand to operator" applies cleanly.
    q_ambig_hand = _ask_promo(
        ql, "ambiguous_flaky_timeout", "sig-ambig-2", detail="transient timeout"
    )
    duty.propose_from_duty_agent(
        ql,
        q_ambig_hand.id,
        lambda _q: (_reply("promotion_remedy", "hand to operator"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q_ambig_hand.id and x.answer == "hand to operator"
        for x in ql.list_answered()
    )

    # 5. Another deterministic signature applies (3rd action -> hits hourly ceiling).
    q_det2 = _ask_promo(ql, "release_canary_failed", "sig-det-2")
    duty.propose_from_duty_agent(
        ql,
        q_det2.id,
        lambda _q: (_reply("promotion_remedy", "apply remedy"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q_det2.id and x.answer == "apply remedy" for x in ql.list_answered()
    )

    # 6. Hourly ceiling (3) blocks a 4th action even on a fresh deterministic signature.
    q_cap = _ask_promo(ql, "candidate_smoke_test_failed", "sig-det-3")
    duty.propose_from_duty_agent(
        ql,
        q_cap.id,
        lambda _q: (_reply("promotion_remedy", "apply remedy"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_cap.id for x in ql.list_open())

    actions = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == "promotion_remedy"
    ]
    assert len(actions) == 3

    # Also verify opt-in via duty_classes.json.
    proj_json = tmp_path / "json_enabled"
    proj_json.mkdir()
    (proj_json / "project.yaml").write_text("key: duty-promo-json\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj_json)
    (proj_json / "duty_classes.json").write_text(
        json.dumps({"promotion_remedy": True}), encoding="utf-8"
    )
    ql_json = QuestionList(proj_json)
    q_json = _ask_promo(ql_json, "server_release_check_failed", "sig-json-1")
    duty.propose_from_duty_agent(
        ql_json,
        q_json.id,
        lambda _q: (_reply("promotion_remedy", "apply remedy"), 0.0),
        mode="answer",
    )
    assert any(
        x.id == q_json.id and x.answer == "apply remedy"
        for x in ql_json.list_answered()
    )


@verifies("COM-1572")
def test_unified_apply_classes_and_actionable_split(tmp_path, monkeypatch):
    from src.agents import duty_runtime, duty_service
    from src.journal.reader import JournalReader

    # 1. OTHER_SUBTYPE_CLASSES splits cleanly into ACTIONABLE_QUESTION_CLASSES and OWNER_ONLY_CLASSES.
    expected_actionable = frozenset(
        {
            "acknowledge_notice",
            "acceptance_failure",
            "failed_plan_no_remedy",
            "promotion_remedy",
            "idle_plan_resumed",
        }
    )
    expected_owner_only = frozenset({"confirmed_element_change", "duty_limit_pause"})
    assert expected_actionable == duty.ACTIONABLE_QUESTION_CLASSES
    assert expected_owner_only == duty.OWNER_ONLY_CLASSES
    assert duty.ACTIONABLE_QUESTION_CLASSES.isdisjoint(duty.OWNER_ONLY_CLASSES)
    assert (
        frozenset(duty.OTHER_SUBTYPE_CLASSES)
        == duty.ACTIONABLE_QUESTION_CLASSES | duty.OWNER_ONLY_CLASSES
    )

    # 2. All five actionable subtypes are in ACTION_CLASSES and accepted by _enabled_classes without ValueError.
    assert expected_actionable <= duty_runtime.ACTION_CLASSES
    proj = tmp_path / "policy_enabled"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: duty-unified-test\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  action_ceiling_per_hour: 3\n"
        "  action_limit_per_element: 2\n"
        "  apply_classes:\n"
        "    acknowledge_notice: true\n"
        "    acceptance_failure: true\n"
        "    failed_plan_no_remedy: true\n"
        "    promotion_remedy: true\n"
        "    idle_plan_resumed: true\n",
        encoding="utf-8",
    )
    enabled_cfg = duty_service._enabled_classes(proj)
    assert all(enabled_cfg.get(cls) is True for cls in expected_actionable)

    # 3. acknowledge_notice applies via local.yaml duty.apply_classes within per-element and hourly bounds.
    ql = QuestionList(proj)

    def _ask_notice(elem: str, suffix: str) -> Question:
        return ql.ask(
            "engine",
            f"[team:delivery][{elem}] Terminal notice {suffix}.",
            options=["acknowledge"],
            audience="team",
            category="technical",
            context={"element_id": elem},
        )

    q_a1 = _ask_notice("COM-101", "1")
    q_a2 = _ask_notice("COM-101", "2")
    q_a3 = _ask_notice("COM-101", "3")
    q_b1 = _ask_notice("COM-102", "1")
    q_c1 = _ask_notice("COM-103", "1")

    for q in (q_a1, q_a2, q_a3, q_b1, q_c1):
        duty.propose_from_duty_agent(
            ql,
            q.id,
            lambda _q: (_reply("acknowledge_notice", "acknowledge"), 0.0),
            mode="answer",
        )

    # Per-element limit (2) blocks q_a3; hourly ceiling (3) allows q_b1 then blocks q_c1.
    open_ids = {q.id for q in ql.list_open()}
    assert q_a1.id not in open_ids
    assert q_a2.id not in open_ids
    assert q_a3.id in open_ids
    assert q_b1.id not in open_ids
    assert q_c1.id in open_ids
    for consumed_id in (q_a1.id, q_a2.id, q_b1.id):
        row = ql._store.get(consumed_id)
        assert row is not None and row["status"] == "consumed"

    actions = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == "acknowledge_notice"
    ]
    assert len(actions) == 3

    # 4. Agreement switch (>= 90% over >= 20 human answers) also enables acknowledge_notice without local.yaml.
    proj_agree = tmp_path / "agreement_enabled"
    proj_agree.mkdir()
    (proj_agree / "project.yaml").write_text("key: duty-agree-test\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj_agree)
    ql_agree = QuestionList(proj_agree)
    for i in range(20):
        qh = ql_agree.ask(
            "engine",
            f"[team:delivery][COM-{i}] Notice {i}",
            options=["acknowledge"],
            audience="team",
            category="technical",
        )
        duty.propose_from_duty_agent(
            ql_agree,
            qh.id,
            lambda _q: (_reply("acknowledge_notice", "acknowledge"), 0.0),
            mode="propose",
        )
        ql_agree.answer(qh.id, "acknowledge")
    assert duty.class_enabled_map(ql_agree).get("acknowledge_notice") is True

    q_auto = ql_agree.ask(
        "engine",
        "[team:delivery][COM-999] Notice auto",
        options=["acknowledge"],
        audience="team",
        category="technical",
        context={"element_id": "COM-999"},
    )
    duty.propose_from_duty_agent(
        ql_agree,
        q_auto.id,
        lambda _q: (_reply("acknowledge_notice", "acknowledge"), 0.0),
        mode="answer",
    )
    assert all(q.id != q_auto.id for q in ql_agree.list_open())
    row_auto = ql_agree._store.get(q_auto.id)
    assert row_auto is not None and row_auto["status"] == "consumed"


@verifies("COM-2100")
def test_report_unappliable_skips_non_actionable_and_owner_only(tmp_path, monkeypatch):
    from src.agents import duty_runtime

    events = _events(monkeypatch)
    ql = QuestionList(tmp_path)

    # 1. OWNER_ONLY_CLASSES are never auto-answered even when duty_classes.json tries to enable them.
    (tmp_path / "duty_classes.json").write_text(
        json.dumps({"confirmed_element_change": True, "duty_limit_pause": True}),
        encoding="utf-8",
    )
    assert "confirmed_element_change" not in duty.class_enabled_map(ql)
    assert "duty_limit_pause" not in duty.class_enabled_map(ql)

    q_owner_change = ql.ask(
        "analyst",
        "[team:analysis][SRC-1][COM-10] Applying the analysis of SRC-1 would change the confirmed COM-10.",
        options=[
            "apply (the new statement holds)",
            "keep (the confirmed element holds; the analyst revises)",
        ],
        audience="team",
        category="technical",
        source="SRC-1",
    )
    q_owner_pause = ql.ask(
        duty.ACTOR,
        "re-dispatch: hourly ceiling of 10 applied duty actions reached; raise duty.action_ceiling_per_hour or leave the class paused?",
        options=["replan", "park", "reset limit & retry"],
        audience="team",
        category="technical",
        source="duty",
        context={"kind": "duty_limit_pause"},
    )
    duty.propose_from_duty_agent(
        ql,
        q_owner_change.id,
        lambda _q: (
            _reply("confirmed_element_change", "apply (the new statement holds)"),
            0.0,
        ),
        mode="answer",
    )
    duty.propose_from_duty_agent(
        ql,
        q_owner_pause.id,
        lambda _q: (_reply("duty_limit_pause", "replan"), 0.0),
        mode="answer",
    )
    assert ql.list_answered() == []
    assert {q.id for q in ql.list_open()} >= {q_owner_change.id, q_owner_pause.id}

    # 2. report_unappliable_proposal emits no duty.apply_classes hint for OWNER_ONLY_CLASSES or non-actionable classes.
    events.clear()
    ql2 = QuestionList(tmp_path / "hints")
    non_actionable_cases = [
        ("confirmed_element_change", "SRC-10", "apply (the new statement holds)"),
        ("duty_limit_pause", "SRC-11", "replan"),
        ("other", "SRC-12", "retry"),
        ("3c", "SRC-13", "retry"),
        ("3a", "SRC-14", "retry"),
        ("unknown_class", "SRC-15", "retry"),
    ]
    for cls, src, ans in non_actionable_cases:
        assert cls not in duty_runtime.ACTION_CLASSES
        q = ql2.ask(
            "pm",
            f"Question for {cls} on {src}",
            options=[ans, "dismiss"],
            audience="team",
            category="technical",
            source=src,
        )
        assert (
            duty.report_unappliable_proposal(ql2, q.id, cls, "class-off", ans) is True
        )

    reports = [p for e, p in events if e == "duty/unappliable"]
    notes = [p for e, p in events if e == "operator/notification"]
    assert len(reports) == len(non_actionable_cases)
    assert all("setting" not in r for r in reports)
    assert all("duty.apply_classes" not in n.get("summary", "") for n in notes)

    # 3. report_unappliable_proposal DOES emit duty.apply_classes.<cls> for classes in ACTION_CLASSES.
    events.clear()
    for cls, src, ans in (
        ("acknowledge_notice", "SRC-20", "acknowledge"),
        ("acceptance_failure", "SRC-21", "retry"),
        ("failed_plan_no_remedy", "SRC-22", "replan"),
        ("promotion_remedy", "SRC-23", "apply remedy"),
        ("idle_plan_resumed", "SRC-24", "replan"),
    ):
        assert cls in duty_runtime.ACTION_CLASSES
        q = ql2.ask(
            "pm",
            f"Actionable question for {cls} on {src}",
            options=[ans],
            audience="team",
            category="technical",
            source=src,
        )
        assert (
            duty.report_unappliable_proposal(ql2, q.id, cls, "class-off", ans) is True
        )

    actionable_reports = [p for e, p in events if e == "duty/unappliable"]
    actionable_notes = [p for e, p in events if e == "operator/notification"]
    assert len(actionable_reports) == 5
    for report, note in zip(actionable_reports, actionable_notes, strict=True):
        expected_setting = f"duty.apply_classes.{report['class']}"
        assert report["setting"] == expected_setting
        assert expected_setting in note["summary"]


@verifies("COM-1971")
def test_duty_strict_option_compliance(tmp_path, monkeypatch):
    events = _events(monkeypatch)
    ql = QuestionList(tmp_path)
    (tmp_path / "local.yaml").write_text(
        "duty:\n"
        "  apply_classes:\n"
        "    idle_plan_resumed: true\n"
        "    failed_plan_no_remedy: true\n",
        encoding="utf-8",
    )

    # 1. parse_duty_decision accepts bare/fenced/surrounded JSON and rejects missing/extra keys.
    valid_json = '{"class": "idle_plan_resumed", "decision": "replan", "risk": "low", "reason": "ok"}'
    assert duty.parse_duty_decision(valid_json)["decision"] == "replan"
    assert (
        duty.parse_duty_decision(f"```json\n{valid_json}\n```")["decision"] == "replan"
    )
    assert duty.parse_duty_decision(f"Here: {valid_json} done")["decision"] == "replan"
    assert duty.parse_duty_decision('{"class": "3a", "decision": "retry"}') is None
    assert (
        duty.parse_duty_decision(
            '{"class": "3a", "decision": "retry", "risk": "low", "reason": "r", "extra": 1}'
        )
        is None
    )

    # 2. propose_from_duty_agent rejects out-of-option answers ("keep"/"retry" on idle_plan_resumed,
    #    "refine" on failed_plan_no_remedy), leaves questions open, and never auto-applies them.
    q_idle = ql.ask(
        "engine",
        "[team:delivery][COM-50] Plan PLAN-IDLE-1 was resumed from idle_plan but no plan or task came of it.",
        options=["replan", "park"],
        audience="team",
        category="technical",
    )
    for bad_decision in ("keep", "retry"):
        res = duty.propose_from_duty_agent(
            ql,
            q_idle.id,
            lambda _q, d=bad_decision: (_reply("idle_plan_resumed", d), 0.0),
            mode="answer",
        )
        assert res is None

    q_failed = ql.ask(
        "engine",
        "[team:delivery][COM-51] Plan PLAN-FAIL-1 failed and reconciliation posted no task or plan as a remedy.",
        options=["replan", "acknowledge"],
        audience="team",
        category="technical",
    )
    res_bad_failed = duty.propose_from_duty_agent(
        ql,
        q_failed.id,
        lambda _q: (_reply("failed_plan_no_remedy", "refine"), 0.0),
        mode="answer",
    )
    assert res_bad_failed is None
    assert ql.list_answered() == []
    open_map = {q.id: q for q in ql.list_open()}
    assert q_idle.id in open_map and "proposal" not in (
        open_map[q_idle.id].context or {}
    )
    assert q_failed.id in open_map and "proposal" not in (
        open_map[q_failed.id].context or {}
    )
    assert any(
        e == "duty/failed" and p.get("question_id") == q_idle.id for e, p in events
    )
    assert any(
        e == "duty/failed" and p.get("question_id") == q_failed.id for e, p in events
    )

    # 3. propose_escalation_answer rejects when the class's default answer is outside declared options.
    q_3a_mismatch = ql.ask(
        "pm",
        "Task T-99 failed: ECONNREFUSED 127.0.0.1:8080",
        options=["replan", "park"],
        audience="team",
        category="technical",
    )
    assert (
        duty.propose_escalation_answer(
            ql, q_3a_mismatch.id, confidence=0.95, evidence=[], mode="answer"
        )
        is None
    )
    stored_mismatch = next(q for q in ql.list_open() if q.id == q_3a_mismatch.id)
    assert "proposal" not in (stored_mismatch.context or {})

    # 4. answer_as_operator rejects proposals whose answer is not in declared options, and accepts valid ones.
    assert (
        duty.answer_as_operator(
            ql,
            q_idle.id,
            {
                "question_id": q_idle.id,
                "class": "idle_plan_resumed",
                "answer": "keep",
                "cost_usd": 0.0,
            },
        )
        is None
    )
    assert any(q.id == q_idle.id for q in ql.list_open())
    valid_proposal = {
        "question_id": q_idle.id,
        "class": "idle_plan_resumed",
        "answer": "replan",
        "cost_usd": 0.0,
        "reason": "replan stuck element",
    }
    assert duty.answer_as_operator(ql, q_idle.id, valid_proposal) == valid_proposal
    assert any(q.id == q_idle.id and q.answer == "replan" for q in ql.list_answered())

    # 5. duty_prompt exposes the declared options strictly.
    prompt = duty.duty_prompt(q_failed)
    assert "['replan', 'acknowledge']" in prompt
