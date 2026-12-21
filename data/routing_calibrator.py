"""The routing-policy calibrator core: what a ladder costs, and which one to run.

A *ladder* is the escalation sequence a class of tasks is allowed to walk —
``sonnet/medium`` first, then ``opus/medium``, then ``opus/high``. Its price
is not the sum of its rungs: the second rung only runs when the first one
failed, so the cost of a ladder is a cascade,

    E = c1 + (1−p1)·(c2 + (1−p2)·(c3 + …)) + v·attempts_expected + rework_cost

where ``ci`` is what rung *i* costs when it runs, ``pi`` its probability of
succeeding in this class, ``v`` the price of one extra attempt and
``rework_cost`` what the class historically spends on fixing what came back.
The ladder succeeds when any rung does, so ``P(success) = 1 − Π(1−pi)``.

Every ``pi`` is estimated from :class:`~data.task_record.TaskRecord` — from
the **confirmed** outcomes only, the ones a tester actually graded — and is
beta/additive smoothed towards a class prior. Smoothing is not cosmetic here:
a rung with one observation would otherwise come out at ``p=0`` or ``p=1``,
and a rung the calibrator believes is certain is a rung it never revises. The
smoothed value is therefore *strictly* inside ``(0, 1)`` by construction, for
every possible input (:func:`smoothed_success_probability`).

Selection is: among the ladders the classifier allows this class, take the
cheapest by ``E`` **of those whose ``P(success)`` clears the class threshold**.
If none clears it the choice falls back to the ladder with the highest
``P(success)`` — the best available, not the cheapest — and that is recorded
as a **degraded** choice rather than passed off as a normal one.

Aggregates and the selection are recomputed once every ``N`` completed tasks
(:class:`RoutingCalibrator`, ``N`` configurable). Between recomputes the
active policy version is served unchanged, so a task started at any moment
can be explained by exactly one published policy.

Nothing here reads a clock, calls a model or writes a file: the calibrator is
a pure function of the records it is given plus the seed it carries, so the
same history replays to the same policy, byte for byte. Journal records it
wants written are *returned* (:class:`RoutingJournalRecord`) rather than
emitted, which is what keeps that true.

The same recompute also revises the thresholds of the pre-start difficulty
estimate (COM-337). They are not a second learner: they are numbers of the
versioned policy (:mod:`data.difficulty_policy`), recomputed here from the
outcomes of completed attempts by the same rule as everything else — a band
keeps the scores whose confirmed attempts actually succeeded at its
``success_floor``, a score with fewer than ``min_outcomes`` confirmed attempts
moves nothing, and a revision travels inside the candidate
:class:`RoutingPolicy` so the acceptance rule in force (COM-099) decides it and
a rollback restores it in one operation. Until a candidate is accepted the
thresholds already in force stay in force.

@implements MOD-019
@implements COM-097
@implements COM-340
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from itertools import combinations
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from data.difficulty_policy import DifficultyPolicy
from data.run_metrics import is_passing_verdict
from data.task_class import class_key
from data.task_record import UNKNOWN, Arm, TaskRecord
from src.tracing import implements

#: Journal kinds the calibrator asks for. ``routing/updated`` carries an
#: accepted or rolled-back policy version, ``routing/rejected`` a candidate
#: that failed its acceptance test, ``routing/degraded`` a class no allowed
#: ladder could serve at its threshold, ``routing/blocked`` an attempt a
#: safety invariant stopped (REQ-019).
ROUTING_UPDATED = "routing/updated"
ROUTING_REJECTED = "routing/rejected"
ROUTING_DEGRADED = "routing/degraded"
ROUTING_BLOCKED = "routing/blocked"

#: Weight of the class prior in the beta/additive smoothing, in pseudo-
#: observations. Two is deliberately small: it keeps a one-observation rung
#: away from 0 and 1 without drowning a rung that has real evidence.
DEFAULT_PRIOR_STRENGTH = 2.0

#: The prior probability a rung succeeds, used when the class has no better
#: estimate of its own. Strictly inside (0, 1), like everything downstream.
DEFAULT_CLASS_PRIOR = 0.5

#: ``P(success)`` a ladder must reach before it is eligible on cost.
DEFAULT_SUCCESS_THRESHOLD = 0.8

#: Completed tasks between two recomputes of the aggregates and the policy.
DEFAULT_RECOMPUTE_EVERY = 25

#: How far a smoothed probability is held away from the open interval's ends
#: when a caller hands in a degenerate prior (0.0 or 1.0).
_EPSILON = 1e-9

__all__ = [
    "DEFAULT_CLASS_PRIOR",
    "DEFAULT_PRIOR_STRENGTH",
    "DEFAULT_RECOMPUTE_EVERY",
    "DEFAULT_SUCCESS_THRESHOLD",
    "ROUTING_BLOCKED",
    "ROUTING_DEGRADED",
    "ROUTING_REJECTED",
    "ROUTING_UPDATED",
    "ClassAggregates",
    "ClassPolicy",
    "DifficultyCalibration",
    "Ladder",
    "LadderChoice",
    "LadderEvaluation",
    "RoutingCalibrator",
    "RoutingJournalRecord",
    "RoutingPolicy",
    "ScoreOutcomes",
    "Step",
    "StepStats",
    "aggregate_class",
    "aggregate_classes",
    "difficulty_outcomes",
    "form_candidate_ladders",
    "is_confirmed",
    "is_success",
    "ladder_expected_cost",
    "ladder_success_probability",
    "optimize_ladder_points",
    "recalibrate_difficulty",
    "record_class_key",
    "select_ladder",
    "smoothed_success_probability",
    "step_key",
]


# ── what the calibrator is given ──


class Step(BaseModel):
    """One rung of a ladder: what it is, what it costs, how strong it is.

    ``strength`` orders the rungs by capability rather than by price — the
    cold-start heuristic of COM-100 picks the *strongest* allowed rung for a
    risky class, and "strongest" is not derivable from cost alone.
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    cost_usd: float = Field(ge=0.0)
    strength: int = 0


