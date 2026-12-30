"""Unit tests for operator-on-duty fire-control action classes and policies."""

import json
from pathlib import Path

import pytest

from src.agents import (
    duty_runtime,
    duty_service,
    question_routing_policy,
)
from src.agents import (
    operator_on_duty as duty,
)
from src.agents.questions import Question, QuestionList
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.tracing import verifies

FIRE_CONTROL_CLASSES = (
    "canary_hold",
    "composed_agent_exhausted",
    "plan_liveness_recovery",
)


@verifies("COM-3266")
def test_fire_control_action_classes_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert set(FIRE_CONTROL_CLASSES) <= duty_runtime.ACTION_CLASSES

    assert duty_runtime.remedy_is_bounded(
        "canary_hold",
        {"status": "open", "audience": "team", "decision": "retry"},
    )
    assert duty_runtime.remedy_is_bounded(
        "canary_hold",
        {"status": "open", "audience": "team", "decision": "refine"},
    )
    assert not duty_runtime.remedy_is_bounded(
        "canary_hold",
        {"status": "open", "audience": "team", "decision": "close"},
    )
    assert not duty_runtime.remedy_is_bounded(
        "canary_hold",
        {"status": "open", "audience": "owner", "decision": "retry"},
    )

    assert duty_runtime.remedy_is_bounded(
        "composed_agent_exhausted",
        {"status": "open", "audience": "team", "decision": "refine"},
    )
    assert not duty_runtime.remedy_is_bounded(
        "composed_agent_exhausted",
        {"status": "open", "audience": "team", "decision": "close"},
    )
    assert not duty_runtime.remedy_is_bounded(
        "composed_agent_exhausted",
        {"status": "open", "audience": "owner", "decision": "refine"},
    )

    for decision in ("retry", "replan", "keep"):
        assert duty_runtime.remedy_is_bounded(
            "plan_liveness_recovery",
            {"status": "open", "audience": "team", "decision": decision},
        )
    assert not duty_runtime.remedy_is_bounded(
        "plan_liveness_recovery",
        {"status": "open", "audience": "team", "decision": "close"},
    )
    assert not duty_runtime.remedy_is_bounded(
        "plan_liveness_recovery",
        {"status": "answered", "audience": "team", "decision": "retry"},
    )

    validated = question_routing_policy._validate_legacy_apply_classes(
        {
            "apply_classes": {
                "canary_hold": True,
                "composed_agent_exhausted": False,
                "plan_liveness_recovery": True,
            }
        }
    )
    assert validated == {
        "canary_hold": True,
        "composed_agent_exhausted": False,
        "plan_liveness_recovery": True,
    }

    with pytest.raises(ValueError, match="duty.apply_classes"):
        question_routing_policy._validate_legacy_apply_classes(
            {"apply_classes": {"canary_hold": "yes"}}
        )

    proj = tmp_path / "duty_fire_control"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: sample-duty-test\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  apply_classes:\n"
        "    canary_hold: true\n"
        "    composed_agent_exhausted: false\n"
        "    plan_liveness_recovery: true\n",
        encoding="utf-8",
    )
    enabled = duty_service._enabled_classes(proj)
    assert enabled["canary_hold"] is True
    assert enabled["composed_agent_exhausted"] is False
    assert enabled["plan_liveness_recovery"] is True


def _reply(cls: str, decision: str, reason: str = "fire-control policy") -> str:
    return json.dumps(
        {
            "class": cls,
            "decision": decision,
            "risk": "low",
            "reason": reason,
        }
    )


