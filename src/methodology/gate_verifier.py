"""COM-145: ``GateVerifier`` — the consensus gate's automatic verifier.

Whenever the gate policy asks for ``gate_type=consensus`` (risk class C), it is
this component that rules, and it rules *without* waiting for anybody:

- **Who verifies.** A verifier is a role — a structural point in the
  SOUL × skills space (:class:`RoleIdentity`: an identity, a SOUL ``core`` and
  a ``model``) — whose core and/or model differ from the author's, so the
  verdict is not the author's own reading run twice.
  :func:`select_verifier` picks one out of the candidates offered, preferring
  the greatest distance (both core and model differ) over the least (one of
  them does).
- **Never itself.** A candidate whose role identity *is* the author's cannot
  close the gate: the PM does not review its own plan, the analyst does not
  certify its own document. When the pool holds nobody else, the gate stays
  shut and the refusal is recorded with ``reason=self_review_forbidden``
  (:data:`~src.methodology.gate_decision.REASON_SELF_REVIEW_FORBIDDEN`) —
  never an ``approved``.
- **The verdict.** ``approved``/``rejected`` with ``by=consensus:<scope>``
  (the scope of the gate type — see :data:`CONSENSUS_SCOPE_BY_GATE`) and the
  verifier's grounds, written to the ``GateDecision`` journal (ENT-013).
- **No human in the loop.** The verifier is invoked automatically. A human is
  waited for only at risk class D or when the gate's own rules say so
  (``requires_human``); either way the wait itself is a recorded
  ``escalated`` decision, not a silent stall.

Which candidates exist, how many mediation rounds a gate spends and what
evidence it demands are COM-146..COM-148's business: this module picks the
verifier, forbids self-review, runs the call and writes the record.


"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.methodology.gate_decision import (
    BY_CONSENSUS_ANALYSTS,
    BY_CONSENSUS_PLAN_REVIEW,
    BY_CONSENSUS_RELEASE_REVIEW,
    REASON_SELF_REVIEW_FORBIDDEN,
    ROLE_RE,
    GateDecision,
    GateDecisionJournal,
    GateType,
    GateVerdict,
    self_review_forbidden,
)
from src.methodology.risk_class import RiskAssessment, RiskClass
from src.tracing import implements, implements_module

implements_module("COM-145")


#: The consensus scope each gate type rules under (ENT-013's three scopes).
CONSENSUS_SCOPE_BY_GATE: dict[GateType, str] = {
    GateType.REVIEW: BY_CONSENSUS_ANALYSTS,
    GateType.PLAN: BY_CONSENSUS_PLAN_REVIEW,
    GateType.RELEASE: BY_CONSENSUS_RELEASE_REVIEW,
}

#: Reason of an escalation made because no candidate is far enough from the
#: author to be independent of it (same core *and* same model).
REASON_NO_INDEPENDENT_VERIFIER = "no_independent_verifier"

#: Reason of an escalation the rules themselves demand: risk class D, or a
#: gate whose own rules ask for a human.
REASON_HUMAN_REVIEW_REQUIRED = "human_review_required"

#: The only class at which waiting for a human is permitted without a gate
#: rule asking for it.
HUMAN_WAIT_RISK = RiskClass.D


@implements("COM-145")
class RoleIdentity(BaseModel):
    """A role as the verifier picker sees it: identity, SOUL core, model.

    The identity is what the journal records (``author_role`` /
    ``verifier_role``); the core and the model are what independence is
    measured on.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The role identity — ``analyst``, ``delivery-coordinator``, ``plan-reviewer``.
    role: str
    #: The SOUL core the role runs on.
    core: str
    #: The LLM model the role runs on.
    model: str

    @field_validator("role")
    @classmethod
    def _validate_role(cls, value: str) -> str:
        text = value.strip()
        if not ROLE_RE.match(text):
            raise ValueError(f"{value!r} is not a valid role identity")
        return text

    @field_validator("core", "model")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    def is_same_role_as(self, other: RoleIdentity) -> bool:
        """Whether this is the same role identity as ``other`` — self-review."""
        return self.role == other.role

    def distance_from(self, other: RoleIdentity) -> int:
        """How far this role sits from ``other``: differing core and/or model.

        ``0`` — the same core *and* the same model, i.e. no independence at
        all; ``1`` — one of them differs; ``2`` — both do.
        """
        return int(self.core != other.core) + int(self.model != other.model)

    def is_independent_of(self, other: RoleIdentity) -> bool:
        """Whether core and/or model differ from ``other``'s (COM-145)."""
        return self.distance_from(other) > 0