class Ladder(BaseModel):
    """An escalation sequence allowed for a class, cheapest rung first."""

    model_config = ConfigDict(extra="forbid")

    key: str
    steps: list[Step] = Field(min_length=1)

    @property
    def step_keys(self) -> list[str]:
        return [step.key for step in self.steps]


class RoutingJournalRecord(BaseModel):
    """A journal entry the calibrator wants written, with its numbers.

    Returned rather than emitted: the calibrator stays a pure function, and
    the caller owns the journal. The payload is plain JSON so it can be used
    as a :class:`~src.journal.models.JournalEvent` payload unchanged.
    """

    model_config = ConfigDict(extra="forbid")

    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)


# ── the aggregates the estimates are read off ──


class StepStats(BaseModel):
    """Confirmed outcomes of one rung in one class.

    ``trials`` counts the attempts that reached verification; ``successes``
    those the tester confirmed. An attempt still running, or one nobody
    graded, is in neither: an ungraded attempt is not a failure.
    """

    model_config = ConfigDict(extra="forbid")

    successes: int = 0
    trials: int = 0
    cost_usd_total: float = 0.0
    cost_attempts: int = 0

    @property
    def mean_cost_usd(self) -> float | None:
        """What this rung cost on average, or ``None`` if nobody measured it."""

        if self.cost_attempts == 0:
            return None
        return self.cost_usd_total / self.cost_attempts


class ClassAggregates(BaseModel):
    """Everything the ladder maths needs about one class.

    ``confirmed_outcomes`` is the count the cold-start threshold N is read
    against (COM-100), and ``prior`` is the class's own success rate — the
    value thin rungs are smoothed towards.
    """

    model_config = ConfigDict(extra="forbid")

    class_key: str
    risk: str = UNKNOWN
    confirmed_outcomes: int = 0
    by_step: dict[str, StepStats] = Field(default_factory=dict)
    prior: float = DEFAULT_CLASS_PRIOR
    #: Price of one extra attempt — the ``v`` of the cascade.
    attempt_cost_usd: float = 0.0
    attempts_expected: float = 0.0
    rework_cost_usd: float = 0.0

    def stats(self, step: str) -> StepStats:
        """The rung's statistics, empty rather than missing when it never ran."""

        return self.by_step.get(step, StepStats())


# ── what the calibrator produces ──