@verifies("COM-3267")
def test_canary_hold_and_composed_agent_exhausted_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for cls in ("canary_hold", "composed_agent_exhausted"):
        assert cls in duty.OTHER_SUBTYPE_CLASSES
        assert cls in duty.ACTIONABLE_QUESTION_CLASSES
        assert cls in duty.FIXED_CLASSES

    canary_sample = Question(
        id="Q-CANARY-SAMPLE",
        question=(
            "[team:delivery] Canary task PLAN-SAMPLE-1::T1 failed on the coder path "
            "(gate: refused as no_edits, build rev-100). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
    )
    assert duty.reclassify_other_subtype(canary_sample) == "canary_hold"
    assert duty.classify_escalation(canary_sample) == "canary_hold"

    composed_sample = Question(
        id="Q-COMP-SAMPLE",
        question=(
            "[team:delivery][COM-10] Task PLAN-SAMPLE-2::T1 failed: composed agent "
            "developer-1 also failed: out of attempts"
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
    )
    assert duty.reclassify_other_subtype(composed_sample) == "composed_agent_exhausted"
    assert duty.classify_escalation(composed_sample) == "composed_agent_exhausted"

    # Default-on when duty.answer_mode is true (no duty.apply_classes configured).
    proj = tmp_path / "default_on_canary_composed"
    proj.mkdir()
    (proj / "project.yaml").write_text(
        "key: sample-canary-composed\n", encoding="utf-8"
    )
    monkeypatch.setattr("src.tracing._process_project", proj)
    ql = QuestionList(proj)

    def _ask_canary(
        plan_id: str,
        task_id: str,
        *,
        elem_id: str = "COM-10",
        audience: str = "team",
    ) -> Question:
        return ql.ask(
            "delivery-coordinator",
            (
                f"[team:delivery] Canary task {plan_id}::{task_id} failed on the coder path "
                "(gate: test_failure, build rev-1). Queued coder tasks stay held."
            ),
            options=["retry", "refine", "close"],
            audience=audience,
            category="technical",
            context={
                "element_id": elem_id,
                "plan_id": plan_id,
                "task_id": f"{plan_id}::{task_id}",
            },
        )

    def _ask_composed(
        plan_id: str,
        *,
        elem_id: str = "COM-20",
        audience: str = "team",
    ) -> Question:
        return ql.ask(
            "delivery-coordinator",
            (
                f"[team:delivery][{elem_id}] Task {plan_id}::T1 failed: "
                "composed agent developer-1 also failed: verification error"
            ),
            options=["retry", "refine", "close"],
            audience=audience,
            category="technical",
            context={
                "element_id": elem_id,
                "element_ids": [elem_id],
                "plan_id": plan_id,
            },
        )

    # 1. canary_hold: first failure for (PLAN-A, T1) auto-answers "retry".
    q_c1 = _ask_canary("PLAN-A", "T1", elem_id="COM-10")
    res_c1 = duty.propose_from_duty_agent(
        ql,
        q_c1.id,
        lambda _q: (_reply("canary_hold", "retry"), 0.0),
        mode="answer",
    )
    assert res_c1 is not None and res_c1["answer"] == "retry"
    assert any(x.id == q_c1.id and x.answer == "retry" for x in ql.list_answered())

    # 2. canary_hold: second failure for the SAME (PLAN-A, T1) transitions to "refine"
    # even when the agent decision suggests "retry".
    q_c2 = _ask_canary("PLAN-A", "T1", elem_id="COM-10")
    res_c2 = duty.propose_from_duty_agent(
        ql,
        q_c2.id,
        lambda _q: (_reply("canary_hold", "retry"), 0.0),
        mode="answer",
    )
    assert res_c2 is not None and res_c2["answer"] == "refine"
    assert any(x.id == q_c2.id and x.answer == "refine" for x in ql.list_answered())

    # 3. canary_hold: different task (PLAN-A, T2) starts fresh with "retry".
    q_c_other_task = _ask_canary("PLAN-A", "T2", elem_id="COM-11")
    res_c_other = duty.propose_from_duty_agent(
        ql,
        q_c_other_task.id,
        lambda _q: (_reply("canary_hold", "refine"), 0.0),
        mode="answer",
    )
    assert res_c_other is not None and res_c_other["answer"] == "retry"
    assert any(
        x.id == q_c_other_task.id and x.answer == "retry" for x in ql.list_answered()
    )

    # 4. composed_agent_exhausted: first occurrence for PLAN-B auto-answers "refine".
    q_m1 = _ask_composed("PLAN-B", elem_id="COM-20")
    res_m1 = duty.propose_from_duty_agent(
        ql,
        q_m1.id,
        lambda _q: (_reply("composed_agent_exhausted", "refine"), 0.0),
        mode="answer",
    )
    assert res_m1 is not None and res_m1["answer"] == "refine"
    assert any(x.id == q_m1.id and x.answer == "refine" for x in ql.list_answered())

    # 5. composed_agent_exhausted: repeat occurrence for PLAN-B escalates (stays open).
    q_m2 = _ask_composed("PLAN-B", elem_id="COM-20")
    res_m2 = duty.propose_from_duty_agent(
        ql,
        q_m2.id,
        lambda _q: (_reply("composed_agent_exhausted", "refine"), 0.0),
        mode="answer",
    )
    assert res_m2 is not None and res_m2.get("escalated") is True
    assert any(x.id == q_m2.id for x in ql.list_open())
    assert all(x.id != q_m2.id for x in ql.list_answered())

    # 6. Never-automatic guards: "close" and audience="owner" never auto-answer.
    q_canary_close = _ask_canary("PLAN-CLOSE-1", "T1", elem_id="COM-30")
    duty.propose_from_duty_agent(
        ql,
        q_canary_close.id,
        lambda _q: (_reply("canary_hold", "close"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_canary_close.id for x in ql.list_open())

    q_composed_close = _ask_composed("PLAN-CLOSE-2", elem_id="COM-31")
    duty.propose_from_duty_agent(
        ql,
        q_composed_close.id,
        lambda _q: (_reply("composed_agent_exhausted", "close"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_composed_close.id for x in ql.list_open())

    q_owner = _ask_canary("PLAN-OWNER-1", "T1", elem_id="COM-32")
    ql._store.update(q_owner.id, audience="owner")
    q_owner = next(x for x in ql.list_open() if x.id == q_owner.id)
    assert q_owner.audience == "owner"
    assert duty.guard_auto_answer(q_owner, confidence=0.9, decision="retry") == "owner"
    duty.propose_from_duty_agent(
        ql,
        q_owner.id,
        lambda _q: (_reply("canary_hold", "retry"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_owner.id for x in ql.list_open())

    # 7. Verify duty/action journal entries contain before, after, and question_id.
    actions = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") in ("canary_hold", "composed_agent_exhausted")
    ]
    assert len(actions) == 4
    by_qid = {a["question_id"]: a for a in actions}
    assert by_qid[q_c1.id]["before"] == {"status": "open"}
    assert by_qid[q_c1.id]["after"] == {"status": "answered", "answer": "retry"}
    assert by_qid[q_c2.id]["after"] == {"status": "answered", "answer": "refine"}
    assert by_qid[q_c_other_task.id]["after"] == {
        "status": "answered",
        "answer": "retry",
    }
    assert by_qid[q_m1.id]["before"] == {"status": "open"}
    assert by_qid[q_m1.id]["after"] == {"status": "answered", "answer": "refine"}

    # 8. Explicit duty.apply_classes false disables default-on auto-answering.
    proj_off = tmp_path / "disabled_canary_composed"
    proj_off.mkdir()
    (proj_off / "project.yaml").write_text("key: sample-off\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj_off)
    (proj_off / "local.yaml").write_text(
        "duty:\n"
        "  answer_mode: true\n"
        "  apply_classes:\n"
        "    canary_hold: false\n"
        "    composed_agent_exhausted: false\n",
        encoding="utf-8",
    )
    ql_off = QuestionList(proj_off)
    q_off = ql_off.ask(
        "delivery-coordinator",
        "[team:delivery] Canary task PLAN-OFF-1::T1 failed on the coder path (gate: err, build b1).",
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={"plan_id": "PLAN-OFF-1", "task_id": "T1"},
    )
    duty.propose_from_duty_agent(
        ql_off,
        q_off.id,
        lambda _q: (_reply("canary_hold", "retry"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_off.id for x in ql_off.list_open())


@verifies("COM-3268")
def test_plan_liveness_recovery_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "plan_liveness_recovery" in duty.OTHER_SUBTYPE_CLASSES
    assert "plan_liveness_recovery" in duty.ACTIONABLE_QUESTION_CLASSES
    assert "plan_liveness_recovery" in duty.FIXED_CLASSES

    sample = Question(
        id="Q-LIVE-SAMPLE",
        question=(
            "[team] plan PLAN-LIVE-1 in state implementing has no task and no open question; "
            "last event task/done, expected step verify. What should happen to it?"
        ),
        options=["retry", "replan", "keep"],
        audience="team",
        category="technical",
    )
    assert duty.reclassify_other_subtype(sample) == "plan_liveness_recovery"
    assert duty.classify_escalation(sample) == "plan_liveness_recovery"

    owner_copy = Question(
        id="Q-LIVE-OWNER-COPY",
        question=(
            "[owner] plan PLAN-LIVE-1 in state implementing has no task and no open question; "
            "last event task/done, expected step verify. What should happen to it?"
        ),
        options=["retry", "replan", "keep"],
        audience="owner",
        category="product",
    )
    assert duty.reclassify_other_subtype(owner_copy) is None

    proj = tmp_path / "liveness_policy"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: sample-liveness\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  answer_mode: true\n"
        "  action_limit_per_element: 2\n"
        "  action_ceiling_per_hour: 10\n",
        encoding="utf-8",
    )
    ql = QuestionList(proj)
    writer = JournalWriter(proj)

    def _ask_liveness(
        plan_id: str,
        *,
        state: str = "implementing",
        elem_id: str | None = None,
        audience: str = "team",
        options: list[str] | None = None,
    ) -> Question:
        ctx: dict[str, object] = {"plan_id": plan_id}
        if elem_id:
            ctx["element_id"] = elem_id
        return ql.ask(
            "engine",
            (
                f"[team] plan {plan_id} in state {state} has no task and no open question; "
                "last event task/done, expected step verify. What should happen to it?"
            ),
            options=options or ["retry", "replan", "keep"],
            audience=audience,
            category="technical",
            source="next_action_liveness",
            context=ctx,
        )

    # 1. Terminal plan -> auto-answers "keep".
    writer.append(
        "plan/terminal",
        {"plan_id": "PLAN-TERM-1", "terminal": True, "reason": "done"},
    )
    q_term = _ask_liveness("PLAN-TERM-1", elem_id="COM-101")
    res_term = duty.propose_from_duty_agent(
        ql,
        q_term.id,
        lambda _q: (_reply("plan_liveness_recovery", "retry"), 0.0),
        mode="answer",
    )
    assert res_term is not None and res_term["answer"] == "keep"
    assert any(x.id == q_term.id and x.answer == "keep" for x in ql.list_answered())

    # 2. Superseded plan -> auto-answers "keep".
    writer.append(
        "plan/superseded",
        {"plan_id": "PLAN-SUP-1", "superseded_by": "PLAN-SUP-2"},
    )
    q_sup = _ask_liveness("PLAN-SUP-1", elem_id="COM-102")
    res_sup = duty.propose_from_duty_agent(
        ql,
        q_sup.id,
        lambda _q: (_reply("plan_liveness_recovery", "replan"), 0.0),
        mode="answer",
    )
    assert res_sup is not None and res_sup["answer"] == "keep"
    assert any(x.id == q_sup.id and x.answer == "keep" for x in ql.list_answered())

    # 3. Plan with an in-flight / queued task -> auto-answers "keep" (even if agent proposed "replan").
    writer.append(
        "task/queued",
        {"plan_id": "PLAN-QUEUED-1", "task_id": "PLAN-QUEUED-1::T1"},
    )
    q_live = _ask_liveness("PLAN-QUEUED-1", elem_id="COM-103")
    res_live = duty.propose_from_duty_agent(
        ql,
        q_live.id,
        lambda _q: (_reply("plan_liveness_recovery", "replan"), 0.0),
        mode="answer",
    )
    assert res_live is not None and res_live["answer"] == "keep"
    assert any(x.id == q_live.id and x.answer == "keep" for x in ql.list_answered())

    # 4. Stranded active plan: "retry" once per plan_id, then "replan" on repeat,
    # bounded by per-element duty ceiling (action_limit_per_element=2).
    q_s1 = _ask_liveness("PLAN-STRANDED-1", elem_id="COM-104")
    res_s1 = duty.propose_from_duty_agent(
        ql,
        q_s1.id,
        lambda _q: (_reply("plan_liveness_recovery", "retry"), 0.0),
        mode="answer",
    )
    assert res_s1 is not None and res_s1["answer"] == "retry"
    assert any(x.id == q_s1.id and x.answer == "retry" for x in ql.list_answered())

    q_s2 = _ask_liveness("PLAN-STRANDED-1", elem_id="COM-104")
    res_s2 = duty.propose_from_duty_agent(
        ql,
        q_s2.id,
        lambda _q: (_reply("plan_liveness_recovery", "retry"), 0.0),
        mode="answer",
    )
    assert res_s2 is not None and res_s2["answer"] == "replan"
    assert any(x.id == q_s2.id and x.answer == "replan" for x in ql.list_answered())

    # Third recovery on COM-104 hits per-element ceiling (2) and stays open.
    q_s3_cap = _ask_liveness("PLAN-STRANDED-1", elem_id="COM-104")
    duty.propose_from_duty_agent(
        ql,
        q_s3_cap.id,
        lambda _q: (_reply("plan_liveness_recovery", "replan"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_s3_cap.id for x in ql.list_open())
    assert all(x.id != q_s3_cap.id for x in ql.list_answered())

    # 5. Never-automatic guards preserved for "close" and audience="owner".
    q_close = _ask_liveness(
        "PLAN-GUARD-CLOSE",
        elem_id="COM-105",
        options=["retry", "replan", "keep", "close"],
    )
    duty.propose_from_duty_agent(
        ql,
        q_close.id,
        lambda _q: (_reply("plan_liveness_recovery", "close"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_close.id for x in ql.list_open())

    q_owner = _ask_liveness(
        "PLAN-GUARD-OWNER",
        elem_id="COM-106",
    )
    ql._store.update(q_owner.id, audience="owner")
    q_owner = next(x for x in ql.list_open() if x.id == q_owner.id)
    assert q_owner.audience == "owner"
    assert duty.guard_auto_answer(q_owner, confidence=0.9, decision="keep") == "owner"
    duty.propose_from_duty_agent(
        ql,
        q_owner.id,
        lambda _q: (_reply("plan_liveness_recovery", "keep"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_owner.id for x in ql.list_open())

    # 6. Verify duty/action events carry before, after, and question_id.
    actions = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == "plan_liveness_recovery"
    ]
    assert len(actions) == 5
    by_qid = {a["question_id"]: a for a in actions}
    for q_keep in (q_term, q_sup, q_live):
        assert by_qid[q_keep.id]["before"] == {"status": "open"}
        assert by_qid[q_keep.id]["after"] == {"status": "answered", "answer": "keep"}
    assert by_qid[q_s1.id]["after"] == {"status": "answered", "answer": "retry"}
    assert by_qid[q_s2.id]["after"] == {"status": "answered", "answer": "replan"}

    # 7. Explicit duty.apply_classes.plan_liveness_recovery: false disables default-on auto-answer.
    proj_off = tmp_path / "liveness_off"
    proj_off.mkdir()
    (proj_off / "project.yaml").write_text(
        "key: sample-liveness-off\n", encoding="utf-8"
    )
    monkeypatch.setattr("src.tracing._process_project", proj_off)
    (proj_off / "local.yaml").write_text(
        "duty:\n"
        "  answer_mode: true\n"
        "  apply_classes:\n"
        "    plan_liveness_recovery: false\n",
        encoding="utf-8",
    )
    ql_off = QuestionList(proj_off)
    q_off = ql_off.ask(
        "engine",
        "[team] plan PLAN-OFF-2 in state implementing has no task and no open question.",
        options=["retry", "replan", "keep"],
        audience="team",
        category="technical",
        context={"plan_id": "PLAN-OFF-2"},
    )
    duty.propose_from_duty_agent(
        ql_off,
        q_off.id,
        lambda _q: (_reply("plan_liveness_recovery", "retry"), 0.0),
        mode="answer",
    )
    assert any(x.id == q_off.id for x in ql_off.list_open())


@verifies("COM-2164")
def test_reevaluate_open_questions_on_policy_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "policy_reeval"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: sample-policy-reeval\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)

    local_yaml = proj / "local.yaml"
    local_yaml.write_text(
        "duty:\n"
        "  answer_mode: true\n"
        "  action_ceiling_per_hour: 1\n"
        "  action_limit_per_element: 1\n"
        "  apply_classes:\n"
        "    canary_hold: false\n",
        encoding="utf-8",
    )

    fp_off = duty.duty_policy_fingerprint(proj)
    assert fp_off == duty.duty_policy_fingerprint(proj)

    ql = QuestionList(proj)
    q_canary = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-POL-1::T1 failed on the coder path "
            "(gate: test_failure, build rev-1). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        source="kpi:canary",
        context={
            "kind": "kpi_breach",
            "cause": "cause-1",
            "element_id": "COM-201",
            "plan_id": "PLAN-POL-1",
            "task_id": "PLAN-POL-1::T1",
        },
    )
    q_canary_2 = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-POL-2::T1 failed on the coder path "
            "(gate: test_failure, build rev-2). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        source="kpi:canary2",
        context={
            "kind": "kpi_breach",
            "cause": "cause-1",
            "element_id": "COM-202",
            "plan_id": "PLAN-POL-2",
            "task_id": "PLAN-POL-2::T1",
        },
    )
    q_owner_only = ql.ask(
        "delivery-coordinator",
        "[team:delivery] Confirmed element COM-203 changed; should delivery replan?",
        options=["replan", "close"],
        audience="team",
        category="technical",
        context={
            "element_id": "COM-203",
            "proposal": {
                "question_id": "placeholder",
                "class": "confirmed_element_change",
                "answer": "replan",
                "policy_fingerprint": fp_off,
            },
            "unappliable_reported": True,
            "unappliable_class": "confirmed_element_change",
            "unappliable_reason": "owner-only-class",
            "unappliable_policy_fingerprint": fp_off,
        },
    )
    q_never = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-POL-NEVER::T1 failed on the coder path "
            "(gate: test_failure, build rev-3). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={
            "element_id": "COM-204",
            "plan_id": "PLAN-POL-NEVER",
            "task_id": "PLAN-POL-NEVER::T1",
            "proposal": {
                "question_id": "placeholder",
                "class": "canary_hold",
                "answer": "close",
                "policy_fingerprint": fp_off,
            },
            "unappliable_reported": True,
            "unappliable_class": "canary_hold",
            "unappliable_reason": "never-automatic",
            "unappliable_policy_fingerprint": fp_off,
        },
    )
    q_answered = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-POL-DONE::T1 failed on the coder path "
            "(gate: test_failure, build rev-4). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={
            "element_id": "COM-205",
            "plan_id": "PLAN-POL-DONE",
            "task_id": "PLAN-POL-DONE::T1",
        },
    )
    ql.answer(q_answered.id, "retry")

    calls: list[str] = []

    def _agent(q: Question) -> tuple[str | None, float]:
        calls.append(q.id)
        return (_reply("canary_hold", "retry"), 0.0)

    # 1. First pass: canary_hold is disabled, so both open canary questions stay open
    #    with recorded policy_fingerprint and unappliable_* flags.
    duty.run_duty_proposals(ql, agent=_agent)
    assert calls.count(q_canary.id) == 1
    assert calls.count(q_canary_2.id) == 1
    cur = next(x for x in ql.list_open() if x.id == q_canary.id)
    assert cur.context["proposal"]["policy_fingerprint"] == fp_off
    assert cur.context["unappliable_reported"] is True
    assert cur.context["unappliable_class"] == "canary_hold"
    assert cur.context["unappliable_reason"] == "class-off"
    assert cur.context["unappliable_policy_fingerprint"] == fp_off
    assert cur.context["unappliable_subject"]

    # 2. Repeat open-breach with unchanged cause preserves proposal & unappliable_* flags;
    #    second pass with unchanged cause and policy makes NO new agent call.
    ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-POL-1::T1 failed on the coder path "
            "(gate: test_failure, build rev-1, 2026-12-28T10:00:00Z). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        source="kpi:canary",
        context={
            "kind": "kpi_breach",
            "cause": "cause-1",
            "element_id": "COM-201",
            "plan_id": "PLAN-POL-1",
            "task_id": "PLAN-POL-1::T1",
        },
    )
    after_repeat = next(x for x in ql.list_open() if x.id == q_canary.id)
    assert after_repeat.context["proposal"]["policy_fingerprint"] == fp_off
    assert after_repeat.context["unappliable_reported"] is True
    assert after_repeat.context["unappliable_class"] == "canary_hold"
    assert after_repeat.context["unappliable_reason"] == "class-off"
    assert after_repeat.context["unappliable_policy_fingerprint"] == fp_off
    assert (
        after_repeat.context["unappliable_subject"]
        == cur.context["unappliable_subject"]
    )

    duty.run_duty_proposals(ql, agent=_agent)
    assert calls.count(q_canary.id) == 1
    assert calls.count(q_canary_2.id) == 1

    # 3. Cause change re-evaluates q_canary and drops the previous pending decision.
    ql._store.update(q_canary.id, context={**after_repeat.context, "cause": "cause-2"})
    duty.run_duty_proposals(ql, agent=_agent)
    assert calls.count(q_canary.id) == 2
    assert calls.count(q_canary_2.id) == 1
    cause_events = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/reevaluate"])
        if (e.payload or {}).get("question_id") == q_canary.id
    ]
    assert any(
        e.get("old_cause") == "cause-1" and e.get("cause") == "cause-2"
        for e in cause_events
    )

    # 4. Enable canary_hold in local.yaml -> fingerprint changes.
    local_yaml.write_text(
        "duty:\n"
        "  answer_mode: true\n"
        "  action_ceiling_per_hour: 1\n"
        "  action_limit_per_element: 1\n"
        "  apply_classes:\n"
        "    canary_hold: true\n",
        encoding="utf-8",
    )
    fp_on = duty.duty_policy_fingerprint(proj)
    assert fp_on != fp_off

    # Guards: answered, owner-only, and _NEVER_DECISIONS are never re-evaluated.
    q_ans_obj = next(x for x in ql.list_answered() if x.id == q_answered.id)
    assert duty.reevaluate_duty_on_policy_change(ql, q_ans_obj, fp_on) is False
    q_owner_obj = next(x for x in ql.list_open() if x.id == q_owner_only.id)
    assert duty.reevaluate_duty_on_policy_change(ql, q_owner_obj, fp_on) is False
    q_never_obj = next(x for x in ql.list_open() if x.id == q_never.id)
    assert duty.reevaluate_duty_on_policy_change(ql, q_never_obj, fp_on) is False

    # Re-evaluation pass auto-answers the first canary_hold question, while
    # action_ceiling_per_hour=1 keeps the second one open.
    duty.run_duty_proposals(ql, agent=_agent)
    assert calls.count(q_canary.id) == 3
    assert calls.count(q_canary_2.id) == 2
    assert calls.count(q_owner_only.id) == 0
    assert calls.count(q_never.id) == 0
    assert any(x.id == q_canary.id and x.answer == "retry" for x in ql.list_answered())
    assert any(x.id == q_canary_2.id for x in ql.list_open())
    assert any(x.id == q_owner_only.id for x in ql.list_open())
    assert any(x.id == q_never.id for x in ql.list_open())

    policy_events = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/reevaluate"])
        if (e.payload or {}).get("reason") == "policy_change"
    ]
    assert {e["question_id"] for e in policy_events} == {q_canary.id, q_canary_2.id}


def test_nested_split_source_approval_and_3f_auto_answer(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    sources_root = proj / "aspects" / "sources" / "SRC-5272"
    sources_root.mkdir(parents=True)
    (sources_root / "SRC-5301.md").write_text(
        "---\nid: SRC-5301\nowner_approved: true\n---\nSplit child approved.\n",
        encoding="utf-8",
    )
    (sources_root / "SRC-5309.md").write_text(
        "---\nid: SRC-5309\nowner_approved: false\n---\nSplit child unapproved.\n",
        encoding="utf-8",
    )
    local_yaml = proj / "local.yaml"
    local_yaml.write_text(
        "duty:\n  answer_mode: true\n",
        encoding="utf-8",
    )

    assert duty.source_owner_approved(proj, "[team:analysis][SRC-5301] intake") is True
    assert duty.source_owner_approved(proj, "[team:analysis][SRC-5309] intake") is False

    ql = QuestionList(proj)
    state_path = duty._class_state_path(ql)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"3f": True}), encoding="utf-8")
    q_approved = ql.ask(
        "analysis-coordinator",
        "[team:analysis][SRC-5301] Which elements does this source affect?",
        options=["analyze", "park"],
        audience="team",
        category="product",
        context={"affected_elements": ["COM-1"]},
    )
    q_unapproved = ql.ask(
        "analysis-coordinator",
        "[team:analysis][SRC-5309] Which elements does this source affect?",
        options=["analyze", "park"],
        audience="team",
        category="product",
        context={"affected_elements": ["COM-2"]},
    )
    q_owner = ql.ask(
        "analysis-coordinator",
        "[team:analysis][SRC-5301] Which elements does this source affect? (owner)",
        options=["analyze", "park"],
        audience="owner",
        category="product",
        context={"affected_elements": ["COM-3"]},
    )
    q_stale_lock = ql.ask(
        "analysis-coordinator",
        "[team:analysis][SRC-5301] Which elements does this source affect? (stale lock)",
        options=["analyze", "park"],
        audience="team",
        category="product",
        context={"affected_elements": ["COM-4"]},
    )
    ql._store.update(
        q_stale_lock.id,
        context={
            **q_stale_lock.context,
            "routing": {
                "rule_id": "tier3-human-owner-invariant",
                "owner": "human",
                "mode": "escalate_owner",
                "never_auto": True,
            },
            "rule_id": "tier3-human-owner-invariant",
            "owner": "human",
            "proposal": {
                "question_id": q_stale_lock.id,
                "class": "3f",
                "answer": "analyze",
                "risk": "low",
                "reason": "owner already approved split source",
                "cost_usd": 0.0,
                "actor": duty.ACTOR,
            },
        },
    )

    # Guard keeps blocking explicit never_auto, non-tier3 never_auto, and audience=owner.
    assert (
        duty.guard_auto_answer(
            q_approved,
            confidence=duty.DUTY_CONFIDENCE,
            decision="analyze",
            allow_product=True,
            never_auto=True,
        )
        == "never-automatic"
    )
    assert (
        duty.guard_auto_answer(
            q_owner,
            confidence=duty.DUTY_CONFIDENCE,
            decision="analyze",
            allow_product=True,
        )
        == "owner"
    )
    q_other_lock = q_approved.model_copy(
        update={
            "context": {
                **q_approved.context,
                "routing": {"rule_id": "explicit-lock", "never_auto": True},
            }
        }
    )
    assert (
        duty.guard_auto_answer(
            q_other_lock,
            confidence=duty.DUTY_CONFIDENCE,
            decision="analyze",
            allow_product=True,
        )
        == "never-automatic"
    )

    def _reply(_q: Question) -> tuple[str, float]:
        return (
            json.dumps(
                {
                    "class": "3f",
                    "decision": "analyze",
                    "risk": "low",
                    "reason": "approved intake",
                }
            ),
            0.0,
        )

    res_approved = duty.propose_from_duty_agent(
        ql, q_approved.id, _reply, mode="answer"
    )
    assert res_approved is not None and res_approved["answer"] == "analyze"
    assert any(x.id == q_approved.id and x.answer == "analyze" for x in ql.list_answered())

    res_unapproved = duty.propose_from_duty_agent(
        ql, q_unapproved.id, _reply, mode="answer"
    )
    assert res_unapproved is not None
    assert any(x.id == q_unapproved.id for x in ql.list_open())

    res_owner = duty.propose_from_duty_agent(ql, q_owner.id, _reply, mode="answer")
    assert res_owner is not None
    assert any(x.id == q_owner.id for x in ql.list_open())

    # run_duty_proposals strips stale tier3-human-owner-invariant and applies the
    # existing 3f proposal without invoking the agent again.
    agent_calls: list[str] = []

    def _no_call(q: Question) -> tuple[str, float]:
        agent_calls.append(q.id)
        return _reply(q)

    applied = duty.run_duty_proposals(ql, agent=_no_call)
    assert any(p["question_id"] == q_stale_lock.id and p["answer"] == "analyze" for p in applied)
    assert q_stale_lock.id not in agent_calls
    answered_stale = next(
        x for x in ql.list_answered() if x.id == q_stale_lock.id
    )
    assert answered_stale.answer == "analyze"
    assert "routing" not in (answered_stale.context or {})
    assert "rule_id" not in (answered_stale.context or {})
    assert "owner" not in (answered_stale.context or {})


def test_transient_duty_failure_retries_with_backoff_and_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    (proj / "project.yaml").write_text("key: sample-transient-retry\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  answer_mode: true\n"
        "  apply_classes:\n"
        "    canary_hold: true\n",
        encoding="utf-8",
    )
    ql = QuestionList(proj)

    # 1. Fresh failure writes duty_failures=1, duty_defer_until > now, unappliable_reported=True.
    #    Immediate second run skips while deferred; after defer expires it re-evaluates and answers.
    q_fresh = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-RETRY-1::T1 failed on the coder path "
            "(gate: test_failure, build rev-1). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={"element_id": "COM-101", "plan_id": "PLAN-RETRY-1"},
    )
    calls_fresh: list[int] = []

    def _fail_then_succeed(q: Question) -> tuple[str | None, float]:
        calls_fresh.append(int((q.context or {}).get("duty_failures") or 0))
        if len(calls_fresh) == 1:
            return ("", 0.0)
        return (_reply("canary_hold", "retry"), 0.0)

    before = time.time()
    duty.run_duty_proposals(ql, agent=_fail_then_succeed)
    cur = next(x for x in ql.list_open() if x.id == q_fresh.id)
    assert cur.context["duty_failures"] == 1
    assert cur.context["unappliable_reported"] is True
    assert cur.context["unappliable_reason"] == "missing or invalid duty decision"
    assert float(cur.context["duty_defer_until"]) > before

    # Still deferred -> skipped without invoking agent.
    duty.run_duty_proposals(ql, agent=_fail_then_succeed)
    assert len(calls_fresh) == 1

    # Expire backoff -> clears unappliable_*, preserves duty_failures=1, retries and answers.
    ql._store.update(
        q_fresh.id,
        context={**cur.context, "duty_defer_until": time.time() - 1.0},
    )
    duty.run_duty_proposals(ql, agent=_fail_then_succeed)
    assert calls_fresh == [0, 1]
    assert any(x.id == q_fresh.id and x.answer == "retry" for x in ql.list_answered())
    reeval_events = [
        e.payload
        for e in JournalReader(proj).iter_events(kinds=["duty/reevaluate"])
        if (e.payload or {}).get("question_id") == q_fresh.id
    ]
    assert any(
        e.get("reason") == "transient_failure_retry" and e.get("duty_failures") == 1
        for e in reeval_events
    )

    # 2. Historical 429 failure without duty_defer_until retries immediately.
    q_hist = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-HIST-429::T1 failed on the coder path "
            "(gate: test_failure, build rev-2). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={"element_id": "COM-102", "plan_id": "PLAN-HIST-429"},
    )
    ql._store.update(
        q_hist.id,
        context={
            **q_hist.context,
            "unappliable_reported": True,
            "unappliable_reason": "duty agent failed: RESOURCE_EXHAUSTED (code 429)",
            "unappliable_class": "other",
            "unappliable_subject": "PLAN-HIST-429",
            "duty_failures": 1,
            "duty_incident": True,
        },
    )
    hist_calls: list[int] = []

    def _hist_succeed(q: Question) -> tuple[str | None, float]:
        hist_calls.append(int((q.context or {}).get("duty_failures") or 0))
        return (_reply("canary_hold", "retry"), 0.0)

    duty.run_duty_proposals(ql, agent=_hist_succeed)
    assert hist_calls == [1]
    assert any(x.id == q_hist.id and x.answer == "retry" for x in ql.list_answered())

    # 3. Repeated failures stop permanently at MAX_DUTY_FAILURE_RETRIES.
    q_cap = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-CAP::T1 failed on the coder path "
            "(gate: test_failure, build rev-3). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={"element_id": "COM-103", "plan_id": "PLAN-CAP"},
    )
    cap_calls = 0

    def _always_fail(_q: Question) -> tuple[str | None, float]:
        nonlocal cap_calls
        cap_calls += 1
        raise RuntimeError("still failing")

    for _ in range(duty.MAX_DUTY_FAILURE_RETRIES):
        cur_cap = next(x for x in ql.list_open() if x.id == q_cap.id)
        if cur_cap.context.get("duty_defer_until"):
            ql._store.update(
                q_cap.id,
                context={**cur_cap.context, "duty_defer_until": time.time() - 1.0},
            )
        duty.run_duty_proposals(ql, agent=_always_fail)

    assert cap_calls == duty.MAX_DUTY_FAILURE_RETRIES
    cur_cap = next(x for x in ql.list_open() if x.id == q_cap.id)
    assert cur_cap.context["duty_failures"] == duty.MAX_DUTY_FAILURE_RETRIES
    ql._store.update(
        q_cap.id,
        context={**cur_cap.context, "duty_defer_until": time.time() - 1.0},
    )
    duty.run_duty_proposals(ql, agent=_always_fail)
    assert cap_calls == duty.MAX_DUTY_FAILURE_RETRIES

    # 4. Non-transient reasons are never cleared.
    for reason in (
        "class-off",
        "never-automatic",
        "owner-only-class",
        "retry is not allowed at the round limit",
    ):
        q_nt = ql.ask(
            "delivery-coordinator",
            f"[team:delivery] Non-transient ({reason})",
            options=["retry", "close"],
            audience="team",
            category="technical",
            context={"element_id": "COM-104"},
        )
        ql._store.update(
            q_nt.id,
            context={
                **q_nt.context,
                "unappliable_reported": True,
                "unappliable_reason": reason,
                "duty_failures": 1,
            },
        )
        q_nt_obj = next(x for x in ql.list_open() if x.id == q_nt.id)
        assert duty.reevaluate_duty_on_transient_failure(ql, q_nt_obj) is False
        reloaded = next(x for x in ql.list_open() if x.id == q_nt.id)
        assert reloaded.context["unappliable_reported"] is True


