"""COM-147: the plan gate — deterministic checks first, the plan reviewer second.

The plan gate closes in two stages, and the first one never asks anybody
anything:

1. **Deterministic checks, without false positives.** Four of them, in the
   order COM-147 names them (:class:`PlanCheck`): the file paths the plan
   names exist; every task complies with the project NFRs in force, *read
   with the direction of the work* — REQ-012's own check
   (:func:`~delivery.wbs_nfr_validator.find_wbs_nfr_violations`) is
   reused rather than re-implemented, because the direction rule is exactly
   what keeps a marker from being a verdict; every acceptance criterion of
   the batch is covered by some task; every task's size is inside the policy
   (FIE-023's ``S``/``M``). A check that cannot tell — no repository root to
   resolve paths against, a task that states no size, a plan that names no
   criteria — reports nothing, which is what "no false positives" means
   here. Any failed check rejects the gate
   (:class:`PlanCheckFailure` names the offending item *and* where in the
   plan it sits), and no verifier is called: the refusal is the checks'
   own, so it is recorded ``by=auto``.
2. **For risk class C/D, the plan reviewer.** A role that is not the plan's
   author — :class:`~src.methodology.gate_verifier.GateVerifier` picks it and
   holds the self-review ban — rules on the three things COM-147 hands it
   (:class:`PlanReviewAspect`): the structure of the WBS, whether the tasks
   match the acceptance criteria and the modules the plan declares, and
   whether the plan invents behaviour the requirements never asked for. Its
   ``approved`` closes the gate with ``by=consensus:plan-review``.

**A/B stop after stage 1** and close ``by=auto``: no reviewer is called and
no human is waited for. **C and D alike go to the reviewer** — waiting for a
human at class D is something COM-145 *permits* a gate to do, not something
it imposes, and the plan gate's own rule is that the plan reviewer rules on
D too (``human_wait=False``); a human is still waited for when the gate is
asked for one explicitly (``requires_human``).

Who may verify whom and how a verdict is recorded stay COM-145's and
ENT-013's; this module holds the plan gate's own two stages and nothing else.


"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from src.extensions.registry import get_extension
from src.methodology.estimate import EstimateSize
from src.methodology.gate_decision import (
    BY_AUTO,
    BY_CONSENSUS_PLAN_REVIEW,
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
from src.methodology.risk_class import RiskAssessment, RiskClass
from src.tracing import implements, implements_module

implements_module("COM-147")


#: The sizes a planned task may have. FIE-023's policy verbatim — ``L`` is
#: absent because a task that large is one to split, not one to plan.
TASK_SIZE_POLICY: frozenset[str] = frozenset(item.value for item in EstimateSize)

#: The risk classes that stop after stage 1 and close ``by=auto``.
AUTO_RISK_CLASSES: frozenset[RiskClass] = frozenset({RiskClass.A, RiskClass.B})

#: The role that rules on a plan it did not write.
PLAN_REVIEWER_ROLE = "plan-reviewer"

#: The reason a gate rejected by stage 1 carries, so a refusal of the
#: deterministic kind is findable in the journal without reading prose.
REASON_PLAN_CHECKS_FAILED = "plan_checks_failed"


class PlanCheck(StrEnum):
    """The deterministic checks of stage 1, in the order they run (COM-147)."""

    #: A file path the plan says it edits does not exist.
    PATH_MISSING = "path_missing"
    #: A task contradicts a project NFR in force (REQ-012, direction-aware).
    NFR_VIOLATION = "nfr_violation"
    #: An acceptance criterion of the batch that no task covers.
    CRITERION_UNCOVERED = "criterion_uncovered"
    #: A task whose size is outside :data:`TASK_SIZE_POLICY`.
    TASK_SIZE_OUT_OF_POLICY = "task_size_out_of_policy"


class PlanReviewAspect(StrEnum):
    """What the plan reviewer rules on at stage 2 (COM-147)."""

    #: The shape of the work breakdown itself.
    WBS_STRUCTURE = "wbs_structure"
    #: Whether the tasks answer the acceptance criteria and the declared modules.
    TASKS_MATCH_CRITERIA_AND_MODULES = "tasks_match_criteria_and_modules"
    #: Behaviour the plan invents, which no requirement asked for.
    INVENTED_BEHAVIOUR = "invented_behaviour"


@implements("COM-147")
class PlanTask(BaseModel):
    """One task of the plan under the gate, as the checks read it.

    ``paths`` are the files the task says it *edits* — those are what the
    existence check is about; ``new_paths`` are the files it says it creates,
    and a file that does not exist yet is the point of creating it, so they
    are never checked. That split is the whole of the path check's freedom
    from false positives.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str
    #: The task's one-line goal and its body — both are read for NFRs, the
    #: same two fields REQ-012 reads (``TASK_TEXT_FIELDS``).
    goal: str = ""
    description: str = ""
    #: The acceptance criteria this task covers (COM-037's ``ac_ref``, one or
    #: more of them).
    ac_refs: tuple[str, ...] = ()
    #: The modules the task declares it touches.
    modules: tuple[str, ...] = ()
    #: Existing files the task edits — checked for existence.
    paths: tuple[str, ...] = ()
    #: Files the task creates — never checked for existence.
    new_paths: tuple[str, ...] = ()
    #: ``S``/``M`` per :data:`TASK_SIZE_POLICY`; empty when none was stated.
    size: str = ""

    @field_validator("task_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    def as_wbs_task(self) -> dict[str, str]:
        """This task in the shape REQ-012's NFR check reads."""
        return {
            "id": self.task_id,
            "goal": self.goal,
            "description": self.description,
        }


@implements("COM-147")
class PlanUnderGate(BaseModel):
    """The plan the gate rules on: its tasks and what they must cover."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str
    tasks: tuple[PlanTask, ...] = ()
    #: The acceptance criteria of the batch the plan is written for; every one
    #: of them must be covered by a task.
    criteria: tuple[str, ...] = ()
    #: The modules the plan declares it touches, for the reviewer to weigh the
    #: tasks against.
    modules: tuple[str, ...] = ()

    @field_validator("plan_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


@implements("COM-147")
class PlanCheckFailure(BaseModel):
    """One failed deterministic check: the item, and its place in the plan.

    COM-147 asks a rejection to name «a specific item and place in the plan», so
    both halves are fields rather than prose: ``item`` is the path, the NFR
    id, the criterion id or the size that failed, and ``location`` is where in
    the plan it was read from (``tasks[2]:T-3.paths[0]``).


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    check: PlanCheck
    item: str
    location: str
    detail: str
    #: The task the failure belongs to; ``None`` for a plan-wide one.
    task_id: str | None = None

    def as_line(self) -> str:
        """This failure as one line of the rejection's grounds."""
        return f"[{self.check.value}] {self.location}: {self.detail}"


@implements("COM-147")
class PlanReviewFinding(BaseModel):
    """One thing the plan reviewer objected to (COM-147)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspect: PlanReviewAspect
    detail: str
    #: The task it is about; ``None`` when it is about the plan as a whole.
    task_id: str | None = None

    @field_validator("detail")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


@implements("COM-147")
class PlanReviewRequest(BaseModel):
    """What the plan reviewer is handed at stage 2.

    The deterministic checks have already passed by then, and
    :attr:`checks_passed` says so: the reviewer spends its reading on the
    three things no check can decide, not on the four that already did.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: PlanUnderGate
    author: RoleIdentity
    reviewer: RoleIdentity
    assessment: RiskAssessment
    checks_passed: tuple[PlanCheck, ...] = ()
    aspects: tuple[PlanReviewAspect, ...] = tuple(PlanReviewAspect)
    evidence_refs: tuple[str, ...] = ()


@implements("COM-147")
class PlanReviewOpinion(BaseModel):
    """The plan reviewer's verdict — the second stage's whole answer.

    A ``rejected`` names what it objected on and a ``approved`` names
    nothing: a rejection with no finding would not tell the planner what to
    fix, and an approval with one would not be an approval.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str
    verdict: GateVerdict
    rationale: str
    findings: tuple[PlanReviewFinding, ...] = ()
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
    def _ruling_only(cls, value: GateVerdict) -> GateVerdict:
        if value not in (GateVerdict.APPROVED, GateVerdict.REJECTED):
            raise ValueError(
                f"the plan reviewer rules approved/rejected, not {value.value!r}: "
                "blocked and escalated are the gate's own decisions"
            )
        return value

    @model_validator(mode="after")
    def _findings_match_the_verdict(self) -> PlanReviewOpinion:
        if self.verdict is GateVerdict.REJECTED and not self.findings:
            raise ValueError(
                "a rejected plan names what it was rejected on: no finding was given"
            )
        if self.verdict is GateVerdict.APPROVED and self.findings:
            raise ValueError(
                f"an approved plan carries no findings: {len(self.findings)} were given"
            )
        return self


@implements("COM-147")
class PlanOutcome(BaseModel):
    """How one plan gate ended: the decision, and which stage decided it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: GateDecision
    #: The deterministic checks that failed, in the order they ran — empty
    #: when stage 1 passed.
    failures: tuple[PlanCheckFailure, ...] = ()
    #: The plan reviewer's verdict, when stage 2 ran.
    review: PlanReviewOpinion | None = None

    @property
    def stage(self) -> int:
        """Which stage produced the decision: ``1`` or ``2``."""
        return 2 if self.review is not None else 1

    @property
    def approved(self) -> bool:
        return self.decision.verdict is GateVerdict.APPROVED


#: How the plan reviewer is actually called. Synchronous and automatic, like
#: COM-145's own invoker: the plan gate waits for no human.
PlanReviewer = Callable[[PlanReviewRequest], PlanReviewOpinion]


def _path_failures(
    plan: PlanUnderGate, *, repo_root: str | Path | None
) -> list[PlanCheckFailure]:
    """Paths the plan says it edits that are not there (COM-147).

    Reports nothing at all when there is no root to resolve against: a path
    that cannot be looked up is not a path that is missing.
    """
    if repo_root is None:
        return []
    root = Path(repo_root)
    failures: list[PlanCheckFailure] = []
    for index, task in enumerate(plan.tasks):
        for position, raw in enumerate(task.paths):
            path = str(raw).strip()
            if not path:
                continue
            candidate = Path(path)
            resolved = candidate if candidate.is_absolute() else root / candidate
            if resolved.exists():
                continue
            failures.append(
                PlanCheckFailure(
                    check=PlanCheck.PATH_MISSING,
                    item=path,
                    location=f"tasks[{index}]:{task.task_id}.paths[{position}]",
                    task_id=task.task_id,
                    detail=(
                        f"the task changes a file {path}, that is not in the repository "
                        f"({root}); the file the task creates is declared in "
                        "new_paths"
                    ),
                )
            )
    return failures


def _nfr_failures(
    plan: PlanUnderGate, *, constraints: Sequence[Any]
) -> list[PlanCheckFailure]:
    """Tasks contradicting an NFR in force, read with the direction of the work.

    REQ-012's own check does the reading: a marker is a violation only in a
    clause that also preserves compatibility, and removal work is the NFR
    being carried out rather than broken — which is the direction rule
    COM-147 asks this stage to honour.
    """
    if not constraints:
        return []
    by_id = {task.task_id: (index, task) for index, task in enumerate(plan.tasks)}
    failures: list[PlanCheckFailure] = []
    # The NFR reading lives in the delivery plugin; without it nothing is flagged.
    violations = get_extension("delivery").find_wbs_nfr_violations(
        [task.as_wbs_task() for task in plan.tasks], constraints
    )
    for violation in violations or ():
        index, task = by_id[violation.task_id]
        failures.append(
            PlanCheckFailure(
                check=PlanCheck.NFR_VIOLATION,
                item=violation.nfr_id,
                location=f"tasks[{index}]:{task.task_id}.{violation.field}",
                task_id=task.task_id,
                detail=(
                    f"the task contradicts {violation.nfr_id}: «{violation.marker}» "
                    f"in the preservation context («{violation.context}») — "
                    f"{violation.context_text.strip()}"
                ),
            )
        )
    return failures


def _coverage_failures(plan: PlanUnderGate) -> list[PlanCheckFailure]:
    """Acceptance criteria of the batch that no task of the plan covers."""
    covered = {
        str(ref).strip()
        for task in plan.tasks
        for ref in task.ac_refs
        if str(ref).strip()
    }
    failures: list[PlanCheckFailure] = []
    for index, raw in enumerate(plan.criteria):
        criterion = str(raw).strip()
        if not criterion or criterion in covered:
            continue
        failures.append(
            PlanCheckFailure(
                check=PlanCheck.CRITERION_UNCOVERED,
                item=criterion,
                location=f"criteria[{index}]",
                detail=(
                    f"acceptance criterion {criterion} is not covered by any task "
                    f"of the plan ({len(plan.tasks)} tasks)"
                ),
            )
        )
    return failures


def _size_failures(plan: PlanUnderGate) -> list[PlanCheckFailure]:
    """Tasks whose stated size is outside the policy.

    A task that states no size is left alone: an absent estimate is COM-159's
    refusal, not a size out of policy.
    """
    allowed = ", ".join(sorted(TASK_SIZE_POLICY))
    failures: list[PlanCheckFailure] = []
    for index, task in enumerate(plan.tasks):
        size = task.size.strip().upper()
        if not size or size in TASK_SIZE_POLICY:
            continue
        failures.append(
            PlanCheckFailure(
                check=PlanCheck.TASK_SIZE_OUT_OF_POLICY,
                item=size,
                location=f"tasks[{index}]:{task.task_id}.size",
                task_id=task.task_id,
                detail=(
                    f"task size «{size}» outside the policy (allowed: {allowed}); "
                    "the task must be split"
                ),
            )
        )
    return failures


@implements("COM-147")
def run_deterministic_checks(
    plan: PlanUnderGate,
    *,
    constraints: Iterable[Any] = (),
    repo_root: str | Path | None = None,
) -> tuple[PlanCheckFailure, ...]:
    """Stage 1 of the plan gate: the four checks, in COM-147's order.

    Pure and deterministic — no model is asked anything, the same plan and
    the same repository always give the same answer. Every failure of every
    check is reported, so the planner fixes the plan in one pass rather than
    one rejection at a time.


    """
    active = list(constraints)
    return (
        *_path_failures(plan, repo_root=repo_root),
        *_nfr_failures(plan, constraints=active),
        *_coverage_failures(plan),
        *_size_failures(plan),
    )


@implements("COM-147")
class PlanGate:
    """The plan gate: the deterministic checks, then — for C/D — the reviewer.

    Built on :class:`~src.methodology.gate_verifier.GateVerifier`, which picks
    the reviewer apart from the plan's author, keeps the self-review ban and
    records every decision; the two stages themselves are this class's.


    """

    def __init__(
        self,
        journal: GateDecisionJournal,
        *,
        review: PlanReviewer,
        repo_root: str | Path | None = None,
        constraints: Iterable[Any] = (),
    ) -> None:
        self._journal = journal
        self._review = review
        self._repo_root = repo_root
        self._constraints = tuple(constraints)

    @property
    def journal(self) -> GateDecisionJournal:
        return self._journal

    @implements("COM-147", "COM-455")
    def close(
        self,
        *,
        plan: PlanUnderGate,
        assessment: RiskAssessment,
        author: RoleIdentity,
        candidates: Sequence[RoleIdentity] = (),
        constraints: Iterable[Any] | None = None,
        repo_root: str | Path | None = None,
        evidence_refs: Iterable[str] = (),
        requires_human: bool = False,
        missing_evidence: Iterable[str] = (),
        run_id: str | None = None,
    ) -> PlanOutcome:
        """Rule on ``plan``'s gate and return the recorded outcome.

        The decision type comes from the policy table and ``requires_human``
        (COM-038 plan origin) only; ``missing_evidence`` is noted in the
        journal and never changes it.



        """
        missing = tuple(missing_evidence)
        evidence = tuple(evidence_refs)
        failures = run_deterministic_checks(
            plan,
            constraints=(
                self._constraints if constraints is None else tuple(constraints)
            ),
            repo_root=self._repo_root if repo_root is None else repo_root,
        )
        if failures:
            return PlanOutcome(
                decision=self._record(
                    self._rejection(
                        plan=plan,
                        assessment=assessment,
                        author=author,
                        failures=failures,
                        evidence=evidence,
                    ),
                    run_id=run_id,
                    agent=author.role,
                ),
                failures=failures,
            )

        if assessment.risk_class in AUTO_RISK_CLASSES and not requires_human:
            return PlanOutcome(
                decision=self._record(
                    self._auto_approval(
                        plan=plan,
                        assessment=assessment,
                        author=author,
                        evidence=evidence,
                        missing=missing,
                    ),
                    run_id=run_id,
                    agent=author.role,
                )
            )

        opinion: list[PlanReviewOpinion] = []
        verifier = GateVerifier(
            self._journal,
            invoke=lambda call: self._reviewed(call, plan=plan, into=opinion),
        )
        decision = verifier.verify(
            gate_type=GateType.PLAN,
            target=plan.plan_id,
            assessment=assessment,
            author=author,
            candidates=candidates,
            evidence_refs=evidence,
            requires_human=requires_human,
            # COM-147's own rule: the plan reviewer rules on class D as well,
            # so the wait COM-145 permits at D is not taken here.
            human_wait=False,
            run_id=run_id,
        )
        return PlanOutcome(decision=decision, review=opinion[0] if opinion else None)

    # ── stage 1: the checks decide alone ──

    def _rejection(
        self,
        *,
        plan: PlanUnderGate,
        assessment: RiskAssessment,
        author: RoleIdentity,
        failures: tuple[PlanCheckFailure, ...],
        evidence: tuple[str, ...],
    ) -> GateDecision:
        """The ``rejected`` a failed deterministic check produces.

        ``by=auto`` and no verifier: the refusal is the checks' own, and no
        role was asked for it. Every failure is named in the grounds with the
        place in the plan it was read from, which is what COM-147 asks a
        rejection to carry.
        """
        lines = "; ".join(failure.as_line() for failure in failures)
        return GateDecision(
            gate_type=GateType.PLAN,
            target=plan.plan_id,
            verdict=GateVerdict.REJECTED,
            by=BY_AUTO,
            author_role=author.role,
            verifier_role=None,
            rationale=(
                f"gate plan for {plan.plan_id} rejected by the deterministic "
                f"checks ({len(failures)}): {lines}"
            ),
            evidence_refs=evidence,
            reason=REASON_PLAN_CHECKS_FAILED,
            **assessment.as_decision_fields(),
        )

    def _auto_approval(
        self,
        *,
        plan: PlanUnderGate,
        assessment: RiskAssessment,
        author: RoleIdentity,
        evidence: tuple[str, ...],
        missing: tuple[str, ...] = (),
    ) -> GateDecision:
        """The ``approved`` an A/B plan gets from stage 1 alone."""
        note = (
            f"; missing evidence (note only): {', '.join(missing)}" if missing else ""
        )
        checks = ", ".join(check.value for check in PlanCheck)
        return GateDecision(
            gate_type=GateType.PLAN,
            target=plan.plan_id,
            verdict=GateVerdict.APPROVED,
            by=BY_AUTO,
            author_role=author.role,
            verifier_role=None,
            rationale=(
                f"gate plan for {plan.plan_id} closed at rung 1: risk class "
                f"{assessment.risk_class.value} — deterministic checks "
                f"({checks}) passed, no plan reviewer needed{note}"
            ),
            evidence_refs=evidence,
            **assessment.as_decision_fields(),
        )

    # ── stage 2: the consensus call COM-145 runs for us ──

    def _reviewed(
        self,
        call: VerifierCall,
        *,
        plan: PlanUnderGate,
        into: list[PlanReviewOpinion],
    ) -> VerifierVerdict:
        """The plan reviewer's verdict, as COM-145's invoker sees it."""
        reviewer = call.verifier
        opinion = self._review(
            PlanReviewRequest(
                plan=plan,
                author=call.author,
                reviewer=reviewer,
                assessment=call.assessment,
                checks_passed=tuple(PlanCheck),
                evidence_refs=call.evidence_refs,
            )
        )
        if opinion.role != reviewer.role:
            raise ValueError(
                f"the plan reviewer asked was {reviewer.role!r}, but the "
                f"verdict came back from {opinion.role!r}"
            )
        into.append(opinion)
        if opinion.verdict is GateVerdict.APPROVED:
            grounds = (
                f"plan reviewer ({reviewer.role}) confirmed the structure WBS, "
                f"tasks match the acceptance criteria and modules and there is no "
                f"invented behaviour in {plan.plan_id}. {opinion.rationale}"
            )
        else:
            objections = "; ".join(
                f"[{finding.aspect.value}]"
                + (f" {finding.task_id}:" if finding.task_id else "")
                + f" {finding.detail}"
                for finding in opinion.findings
            )
            grounds = (
                f"plan reviewer ({reviewer.role}) rejected {plan.plan_id}: "
                f"{objections}. {opinion.rationale}"
            )
        return VerifierVerdict(
            verdict=opinion.verdict,
            rationale=grounds,
            evidence_refs=opinion.evidence_refs,
        )

    def _record(
        self, decision: GateDecision, *, run_id: str | None, agent: str | None
    ) -> GateDecision:
        self._journal.append(decision, run_id=run_id, agent=agent)
        return decision


__all__ = [
    "AUTO_RISK_CLASSES",
    "BY_CONSENSUS_PLAN_REVIEW",
    "PLAN_REVIEWER_ROLE",
    "REASON_PLAN_CHECKS_FAILED",
    "TASK_SIZE_POLICY",
    "PlanCheck",
    "PlanCheckFailure",
    "PlanGate",
    "PlanOutcome",
    "PlanReviewAspect",
    "PlanReviewFinding",
    "PlanReviewOpinion",
    "PlanReviewRequest",
    "PlanReviewer",
    "PlanTask",
    "PlanUnderGate",
    "run_deterministic_checks",
]