class LadderEvaluation(BaseModel):
    """One ladder priced and scored for one class."""

    model_config = ConfigDict(extra="forbid")

    ladder_key: str
    step_keys: list[str] = Field(default_factory=list)
    step_costs: list[float] = Field(default_factory=list)
    step_probabilities: list[float] = Field(default_factory=list)
    expected_cost: float = 0.0
    success_probability: float = 0.0
    meets_threshold: bool = False


class LadderChoice(BaseModel):
    """The ladder picked for a class, and why.

    ``degraded`` means no allowed ladder reached the class threshold and the
    choice is the best ``P(success)`` available instead of the cheapest
    eligible one. It is a recorded fact, not a detail: ``journal`` then
    carries the ``routing/degraded`` entry with the numbers behind it.
    """

    model_config = ConfigDict(extra="forbid")

    class_key: str
    ladder_key: str
    threshold: float
    degraded: bool = False
    evaluations: list[LadderEvaluation] = Field(default_factory=list)
    journal: list[RoutingJournalRecord] = Field(default_factory=list)

    @property
    def chosen(self) -> LadderEvaluation:
        """The evaluation of the ladder that was picked."""

        for evaluation in self.evaluations:
            if evaluation.ladder_key == self.ladder_key:
                return evaluation
        raise KeyError(self.ladder_key)


class ClassPolicy(BaseModel):
    """The active routing decision for one class."""

    model_config = ConfigDict(extra="forbid")

    class_key: str
    ladder_key: str
    step_keys: list[str] = Field(default_factory=list)
    expected_cost: float = 0.0
    success_probability: float = 0.0
    threshold: float = DEFAULT_SUCCESS_THRESHOLD
    degraded: bool = False
    cold_start: bool = False

    @property
    def first_step(self) -> str:
        """The greedy first rung — the one the minimal-E ladder starts on."""

        return self.step_keys[0]


class ScoreOutcomes(BaseModel):
    """How the attempts that started at one difficulty score actually ended.

    The input aggregate of a difficulty-threshold revision: confirmed first
    attempts at that score, and how many of them succeeded. It travels inside
    the policy version, so the numbers a boundary was moved on are read off the
    version rather than recomputed from a history that has moved on since.

    @implements COM-340
    """

    model_config = ConfigDict(extra="forbid")

    score: int
    confirmed: int = 0
    successes: int = 0

    @property
    def success_rate(self) -> float | None:
        """The observed share of successes, or ``None`` with nothing confirmed."""

        return self.successes / self.confirmed if self.confirmed else None


class RoutingPolicy(BaseModel):
    """One version of the whole policy, with the aggregates it was computed from.

    Carrying the aggregates inside the version is what makes a version
    reproducible: the numbers behind a past decision are read off the
    version, not recomputed from a history that has moved on since.

    ``difficulty`` is the revision of the pre-start difficulty thresholds this
    version carries, and ``difficulty_outcomes`` the aggregates it was computed
    from (COM-340). They ride along with the rest of the policy on purpose: the
    acceptance rule and the rollback that already govern a version then govern
    the thresholds too, with no second mechanism to keep in step.
    """

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    seed: int = 0
    confirmed_outcomes: int = 0
    classes: dict[str, ClassPolicy] = Field(default_factory=dict)
    aggregates: dict[str, ClassAggregates] = Field(default_factory=dict)
    difficulty: DifficultyPolicy | None = None
    difficulty_outcomes: dict[str, ScoreOutcomes] = Field(default_factory=dict)

    def for_class(self, key: str) -> ClassPolicy | None:
        return self.classes.get(key)


# ── reading the records ──


def is_confirmed(record: TaskRecord) -> bool:
    """Whether the attempt reached verification and so may move statistics.

    "Confirmed" is about the *outcome being established*, not about it being
    a success: a graded failure teaches the calibrator as much as a graded
    pass. An attempt nobody verified teaches it nothing and is skipped —
    which is the rule COM-098's posteriors are updated under too.
    """

    return record.verify is not None


@implements("COM-092")
def is_success(record: TaskRecord) -> bool:
    """Whether verification confirmed the attempt."""

    return record.verify is not None and is_passing_verdict(record.verify.verdict)


