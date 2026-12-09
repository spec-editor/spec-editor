"""COM-148: the release gate — A/B automatic, C/D ruled on the evidence.

The release gate is the one COM-145 opens for ``gate_type=release``, and this
module is what rules inside it:

- **Risk A/B closes itself.** A change of class ``A``/``B`` is released with
  ``by=auto`` (:data:`~src.methodology.gate_decision.BY_AUTO`): no role is
  asked, nothing waits.
- **Risk C/D is the release manager's, and strictly on the evidence.** The
  «release manager» is a PM-side role (:data:`RELEASE_MANAGER_ROLE`), never
  the author of the change — COM-145's self-review ban is what keeps that
  true. What it rules on is a fixed set of evidence
  (:class:`ReleaseEvidence`): a tester verdict for *every* element of the
  batch, the deploy manifest, the stand hash, the NFR measurements, and the
  radius of the change (COM-149's :attr:`RiskAssessment.radius`).
- **Missing evidence is not a reason to ask a human.** Any required piece
  absent → ``blocked`` with :data:`REASON_EVIDENCE_INCOMPLETE` and every
  missing piece named on the record (:attr:`ReleaseOutcome.missing`). A
  complete set that contradicts itself — a tester rejected an element, an NFR
  is out of budget — → ``rejected`` with
  :data:`REASON_EVIDENCE_CONTRADICTS`. Neither ever escalates.
- **A human is asked only at D, or when a user would see it.** Class ``D`` or
  ``product_visible`` (COM-149's flag) → ``escalated``, with exactly one
  question per source, phrased in the language of the product rather than in
  the words of the change.
- **Everything else, evidence complete and consistent → ``approved``** with
  ``by=consensus:release-review``.
- **A feature-source element with no completed plan is refused first,
  whatever the class (COM-498).** An element that came from a whole-plan
  ``feature``-tagged source (:class:`FeatureSourceStatus`) is never released
  on risk class alone, and never by an otherwise-complete evidence set,
  while its plan has not been carried out and verified — ``blocked`` with
  :data:`REASON_FEATURE_PLAN_INCOMPLETE`, naming the source and the missing
  plan.

Who may verify whom and how a decision is recorded stay COM-145's and
ENT-013's; this module holds the release gate's own rules and nothing else.




"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, field_validator

from src.methodology.gate_decision import (
    BY_AUTO,
    BY_CONSENSUS_RELEASE_REVIEW,
    GateDecision,
    GateDecisionJournal,
    GateType,
    GateVerdict,
)
from src.methodology.gate_verifier import (
    REASON_HUMAN_REVIEW_REQUIRED,
    GateVerifier,
    RoleIdentity,
    VerifierCall,
    VerifierVerdict,
)
from src.methodology.risk_class import RiskAssessment, RiskClass
from src.tracing import implements, implements_module

implements_module("COM-148", "COM-498", "REQ-057")


#: The classes the gate closes on its own, with ``by=auto``.
AUTO_RISK_CLASSES = frozenset({RiskClass.A, RiskClass.B})

#: The role that rules on a C/D release: the PM-side «release manager». Its
#: core is the project-management one, so it is a different structural point
#: from any authoring role — and COM-145 refuses it outright should it ever
#: be the author of the change under the gate.
RELEASE_MANAGER_ROLE = "release-manager"
RELEASE_MANAGER = RoleIdentity(
    role=RELEASE_MANAGER_ROLE, core="project-management", model="release-manager"
)

#: The pieces of evidence a C/D release may not be approved without.
EVIDENCE_TESTER_VERDICTS = "tester_verdicts"
#: REQ-057: a code-change element's tester verdict carries no live-run
#: evidence (a run journal event or a view screenshot).
EVIDENCE_LIVE_RUN = "live_run_evidence"
EVIDENCE_DEPLOY_MANIFEST = "deploy_manifest"
EVIDENCE_STAND_HASH = "stand_hash"
EVIDENCE_NFR_MEASUREMENTS = "nfr_measurements"
EVIDENCE_CHANGE_RADIUS = "change_radius"

#: Reason of a release left shut because a required piece of evidence is not
#: there. The missing pieces are named in the rationale, one by one.
REASON_EVIDENCE_INCOMPLETE = "release_evidence_incomplete"

#: Reason of a release refused because the evidence, though complete,
#: contradicts a release: a tester rejected an element, an NFR is out of
#: budget.
REASON_EVIDENCE_CONTRADICTS = "release_evidence_contradicts"

#: Reason of a release handed to a human because a user would see it
#: (COM-149's ``product_visible``), whatever the class.
REASON_PRODUCT_VISIBLE = "product_visible_release"

#: Reason a release is refused because a batch element came from a
#: whole-plan ``feature``-tagged source (COM-498) whose plan has not yet
#: been carried out and verified — checked ahead of everything else in
#: :meth:`ReleaseGate.close`, so such an element is never confirmed by the
#: risk class alone, nor by an otherwise-complete evidence set.
REASON_FEATURE_PLAN_INCOMPLETE = "feature_source_plan_incomplete"


@implements("COM-498")
class FeatureSourceStatus(BaseModel):
    """Where a ``feature``-tagged, whole-plan source's delivery stands for one
    of its elements (COM-498).

    ``plan_id`` is ``None`` when the source has no delivery plan at all yet;
    :attr:`plan_completed` is ``True`` only once that plan has been carried
    out and its elements verified — the gate reads this and this alone to
    decide whether the element may be confirmed.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    plan_id: str | None = None
    plan_completed: bool = False


