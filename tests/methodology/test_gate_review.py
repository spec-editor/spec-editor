"""COM-146: review gate — consensus:analysts, mediated by analyst-manager."""

import pytest

from src.methodology.gate_decision import GateDecisionJournal, GateVerdict
from src.methodology.gate_review import (
    MAX_MEDIATION_ROUNDS,
    AnalystOpinion,
    DisagreementKind,
    MediationVerdict,
    ReviewGate,
)
from src.methodology.gate_verifier import RoleIdentity
from src.methodology.risk_class import RiskAssessment, RiskClass

AUTHOR = RoleIdentity(role="analyst", core="core-a", model="m1")
VALIDATOR = RoleIdentity(role="analyst-validator", core="core-b", model="m2")


def _assessment() -> RiskAssessment:
    return RiskAssessment(
        risk_class=RiskClass.C, product_visible=False, rationale="test assessment"
    )


def _opinion(role: str, verdict: GateVerdict) -> AnalystOpinion:
    return AnalystOpinion(role=role, verdict=verdict, rationale=f"{role} says so")


@pytest.fixture
def journal(tmp_path) -> GateDecisionJournal:
    (tmp_path / "aspects").mkdir()
    return GateDecisionJournal(tmp_path)


def _close(journal, validator_verdict, mediate, asked=None):
    gate = ReviewGate(
        journal,
        validate=lambda call: _opinion(call.verifier.role, validator_verdict),
        mediate=mediate,
        ask_human=(lambda q: asked.append(q)) if asked is not None else None,
    )
    return gate.close(
        target="SRC-1",
        assessment=_assessment(),
        author=AUTHOR,
        author_opinion=_opinion(AUTHOR.role, GateVerdict.APPROVED),
        candidates=[AUTHOR, VALIDATOR],
    )


def _no_mediation(request):
    raise AssertionError("agreement must not be mediated")


def test_agreement_approves_by_consensus_analysts(journal):
    outcome = _close(journal, GateVerdict.APPROVED, _no_mediation)
    assert outcome.decision.verdict is GateVerdict.APPROVED
    assert outcome.decision.by == "consensus:analysts"
    assert outcome.rounds == ()
    assert journal.read(target="SRC-1") == [outcome.decision]


def test_technical_disagreement_settled_by_manager_within_two_rounds(journal):
    seen = []

    def mediate(request):
        seen.append(request.round)
        if request.round == 1:
            return MediationVerdict(
                disagreement=DisagreementKind.TECHNICAL, rationale="try again"
            )
        return MediationVerdict(
            disagreement=DisagreementKind.TECHNICAL,
            resolution=GateVerdict.APPROVED,
            rationale="wording only",
        )

    outcome = _close(journal, GateVerdict.REJECTED, mediate)
    assert seen == [1, 2]
    assert len(outcome.rounds) == 2 <= MAX_MEDIATION_ROUNDS
    assert not outcome.escalated
    assert outcome.decision.by == "consensus:analysts"


def test_product_ambiguity_escalates_with_one_question(journal):
    asked = []

    def mediate(request):
        return MediationVerdict(
            disagreement=DisagreementKind.PRODUCT,
            rationale="owner intent unclear",
            question="Should the report include archived orders?",
        )

    outcome = _close(journal, GateVerdict.REJECTED, mediate, asked)
    assert outcome.escalated
    assert outcome.question == "Should the report include archived orders?"
    assert asked == [outcome.question]