def test_quota_cooldown_defers_until_reset_without_burning_failure_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from datetime import UTC, datetime, timedelta

    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    (proj / "project.yaml").write_text("key: sample-quota-cooldown\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n  apply_classes:\n    canary_hold: true\n",
        encoding="utf-8",
    )
    ql = QuestionList(proj)

    reset_dt = datetime.now(UTC) + timedelta(minutes=16, seconds=27)
    reset_iso = reset_dt.isoformat()
    q_fresh = ql.ask(
        "delivery-coordinator",
        (
            "[team:delivery] Canary task PLAN-Q-1::T1 failed on the coder path "
            "(gate: test_failure, build rev-1). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={"element_id": "COM-201", "plan_id": "PLAN-Q-1"},
    )
    calls: list[str] = []

    def _quota_then_ok(q: Question) -> tuple[str | None, float]:
        calls.append(q.id)
        if len(calls) == 1:
            raise RuntimeError(
                f"gemini-subscription: session_limit until {reset_iso} — "
                "RESOURCE_EXHAUSTED (code 429): Resets in 16m27s."
            )
        return (_reply("canary_hold", "retry"), 0.0)

    duty.run_duty_proposals(ql, agent=_quota_then_ok)
    cur = next(x for x in ql.list_open() if x.id == q_fresh.id)
    assert int(cur.context.get("duty_failures") or 0) == 0
    assert cur.context["unappliable_reported"] is True
    assert float(cur.context["duty_defer_until"]) >= reset_dt.timestamp() + 15.0

    # Deferred -> skipped without calling agent.
    duty.run_duty_proposals(ql, agent=_quota_then_ok)
    assert len(calls) == 1

    # Even if duty_defer_until is removed before reset_at passes, reevaluate waits.
    ql._store.update(
        q_fresh.id,
        context={k: v for k, v in cur.context.items() if k != "duty_defer_until"},
    )
    cur_no_defer = next(x for x in ql.list_open() if x.id == q_fresh.id)
    assert duty.reevaluate_duty_on_transient_failure(ql, cur_no_defer) is False

    # Historical Q-29581 shape (past reset_at, duty_failures=3 already hit) recovers cleanly.
    q_hist = ql.ask(
        "delivery-engine",
        (
            "[team:delivery] Canary task PLAN-Q-HIST::T1 failed on the coder path "
            "(gate: test_failure, build rev-2). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={"element_id": "COM-202", "plan_id": "PLAN-Q-HIST"},
    )
    past_iso = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    ql._store.update(
        q_hist.id,
        context={
            **q_hist.context,
            "duty_failures": duty.MAX_DUTY_FAILURE_RETRIES,
            "duty_incident": True,
            "unappliable_reported": True,
            "unappliable_class": "other",
            "unappliable_subject": q_hist.id,
            "unappliable_reason": (
                f"duty agent failed: gemini-subscription: session_limit until {past_iso} "
                "— RESOURCE_EXHAUSTED (code 429)"
            ),
        },
    )
    hist_calls = 0

    def _hist_ok(_q: Question) -> tuple[str | None, float]:
        nonlocal hist_calls
        hist_calls += 1
        return (_reply("canary_hold", "retry"), 0.0)

    duty.run_duty_proposals(ql, agent=_hist_ok)
    assert hist_calls == 1
    answered = next(x for x in ql.list_answered() if x.id == q_hist.id)
    assert answered.answer == "retry"
    assert answered.context["duty_quota_retries"] == 1
    assert answered.context["duty_failures"] == duty.MAX_DUTY_FAILURE_RETRIES

    # Stops permanently once duty_quota_retries reaches MAX_DUTY_QUOTA_RETRIES.
    q_cap = ql.ask(
        "delivery-engine",
        (
            "[team:delivery] Canary task PLAN-Q-CAP::T1 failed on the coder path "
            "(gate: test_failure, build rev-3). Queued coder tasks stay held."
        ),
        options=["retry", "refine", "close"],
        audience="team",
        category="technical",
        context={"element_id": "COM-203", "plan_id": "PLAN-Q-CAP"},
    )
    ql._store.update(
        q_cap.id,
        context={
            **q_cap.context,
            "duty_failures": 0,
            "duty_quota_retries": duty.MAX_DUTY_QUOTA_RETRIES,
            "unappliable_reported": True,
            "unappliable_reason": (
                f"duty agent failed: gemini-subscription: session_limit until {past_iso} "
                "— RESOURCE_EXHAUSTED (code 429)"
            ),
            "duty_defer_until": time.time() - 1.0,
        },
    )
    q_cap_obj = next(x for x in ql.list_open() if x.id == q_cap.id)
    assert duty.reevaluate_duty_on_transient_failure(ql, q_cap_obj) is False


def test_no_task_after_intake_classified_as_plan_liveness_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    (proj / "project.yaml").write_text("key: sample-intake-liveness\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", proj)
    (proj / "local.yaml").write_text(
        "duty:\n"
        "  answer_mode: true\n"
        "  action_limit_per_element: 3\n"
        "  apply_classes:\n"
        "    plan_liveness_recovery: true\n",
        encoding="utf-8",
    )
    ql = QuestionList(proj)

    def _ask(plan_id: str) -> Question:
        return ql.ask(
            "delivery-coordinator",
            f"[team:delivery][COM-3072] plan {plan_id} has no queued or running task after intake",
            options=["retry", "refine", "close"],
            audience="team",
            category="technical",
            context={
                "kind": "no_task_after_intake",
                "plan_id": plan_id,
                "element_ids": ["COM-3072"],
            },
        )

    # First occurrence -> retry.
    q1 = _ask("PLAN-COM-3072-946776ed")
    assert duty.classify_escalation(q1) == duty.PLAN_LIVENESS_RECOVERY_CLASS
    res1 = duty.propose_from_duty_agent(
        ql, q1.id, lambda _q: (_reply("other", "retry"), 0.0), mode="answer"
    )
    assert res1 is not None and res1["answer"] == "retry"
    assert any(x.id == q1.id and x.answer == "retry" for x in ql.list_answered())

    # Second occurrence on same plan -> replan maps to available "refine" option.
    q2 = _ask("PLAN-COM-3072-946776ed")
    res2 = duty.propose_from_duty_agent(
        ql, q2.id, lambda _q: (_reply("other", "retry"), 0.0), mode="answer"
    )
    assert res2 is not None and res2["answer"] == "refine"
    assert any(x.id == q2.id and x.answer == "refine" for x in ql.list_answered())

    # "close" remains blocked as never-automatic.
    q3 = _ask("PLAN-COM-3072-close")
    res3 = duty.propose_from_duty_agent(
        ql, q3.id, lambda _q: (_reply("other", "close"), 0.0), mode="answer"
    )
    assert res3 is not None
    assert any(x.id == q3.id for x in ql.list_open())