@implements("COM-498")
def feature_plan_gaps(
    batch: Sequence[str], feature_sources: Mapping[str, FeatureSourceStatus]
) -> tuple[str, ...]:
    """Every batch element whose feature-source plan is not yet complete.

    Named as ``"<element_id>:<source_id>:<plan_id-or-'no_plan'>"`` so the
    refusal carries the source and the missing plan for each element,
    exactly as COM-498 asks. An element absent from ``feature_sources`` did
    not come from such a source and is never named here.


    """
    gaps: list[str] = []
    for element_id in batch:
        status = feature_sources.get(element_id)
        if status is not None and not status.plan_completed:
            gaps.append(
                f"{element_id}:{status.source_id}:{status.plan_id or 'no_plan'}"
            )
    return tuple(dict.fromkeys(gaps))


def verdict_has_evidence(verdict: TesterVerdict | None) -> bool:
    """Whether ``verdict`` exists and, when it approves, carries live-run evidence
    (REQ-057); a rejection confirms nothing and needs none."""
    return verdict is not None and (
        verdict.verdict is not GateVerdict.APPROVED or verdict.has_live_evidence
    )


def _ruling_only(value: GateVerdict) -> GateVerdict:
    if value not in (GateVerdict.APPROVED, GateVerdict.REJECTED):
        raise ValueError(
            f"a tester states approved/rejected, not {value.value!r}: "
            "blocked and escalated are the gate's own decisions"
        )
    return value


@implements("COM-148")
class TesterVerdict(BaseModel):
    """The tester's verdict on one element of the batch (COM-148)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Not a pytest case, despite the ``Test...`` prefix a test module that
    #: imports this class would otherwise be warned about.
    __test__ = False

    element_id: str
    verdict: GateVerdict
    #: Where the verdict itself can be read — a report id, a journal ref.
    ref: str
    rationale: str | None = None
    #: REQ-057: the journal event of the live run of the element's scenario.
    live_run_event: str | None = None
    #: REQ-057: the screenshot of the view, attached to the verdict.
    screenshot: str | None = None

    @property
    def has_live_evidence(self) -> bool:
        """Whether the verdict cites a live-run event or a screenshot."""
        return bool(
            (self.live_run_event or "").strip() or (self.screenshot or "").strip()
        )

    @field_validator("element_id", "ref")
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


@implements("COM-148")
class NfrMeasurement(BaseModel):
    """One measured non-functional requirement of the release (COM-148)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: What was measured — an NFR element id, or the name of the budget.
    name: str
    #: Where the measurement can be read.
    ref: str
    #: Whether the measured value stays inside its budget. ``False`` is a
    #: contradiction, and the release is refused on it.
    within_budget: bool
    #: The measured value as it was reported, for the record.
    value: str | None = None

    @field_validator("name", "ref")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


