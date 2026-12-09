"""Methodology-engine gates (MOD-005): their decisions, and who makes them.

- ENT-013 — :class:`GateDecision` and its journal, what every gate writes its
  verdict into;
- COM-149 — :func:`classify_change` and :class:`RiskAssessment`, the risk
  class and ``product_visible`` flag every gate reads *before* it rules, and
  which travel with the verdict on the same record;
- COM-145 — :class:`GateVerifier`, which picks the verifier role for a
  ``consensus`` gate (a core and/or model apart from the author's, never the
  author itself), calls it without waiting for a human, and records the
  verdict. The gate-specific rules on top of it are COM-146..COM-148's;
- COM-146 — :class:`ReviewGate`, the review gate itself: the author and the
  independent validator agreeing closes it, disagreement goes to at most two
  journalled rounds of analysis-coordinator, and only a product ambiguity or a
  standing deadlock reaches a human — with one question about the product;
- COM-147 — :class:`PlanGate`, the plan gate: four deterministic checks that
  never fire falsely (:func:`run_deterministic_checks`) reject a plan
  ``by=auto`` naming the failed item and its place in the plan, risk A/B
  closes on those checks alone, and C/D additionally needs the verdict of a
  plan reviewer that is not the plan's author — ``by=consensus:plan-review``;
- COM-148 — :class:`ReleaseGate`, the release gate: risk A/B closes itself
  with ``by=auto``, C/D is the release manager's and is ruled strictly on
  :class:`ReleaseEvidence` (missing evidence blocks, it never escalates), and
  only class D or a user-visible change reaches a human — one question per
  source, in the language of the product.
"""

from __future__ import annotations

from src.methodology.gate_decision import (
    BY_AUTO,
    BY_CONSENSUS_ANALYSTS,
    BY_CONSENSUS_PLAN_REVIEW,
    BY_CONSENSUS_RELEASE_REVIEW,
    GATE_DECISION_KIND,
    REASON_SELF_REVIEW_FORBIDDEN,
    GateDecision,
    GateDecisionJournal,
    GateDecisionJournalError,
    GateType,
    GateVerdict,
    by_human,
    new_decision_id,
    self_review_forbidden,
)
from src.methodology.gate_plan import (
    PLAN_REVIEWER_ROLE,
    REASON_PLAN_CHECKS_FAILED,
    TASK_SIZE_POLICY,
    PlanCheck,
    PlanCheckFailure,
    PlanGate,
    PlanOutcome,
    PlanReviewAspect,
    PlanReviewFinding,
    PlanReviewOpinion,
    PlanReviewRequest,
    PlanTask,
    PlanUnderGate,
    run_deterministic_checks,
)
from src.methodology.gate_release import (
    AUTO_RISK_CLASSES,
    EVIDENCE_CHANGE_RADIUS,
    EVIDENCE_DEPLOY_MANIFEST,
    EVIDENCE_NFR_MEASUREMENTS,
    EVIDENCE_STAND_HASH,
    EVIDENCE_TESTER_VERDICTS,
    REASON_EVIDENCE_CONTRADICTS,
    REASON_EVIDENCE_INCOMPLETE,
    REASON_PRODUCT_VISIBLE,
    RELEASE_MANAGER,
    RELEASE_MANAGER_ROLE,
    NfrMeasurement,
    ReleaseEvidence,
    ReleaseGate,
    ReleaseOutcome,
    TesterVerdict,
    release_evidence,
)
from src.methodology.gate_review import (
    ANALYST_MANAGER_ROLE,
    MAX_MEDIATION_ROUNDS,
    REASON_CONSENSUS_NOT_REACHED,
    REASON_PRODUCT_AMBIGUITY,
    REVIEW_ROUND_KIND,
    AnalystOpinion,
    DisagreementKind,
    MediationRequest,
    MediationRound,
    MediationVerdict,
    ReviewGate,
    ReviewOutcome,
    ReviewRoundJournalError,
    read_rounds,
)
from src.methodology.gate_verifier import (
    CONSENSUS_SCOPE_BY_GATE,
    HUMAN_WAIT_RISK,
    REASON_HUMAN_REVIEW_REQUIRED,
    REASON_NO_INDEPENDENT_VERIFIER,
    GateVerifier,
    RoleIdentity,
    VerifierCall,
    VerifierVerdict,
    select_verifier,
)
from src.methodology.risk_class import (
    HIGH_RISK_SUBSYSTEMS,
    PRODUCT_VISIBLE_SUBSYSTEMS,
    RiskAssessment,
    Subsystem,
    classify_change,
    subsystems_of,
)

__all__ = [
    "ANALYST_MANAGER_ROLE",
    "AUTO_RISK_CLASSES",
    "BY_AUTO",
    "BY_CONSENSUS_ANALYSTS",
    "BY_CONSENSUS_PLAN_REVIEW",
    "BY_CONSENSUS_RELEASE_REVIEW",
    "CONSENSUS_SCOPE_BY_GATE",
    "EVIDENCE_CHANGE_RADIUS",
    "EVIDENCE_DEPLOY_MANIFEST",
    "EVIDENCE_NFR_MEASUREMENTS",
    "EVIDENCE_STAND_HASH",
    "EVIDENCE_TESTER_VERDICTS",
    "GATE_DECISION_KIND",
    "HIGH_RISK_SUBSYSTEMS",
    "HUMAN_WAIT_RISK",
    "MAX_MEDIATION_ROUNDS",
    "PLAN_REVIEWER_ROLE",
    "PRODUCT_VISIBLE_SUBSYSTEMS",
    "REASON_CONSENSUS_NOT_REACHED",
    "REASON_EVIDENCE_CONTRADICTS",
    "REASON_EVIDENCE_INCOMPLETE",
    "REASON_HUMAN_REVIEW_REQUIRED",
    "REASON_NO_INDEPENDENT_VERIFIER",
    "REASON_PLAN_CHECKS_FAILED",
    "REASON_PRODUCT_AMBIGUITY",
    "REASON_PRODUCT_VISIBLE",
    "REASON_SELF_REVIEW_FORBIDDEN",
    "RELEASE_MANAGER",
    "RELEASE_MANAGER_ROLE",
    "REVIEW_ROUND_KIND",
    "TASK_SIZE_POLICY",
    "AnalystOpinion",
    "DisagreementKind",
    "GateDecision",
    "GateDecisionJournal",
    "GateDecisionJournalError",
    "GateType",
    "GateVerdict",
    "GateVerifier",
    "MediationRequest",
    "MediationRound",
    "MediationVerdict",
    "NfrMeasurement",
    "PlanCheck",
    "PlanCheckFailure",
    "PlanGate",
    "PlanOutcome",
    "PlanReviewAspect",
    "PlanReviewFinding",
    "PlanReviewOpinion",
    "PlanReviewRequest",
    "PlanTask",
    "PlanUnderGate",
    "ReleaseEvidence",
    "ReleaseGate",
    "ReleaseOutcome",
    "ReviewGate",
    "ReviewOutcome",
    "ReviewRoundJournalError",
    "RiskAssessment",
    "RoleIdentity",
    "Subsystem",
    "TesterVerdict",
    "VerifierCall",
    "VerifierVerdict",
    "by_human",
    "classify_change",
    "new_decision_id",
    "read_rounds",
    "release_evidence",
    "run_deterministic_checks",
    "select_verifier",
    "self_review_forbidden",
    "subsystems_of",
]