@implements("COM-145")
class VerifierCall(BaseModel):
    """What the picked verifier is asked to rule on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate_type: GateType
    #: The artefact under the gate (an element id, a plan id, a wave).
    target: str
    #: The class and ``product_visible`` flag of the change (COM-149).
    assessment: RiskAssessment
    author: RoleIdentity
    verifier: RoleIdentity
    #: The ``by`` the resulting decision will carry: ``consensus:<scope>``.
    scope: str
    #: The evidence the gate already holds, handed to the verifier to rule on.
    evidence_refs: tuple[str, ...] = ()


@implements("COM-145")
class VerifierVerdict(BaseModel):
    """What the verifier ruled — the verdict half of the record.

    Only ``approved``/``rejected``: a verifier rules on the artefact. Leaving
    the gate shut without a ruling (``blocked``) and handing it to a human
    (``escalated``) are the engine's decisions, not the verifier's.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: GateVerdict
    #: Why, in words. Never empty — a verdict with no grounds is not one.
    rationale: str
    #: Evidence the verifier cites on top of what it was given.
    evidence_refs: tuple[str, ...] = ()
    #: Mediation rounds this verdict took (COM-146 spends up to two).
    rounds: int = Field(default=0, ge=0)

    @field_validator("rationale")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("verdict")
    @classmethod
    def _ruling_only(cls, value: GateVerdict) -> GateVerdict:
        if value not in (GateVerdict.APPROVED, GateVerdict.REJECTED):
            raise ValueError(
                f"a verifier rules approved/rejected, not {value.value!r}: "
                "blocked and escalated are the gate's own decisions"
            )
        return value


#: How a verifier role is actually called. Synchronous and automatic: COM-145
#: waits for no human, so the gate hands the call out and gets a verdict back.
VerifierInvoker = Callable[[VerifierCall], VerifierVerdict]


@implements("COM-145")
def select_verifier(
    *, author: RoleIdentity, candidates: Iterable[RoleIdentity]
) -> RoleIdentity | None:
    """The candidate best suited to verify ``author``'s artefact, or ``None``.

    Eligible is a candidate that is neither the author's own role identity
    (the self-review ban) nor a copy of its core *and* model (no
    independence). Of the eligible ones the farthest wins — both core and
    model differing beats only one of them — and ties keep the order the
    candidates were offered in, so the choice is reproducible.


    """
    eligible = [
        candidate
        for candidate in candidates
        if not candidate.is_same_role_as(author) and candidate.is_independent_of(author)
    ]
    if not eligible:
        return None
    return max(eligible, key=lambda candidate: candidate.distance_from(author))