@implements("COM-148")
class ReleaseEvidence(BaseModel):
    """The whole set of evidence a C/D release is decided on (COM-148)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tester_verdicts: tuple[TesterVerdict, ...] = ()
    #: The manifest of what is deployed — an id or a path, not its contents.
    deploy_manifest: str | None = None
    #: The hash of the stand the batch was verified on.
    stand_hash: str | None = None
    nfr_measurements: tuple[NfrMeasurement, ...] = ()

    def verdict_for(self, element_id: str) -> TesterVerdict | None:
        """The tester's verdict on ``element_id``, if there is one.

        The last one recorded wins, so a re-test of an element supersedes the
        verdict it was re-tested after.
        """
        found: TesterVerdict | None = None
        for verdict in self.tester_verdicts:
            if verdict.element_id == element_id:
                found = verdict
        return found

    @implements("REQ-057")
    def missing(
        self,
        *,
        batch: Sequence[str],
        radius: int,
        no_code_change: Collection[str] = (),
    ) -> tuple[str, ...]:
        """Every required piece of evidence that is not there, named.

        A batch element with no tester verdict is named individually
        (``tester_verdicts:<element>``), because "some element of the batch
        was never tested" is not something a release manager can act on.
        ``radius`` is COM-149's :attr:`RiskAssessment.radius`: ``0`` is "the
        radius of the change was never measured", not "nothing was touched".

        REQ-057: a verdict on an element that changed code counts only with a
        live-run event or screenshot attached; elements in ``no_code_change``
        (``code_change_required=false``) are judged on the model text as before.


        """
        gaps: list[str] = []
        if not batch:
            gaps.append(EVIDENCE_TESTER_VERDICTS)
        for element_id in batch:
            if self.verdict_for(element_id) is None:
                gaps.append(f"{EVIDENCE_TESTER_VERDICTS}:{element_id}")
            elif element_id not in no_code_change and not verdict_has_evidence(
                self.verdict_for(element_id)
            ):
                gaps.append(f"{EVIDENCE_LIVE_RUN}:{element_id}")
        if not (self.deploy_manifest or "").strip():
            gaps.append(EVIDENCE_DEPLOY_MANIFEST)
        if not (self.stand_hash or "").strip():
            gaps.append(EVIDENCE_STAND_HASH)
        if not self.nfr_measurements:
            gaps.append(EVIDENCE_NFR_MEASUREMENTS)
        if radius <= 0:
            gaps.append(EVIDENCE_CHANGE_RADIUS)
        return tuple(dict.fromkeys(gaps))

    def contradictions(self, *, batch: Sequence[str]) -> tuple[str, ...]:
        """What in the evidence speaks against releasing, named.

        Only over the elements of ``batch`` and the measurements taken: a
        tester verdict of ``rejected`` and an NFR outside its budget.
        """
        against: list[str] = []
        for element_id in batch:
            verdict = self.verdict_for(element_id)
            if verdict is not None and verdict.verdict is GateVerdict.REJECTED:
                against.append(f"{EVIDENCE_TESTER_VERDICTS}:{element_id}")
        for measurement in self.nfr_measurements:
            if not measurement.within_budget:
                against.append(f"{EVIDENCE_NFR_MEASUREMENTS}:{measurement.name}")
        return tuple(dict.fromkeys(against))

    def refs(self) -> tuple[str, ...]:
        """Every reference this evidence carries, deduplicated, in order."""
        cited = [verdict.ref for verdict in self.tester_verdicts]
        if (self.deploy_manifest or "").strip():
            cited.append(str(self.deploy_manifest).strip())
        if (self.stand_hash or "").strip():
            cited.append(str(self.stand_hash).strip())
        cited.extend(measurement.ref for measurement in self.nfr_measurements)
        return tuple(dict.fromkeys(cited))


@implements("COM-148")
class ReleaseOutcome(BaseModel):
    """How one release gate ended: the decision, and what it turned on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: GateDecision
    #: The required evidence that was absent — empty unless ``blocked``.
    missing: tuple[str, ...] = ()
    #: What in the evidence spoke against the release — empty unless
    #: ``rejected`` on the evidence.
    contradictions: tuple[str, ...] = ()
    #: The questions put to a human, one per source — empty unless
    #: ``escalated``.
    questions: tuple[str, ...] = ()
    #: The ids those questions were filed under, when the queue gave any.
    question_ids: tuple[str, ...] = ()

    @property
    def approved(self) -> bool:
        return self.decision.verdict is GateVerdict.APPROVED

    @property
    def escalated(self) -> bool:
        return self.decision.verdict is GateVerdict.ESCALATED


