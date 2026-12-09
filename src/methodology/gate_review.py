"""COM-146: the review gate — ``consensus:analysts``, mediated by analysis-coordinator.

The review gate is the one COM-145 opens for ``gate_type=review``, and this
module is what rules inside it:

- **Two analysts agree → the gate closes.** The author of the document and an
  independent validator (a role COM-145 picked, never the author itself) state
  their verdict on the substance; when the two verdicts match, the gate is
  ``approved`` with ``by=consensus:analysts`` and nobody is asked anything.
- **They disagree → analysis-coordinator mediates, at most twice.** Each round is
  written to the journal as its own ``gate/review-round`` record
  (:class:`MediationRound`), so the two positions and what the manager did
  with them are readable afterwards. :data:`MAX_MEDIATION_ROUNDS` is a hard
  ceiling: a third round is never run.
- **A technical disagreement never reaches a human.** Wording, references,
  structure — :attr:`DisagreementKind.TECHNICAL` — is the manager's to settle,
  and it settles it with an ``approved``/``rejected`` of its own.
- **A human is asked one question, in the language of the product.** Only two
  things reach a human: an ambiguity about what the owner actually wants
  (:attr:`DisagreementKind.PRODUCT`, reason
  :data:`REASON_PRODUCT_AMBIGUITY`), and a disagreement still standing after
  the second round (:data:`REASON_CONSENSUS_NOT_REACHED`). Either way the
  escalation carries exactly one question about the product, not about the
  analysts' argument, and the reason is on the record.

Who may verify whom, how the verifier is picked and how the verdict is
recorded stay COM-145's and ENT-013's; this module holds the review gate's own
rules and nothing else.


"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.journal import get_journal
from src.journal.models import JournalEvent, now_ts
from src.journal.native_streams import iter_events as _native_journal_iter
from src.journal.native_streams import source_policy as _native_source_policy
from src.methodology.gate_decision import (
    BY_CONSENSUS_ANALYSTS,
    ROLE_RE,
    GateDecision,
    GateDecisionJournal,
    GateType,
    GateVerdict,
)
from src.methodology.gate_verifier import (
    GateVerifier,
    RoleIdentity,
    VerifierCall,
    VerifierVerdict,
)
from src.methodology.risk_class import RiskAssessment
from src.tracing import implements, implements_module

implements_module("COM-146")


#: The journal kind one mediation round is written under.
REVIEW_ROUND_KIND = "gate/review-round"

#: How many mediation rounds analysis-coordinator gets. A third is never run.
MAX_MEDIATION_ROUNDS = 2

#: The role that mediates between the two analysts.
ANALYST_MANAGER_ROLE = "analysis-coordinator"

#: Reason of an escalation made because the disagreement is about what the
#: owner wants from the product, which no analyst may decide for them.
REASON_PRODUCT_AMBIGUITY = "product_requirement_ambiguous"

#: Reason of an escalation made because the two analysts still disagree after
#: :data:`MAX_MEDIATION_ROUNDS` rounds of mediation.
REASON_CONSENSUS_NOT_REACHED = "consensus_not_reached"


class DisagreementKind(StrEnum):
    """What the two analysts are actually arguing about (COM-146)."""

    #: Wording, references, structure — analysis-coordinator decides, no human.
    TECHNICAL = "technical"
    #: What the owner wants from the product — only a human can say.
    PRODUCT = "product"


def _ruling_only(value: GateVerdict) -> GateVerdict:
    if value not in (GateVerdict.APPROVED, GateVerdict.REJECTED):
        raise ValueError(
            f"an analyst states approved/rejected, not {value.value!r}: "
            "blocked and escalated are the gate's own decisions"
        )
    return value


@implements("COM-146")
class AnalystOpinion(BaseModel):
    """One analyst's verdict on the document under the review gate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The role stating it — the author's, or the validator's COM-145 picked.
    role: str
    verdict: GateVerdict
    #: Why, in words. Never empty.
    rationale: str
    #: What this opinion takes the disagreement to be about, if it dissents.
    #: A hint for the mediator: the classification that counts is the
    #: mediator's own (:attr:`MediationVerdict.disagreement`).
    disagreement: DisagreementKind = DisagreementKind.TECHNICAL
    evidence_refs: tuple[str, ...] = ()

    @field_validator("role")
    @classmethod
    def _validate_role(cls, value: str) -> str:
        text = value.strip()
        if not ROLE_RE.match(text):
            raise ValueError(f"{value!r} is not a valid role identity")
        return text

    @field_validator("rationale")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("verdict")
    @classmethod
    def _verdict_is_a_ruling(cls, value: GateVerdict) -> GateVerdict:
        return _ruling_only(value)


