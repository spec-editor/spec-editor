"""COM-145: GateVerifier — automatic consensus verifier, no self-review."""

import pytest

from src.methodology.gate_decision import (
    REASON_SELF_REVIEW_FORBIDDEN,
    GateDecisionJournal,
    GateType,
    GateVerdict,
)
from src.methodology.gate_verifier import (
    GateVerifier,
    RoleIdentity,
    VerifierCall,
    VerifierVerdict,
    select_verifier,
)
from src.methodology.risk_class import RiskAssessment, RiskClass

AUTHOR = RoleIdentity(role="analyst", core="core-a", model="m1")
OTHER = RoleIdentity(role="plan-reviewer", core="core-b", model="m2")
SAME_CORE = RoleIdentity(role="reviewer-x", core="core-a", model="m1")


def _assessment(risk: RiskClass = RiskClass.C) -> RiskAssessment:
    return RiskAssessment(
        risk_class=risk, product_visible=False, rationale="test assessment"
    )


class _Invoker:
    def __init__(self) -> None:
        self.calls: list[VerifierCall] = []

    def __call__(self, call: VerifierCall) -> VerifierVerdict:
        self.calls.append(call)
        return VerifierVerdict(verdict=GateVerdict.APPROVED, rationale="looks right")


@pytest.fixture
def journal(tmp_path) -> GateDecisionJournal:
    (tmp_path / "aspects").mkdir()
    return GateDecisionJournal(tmp_path)


def test_consensus_invoked_with_independent_verifier(journal):
    invoker = _Invoker()
    decision = GateVerifier(journal, invoke=invoker).verify(
        gate_type=GateType.REVIEW,
        target="COM-1",
        assessment=_assessment(),
        author=AUTHOR,
        candidates=[AUTHOR, SAME_CORE, OTHER],
    )
    assert len(invoker.calls) == 1
    assert invoker.calls[0].verifier == OTHER
    assert OTHER.is_independent_of(AUTHOR)
    assert decision.verdict is GateVerdict.APPROVED
    assert decision.by == "consensus:analysts"
    assert decision.verifier_role == "plan-reviewer"
    assert journal.read(target="COM-1") == [decision]


def test_self_review_forbidden_when_only_author_available(journal):
    invoker = _Invoker()
    decision = GateVerifier(journal, invoke=invoker).verify(
        gate_type=GateType.PLAN,
        target="PLAN-1",
        assessment=_assessment(),
        author=AUTHOR,
        candidates=[AUTHOR],
    )
    assert invoker.calls == []
    assert decision.verdict is GateVerdict.ESCALATED
    assert decision.reason == REASON_SELF_REVIEW_FORBIDDEN
    assert journal.read(reason=REASON_SELF_REVIEW_FORBIDDEN) == [decision]


def test_select_verifier_prefers_farthest():
    near = RoleIdentity(role="n", core="core-a", model="m2")
    assert select_verifier(author=AUTHOR, candidates=[near, OTHER]) == OTHER
    assert select_verifier(author=AUTHOR, candidates=[AUTHOR, SAME_CORE]) is None
