"""COM-148: release gate — the release manager rules on the evidence."""

import pytest

from src.methodology.gate_decision import GateDecisionJournal, GateVerdict
from src.methodology.gate_release import (
    NfrMeasurement,
    ReleaseGate,
    TesterVerdict,
    release_evidence,
)
from src.methodology.gate_verifier import RoleIdentity
from src.methodology.risk_class import RiskAssessment, RiskClass

AUTHOR = RoleIdentity(role="coder", core="coding", model="m1")
BATCH = ("COM-1", "COM-2")


def _assessment(risk: RiskClass, *, visible: bool = False) -> RiskAssessment:
    return RiskAssessment(
        risk_class=risk, product_visible=visible, radius=3, rationale="test"
    )


def _full_evidence():
    return release_evidence(
        tester_verdicts=[
            TesterVerdict(
                element_id=e,
                verdict=GateVerdict.APPROVED,
                ref=f"TV-{e}",
                live_run_event=f"ev-{e}",
            )
            for e in BATCH
        ],
        deploy_manifest="manifest-1",
        stand_hash="abc123",
        nfr_measurements=[NfrMeasurement(name="NFR-1", ref="m-1", within_budget=True)],
    )


@pytest.fixture
def journal(tmp_path) -> GateDecisionJournal:
    (tmp_path / "aspects").mkdir()
    return GateDecisionJournal(tmp_path)


def test_release_auto_ab(journal):
    outcome = ReleaseGate(journal).close(
        target="WAVE-1",
        batch=BATCH,
        assessment=_assessment(RiskClass.B),
        author=AUTHOR,
    )
    assert outcome.decision.verdict is GateVerdict.APPROVED
    assert outcome.decision.by == "auto"


def test_release_manager_evidence_approves_c(journal):
    outcome = ReleaseGate(journal).close(
        target="WAVE-1",
        batch=BATCH,
        assessment=_assessment(RiskClass.C),
        author=AUTHOR,
        evidence=_full_evidence(),
    )
    assert outcome.decision.verdict is GateVerdict.APPROVED
    assert outcome.decision.by == "consensus:release-review"
    assert outcome.decision.verifier_role == "release-manager"


def test_release_manager_evidence_incomplete_blocks(journal):
    outcome = ReleaseGate(journal).close(
        target="WAVE-1",
        batch=BATCH,
        assessment=_assessment(RiskClass.C),
        author=AUTHOR,
        evidence=release_evidence(deploy_manifest="manifest-1"),
    )
    assert outcome.decision.verdict is GateVerdict.BLOCKED
    assert "stand_hash" in outcome.missing


def test_human_escalation_only_for_d_or_product_visible(journal):
    asked = []
    gate = ReleaseGate(journal, ask_human=lambda q: asked.append(q))
    for risk, visible in ((RiskClass.D, False), (RiskClass.C, True)):
        outcome = gate.close(
            target=f"WAVE-{risk.value}-{visible}",
            batch=BATCH,
            assessment=_assessment(risk, visible=visible),
            author=AUTHOR,
            evidence=_full_evidence(),
            sources=("SRC-1",),
        )
        assert outcome.decision.verdict is GateVerdict.ESCALATED
    assert len(asked) == 2