#: How the one question per source reaches a human. Returns the id it was
#: filed under, when the caller's question queue gives one.
AskHuman = Callable[[str], str | None]

#: How the product question about one source is phrased, when the caller has
#: better words for it than :func:`default_question`.
QuestionForSource = Callable[[str], str]


def default_question(source: str) -> str:
    """The one product question asked about ``source`` (COM-148).

    In the language of the product — what the user will see and whether that
    is what was wanted — never about manifests, stands or classes of risk.
    """
    return f"Changes for «{source}» are ready to show to users — release them now?"


@implements("COM-148")
class ReleaseGate:
    """The release gate: automatic below C, evidence-bound at C and above.

    Built on :class:`~src.methodology.gate_verifier.GateVerifier`, which picks
    the release manager apart from the author, keeps the self-review ban and
    records every decision; which evidence a release needs, and what an
    incomplete set does to it, is this class's.


    """

    def __init__(
        self,
        journal: GateDecisionJournal,
        *,
        ask_human: AskHuman | None = None,
        question_for: QuestionForSource | None = None,
        release_manager: RoleIdentity | None = None,
    ) -> None:
        self._journal = journal
        self._ask_human = ask_human
        self._question_for = question_for or default_question
        self._release_manager = release_manager or RELEASE_MANAGER

    @property
    def journal(self) -> GateDecisionJournal:
        return self._journal

    @property
    def release_manager(self) -> RoleIdentity:
        return self._release_manager

    @implements("COM-148", "COM-498", "COM-455")
    def close(
        self,
        *,
        target: str,
        batch: Sequence[str],
        assessment: RiskAssessment,
        author: RoleIdentity,
        evidence: ReleaseEvidence | None = None,
        sources: Sequence[str] = (),
        candidates: Sequence[RoleIdentity] | None = None,
        run_id: str | None = None,
        feature_sources: Mapping[str, FeatureSourceStatus] | None = None,
        no_code_change: Collection[str] = (),
    ) -> ReleaseOutcome:
        """Rule on ``target``'s release gate and return the recorded outcome.

        ``batch`` is every element being released — a tester verdict is
        required for each of them; ``sources`` are the ``SRC-*`` the batch
        answers, one question each when a human is asked at all.

        ``feature_sources`` (COM-498) is checked first, ahead of the risk
        class and of the ordinary evidence: a batch element that came from a
        whole-plan ``feature``-tagged source whose plan is not yet completed
        and verified is refused here, naming the source and the missing plan,
        whatever the risk class says — a risk A/B element from such a source
        is not released on the class alone.




        """
        evidence = evidence or ReleaseEvidence()
        pool = tuple(candidates) if candidates is not None else (self._release_manager,)

        gaps = feature_plan_gaps(batch, feature_sources or {})
        if gaps:
            return ReleaseOutcome(
                decision=self._blocked_feature_plan(
                    target, assessment, author, gaps, run_id
                ),
                missing=gaps,
            )

        if assessment.risk_class in AUTO_RISK_CLASSES:
            # COM-455: incomplete evidence is only noted, never a reason to
            # change the decision type.
            noted = evidence.missing(
                batch=batch, radius=assessment.radius, no_code_change=no_code_change
            )
            return ReleaseOutcome(
                decision=self._auto(target, assessment, author, run_id, noted)
            )

        missing = evidence.missing(
            batch=batch, radius=assessment.radius, no_code_change=no_code_change
        )
        if missing:
            return ReleaseOutcome(
                decision=self._blocked(
                    target, assessment, author, evidence, missing, run_id
                ),
                missing=missing,
            )

        contradictions = evidence.contradictions(batch=batch)
        if contradictions:
            return ReleaseOutcome(
                decision=self._refused(
                    target, assessment, author, evidence, contradictions, run_id
                ),
                contradictions=contradictions,
            )

        if assessment.risk_class is RiskClass.D or assessment.product_visible:
            return self._escalate(
                target=target,
                assessment=assessment,
                author=author,
                evidence=evidence,
                sources=sources,
                run_id=run_id,
            )

        verifier = GateVerifier(
            self._journal,
            invoke=lambda call: self._rule(call, batch=batch, evidence=evidence),
        )
        decision = verifier.verify(
            gate_type=GateType.RELEASE,
            target=target,
            assessment=assessment,
            author=author,
            candidates=pool,
            evidence_refs=evidence.refs(),
            run_id=run_id,
        )
        return ReleaseOutcome(decision=decision)

    # ── the ruling COM-145 runs for us ──

    def _rule(
        self,
        call: VerifierCall,
        *,
        batch: Sequence[str],
        evidence: ReleaseEvidence,
    ) -> VerifierVerdict:
        """The release manager's verdict — the evidence, and nothing else.

        Reached only with a complete, non-contradicting set (:meth:`close`
        checks both before a verifier is ever picked), so the verdict here is
        an ``approved`` that names what it stands on.
        """
        return VerifierVerdict(
            verdict=GateVerdict.APPROVED,
            rationale=(
                f"release manager ({call.verifier.role}) allows the release "
                f"{call.target}: tester verdicts on all elements of the batch "
                f"({len(batch)}), deploy manifest, stand hash, measurements NFR "
                f"({len(evidence.nfr_measurements)}) and change radius "
                f"({call.assessment.radius} elements) are in place and do not contradict "
                "each other"
            ),
            evidence_refs=evidence.refs(),
        )

    # ── the records ──

    def _auto(
        self,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        run_id: str | None,
        missing: tuple[str, ...] = (),
    ) -> GateDecision:
        """The A/B release: closed by the class alone, with ``by=auto``."""
        note = (
            f"; missing evidence (note only): {', '.join(missing)}" if missing else ""
        )
        return self._record(
            GateDecision(
                gate_type=GateType.RELEASE,
                target=target,
                verdict=GateVerdict.APPROVED,
                by=BY_AUTO,
                author_role=author.role,
                verifier_role=None,
                rationale=(
                    f"release {target} closed automatically: risk class "
                    f"{assessment.risk_class.value} needs no verdict "
                    f"of the release manager. {assessment.rationale}{note}"
                ),
                **assessment.as_decision_fields(),
            ),
            run_id=run_id,
            agent=author.role,
        )

    @implements("COM-498")
    def _blocked_feature_plan(
        self,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        gaps: tuple[str, ...],
        run_id: str | None,
    ) -> GateDecision:
        """Refuse a release naming the feature source and its missing plan.

        Never an escalation — the same discipline as :meth:`_blocked`: what
        is missing is a plan, not a human's opinion.


        """
        return self._record(
            GateDecision(
                gate_type=GateType.RELEASE,
                target=target,
                verdict=GateVerdict.BLOCKED,
                by=BY_CONSENSUS_RELEASE_REVIEW,
                author_role=author.role,
                verifier_role=None,
                rationale=(
                    f"release {target} not allowed: elements from a whole-plan "
                    "source with the tag feature are waiting for the executed and "
                    f"verified plan — {', '.join(gaps)}"
                ),
                reason=REASON_FEATURE_PLAN_INCOMPLETE,
                **assessment.as_decision_fields(),
            ),
            run_id=run_id,
            agent=self._release_manager.role,
        )

    def _blocked(
        self,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        evidence: ReleaseEvidence,
        missing: tuple[str, ...],
        run_id: str | None,
    ) -> GateDecision:
        """The release left shut for want of evidence — never an escalation."""
        return self._record(
            GateDecision(
                gate_type=GateType.RELEASE,
                target=target,
                verdict=GateVerdict.BLOCKED,
                by=BY_CONSENSUS_RELEASE_REVIEW,
                author_role=author.role,
                verifier_role=None,
                rationale=(
                    f"release {target} not allowed: the evidence set "
                    f"is incomplete, missing — {', '.join(missing)}. Question "
                    "is not put to a human: the missing items must be gathered, not "
                    "decided for them"
                ),
                evidence_refs=evidence.refs(),
                reason=REASON_EVIDENCE_INCOMPLETE,
                **assessment.as_decision_fields(),
            ),
            run_id=run_id,
            agent=self._release_manager.role,
        )

    def _refused(
        self,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        evidence: ReleaseEvidence,
        contradictions: tuple[str, ...],
        run_id: str | None,
    ) -> GateDecision:
        """The release refused because its own evidence speaks against it."""
        return self._record(
            GateDecision(
                gate_type=GateType.RELEASE,
                target=target,
                verdict=GateVerdict.REJECTED,
                by=BY_CONSENSUS_RELEASE_REVIEW,
                author_role=author.role,
                verifier_role=None,
                rationale=(
                    f"release {target} rejected: the evidence set is complete, "
                    f"but contradicts the release — {', '.join(contradictions)}"
                ),
                evidence_refs=evidence.refs(),
                reason=REASON_EVIDENCE_CONTRADICTS,
                **assessment.as_decision_fields(),
            ),
            run_id=run_id,
            agent=self._release_manager.role,
        )

    def _escalate(
        self,
        *,
        target: str,
        assessment: RiskAssessment,
        author: RoleIdentity,
        evidence: ReleaseEvidence,
        sources: Sequence[str],
        run_id: str | None,
    ) -> ReleaseOutcome:
        """Ask a human one question per source and record the escalation.

        The only two grounds COM-148 allows: class ``D``, and a change a user
        would see. Everything else the release manager settles itself.
        """
        named = (str(source).strip() for source in sources)
        asked = tuple(dict.fromkeys(source for source in named if source))
        questions = tuple(self._question_for(source) for source in asked) or (
            self._question_for(target),
        )
        question_ids = tuple(
            filter(
                None,
                (self._ask_human(question) for question in questions)
                if self._ask_human
                else (),
            )
        )
        why = (
            f"risk class {assessment.risk_class.value}"
            if assessment.risk_class is RiskClass.D
            else "the changes are visible to the user"
        )
        reason = (
            REASON_HUMAN_REVIEW_REQUIRED
            if assessment.risk_class is RiskClass.D
            else REASON_PRODUCT_VISIBLE
        )
        decision = self._record(
            GateDecision(
                gate_type=GateType.RELEASE,
                target=target,
                verdict=GateVerdict.ESCALATED,
                by=BY_CONSENSUS_RELEASE_REVIEW,
                author_role=author.role,
                verifier_role=self._release_manager.role,
                rationale=(
                    f"release {target} escalated to a human: {why}. Set "
                    "of evidence is complete, no questions about it. "
                    f"Questions ({len(questions)}): " + " | ".join(questions)
                ),
                evidence_refs=tuple(
                    dict.fromkeys(
                        (
                            *evidence.refs(),
                            *(f"question:{qid}" for qid in question_ids),
                        )
                    )
                ),
                reason=reason,
                **assessment.as_decision_fields(),
            ),
            run_id=run_id,
            agent=self._release_manager.role,
        )
        return ReleaseOutcome(
            decision=decision, questions=questions, question_ids=question_ids
        )

    def _record(
        self, decision: GateDecision, *, run_id: str | None, agent: str | None
    ) -> GateDecision:
        """Write ``decision`` to the journal and hand it back."""
        self._journal.append(decision, run_id=run_id, agent=agent)
        return decision