def step_key(arm: Arm | None) -> str | None:
    """The rung an arm ran on — ``"opus/high"`` — or ``None`` without an arm."""

    if arm is None:
        return None
    return f"{arm.model}/{arm.effort or UNKNOWN}"


def record_class_key(record: TaskRecord) -> str:
    """The class key frozen on a record (COM-090)."""

    return class_key(record.role, record.task_class)


# ── the maths ──


def smoothed_success_probability(
    successes: float,
    trials: float,
    *,
    prior: float = DEFAULT_CLASS_PRIOR,
    strength: float = DEFAULT_PRIOR_STRENGTH,
) -> float:
    """Beta/additive-smoothed ``p``, strictly inside ``(0, 1)``.

    ``p = (successes + strength·prior) / (trials + strength)``. With
    ``strength > 0`` and a prior held inside the open interval, the result
    cannot reach either end however the observations fall: a rung that won
    every one of its three attempts lands below 1, a rung that lost all of
    them lands above 0, and both stay revisable.
    """

    if strength <= 0.0:
        raise ValueError("strength must be positive for the result to stay in (0, 1)")
    if trials < 0 or successes < 0 or successes > trials:
        raise ValueError(f"impossible counts: {successes} successes of {trials} trials")

    bounded_prior = min(max(prior, _EPSILON), 1.0 - _EPSILON)
    value = (successes + strength * bounded_prior) / (trials + strength)
    # Floating point can still round the quotient onto an end for extreme
    # inputs; the open interval is a contract, so it is enforced and not
    # merely intended.
    return min(max(value, _EPSILON), 1.0 - _EPSILON)


def ladder_expected_cost(
    step_costs: Sequence[float],
    step_probabilities: Sequence[float],
    *,
    attempt_cost_usd: float = 0.0,
    attempts_expected: float = 0.0,
    rework_cost_usd: float = 0.0,
) -> float:
    """The cascade ``E`` of one ladder.

    ``E = c1 + (1−p1)·(c2 + (1−p2)·(c3 + …)) + v·attempts_expected + rework``.
    The cascade is folded from the last rung back, which is the same
    expression written the way it is evaluated: each rung's cost is only
    reached when everything before it failed.
    """

    if len(step_costs) != len(step_probabilities):
        raise ValueError("a ladder needs one probability per rung")
    if not step_costs:
        raise ValueError("a ladder has at least one rung")

    tail = 0.0
    for cost, probability in zip(
        reversed(step_costs), reversed(step_probabilities), strict=True
    ):
        tail = cost + (1.0 - probability) * tail
    return tail + attempt_cost_usd * attempts_expected + rework_cost_usd


def ladder_success_probability(step_probabilities: Iterable[float]) -> float:
    """``P(success) = 1 − Π(1−pi)`` — the ladder works if any rung does."""

    failure = 1.0
    for probability in step_probabilities:
        failure *= 1.0 - probability
    return 1.0 - failure


def evaluate_ladder(
    ladder: Ladder,
    aggregates: ClassAggregates,
    *,
    threshold: float = DEFAULT_SUCCESS_THRESHOLD,
    prior_strength: float = DEFAULT_PRIOR_STRENGTH,
) -> LadderEvaluation:
    """Price and score one ladder against one class's aggregates.

    A rung's cost is what it measured in this class when anything measured
    it, and its declared price otherwise — a rung nobody has costed is not a
    free rung.
    """

    costs: list[float] = []
    probabilities: list[float] = []
    for step in ladder.steps:
        stats = aggregates.stats(step.key)
        measured = stats.mean_cost_usd
        costs.append(step.cost_usd if measured is None else measured)
        probabilities.append(
            smoothed_success_probability(
                stats.successes,
                stats.trials,
                prior=aggregates.prior,
                strength=prior_strength,
            )
        )

    expected_cost = ladder_expected_cost(
        costs,
        probabilities,
        attempt_cost_usd=aggregates.attempt_cost_usd,
        attempts_expected=aggregates.attempts_expected,
        rework_cost_usd=aggregates.rework_cost_usd,
    )
    success = ladder_success_probability(probabilities)
    return LadderEvaluation(
        ladder_key=ladder.key,
        step_keys=ladder.step_keys,
        step_costs=costs,
        step_probabilities=probabilities,
        expected_cost=expected_cost,
        success_probability=success,
        meets_threshold=success >= threshold,
    )


