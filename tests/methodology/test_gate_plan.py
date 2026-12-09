"""COM-147: plan gate — deterministic checks, then the plan reviewer for C/D."""

import pytest

from src.methodology.gate_decision import GateDecisionJournal, GateVerdict
from src.methodology.gate_plan import (
    PlanCheck,
    PlanGate,
    PlanReviewAspect,
    PlanReviewFinding,
    PlanReviewOpinion,
    PlanTask,
    PlanUnderGate,
    run_deterministic_checks,
)
from src.methodology.gate_verifier import RoleIdentity
from src.methodology.risk_class import RiskAssessment, RiskClass

AUTHOR = RoleIdentity(role="project-manager", core="core-a", model="m1")
REVIEWER = RoleIdentity(role="plan-reviewer", core="core-b", model="m2")


def _assessment(risk: RiskClass) -> RiskAssessment:
    return RiskAssessment(
        risk_class=risk, product_visible=False, rationale="test assessment"
    )


def _plan(**task_kwargs) -> PlanUnderGate:
    task = PlanTask(task_id="T-1", ac_refs=("COM-1#AC-1",), size="S", **task_kwargs)
    return PlanUnderGate(plan_id="PLAN-1", tasks=(task,), criteria=("COM-1#AC-1",))


@pytest.fixture
def journal(tmp_path) -> GateDecisionJournal:
    (tmp_path / "aspects").mkdir()
    return GateDecisionJournal(tmp_path)


def test_deterministic_checks_no_false_positives(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    plan = _plan(paths=("a.py",), new_paths=("not_yet_there.py",))
    assert run_deterministic_checks(plan, repo_root=tmp_path) == ()


def test_deterministic_checks_report_item_and_place(tmp_path):
    plan = PlanUnderGate(
        plan_id="PLAN-1",
        tasks=(PlanTask(task_id="T-1", paths=("missing.py",), size="XL"),),
        criteria=("COM-1#AC-1",),
    )
    failures = run_deterministic_checks(plan, repo_root=tmp_path)
    assert {f.check for f in failures} == {
        PlanCheck.PATH_MISSING,
        PlanCheck.CRITERION_UNCOVERED,
        PlanCheck.TASK_SIZE_OUT_OF_POLICY,
    }
    assert all(f.location for f in failures)


def test_deterministic_checks_failure_rejects_by_auto(journal, tmp_path):
    gate = PlanGate(journal, review=lambda r: pytest.fail("stage 2 must not run"))
    outcome = gate.close(
        plan=_plan(paths=("missing.py",)),
        assessment=_assessment(RiskClass.C),
        author=AUTHOR,
        candidates=[REVIEWER],
        repo_root=tmp_path,
    )
    assert outcome.decision.verdict is GateVerdict.REJECTED
    assert outcome.stage == 1


def test_plan_review_verdict_approves_by_plan_review(journal):
    gate = PlanGate(
        journal,
        review=lambda r: PlanReviewOpinion(
            role=r.reviewer.role, verdict=GateVerdict.APPROVED, rationale="sound"
        ),
    )
    outcome = gate.close(
        plan=_plan(),
        assessment=_assessment(RiskClass.C),
        author=AUTHOR,
        candidates=[AUTHOR, REVIEWER],
    )
    assert outcome.approved
    assert outcome.stage == 2
    assert outcome.decision.by == "consensus:plan-review"
    assert outcome.decision.verifier_role == "plan-reviewer"


def test_plan_review_verdict_rejection_names_findings(journal):
    gate = PlanGate(
        journal,
        review=lambda r: PlanReviewOpinion(
            role=r.reviewer.role,
            verdict=GateVerdict.REJECTED,
            rationale="invented",
            findings=(
                PlanReviewFinding(
                    aspect=PlanReviewAspect.INVENTED_BEHAVIOUR, detail="no source"
                ),
            ),
        ),
    )
    outcome = gate.close(
        plan=_plan(),
        assessment=_assessment(RiskClass.D),
        author=AUTHOR,
        candidates=[REVIEWER],
    )
    assert outcome.decision.verdict is GateVerdict.REJECTED
    assert outcome.decision.by == "consensus:plan-review"


def test_plan_review_verdict_auto_for_ab(journal):
    gate = PlanGate(journal, review=lambda r: pytest.fail("A/B needs no reviewer"))
    outcome = gate.close(
        plan=_plan(),
        assessment=_assessment(RiskClass.B),
        author=AUTHOR,
    )
    assert outcome.approved
    assert outcome.decision.by == "auto"
