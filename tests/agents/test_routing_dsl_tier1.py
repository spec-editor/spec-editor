"""Unit tests for declarative question routing action controls and Tier 1 default rules."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.agents import operator_on_duty
from src.agents.question_routing import (
    OnRepeatAction,
    RoutingAction,
    route_tier1_analysis_questions,
    route_tier1_delivery_questions,
    validate_routing_action_controls,
)
from src.agents.questions import Question, QuestionList
from src.tracing import verifies


@verifies("COM-3128")
def test_routing_action_controls_schema_and_never_auto():
    action = validate_routing_action_controls(
        {
            "owner": "operator-on-duty",
            "mode": "answer",
            "escalate_after_attempts": 2,
            "escalate_to": "human",
            "on_repeat": {"file_bug": True, "close_question": True},
            "never_auto": True,
        }
    )
    assert isinstance(action, RoutingAction)
    assert action.escalate_to == "human"
    assert action.on_repeat == OnRepeatAction(file_bug=True, close_question=True)
    assert action.never_auto is True

    escalated_action = validate_routing_action_controls(
        {
            "owner": "analysis-coordinator",
            "mode": "answer",
            "escalate_after_attempts": 2,
            "escalate_to": "operator-on-duty",
            "on_repeat": {"file_bug": False, "close_question": False},
            "never_auto": False,
        }
    )
    assert escalated_action.escalate_to == "operator-on-duty"
    assert escalated_action.never_auto is False

    with pytest.raises(ValidationError) as exc_owner:
        validate_routing_action_controls({"escalate_to": "unknown-owner"})
    assert any(err["loc"] == ("escalate_to",) for err in exc_owner.value.errors())

    with pytest.raises(ValidationError) as exc_repeat_bug:
        validate_routing_action_controls(
            {"on_repeat": {"file_bug": "yes", "close_question": False}}
        )
    assert any(
        err["loc"] == ("on_repeat", "file_bug") for err in exc_repeat_bug.value.errors()
    )

    with pytest.raises(ValidationError) as exc_repeat_close:
        validate_routing_action_controls(
            {"on_repeat": {"file_bug": True, "close_question": 1}}
        )
    assert any(
        err["loc"] == ("on_repeat", "close_question")
        for err in exc_repeat_close.value.errors()
    )

    with pytest.raises(ValidationError) as exc_never:
        validate_routing_action_controls({"never_auto": "true"})
    assert any(err["loc"] == ("never_auto",) for err in exc_never.value.errors())

    q = Question(
        agent="coding",
        question="Verify failed on task T1",
        category="technical",
        audience="team",
        options=["retry", "escalate"],
    )
    assert (
        operator_on_duty.guard_auto_answer(
            q,
            confidence=0.95,
            decision="retry",
            never_auto=False,
        )
        is None
    )
    assert (
        operator_on_duty.guard_auto_answer(
            q,
            confidence=0.95,
            decision="retry",
            never_auto=action.never_auto,
        )
        == "never-automatic"
    )

    q_locked = Question(
        agent="coding",
        question="Verify failed on task T1",
        category="technical",
        audience="team",
        options=["retry", "escalate"],
        context={"routing": {"mode": "answer", "never_auto": True}},
    )
    assert (
        operator_on_duty.guard_auto_answer(
            q_locked,
            confidence=0.95,
            decision="retry",
        )
        == "never-automatic"
    )


@verifies("COM-3129")
def test_tier1_analysis_coordinator_routing(tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)

    analysis_questions = [
        Question(
            agent="analyst",
            question="Need clarification on source decomposition",
            category="technical",
            audience="team",
        ),
        Question(
            agent="analysis-validator",
            question="Cross-check coverage gap on REQ-10",
            category="technical",
            audience="team",
        ),
        Question(
            agent="validator",
            source="continuous-validation:tick",
            question="Continuous validation breach detected",
            context={"kind": "validation_finding"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="ops",
            source="model-quality:orphan_elements",
            question="Model quality breach: orphan_elements exceeded threshold",
            context={"kind": "model_quality_breach", "metric": "orphan_elements"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="ops",
            source="model-quality:connectivity_index",
            question="Model quality breach: connectivity_index below minimum",
            context={"kind": "model_quality_breach", "metric": "connectivity_index"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="spec",
            question="Requirement refinement needed for REQ-42",
            context={"kind": "requirement_refinement"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="spec",
            question="Element refinement requested for COM-12",
            category="technical",
            audience="team",
        ),
    ]

    for q in analysis_questions:
        decision = route_tier1_analysis_questions(q)
        assert decision is not None, (
            f"expected Tier 1 analysis route for {q.question!r}"
        )
        assert decision.owner == "analysis-coordinator"
        assert decision.mode == "answer"
        assert decision.escalate_after_attempts == 2
        assert decision.escalate_to == "operator-on-duty"
        assert decision.never_auto is False

    owner_q = Question(
        agent="analyst",
        question="Product priority decision",
        category="product",
        audience="owner",
    )
    assert route_tier1_analysis_questions(owner_q) is None

    delivery_q = Question(
        agent="coding",
        question="Task failed to compile",
        category="technical",
        audience="team",
    )
    assert route_tier1_analysis_questions(delivery_q) is None

    ql = QuestionList(tmp_path)
    stored = ql.ask(
        "analyst",
        "Model quality breach: orphan_elements exceeded threshold",
        ["remediate", "escalate"],
        context={"kind": "model_quality_breach", "metric": "orphan_elements"},
        category="technical",
        audience="team",
    )
    operator_on_duty.run_duty_proposals(ql)
    reloaded = next(x for x in ql.list_open() if x.id == stored.id)
    assert reloaded.context["routing"]["owner"] == "analysis-coordinator"
    assert reloaded.context["routing"]["mode"] == "answer"
    assert reloaded.context["routing"]["escalate_after_attempts"] == 2
    assert reloaded.context["routing"]["escalate_to"] == "operator-on-duty"


@verifies("COM-3130")
def test_tier1_delivery_coordinator_routing(tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)

    delivery_questions = [
        Question(
            agent="coding",
            question="Cannot resolve import in task T1",
            category="technical",
            audience="team",
        ),
        Question(
            agent="tester",
            question="Integration fixture failed during test run",
            category="technical",
            audience="team",
        ),
        Question(
            agent="devops",
            question="Deploy step failed for PLAN-42",
            context={"plan_id": "PLAN-42"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="planner",
            question="Plan validation failed: program_missing for AC-1",
            context={"kind": "plan_validation_failure", "reason": "program_missing"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="planner",
            source="preflight:PLAN-42",
            question="Preflight check failed for criterion selector",
            context={"kind": "preflight_failure"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="verifier",
            question="Verify failed for COM-3130",
            context={"kind": "verify_failure"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="delivery",
            question="Task-level blocker on T3: dependency missing",
            context={"kind": "task_blocker"},
            category="technical",
            audience="team",
        ),
    ]

    for q in delivery_questions:
        decision = route_tier1_delivery_questions(q)
        assert decision is not None, (
            f"expected Tier 1 delivery route for {q.question!r}"
        )
        assert decision.owner == "delivery-coordinator"
        assert decision.mode == "answer"
        assert decision.escalate_after_attempts == 2
        assert decision.escalate_to == "operator-on-duty"
        assert decision.never_auto is False

    global_devops_q = Question(
        agent="devops",
        source="server-processes:health",
        question="Global worker process crashed on host",
        category="technical",
        audience="team",
    )
    assert route_tier1_delivery_questions(global_devops_q) is None

    owner_q = Question(
        agent="coding",
        question="Should we ship this feature?",
        category="product",
        audience="owner",
    )
    assert route_tier1_delivery_questions(owner_q) is None

    analysis_q = Question(
        agent="analyst",
        question="Requirement refinement needed",
        category="technical",
        audience="team",
    )
    assert route_tier1_delivery_questions(analysis_q) is None

    ql = QuestionList(tmp_path)
    stored = ql.ask(
        "coding",
        "Plan validation failed: program_missing for AC-1",
        ["retry", "replan"],
        context={"kind": "plan_validation_failure", "reason": "program_missing"},
        category="technical",
        audience="team",
    )
    operator_on_duty.run_duty_proposals(ql)
    reloaded = next(x for x in ql.list_open() if x.id == stored.id)
    assert reloaded.context["routing"]["owner"] == "delivery-coordinator"
    assert reloaded.context["routing"]["mode"] == "answer"
    assert reloaded.context["routing"]["escalate_after_attempts"] == 2
    assert reloaded.context["routing"]["escalate_to"] == "operator-on-duty"