def select_ladder(
    ladders: Sequence[Ladder],
    aggregates: ClassAggregates,
    *,
    threshold: float = DEFAULT_SUCCESS_THRESHOLD,
    prior_strength: float = DEFAULT_PRIOR_STRENGTH,
) -> LadderChoice:
    """The minimal-``E`` ladder that clears the threshold, or a degraded choice.

    ``ladders`` is already the set the classifier allows this class — the
    calibrator never widens it. Ties break on the ladder key so the choice is
    a function of the inputs and not of the order they arrived in.
    """

    if not ladders:
        raise ValueError("no ladder is allowed for this class")

    evaluations = sorted(
        (
            evaluate_ladder(
                ladder, aggregates, threshold=threshold, prior_strength=prior_strength
            )
            for ladder in ladders
        ),
        key=lambda evaluation: evaluation.ladder_key,
    )

    eligible = [evaluation for evaluation in evaluations if evaluation.meets_threshold]
    if eligible:
        chosen = min(eligible, key=lambda e: (e.expected_cost, e.ladder_key))
        return LadderChoice(
            class_key=aggregates.class_key,
            ladder_key=chosen.ladder_key,
            threshold=threshold,
            degraded=False,
            evaluations=evaluations,
        )

    # Nothing the class is allowed to run is good enough. The task still has
    # to be routed, so the best chance wins over the best price — and the
    # gap is journalled rather than absorbed.
    chosen = max(evaluations, key=lambda e: (e.success_probability, -e.expected_cost))
    degraded_record = RoutingJournalRecord(
        kind=ROUTING_DEGRADED,
        payload={
            "class_key": aggregates.class_key,
            "threshold": threshold,
            "ladder_key": chosen.ladder_key,
            "success_probability": chosen.success_probability,
            "expected_cost": chosen.expected_cost,
            "confirmed_outcomes": aggregates.confirmed_outcomes,
            "candidates": [
                {
                    "ladder_key": e.ladder_key,
                    "success_probability": e.success_probability,
                    "expected_cost": e.expected_cost,
                }
                for e in evaluations
            ],
        },
    )
    return LadderChoice(
        class_key=aggregates.class_key,
        ladder_key=chosen.ladder_key,
        threshold=threshold,
        degraded=True,
        evaluations=evaluations,
        journal=[degraded_record],
    )


def form_candidate_ladders(
    steps: Sequence[Step], *, max_length: int = 4
) -> list[Ladder]:
    """Build every non-empty order-preserving sub-ladder from candidate ``steps``.

    Deduplicates ``steps`` by ``step.key`` (keeping first occurrence) so the
    selector can drop low-ROI intermediate or failing starting rungs cleanly.
    """
    if not steps:
        raise ValueError("steps must not be empty")
    if max_length < 1:
        raise ValueError(f"max_length must be >= 1, got {max_length}")

    unique: list[Step] = []
    seen_keys: set[str] = set()
    for step in steps:
        if step.key not in seen_keys:
            seen_keys.add(step.key)
            unique.append(step)

    limit = min(max_length, len(unique))
    return [
        Ladder(key=" -> ".join(s.key for s in combo), steps=list(combo))
        for k in range(1, limit + 1)
        for combo in combinations(unique, k)
    ]


def optimize_ladder_points(
    steps: Sequence[Step],
    aggregates: ClassAggregates,
    *,
    max_length: int = 4,
    threshold: float = DEFAULT_SUCCESS_THRESHOLD,
    prior_strength: float = DEFAULT_PRIOR_STRENGTH,
) -> LadderChoice:
    """Pick the minimum-expected-cost subset of ``steps`` meeting ``threshold``."""
    candidates = form_candidate_ladders(steps, max_length=max_length)
    return select_ladder(
        candidates,
        aggregates,
        threshold=threshold,
        prior_strength=prior_strength,
    )


# ── aggregation ──