@implements("COM-148")
def release_evidence(
    *,
    tester_verdicts: Iterable[TesterVerdict] = (),
    deploy_manifest: str | None = None,
    stand_hash: str | None = None,
    nfr_measurements: Iterable[NfrMeasurement] = (),
) -> ReleaseEvidence:
    """:class:`ReleaseEvidence` from plain iterables — a caller convenience."""
    return ReleaseEvidence(
        tester_verdicts=tuple(tester_verdicts),
        deploy_manifest=deploy_manifest,
        stand_hash=stand_hash,
        nfr_measurements=tuple(nfr_measurements),
    )


__all__ = [
    "AUTO_RISK_CLASSES",
    "EVIDENCE_CHANGE_RADIUS",
    "EVIDENCE_DEPLOY_MANIFEST",
    "EVIDENCE_LIVE_RUN",
    "EVIDENCE_NFR_MEASUREMENTS",
    "EVIDENCE_STAND_HASH",
    "EVIDENCE_TESTER_VERDICTS",
    "REASON_EVIDENCE_CONTRADICTS",
    "REASON_EVIDENCE_INCOMPLETE",
    "REASON_FEATURE_PLAN_INCOMPLETE",
    "REASON_PRODUCT_VISIBLE",
    "RELEASE_MANAGER",
    "RELEASE_MANAGER_ROLE",
    "AskHuman",
    "FeatureSourceStatus",
    "NfrMeasurement",
    "QuestionForSource",
    "ReleaseEvidence",
    "ReleaseGate",
    "ReleaseOutcome",
    "TesterVerdict",
    "default_question",
    "feature_plan_gaps",
    "release_evidence",
]