@implements("COM-146")
class MediationRequest(BaseModel):
    """What analysis-coordinator is handed for one round of mediation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target: str
    #: 1-based, never above :data:`MAX_MEDIATION_ROUNDS`.
    round: int = Field(ge=1, le=MAX_MEDIATION_ROUNDS)
    mediator: RoleIdentity
    author: AnalystOpinion
    validator: AnalystOpinion
    #: The rounds already spent on this disagreement, oldest first.
    previous: tuple[MediationRound, ...] = ()


@implements("COM-146")
class MediationVerdict(BaseModel):
    """What analysis-coordinator did with one round (COM-146).

    A technical disagreement is the manager's own to settle, so it comes back
    with a ``resolution``; a product ambiguity is not, so it comes back with
    no resolution and with the one question a human is to be asked.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    disagreement: DisagreementKind
    #: ``approved``/``rejected`` when the manager settled it this round;
    #: ``None`` when the analysts are to argue it out once more.
    resolution: GateVerdict | None = None
    #: Why, in words. Never empty.
    rationale: str
    #: The single question for a human, in the language of the product.
    #: Required of a product ambiguity, optional otherwise — a manager that
    #: foresees a deadlock may phrase the question before the rounds run out.
    question: str | None = None
    #: Evidence the manager cites on top of the analysts'.
    evidence_refs: tuple[str, ...] = ()

    @field_validator("rationale")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("resolution")
    @classmethod
    def _resolution_is_a_ruling(cls, value: GateVerdict | None) -> GateVerdict | None:
        return None if value is None else _ruling_only(value)

    @field_validator("question")
    @classmethod
    def _question_is_one(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @model_validator(mode="after")
    def _product_ambiguity_is_the_owners(self) -> MediationVerdict:
        """A product ambiguity is asked about, not ruled on (COM-146)."""
        if self.disagreement is DisagreementKind.PRODUCT:
            if self.resolution is not None:
                raise ValueError(
                    "a product ambiguity is the owner's to settle: "
                    "analysis-coordinator escalates it instead of resolving it"
                )
            if self.question is None:
                raise ValueError(
                    "a product ambiguity escalates with one question in the "
                    "language of the product; none was given"
                )
        return self


@implements("COM-146")
class MediationRound(BaseModel):
    """The record of one mediation round — the ``gate/review-round`` payload."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target: str
    round: int = Field(ge=1, le=MAX_MEDIATION_ROUNDS)
    mediator_role: str
    author_role: str
    validator_role: str
    author_verdict: GateVerdict
    validator_verdict: GateVerdict
    disagreement: DisagreementKind
    resolution: GateVerdict | None
    rationale: str
    question: str | None = None
    created_at: str = Field(default_factory=now_ts)

    def to_payload(self) -> dict[str, object]:
        """This round as the payload of a ``gate/review-round`` event."""
        return self.model_dump(mode="json")


class ReviewRoundJournalError(RuntimeError):
    """Raised when a mediation round could not be written to the journal."""


@implements("COM-146")
class ReviewOutcome(BaseModel):
    """How one review gate ended: the decision, and how it got there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: GateDecision
    #: The mediation rounds spent, oldest first — empty when the analysts
    #: agreed straight away.
    rounds: tuple[MediationRound, ...] = ()
    #: The one question a human was asked, when the gate escalated.
    question: str | None = None
    #: What :data:`AskHuman` returned for that question, if anything.
    question_id: str | None = None

    @property
    def escalated(self) -> bool:
        return self.decision.verdict is GateVerdict.ESCALATED


#: How the independent validator COM-145 picked is actually asked for its
#: opinion. Synchronous and automatic, like COM-145's own invoker.
ValidatorInvoker = Callable[[VerifierCall], AnalystOpinion]

#: How analysis-coordinator is asked to mediate one round.
Mediator = Callable[[MediationRequest], MediationVerdict]

#: How the one product question reaches a human. Returns the id it was filed
#: under, when the caller's question queue gives one.
AskHuman = Callable[[str], str | None]


class _EscalationError(Exception):
    """Signal, raised inside the consensus call, that a human must rule.

    Carries what the escalation record needs; the gate catches it, writes the
    decision and returns it. Never leaves this module.
    """

    def __init__(
        self, *, reason: str, question: str, rationale: str, validator: RoleIdentity
    ) -> None:
        super().__init__(rationale)
        self.reason = reason
        self.question = question
        self.rationale = rationale
        self.validator = validator


@implements("COM-146")
class ReviewGate:
    """The review gate: two analysts, a mediator, and at most one question.

    Built on :class:`~src.methodology.gate_verifier.GateVerifier`, which picks
    the validator apart from the author, keeps the self-review ban and records
    every decision; what happens *between* the two analysts is this class's.


    """

    def __init__(
        self,
        journal: GateDecisionJournal,
        *,
        validate: ValidatorInvoker,
        mediate: Mediator,
        mediator: RoleIdentity | None = None,
        ask_human: AskHuman | None = None,
    ) -> None:
        self._journal = journal
        self._validate = validate
        self._mediate = mediate
        self._mediator = mediator or RoleIdentity(
            role=ANALYST_MANAGER_ROLE, core="management-core", model="mediator"
        )
        self._ask_human = ask_human

    @property
    def journal(self) -> GateDecisionJournal:
        return self._journal

    @property
    def mediator(self) -> RoleIdentity:
        return self._mediator

    @implements("COM-146")
    def close(
        self,
        *,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        author_opinion: AnalystOpinion,
        candidates: Sequence[RoleIdentity],
        evidence_refs: Iterable[str] = (),
        requires_human: bool = False,
        run_id: str | None = None,
    ) -> ReviewOutcome:
        """Rule on ``target``'s review gate and return the recorded outcome.

        ``author_opinion`` is the author's own verdict on the substance; the
        validator's is fetched from :data:`ValidatorInvoker` during the call.


        """
        if author_opinion.role != author.role:
            raise ValueError(
                f"author_opinion is {author_opinion.role!r}'s, not the "
                f"author's ({author.role!r})"
            )
        if self._mediator.role == author.role:
            raise ValueError(
                f"the mediator {self._mediator.role!r} authored {target!r}: "
                "analysis-coordinator may not mediate its own document"
            )

        rounds: list[MediationRound] = []
        verifier = GateVerifier(
            self._journal,
            invoke=lambda call: self._consensus(
                call, author_opinion=author_opinion, rounds=rounds, run_id=run_id
            ),
        )
        try:
            decision = verifier.verify(
                gate_type=GateType.REVIEW,
                target=target,
                assessment=assessment,
                author=author,
                candidates=candidates,
                evidence_refs=evidence_refs,
                requires_human=requires_human,
                run_id=run_id,
            )
        except _EscalationError as escalation:
            return self._escalate(
                escalation,
                target=target,
                assessment=assessment,
                author=author,
                evidence_refs=tuple(evidence_refs),
                rounds=tuple(rounds),
                run_id=run_id,
            )
        return ReviewOutcome(decision=decision, rounds=tuple(rounds))

    # ── the consensus call COM-145 runs for us ──

    def _consensus(
        self,
        call: VerifierCall,
        *,
        author_opinion: AnalystOpinion,
        rounds: list[MediationRound],
        run_id: str | None,
    ) -> VerifierVerdict:
        """The validator's opinion, reconciled with the author's.

        Agreement closes the gate on the spot; disagreement goes to mediation
        and either comes back settled or raises :class:`_EscalationError`.
        """
        validator = call.verifier
        opinion = self._validate(call)
        if opinion.role != validator.role:
            raise ValueError(
                f"the validator asked was {validator.role!r}, but the opinion "
                f"came back from {opinion.role!r}"
            )
        if self._mediator.role == validator.role:
            raise ValueError(
                f"the mediator {self._mediator.role!r} is also the validator "
                f"of {call.target!r}: mediation needs a third role"
            )

        if opinion.verdict is author_opinion.verdict:
            return VerifierVerdict(
                verdict=opinion.verdict,
                rationale=(
                    f"analyst agreement on {call.target}: the author "
                    f"({author_opinion.role}) and the validator ({opinion.role}) "
                    f"converge on «{opinion.verdict.value}». "
                    f"{opinion.rationale}"
                ),
                evidence_refs=tuple(
                    dict.fromkeys(
                        (*author_opinion.evidence_refs, *opinion.evidence_refs)
                    )
                ),
                rounds=0,
            )
        return self._mediated(
            call,
            author_opinion=author_opinion,
            validator_opinion=opinion,
            rounds=rounds,
            run_id=run_id,
        )

    def _mediated(
        self,
        call: VerifierCall,
        *,
        author_opinion: AnalystOpinion,
        validator_opinion: AnalystOpinion,
        rounds: list[MediationRound],
        run_id: str | None,
    ) -> VerifierVerdict:
        """Up to :data:`MAX_MEDIATION_ROUNDS` rounds of analysis-coordinator.

        Every round is journalled before it is acted on, so the record exists
        even of the round that ended in an escalation.
        """
        evidence: list[str] = [
            *author_opinion.evidence_refs,
            *validator_opinion.evidence_refs,
        ]
        for number in range(1, MAX_MEDIATION_ROUNDS + 1):
            verdict = self._mediate(
                MediationRequest(
                    target=call.target,
                    round=number,
                    mediator=self._mediator,
                    author=author_opinion,
                    validator=validator_opinion,
                    previous=tuple(rounds),
                )
            )
            evidence.extend(verdict.evidence_refs)
            round_record = MediationRound(
                target=call.target,
                round=number,
                mediator_role=self._mediator.role,
                author_role=author_opinion.role,
                validator_role=validator_opinion.role,
                author_verdict=author_opinion.verdict,
                validator_verdict=validator_opinion.verdict,
                disagreement=verdict.disagreement,
                resolution=verdict.resolution,
                rationale=verdict.rationale,
                question=verdict.question,
            )
            rounds.append(round_record)
            self._record_round(round_record, run_id=run_id)

            if verdict.disagreement is DisagreementKind.PRODUCT:
                raise _EscalationError(
                    reason=REASON_PRODUCT_AMBIGUITY,
                    # A product ambiguity always carries its question — the
                    # MediationVerdict schema will not let it not.
                    question=str(verdict.question),
                    rationale=(
                        f"gate review for {call.target} escalated to a human: "
                        f"the analysts' disagreement comes down to an ambiguity "
                        f"of the product requirement (round {number} of "
                        f"{MAX_MEDIATION_ROUNDS}). {verdict.rationale}"
                    ),
                    validator=call.verifier,
                )
            if verdict.resolution is not None:
                return VerifierVerdict(
                    verdict=verdict.resolution,
                    rationale=(
                        f"technical disagreement on {call.target} resolved "
                        f"by the mediator ({self._mediator.role}) over {number} "
                        f"round(s) of {MAX_MEDIATION_ROUNDS}: "
                        f"«{verdict.resolution.value}». {verdict.rationale}"
                    ),
                    evidence_refs=tuple(dict.fromkeys(evidence)),
                    rounds=number,
                )

        last = rounds[-1]
        raise _EscalationError(
            reason=REASON_CONSENSUS_NOT_REACHED,
            question=last.question or self._default_question(call.target),
            rationale=(
                f"gate review for {call.target} escalated to a human: after "
                f"{MAX_MEDIATION_ROUNDS} mediation rounds "
                f"({self._mediator.role}) the analysts did not reach agreement "
                f"(the author — «{author_opinion.verdict.value}», the validator — "
                f"«{validator_opinion.verdict.value}»). {last.rationale}"
            ),
            validator=call.verifier,
        )

    @staticmethod
    def _default_question(target: str) -> str:
        """The product question asked when the manager phrased none itself."""
        return (
            f"What should the user get from {target}: which "
            f"result do you consider correct?"
        )

    # ── the records ──

    def _escalate(
        self,
        escalation: _EscalationError,
        *,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        evidence_refs: tuple[str, ...],
        rounds: tuple[MediationRound, ...],
        run_id: str | None,
    ) -> ReviewOutcome:
        """Ask the human the one question and record the escalated decision."""
        question_id = self._ask_human(escalation.question) if self._ask_human else None
        evidence = tuple(
            dict.fromkeys(
                (*evidence_refs, *(("question:" + question_id,) if question_id else ()))
            )
        )
        decision = GateDecision(
            gate_type=GateType.REVIEW,
            target=target,
            verdict=GateVerdict.ESCALATED,
            by=BY_CONSENSUS_ANALYSTS,
            author_role=author.role,
            verifier_role=escalation.validator.role,
            rationale=f"{escalation.rationale} Question: {escalation.question}",
            evidence_refs=evidence,
            rounds=len(rounds),
            reason=escalation.reason,
            **assessment.as_decision_fields(),
        )
        self.journal.append(decision, run_id=run_id, agent=self._mediator.role)
        return ReviewOutcome(
            decision=decision,
            rounds=rounds,
            question=escalation.question,
            question_id=question_id,
        )

    def _record_round(
        self, round_record: MediationRound, *, run_id: str | None
    ) -> JournalEvent:
        """Write one mediation round to the journal. Never best-effort.

        COM-146 asks for every round to be on the record, so a journal that
        cannot take it stops the gate instead of letting a round happen
        unseen — the same stance
        :class:`~src.methodology.gate_decision.GateDecisionJournal` takes.
        """
        project_path: Path = self.journal.project_path
        writer = get_journal(project_path)
        if writer is None:
            raise ReviewRoundJournalError(
                f"journal unavailable for {project_path}: mediation round "
                f"{round_record.round} on {round_record.target} was not recorded"
            )
        try:
            return writer.append(
                REVIEW_ROUND_KIND,
                round_record.to_payload(),
                run_id=run_id,
                agent=round_record.mediator_role,
                elements=[round_record.target],
                ts=round_record.created_at,
            )
        except OSError as exc:
            raise ReviewRoundJournalError(
                f"mediation round {round_record.round} on "
                f"{round_record.target} was not recorded: {exc}"
            ) from exc


MediationRequest.model_rebuild()


@implements("COM-146")
def read_rounds(
    journal: GateDecisionJournal, *, target: str | None = None
) -> list[MediationRound]:
    """Every recorded mediation round of the project, oldest first."""
    from src.journal.reader import JournalReader

    reader = JournalReader(journal.project_path)
    rounds: list[MediationRound] = []
    for event in _native_journal_iter(
        reader, kinds=[REVIEW_ROUND_KIND], element=target
    ):
        try:
            record = MediationRound.model_validate(event.payload)
        except Exception:
            continue
        if target is not None and record.target != target:
            continue
        rounds.append(record)
    return rounds


__all__ = [
    "ANALYST_MANAGER_ROLE",
    "MAX_MEDIATION_ROUNDS",
    "REASON_CONSENSUS_NOT_REACHED",
    "REASON_PRODUCT_AMBIGUITY",
    "REVIEW_ROUND_KIND",
    "AnalystOpinion",
    "AskHuman",
    "DisagreementKind",
    "MediationRequest",
    "MediationRound",
    "MediationVerdict",
    "Mediator",
    "ReviewGate",
    "ReviewOutcome",
    "ReviewRoundJournalError",
    "ValidatorInvoker",
    "read_rounds",
]

# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    read_rounds,
    "0b6c167b51269d3835863a68f53cd4146f53cdc52365454e97938f8d8b42e736",
    "a7bcf979fc4fe1d351538c8a1af1dfa2be4765fcb6b50ec19094eabea8493159",
)