def aggregate_class(
    records: Iterable[TaskRecord],
    *,
    key: str,
    attempt_cost_usd: float = 0.0,
) -> ClassAggregates:
    """Fold the confirmed records of one class into its aggregates.

    Only confirmed outcomes count (:func:`is_confirmed`). ``prior`` is the
    class's own confirmed success rate, which is what makes the smoothing of
    a thin rung borrow from the class it belongs to rather than from nowhere.
    """

    by_step: dict[str, StepStats] = {}
    confirmed = 0
    successes = 0
    risk = UNKNOWN
    attempts_by_task: dict[str, int] = {}
    rework_total = 0.0
    rework_tasks = 0

    for record in records:
        attempts_by_task[record.task_id] = max(
            attempts_by_task.get(record.task_id, 0), record.attempt
        )
        if record.task_class.risk != UNKNOWN:
            risk = record.task_class.risk
        if not is_confirmed(record):
            continue
        confirmed += 1
        won = is_success(record)
        successes += int(won)
        if record.rework_cost_usd is not None:
            rework_total += record.rework_cost_usd
            rework_tasks += 1
        rung = step_key(record.arm)
        if rung is None:
            continue
        stats = by_step.setdefault(rung, StepStats())
        stats.trials += 1
        stats.successes += int(won)
        if record.cost_usd is not None:
            stats.cost_attempts += 1
            stats.cost_usd_total += record.cost_usd

    tasks = len(attempts_by_task)
    return ClassAggregates(
        class_key=key,
        risk=risk,
        confirmed_outcomes=confirmed,
        by_step=dict(sorted(by_step.items())),
        prior=(successes / confirmed if confirmed else DEFAULT_CLASS_PRIOR),
        attempt_cost_usd=attempt_cost_usd,
        attempts_expected=(sum(attempts_by_task.values()) / tasks if tasks else 0.0),
        rework_cost_usd=(rework_total / rework_tasks if rework_tasks else 0.0),
    )


def difficulty_outcomes(records: Iterable[TaskRecord]) -> dict[str, ScoreOutcomes]:
    """Confirmed first attempts folded by the difficulty score they started at.

    First attempts only, and confirmed ones only, for the reasons the rest of
    this module counts that way: the pre-start estimate is a claim about where a
    task *starts*, and an attempt nobody graded says nothing about whether the
    claim held. An attempt with no estimate on record is skipped rather than
    counted at zero — it was started under no threshold at all.

    Keyed by the score as a string and in ascending score order, so the
    aggregate serialises into a policy version reproducibly.

    @implements COM-340
    """

    by_score: dict[int, ScoreOutcomes] = {}
    for record in records:
        if record.difficulty is None or record.attempt != 1 or not is_confirmed(record):
            continue
        score = record.difficulty.score
        entry = by_score.setdefault(score, ScoreOutcomes(score=score))
        entry.confirmed += 1
        entry.successes += int(is_success(record))
    return {str(score): by_score[score] for score in sorted(by_score)}


class DifficultyCalibration(BaseModel):
    """A candidate revision of the difficulty thresholds, and its evidence.

    ``changed`` is false — and ``thresholds`` is the policy that went in,
    version and all — when the evidence lands on the boundaries already in
    force. A recompute that agrees with the policy is not a new revision.

    @implements COM-340
    """

    model_config = ConfigDict(extra="forbid")

    thresholds: DifficultyPolicy
    outcomes: dict[str, ScoreOutcomes] = Field(default_factory=dict)
    changed: bool = False
    previous_thresholds_version: int | None = None
    reason: str = ""


