"""Which rung a task starts on — and the guards that can stop it starting.

Three regimes, decided in this order and never blended:

**Cold start** (COM-100). Fewer than ``N`` confirmed outcomes in the class:
there are no statistics worth sampling, so none are consulted. The default
is the cheapest allowed rung; a class with ``risk = high`` gets the
*strongest* allowed rung regardless of price, because the cheap rung's only
argument is a saving the class cannot afford to test. Every such choice is
tagged :attr:`~data.task_record.TaskRecord.cold_start` so later evaluations
can tell a heuristic pick from a reasoned one, and the class leaves cold
start at the next scheduled recompute after the Nth outcome — not the moment
the outcome lands, so the switch happens on a published policy version.

**Exploration** (COM-098). Thompson sampling over the allowed rungs, each
carrying a posterior of ``reward = success / cost``: a Beta over whether the
rung succeeds and a Gamma over the rate ``1/cost`` at which it spends. Both
are updated **only** by confirmed outcomes — an ungraded attempt moves
nothing. Sampling is seeded from the policy seed and the task id, so the same
task always draws the same numbers and a run is reproducible from the log.
Exploration is capped at 10% of the tasks of a class, *counted by task* and
not by dollars, and is offered only to ``risk = low``; when the window's
budget is spent the component falls back to greedy deterministically.

**Greedy.** The first rung of the active policy's minimal-``E`` ladder.

Over all three sit the invariants of REQ-019, checked before anything is
launched and not weakenable by learning, by exploration or by a newly
accepted policy:

1. the attempts ceiling of the task — at the limit the task ends
   :attr:`~data.task_record.Outcome.EXHAUSTED` and nothing is launched;
2. the projected cost of the rung must fit the task's remaining budget;
3. a spent wave budget forces cheapest-allowed-only with exploration off;
4. ``risk = high`` never explores, under any configuration.

A violated invariant is an error, not a preference: the attempt is blocked
and a ``routing/blocked`` record carries the invariant and the numbers.

@implements MOD-019
@implements COM-098
@implements COM-100
@implements REQ-019
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from random import Random
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from data.routing_calibrator import (
    DEFAULT_CLASS_PRIOR,
    DEFAULT_PRIOR_STRENGTH,
    ROUTING_BLOCKED,
    ClassAggregates,
    RoutingJournalRecord,
    RoutingPolicy,
    Step,
    is_confirmed,
    is_success,
    smoothed_success_probability,
    step_key,
)
from data.task_class import class_key as build_class_key
from data.task_record import UNKNOWN, Outcome, TaskClass, TaskRecord
from src.tracing import implements

#: Risk facet values that matter to routing. Anything else is "above low"
#: for the exploration rule: only a class explicitly marked low explores.
RISK_LOW = "low"
RISK_HIGH = "high"

#: Confirmed outcomes a class needs before statistics replace the cold-start
#: heuristic — the ``N`` of COM-100.
DEFAULT_MIN_CONFIRMED_OUTCOMES = 20

#: Share of a class's tasks that may be routed by sampling, counted by task.
DEFAULT_EXPLORATION_SHARE = 0.10

#: Tasks in one exploration accounting window.
DEFAULT_EXPLORATION_WINDOW = 100

#: Beta prior of the success half of the reward posterior — uniform, so one
#: observation already moves it and none of it is asserted up front.
_BETA_PRIOR_ALPHA = 1.0
_BETA_PRIOR_BETA = 1.0

#: Gamma prior of the spend-rate half. Shape 1 with a rate of one dollar is
#: a weak "a rung costs about a dollar" that any real measurement overrides.
_GAMMA_PRIOR_SHAPE = 1.0
_GAMMA_PRIOR_RATE = 1.0

__all__ = [
    "DEFAULT_EXPLORATION_SHARE",
    "DEFAULT_EXPLORATION_WINDOW",
    "DEFAULT_MIN_CONFIRMED_OUTCOMES",
    "RISK_HIGH",
    "RISK_LOW",
    "ROUTING_FIRST_STEP",
    "ExplorationBudget",
    "FirstStepDecision",
    "FirstStepSelector",
    "Invariant",
    "SelectionMode",
    "StepPosterior",
    "TaskBudget",
    "class_is_known",
    "posteriors_from_records",
    "thompson_choice",
]


class SelectionMode(StrEnum):
    """How the rung was arrived at."""

    COLD_START = "cold_start"
    EXPLORE = "explore"
    GREEDY = "greedy"
    #: A known class whose priors name the rung of lowest expected cost.
    PRIORS = "priors"
    #: The class stays unknown: the pinned rung, nothing estimated.
    PINNED = "pinned"
    #: The wave budget is spent: only the cheapest allowed rung may run.
    CHEAPEST_ONLY = "cheapest_only"
    #: An invariant stopped the attempt; no rung was chosen.
    BLOCKED = "blocked"


class Invariant(StrEnum):
    """The guard that refused an attempt (REQ-019)."""

    ATTEMPTS_CEILING = "attempts_ceiling"
    TASK_BUDGET = "task_budget"
    WAVE_BUDGET = "wave_budget"
    EXPLORATION_FORBIDDEN = "exploration_forbidden"


class TaskBudget(BaseModel):
    """What this task has left, in attempts and in dollars.

    ``wave_remaining_usd`` belongs to the wave, not the task, and is carried
    here because the same check runs at the same moment: a wave out of money
    changes what the task is allowed to start, before the task's own budget
    is even consulted.
    """

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(ge=1)
    attempts_used: int = Field(default=0, ge=0)
    remaining_usd: float = 0.0
    wave_remaining_usd: float = 0.0

    @property
    def attempts_exhausted(self) -> bool:
        return self.attempts_used >= self.max_attempts

    @property
    def wave_exhausted(self) -> bool:
        return self.wave_remaining_usd <= 0.0


class ExplorationBudget(BaseModel):
    """The 10%-of-tasks exploration cap of one class, counted by task.

    The cap is read against the tasks counted *so far*, not against the whole
    window: allowing ten explorations and then ninety greedy runs would also
    average 10%, but the first ten tasks of the window would be explored at
    100%. Holding ``explored ≤ share · counted`` at every task makes the share
    true of every prefix, which works out to every tenth task being sampled.

    The window rolls: once ``window_tasks`` tasks have been decided the
    counters reset together, so the cap is a share of a recent window rather
    than of all history — a class that explored its ten tasks a year ago is
    allowed to look again.
    """

    model_config = ConfigDict(extra="forbid")

    window_tasks: int = Field(default=DEFAULT_EXPLORATION_WINDOW, ge=1)
    share: float = Field(default=DEFAULT_EXPLORATION_SHARE, ge=0.0, le=1.0)
    tasks_in_window: int = Field(default=0, ge=0)
    explored_in_window: int = Field(default=0, ge=0)

    @property
    def cap(self) -> int:
        """Explorations the tasks counted so far in this window add up to.

        The epsilon is there because ``0.1 · 30`` is not 3 in binary floating
        point, and a budget that silently lost its thirtieth task would make
        the share drift below the one that was configured.
        """

        return int(self.share * self.tasks_in_window + 1e-9)

    @property
    def has_room(self) -> bool:
        return self.explored_in_window < self.cap

    def count_task(self) -> None:
        """Record that one more task of the class was routed."""

        if self.tasks_in_window >= self.window_tasks:
            self.tasks_in_window = 0
            self.explored_in_window = 0
        self.tasks_in_window += 1

    def count_exploration(self) -> None:
        self.explored_in_window += 1


class StepPosterior(BaseModel):
    """The reward posterior of one rung: Beta on success, Gamma on spend rate.

    ``reward = success / cost``, so a sample is the product of a sample of
    "does this rung work" and a sample of ``1/cost``. Keeping the two halves
    apart is what lets a rung that succeeds rarely but cheaply be compared
    with one that succeeds often and dearly on the same scale.
    """

    model_config = ConfigDict(extra="forbid")

    step_key: str
    alpha: float = _BETA_PRIOR_ALPHA
    beta: float = _BETA_PRIOR_BETA
    shape: float = _GAMMA_PRIOR_SHAPE
    rate: float = _GAMMA_PRIOR_RATE

    def update(self, *, success: bool, cost_usd: float | None) -> None:
        """Fold in one **confirmed** outcome. Callers filter; this does not."""

        if success:
            self.alpha += 1.0
        else:
            self.beta += 1.0
        if cost_usd is not None and cost_usd > 0.0:
            self.shape += 1.0
            self.rate += cost_usd

    def sample(self, rng: Random) -> float:
        """One draw of ``success / cost`` from the posterior."""

        probability = rng.betavariate(self.alpha, self.beta)
        spend_rate = rng.gammavariate(self.shape, 1.0 / self.rate)
        return probability * spend_rate


def posteriors_from_records(
    records: Iterable[TaskRecord],
    *,
    steps: Sequence[str],
    prior: float = DEFAULT_CLASS_PRIOR,
    strength: float = DEFAULT_PRIOR_STRENGTH,
) -> dict[str, StepPosterior]:
    """Reward posteriors of ``steps``, updated only by confirmed outcomes.

    The Beta half starts from the task class's prior success rate, worth
    ``strength`` pseudo-observations (the default class prior is the uniform
    Beta(1, 1)). An attempt nobody verified is skipped entirely — it is not a
    failure, and counting it as one would make the sampler flee every rung
    with work still in flight.

    @implements COM-098
    """

    posteriors = {
        key: StepPosterior(
            step_key=key, alpha=strength * prior, beta=strength * (1.0 - prior)
        )
        for key in steps
    }
    for record in records:
        if not is_confirmed(record):
            continue
        rung = step_key(record.arm)
        if rung is None or rung not in posteriors:
            continue
        posteriors[rung].update(success=is_success(record), cost_usd=record.cost_usd)
    return posteriors


def _seeded_rng(seed: int, *parts: str) -> Random:
    """A generator whose stream is a function of the seed and the task alone.

    Python's ``hash`` is salted per process, so the digest is taken with
    sha256: the same task under the same policy seed must draw the same
    numbers today, tomorrow and on someone else's machine.
    """

    material = "|".join((str(seed), *parts)).encode("utf-8")
    return Random(int.from_bytes(hashlib.sha256(material).digest()[:8], "big"))


def thompson_choice(
    posteriors: Mapping[str, StepPosterior],
    *,
    steps: Sequence[str],
    rng: Random,
) -> str:
    """The rung with the highest sampled reward; ties break on the rung key."""

    if not steps:
        raise ValueError("Thompson sampling needs at least one allowed rung")
    samples = {key: posteriors[key].sample(rng) for key in steps if key in posteriors}
    if not samples:
        raise ValueError("no posterior for any allowed rung")
    return max(sorted(samples), key=lambda key: samples[key])


class FirstStepDecision(BaseModel):
    """What the task starts on, or why it starts on nothing.

    ``step_key is None`` exactly when ``blocked`` is true. ``outcome`` is set
    only by the attempts ceiling, which ends the task rather than merely
    refusing one step.
    """

    model_config = ConfigDict(extra="forbid")

    class_key: str
    task_id: str
    step_key: str | None = None
    mode: SelectionMode = SelectionMode.GREEDY
    #: ``estimate`` for a task whose class is known, ``pinned`` for one whose
    #: class stays unknown (COM-098); empty for a blocked attempt.
    rung_reason: str = ""
    cold_start: bool = False
    explored: bool = False
    blocked: bool = False
    violated: Invariant | None = None
    outcome: Outcome | None = None
    journal: list[RoutingJournalRecord] = Field(default_factory=list)


#: The journal record of where a first attempt starts and why (COM-098).
ROUTING_FIRST_STEP = "routing/first-step"


def class_is_known(class_key: str) -> bool:
    """Whether every facet of a class key was derived (COM-090 key format)."""

    facets = [part.partition("=")[2] for part in class_key.split("|") if part]
    return bool(facets) and all(value and value != UNKNOWN for value in facets)


def _cheapest(steps: Sequence[Step]) -> Step:
    return min(steps, key=lambda step: (step.cost_usd, step.key))


def _strongest(steps: Sequence[Step]) -> Step:
    return max(steps, key=lambda step: (step.strength, step.cost_usd, step.key))


def _blocked(
    *,
    class_key: str,
    task_id: str,
    invariant: Invariant,
    numbers: dict[str, float | int | str | None],
    outcome: Outcome | None = None,
) -> FirstStepDecision:
    """A refused attempt, with the invariant and its numbers journalled."""

    return FirstStepDecision(
        class_key=class_key,
        task_id=task_id,
        step_key=None,
        mode=SelectionMode.BLOCKED,
        blocked=True,
        violated=invariant,
        outcome=outcome,
        journal=[
            RoutingJournalRecord(
                kind=ROUTING_BLOCKED,
                payload={
                    "class_key": class_key,
                    "task_id": task_id,
                    "invariant": str(invariant),
                    **numbers,
                },
            )
        ],
    )


class FirstStepSelector:
    """Picks the first rung of a task under the active policy and the guards.

    The selector owns the per-class exploration budgets — they are counted by
    task, so they only make sense across decisions — and reads everything
    else from the policy version it is handed. It never launches anything and
    never writes a journal: it returns the decision, its ``cold_start`` tag
    and the records the caller must write.
    """

    def __init__(
        self,
        *,
        policy: RoutingPolicy,
        steps: Mapping[str, Sequence[Step]],
        records: Iterable[TaskRecord] = (),
        min_confirmed_outcomes: int = DEFAULT_MIN_CONFIRMED_OUTCOMES,
        exploration_share: float = DEFAULT_EXPLORATION_SHARE,
        exploration_window: int = DEFAULT_EXPLORATION_WINDOW,
    ) -> None:
        self.policy = policy
        self._steps = {key: list(value) for key, value in steps.items()}
        self._records = list(records)
        self.min_confirmed_outcomes = min_confirmed_outcomes
        self._budgets: dict[str, ExplorationBudget] = {}
        self._exploration_share = exploration_share
        self._exploration_window = exploration_window

    # ── the pieces a decision is read off ──

    def allowed_steps(self, class_key: str) -> list[Step]:
        """The rungs the classifier allows this class; never widened here."""

        return self._steps.get(class_key, [])

    def exploration_budget(self, class_key: str) -> ExplorationBudget:
        return self._budgets.setdefault(
            class_key,
            ExplorationBudget(
                window_tasks=self._exploration_window, share=self._exploration_share
            ),
        )

    def aggregates(self, class_key: str) -> ClassAggregates:
        stored = self.policy.aggregates.get(class_key)
        return stored if stored is not None else ClassAggregates(class_key=class_key)

    def is_cold_start(self, class_key: str) -> bool:
        """Whether the class still has fewer than ``N`` confirmed outcomes.

        Read against the aggregates of the *active policy version*, not
        against live history: that is what makes the switch out of cold start
        happen on a scheduled recompute (COM-100) rather than mid-flight.
        """

        return (
            self.aggregates(class_key).confirmed_outcomes < self.min_confirmed_outcomes
        )

    # ── the decision ──

    @implements("COM-098")
    def select(
        self,
        *,
        class_key: str | None = None,
        task_class: TaskClass | Mapping[str, Any] | None = None,
        role: str | None = None,
        task_id: str,
        risk: str = UNKNOWN,
        budget: TaskBudget,
        force_explore: bool = False,
        pinned_step: str | None = None,
    ) -> FirstStepDecision:
        """The rung this task starts on, or the invariant that stopped it.

        ``force_explore`` is the caller asking for a sampled choice on
        purpose. It is not a way around invariant 4 — asked for a risky
        class, it blocks the attempt rather than granting it — and it creates
        no room in a spent exploration budget.

        A class with an unknown facet starts on ``pinned_step`` (the cheapest
        allowed rung when none is named) with ``rung_reason`` ``pinned``; a
        known class whose priors measured any allowed rung starts on the rung
        of lowest expected cost per confirmed task, ``rung_reason``
        ``estimate`` (COM-098).
        """

        if class_key is None:
            if task_class is None:
                raise ValueError("class_key or task_class is required")
            resolved_class = (
                task_class
                if isinstance(task_class, TaskClass)
                else TaskClass.model_validate(task_class)
            )
            class_key = build_class_key(role or "coding", resolved_class)
            if risk == UNKNOWN and resolved_class.risk != UNKNOWN:
                risk = resolved_class.risk
        elif task_class is not None and risk == UNKNOWN:
            resolved_class = (
                task_class
                if isinstance(task_class, TaskClass)
                else TaskClass.model_validate(task_class)
            )
            if resolved_class.risk != UNKNOWN:
                risk = resolved_class.risk

        # Invariant 1 — the attempts ceiling. Checked first because it ends
        # the task: there is no rung to price once there is no attempt left.
        if budget.attempts_exhausted:
            return _blocked(
                class_key=class_key,
                task_id=task_id,
                invariant=Invariant.ATTEMPTS_CEILING,
                numbers={
                    "attempts_used": budget.attempts_used,
                    "max_attempts": budget.max_attempts,
                },
                outcome=Outcome.EXHAUSTED,
            )

        allowed = self.allowed_steps(class_key)
        if not allowed:
            raise ValueError(f"no step is allowed for class {class_key!r}")

        # Invariant 4 — a risky class never explores, whatever the caller asked.
        if force_explore and risk == RISK_HIGH:
            return _blocked(
                class_key=class_key,
                task_id=task_id,
                invariant=Invariant.EXPLORATION_FORBIDDEN,
                numbers={"risk": risk, "exploration_share": 0.0},
            )

        budget_window = self.exploration_budget(class_key)
        budget_window.count_task()

        cold = self.is_cold_start(class_key)
        wave_exhausted = budget.wave_exhausted
        known = class_is_known(class_key)
        priors = self._lowest_expected_cost(class_key, allowed) if known else None

        if wave_exhausted:
            # Invariant 3 — no money left in the wave: the cheapest allowed
            # rung, and no exploration to argue about.
            chosen = _cheapest(allowed)
            mode = SelectionMode.CHEAPEST_ONLY
            explored = False
        elif not known:
            # COM-098 — the pinned rule is for a class that stays unknown only.
            chosen = next(
                (step for step in allowed if step.key == pinned_step),
                _cheapest(allowed),
            )
            mode = SelectionMode.PINNED
            explored = False
        elif not cold and self._may_explore(risk, budget_window):
            posteriors = posteriors_from_records(
                self._records,
                steps=[step.key for step in allowed],
                prior=self.aggregates(class_key).prior,
            )
            rng = _seeded_rng(self.policy.seed, class_key, task_id)
            picked = thompson_choice(
                posteriors, steps=[step.key for step in allowed], rng=rng
            )
            chosen = next(step for step in allowed if step.key == picked)
            mode = SelectionMode.EXPLORE
            explored = True
            budget_window.count_exploration()
        elif priors is not None:
            chosen = priors
            mode = SelectionMode.PRIORS
            explored = False
        elif cold:
            # COM-100 — no statistics, no sampling. Cheapest by default; for
            # a risky class the strongest, price notwithstanding.
            chosen = _strongest(allowed) if risk == RISK_HIGH else _cheapest(allowed)
            mode = SelectionMode.COLD_START
            explored = False
        else:
            chosen = self._greedy(class_key, allowed)
            mode = SelectionMode.GREEDY
            explored = False

        # Invariant 2 — the rung must fit what the task has left. Last,
        # because it applies to whichever rung the regimes above produced.
        if chosen.cost_usd > budget.remaining_usd:
            return _blocked(
                class_key=class_key,
                task_id=task_id,
                invariant=Invariant.TASK_BUDGET,
                numbers={
                    "step_key": chosen.key,
                    "projected_cost_usd": chosen.cost_usd,
                    "remaining_usd": budget.remaining_usd,
                },
            )

        rung_reason = "estimate" if known else "pinned"
        return FirstStepDecision(
            class_key=class_key,
            task_id=task_id,
            step_key=chosen.key,
            mode=mode,
            cold_start=cold,
            explored=explored,
            rung_reason=rung_reason,
            journal=[
                RoutingJournalRecord(
                    kind=ROUTING_FIRST_STEP,
                    payload={
                        "class_key": class_key,
                        "task_id": task_id,
                        "step_key": chosen.key,
                        "mode": str(mode),
                        "rung_reason": rung_reason,
                    },
                )
            ],
        )

    # ── internals ──

    @implements("COM-098", "COM-2609")
    def choose_first_step(self, **kwargs: Any) -> FirstStepDecision:
        """The COM-098 operation name for :meth:`select`."""

        return self.select(**kwargs)

    def _may_explore(self, risk: str, window: ExplorationBudget) -> bool:
        """Exploration is offered to ``risk = low`` only, and only in budget.

        A class above low risk never reaches the sampler, and a window whose
        budget is spent falls back to greedy deterministically — which is the
        whole point of counting the budget by task rather than by dollars.
        """

        return risk == RISK_LOW and window.has_room

    def _lowest_expected_cost(
        self, class_key: str, allowed: Sequence[Step]
    ) -> Step | None:
        """The allowed rung the class priors give the lowest cost per confirmed task.

        ``cost / p`` per rung, with ``p`` smoothed towards the class prior and
        the cost the measured mean where one exists. ``None`` when the priors
        measured no allowed rung at all — there is nothing to estimate from.

        @implements COM-098
        """

        aggregates = self.aggregates(class_key)
        if not any(aggregates.stats(step.key).trials for step in allowed):
            return None

        def expected(step: Step) -> tuple[float, str]:
            stats = aggregates.stats(step.key)
            p = smoothed_success_probability(
                stats.successes, stats.trials, prior=aggregates.prior
            )
            cost = stats.mean_cost_usd
            return ((step.cost_usd if cost is None else cost) / p, step.key)

        return min(allowed, key=expected)

    def _greedy(self, class_key: str, allowed: Sequence[Step]) -> Step:
        """The first rung of the active policy's minimal-``E`` ladder.

        A class the active policy says nothing about — one recomputed away,
        or never seen — falls back to the cheapest allowed rung rather than
        to an arbitrary one.
        """

        class_policy = self.policy.for_class(class_key)
        if class_policy is not None and class_policy.step_keys:
            first = class_policy.first_step
            for step in allowed:
                if step.key == first:
                    return step
        return _cheapest(allowed)