@implements("COM-145")
class GateVerifier:
    """Runs one consensus gate: picks a verifier, calls it, records the verdict."""

    def __init__(
        self,
        journal: GateDecisionJournal,
        *,
        invoke: VerifierInvoker,
    ) -> None:
        self._journal = journal
        self._invoke = invoke

    @property
    def journal(self) -> GateDecisionJournal:
        return self._journal

    @implements("COM-145")
    def verify(
        self,
        *,
        gate_type: GateType,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        candidates: Sequence[RoleIdentity],
        evidence_refs: Iterable[str] = (),
        requires_human: bool = False,
        human_wait: bool = True,
        run_id: str | None = None,
    ) -> GateDecision:
        """Rule on ``target`` and return the recorded decision.

        The four outcomes, in the order they are decided:

        1. risk class D, or a gate rule asking for a human → ``escalated``
           with ``reason=human_review_required`` (the only permitted wait);
           ``human_wait=False`` declines the first half of it, for a gate
           whose own rules rule on D themselves (COM-147's plan gate does) —
           COM-145 *permits* the wait at D, it does not impose it, and
           ``requires_human`` still escalates whatever the class;
        2. nobody but the author in the pool → ``escalated`` with
           ``reason=self_review_forbidden``;
        3. no candidate independent of the author → ``escalated`` with
           ``reason=no_independent_verifier``;
        4. otherwise the picked verifier is called and its
           ``approved``/``rejected`` becomes the decision, with
           ``by=consensus:<scope>``.

        Every one of them is written to the journal before it is returned.


        """
        scope = CONSENSUS_SCOPE_BY_GATE[gate_type]
        evidence = tuple(evidence_refs)
        fields: dict[str, Any] = assessment.as_decision_fields()

        waits_on_class = assessment.risk_class is HUMAN_WAIT_RISK and human_wait
        if waits_on_class or requires_human:
            why = (
                f"risk class {assessment.risk_class.value}"
                if waits_on_class
                else "the gate rules require a human decision"
            )
            return self._record(
                GateDecision(
                    gate_type=gate_type,
                    target=target,
                    verdict=GateVerdict.ESCALATED,
                    by=scope,
                    author_role=author.role,
                    verifier_role=None,
                    rationale=(
                        f"gate {gate_type.value} for {target} waiting for a human: {why}"
                    ),
                    evidence_refs=evidence,
                    reason=REASON_HUMAN_REVIEW_REQUIRED,
                    **fields,
                ),
                run_id=run_id,
                agent=author.role,
            )

        verifier = select_verifier(author=author, candidates=candidates)
        if verifier is None:
            return self._record(
                self._refusal(
                    gate_type=gate_type,
                    target=target,
                    author=author,
                    candidates=candidates,
                    scope=scope,
                    evidence=evidence,
                    fields=fields,
                ),
                run_id=run_id,
                agent=author.role,
            )

        verdict = self._invoke(
            VerifierCall(
                gate_type=gate_type,
                target=target,
                assessment=assessment,
                author=author,
                verifier=verifier,
                scope=scope,
                evidence_refs=evidence,
            )
        )
        cited = tuple(dict.fromkeys((*evidence, *verdict.evidence_refs)))
        return self._record(
            GateDecision(
                gate_type=gate_type,
                target=target,
                verdict=verdict.verdict,
                by=scope,
                author_role=author.role,
                verifier_role=verifier.role,
                rationale=verdict.rationale,
                evidence_refs=cited,
                rounds=verdict.rounds,
                **fields,
            ),
            run_id=run_id,
            agent=verifier.role,
        )

    def _refusal(
        self,
        *,
        gate_type: GateType,
        target: str,
        author: RoleIdentity,
        candidates: Sequence[RoleIdentity],
        scope: str,
        evidence: tuple[str, ...],
        fields: dict[str, Any],
    ) -> GateDecision:
        """The escalation for a gate no eligible verifier could close.

        The author being in the pool is the self-review ban: it is named as
        the would-be verifier, because that is the fact being recorded.
        Anything else — an empty pool, or candidates running the author's own
        core and model — is a lack of independence, and no verifier is named.
        """
        if any(candidate.is_same_role_as(author) for candidate in candidates):
            return self_review_forbidden(
                gate_type=gate_type,
                target=target,
                risk_class=fields["risk_class"],  # type: ignore[arg-type]
                product_visible=bool(fields["product_visible"]),
                author_role=author.role,
                by=scope,
                rationale=(
                    f"gate {gate_type.value} for {target} not closed: the only "
                    f"available verifier is the author of the artifact ({author.role}); "
                    "another verifier or a human decision is needed"
                ),
                evidence_refs=evidence,
            )
        return GateDecision(
            gate_type=gate_type,
            target=target,
            verdict=GateVerdict.ESCALATED,
            by=scope,
            author_role=author.role,
            verifier_role=None,
            rationale=(
                f"gate {gate_type.value} for {target} not closed: among the "
                f"{len(candidates)} candidates there is no role with a core or model, "
                f"different from the author's ({author.core}/{author.model})"
            ),
            evidence_refs=evidence,
            reason=REASON_NO_INDEPENDENT_VERIFIER,
            **fields,
        )

    def _record(
        self, decision: GateDecision, *, run_id: str | None, agent: str | None
    ) -> GateDecision:
        """Write ``decision`` to the journal and hand it back."""
        self._journal.append(decision, run_id=run_id, agent=agent)
        return decision


__all__ = [
    "CONSENSUS_SCOPE_BY_GATE",
    "HUMAN_WAIT_RISK",
    "REASON_HUMAN_REVIEW_REQUIRED",
    "REASON_NO_INDEPENDENT_VERIFIER",
    "REASON_SELF_REVIEW_FORBIDDEN",
    "GateVerifier",
    "RoleIdentity",
    "VerifierCall",
    "VerifierInvoker",
    "VerifierVerdict",
    "select_verifier",
]