def recalibrate_difficulty(
    policy: DifficultyPolicy, records: Iterable[TaskRecord]
) -> DifficultyCalibration:
    """The difficulty thresholds the outcomes of completed attempts argue for.

    One rule, applied to each band in order from the bottom: the band keeps
    every score up to the last one whose confirmed attempts succeeded at least
    ``success_floor`` of the time, and stops at the first score that has enough
    outcomes and fell below it. A score with fewer than ``min_outcomes``
    confirmed attempts is passed over — it neither extends a band nor ends one —
    and a band the evidence says nothing about at all keeps the boundary it has.
    Boundaries stay strictly ascending, so a band the evidence refutes from its
    first score shrinks to one score instead of being squeezed out of existence.

    Deterministic and free of any call out: the same records and the same policy
    give the same candidate, whatever order the records arrived in. Nothing is
    applied here — the candidate is what :class:`RoutingPolicy` carries to the
    acceptance rule (COM-099), and the thresholds in force stay in force until
    that rule accepts it.

    @implements COM-340
    """

    outcomes = difficulty_outcomes(records)
    observed = {int(key): value for key, value in outcomes.items()}
    highest = max(observed, default=-1)

    boundaries: list[int] = []
    start = 0
    for band in policy.bands:
        found = _evidenced_boundary(
            band.success_floor,
            start=start,
            highest=highest,
            observed=observed,
            min_outcomes=policy.min_outcomes,
        )
        boundary = band.max_score if found is None else max(found, 0)
        if boundaries:
            boundary = max(boundary, boundaries[-1] + 1)
        boundaries.append(boundary)
        start = boundary + 1

    candidate = policy.with_boundaries(boundaries)
    changed = candidate.thresholds_version != policy.thresholds_version
    counted = sum(
        1 for value in observed.values() if value.confirmed >= policy.min_outcomes
    )
    bands = ", ".join(f"{band.band.value}≤{band.max_score}" for band in candidate.bands)
    return DifficultyCalibration(
        thresholds=candidate,
        outcomes=outcomes,
        changed=changed,
        previous_thresholds_version=policy.thresholds_version,
        reason=(
            f"{counted} score(s) with at least {policy.min_outcomes} confirmed "
            f"outcome(s) of {len(observed)} observed; bands {bands}; thresholds "
            + (
                f"version {policy.thresholds_version} → {candidate.thresholds_version}"
                if changed
                else f"unchanged at version {candidate.thresholds_version}"
            )
        ),
    )


def _evidenced_boundary(
    success_floor: float,
    *,
    start: int,
    highest: int,
    observed: Mapping[int, ScoreOutcomes],
    min_outcomes: int,
) -> int | None:
    """The highest score from ``start`` up that still clears ``success_floor``.

    ``None`` when no score in range has enough outcomes to say anything — the
    caller then keeps the boundary the policy already states, because a
    threshold moved on no evidence is a threshold nobody can defend.

    ``start - 1`` when the first score with enough outcomes is *below* the
    floor: that is evidence, and it says the band reaches no further than the
    one before it. The caller still keeps the band non-empty, so a refuted band
    shrinks to a single score rather than disappearing.
    """

    found: int | None = None
    for score in range(start, highest + 1):
        entry = observed.get(score)
        if entry is None or entry.confirmed < min_outcomes:
            continue
        rate = entry.successes / entry.confirmed
        if rate < success_floor:
            return found if found is not None else start - 1
        found = score
    return found


def aggregate_classes(
    records: Iterable[TaskRecord],
    *,
    attempt_cost_usd: float = 0.0,
) -> dict[str, ClassAggregates]:
    """Aggregates for every class present in ``records``, in key order."""

    by_class: dict[str, list[TaskRecord]] = {}
    for record in records:
        by_class.setdefault(record_class_key(record), []).append(record)
    return {
        key: aggregate_class(by_class[key], key=key, attempt_cost_usd=attempt_cost_usd)
        for key in sorted(by_class)
    }


# ── the calibrator itself ──


class RoutingCalibrator:
    """Holds the active policy and recomputes it every ``N`` completed tasks.

    Between recomputes :meth:`serve` returns the same version: a task must be
    explainable by one published policy, and a policy that shifted under the
    task it routed is not one. :meth:`note_completed` counts the tasks that
    finished; when the count reaches ``recompute_every``, :attr:`due` goes
    true and the next :meth:`recompute` bumps the version and resets it.
    """

    def __init__(
        self,
        *,
        ladders: Mapping[str, Sequence[Ladder]],
        thresholds: Mapping[str, float] | None = None,
        default_threshold: float = DEFAULT_SUCCESS_THRESHOLD,
        prior_strength: float = DEFAULT_PRIOR_STRENGTH,
        attempt_cost_usd: float = 0.0,
        recompute_every: int = DEFAULT_RECOMPUTE_EVERY,
        difficulty: DifficultyPolicy | None = None,
        seed: int = 0,
    ) -> None:
        if recompute_every < 1:
            raise ValueError("recompute_every counts tasks and is at least 1")
        self._ladders = {key: list(value) for key, value in ladders.items()}
        self._thresholds = dict(thresholds or {})
        self._difficulty = difficulty
        self._default_threshold = default_threshold
        self._prior_strength = prior_strength
        self._attempt_cost_usd = attempt_cost_usd
        self.recompute_every = recompute_every
        self.seed = seed
        self._completed_since_recompute = 0
        self._policy = RoutingPolicy(version=0, seed=seed)

    # ── serving ──

    @property
    def active_policy(self) -> RoutingPolicy:
        """The version in force right now."""

        return self._policy

    def serve(self) -> RoutingPolicy:
        """The active policy — the same object between two recomputes."""

        return self._policy

    @property
    def completed_since_recompute(self) -> int:
        return self._completed_since_recompute

    @property
    def due(self) -> bool:
        """Whether ``N`` tasks have completed since the last recompute."""

        return self._completed_since_recompute >= self.recompute_every

    def threshold_for(self, key: str) -> float:
        return self._thresholds.get(key, self._default_threshold)

    @property
    def difficulty_in_force(self) -> DifficultyPolicy | None:
        """The difficulty thresholds tasks are estimated with right now.

        Not what the last :meth:`recompute` proposed: a recomputed revision
        rides inside the candidate policy and only becomes the one in force
        when the acceptance rule accepts it (COM-099) — which the caller says
        by calling :meth:`adopt_difficulty`.

        @implements COM-340
        """

        return self._difficulty

    def adopt_difficulty(self, thresholds: DifficultyPolicy | None) -> None:
        """Put the thresholds of an accepted — or rolled-back — version in force.

        The one door: whoever owns the acceptance decision calls this with the
        thresholds of the version now in force, and a rollback calls it with
        the restored version's, which is why rolling back costs one operation
        and no recomputation.

        @implements COM-340
        """

        self._difficulty = thresholds

    def ladders_for(self, key: str) -> list[Ladder]:
        """The ladders the classifier allows this class."""

        return self._ladders.get(key, [])

    # ── counting and recomputing ──

    def note_completed(self, count: int = 1) -> bool:
        """Count completed tasks; returns whether a recompute is now due."""

        if count < 0:
            raise ValueError("completed tasks do not go backwards")
        self._completed_since_recompute += count
        return self.due

    def recompute(self, records: Iterable[TaskRecord]) -> RoutingPolicy:
        """Rebuild the aggregates and the policy, and publish a new version.

        Classes with no allowed ladder are skipped rather than invented: the
        calibrator works strictly inside the set the classifier handed it.

        When the calibrator was given difficulty thresholds, the same records
        also recompute those (:func:`recalibrate_difficulty`) and the candidate
        revision travels inside the returned version together with the
        aggregates behind it. The thresholds *in force* do not move here
        (:meth:`adopt_difficulty`).
        """

        collected = list(records)
        aggregates = aggregate_classes(
            collected, attempt_cost_usd=self._attempt_cost_usd
        )

        classes: dict[str, ClassPolicy] = {}
        for key in sorted(aggregates):
            allowed = self.ladders_for(key)
            if not allowed:
                continue
            choice = select_ladder(
                allowed,
                aggregates[key],
                threshold=self.threshold_for(key),
                prior_strength=self._prior_strength,
            )
            chosen = choice.chosen
            classes[key] = ClassPolicy(
                class_key=key,
                ladder_key=choice.ladder_key,
                step_keys=chosen.step_keys,
                expected_cost=chosen.expected_cost,
                success_probability=chosen.success_probability,
                threshold=choice.threshold,
                degraded=choice.degraded,
            )

        difficulty = (
            recalibrate_difficulty(self._difficulty, collected)
            if self._difficulty is not None
            else None
        )

        self._policy = RoutingPolicy(
            version=self._policy.version + 1,
            seed=self.seed,
            confirmed_outcomes=sum(
                value.confirmed_outcomes for value in aggregates.values()
            ),
            classes=classes,
            aggregates=aggregates,
            difficulty=difficulty.thresholds if difficulty is not None else None,
            difficulty_outcomes=difficulty.outcomes if difficulty is not None else {},
        )
        self._completed_since_recompute = 0
        return self._policy
