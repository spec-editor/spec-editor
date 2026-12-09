"""Judging a candidate routing policy on history, before it routes anything.

A new policy is a claim about tasks that have not happened yet, and the only
evidence available is a log of tasks routed by a *different* policy. Replaying
the log naively answers the wrong question — the log over-represents whatever
the logging policy liked — so the candidate is scored **doubly robust**:

    DR_i = Σ_a π_cand(a|x_i)·q̂(x_i, a)  +  w_i · (r_i − q̂(x_i, a_i))

The first term is a learned model of the reward each rung would earn on this
class (:class:`RewardModel`), evaluated under the candidate's own action
probabilities. The second corrects that model where the log can: the observed
reward minus what the model predicted for the action actually taken, weighted
by the importance ratio ``π_cand(a_i|x_i) / π_log(a_i|x_i)``. It is *doubly*
robust because either half being right is enough — a good reward model
survives a badly estimated logging policy, and good importance weights
survive a bad reward model. The weights are clipped: one rare action under
the logging policy would otherwise carry a ratio of several hundred and the
whole estimate with it.

The comparison is not a point but a distribution. The per-task differences
``DR_cand,i − DR_cur,i`` are bootstrapped with a seeded generator into a
distribution of the mean difference, and the **probability of improvement**
is the share of that distribution above zero. A candidate is accepted only at
``≥ 0.9`` (:data:`DEFAULT_ACCEPTANCE_THRESHOLD`); anything less leaves the
active policy exactly as it was, and the refusal is journalled with its
numbers rather than silently dropped.

Every accepted version is appended to :class:`PolicyVersionJournal` together
with the aggregates it was computed from, so :meth:`PolicyVersionJournal.rollback`
restores a previous version in one operation and publishes the same
``routing/updated`` event naming the version it came from. A policy you cannot
roll back is a policy you cannot safely accept.

A version carries the thresholds of the pre-start difficulty estimate too
(:class:`~data.difficulty_policy.DifficultyPolicy`, recomputed by
:func:`~data.routing_calibrator.recalibrate_difficulty`), so this one rule
decides those as well: a candidate below the threshold leaves the previous
thresholds in force, an accepted one puts its own in force under a new
``thresholds_version``, and a rollback restores the thresholds of the version
it names. There is no separate learner and no separate acceptance to keep in
step with this one.

Reward here is the one COM-098 samples: ``success / cost``, higher is better.

@implements COM-099
@implements COM-340
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from random import Random
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from data.difficulty_policy import DifficultyPolicy
from data.routing_calibrator import (
    ROUTING_REJECTED,
    ROUTING_UPDATED,
    ClassPolicy,
    RoutingJournalRecord,
    RoutingPolicy,
    is_confirmed,
    is_success,
    record_class_key,
    step_key,
)
from data.task_record import TaskRecord

#: Posterior probability of improvement a candidate must reach to be applied.
DEFAULT_ACCEPTANCE_THRESHOLD = 0.9

#: Ceiling on an importance weight. Ten means "this candidate may count one
#: logged task as at most ten"; beyond that a single rare action decides the
#: estimate, which is variance and not evidence.
DEFAULT_WEIGHT_CLIP = 10.0

#: Bootstrap resamples behind the distribution of the difference.
DEFAULT_BOOTSTRAP_SAMPLES = 1000

__all__ = [
    "DEFAULT_ACCEPTANCE_THRESHOLD",
    "DEFAULT_BOOTSTRAP_SAMPLES",
    "DEFAULT_WEIGHT_CLIP",
    "AcceptanceDecision",
    "DREstimate",
    "LoggedDecision",
    "PolicyComparison",
    "PolicyVersion",
    "PolicyVersionJournal",
    "RewardModel",
    "doubly_robust",
    "evaluate_candidate",
    "logged_decisions",
    "logging_probabilities",
    "policy_action_probabilities",
]


class LoggedDecision(BaseModel):
    """One historical routing decision, reduced to what evaluation needs."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    class_key: str
    step_key: str
    reward: float
    cost_usd: float


def logged_decisions(records: Iterable[TaskRecord]) -> list[LoggedDecision]:
    """The confirmed, costed first attempts of ``records``, in task order.

    Only first attempts: the policy under evaluation decides where a task
    *starts*, and a second attempt is the escalation ladder's doing, not the
    policy's. Only confirmed outcomes, for the same reason the posteriors of
    COM-098 use only those. An attempt whose cost nobody measured is dropped
    rather than counted at zero — ``reward = success / cost`` is undefined
    without a cost, and a free rung would dominate every comparison.
    """

    decisions: list[LoggedDecision] = []
    for record in sorted(records, key=lambda r: (r.task_id, r.attempt)):
        if record.attempt != 1 or not is_confirmed(record):
            continue
        rung = step_key(record.arm)
        if rung is None or record.cost_usd is None or record.cost_usd <= 0.0:
            continue
        decisions.append(
            LoggedDecision(
                task_id=record.task_id,
                class_key=record_class_key(record),
                step_key=rung,
                reward=(1.0 / record.cost_usd if is_success(record) else 0.0),
                cost_usd=record.cost_usd,
            )
        )
    return decisions


class RewardModel(BaseModel):
    """The learned half of the estimator: expected reward of a rung in a class.

    Fitted as the mean observed reward per ``(class, rung)``, backing off to
    the class's mean and then to the global mean — a rung the log never took
    in this class still needs a prediction, and the honest one is what
    comparable work earned rather than zero.
    """

    model_config = ConfigDict(extra="forbid")

    by_class_step: dict[str, float] = Field(default_factory=dict)
    by_class: dict[str, float] = Field(default_factory=dict)
    overall: float = 0.0

    @staticmethod
    def _key(class_key: str, step: str) -> str:
        return f"{class_key}{step}"

    @classmethod
    def fit(cls, decisions: Sequence[LoggedDecision]) -> RewardModel:
        """Fit the model on the log."""

        cell: dict[str, list[float]] = {}
        per_class: dict[str, list[float]] = {}
        every: list[float] = []
        for decision in decisions:
            cell.setdefault(cls._key(decision.class_key, decision.step_key), []).append(
                decision.reward
            )
            per_class.setdefault(decision.class_key, []).append(decision.reward)
            every.append(decision.reward)
        return cls(
            by_class_step={
                key: sum(values) / len(values) for key, values in sorted(cell.items())
            },
            by_class={
                key: sum(values) / len(values)
                for key, values in sorted(per_class.items())
            },
            overall=(sum(every) / len(every) if every else 0.0),
        )

    def predict(self, class_key: str, step: str) -> float:
        """Expected reward of one rung in one class."""

        exact = self.by_class_step.get(self._key(class_key, step))
        if exact is not None:
            return exact
        return self.by_class.get(class_key, self.overall)


def policy_action_probabilities(
    policy: RoutingPolicy,
) -> dict[str, dict[str, float]]:
    """A policy's action probabilities — deterministic, so all mass on one rung.

    The calibrator's policies pick a ladder and start on its first rung, so
    ``π(a|x)`` is 1 for that rung and 0 for the rest. Writing it as a
    distribution anyway is what lets a future stochastic policy be evaluated
    by the same estimator without touching it.
    """

    return {
        key: {value.first_step: 1.0}
        for key, value in sorted(policy.classes.items())
        if value.step_keys
    }


def logging_probabilities(
    decisions: Sequence[LoggedDecision],
) -> dict[str, dict[str, float]]:
    """The logging policy, estimated from how often it took each rung.

    The policy that wrote the log is rarely recorded alongside it, so it is
    recovered from its own behaviour: within a class, the share of tasks that
    went to each rung. That empirical policy is exactly what the importance
    weights need in the denominator.
    """

    counts: dict[str, dict[str, int]] = {}
    for decision in decisions:
        counts.setdefault(decision.class_key, {}).setdefault(decision.step_key, 0)
        counts[decision.class_key][decision.step_key] += 1
    return {
        class_key: {
            step: taken / sum(steps.values()) for step, taken in sorted(steps.items())
        }
        for class_key, steps in sorted(counts.items())
    }


class DREstimate(BaseModel):
    """A doubly-robust value, with the evidence and the clipping behind it."""

    model_config = ConfigDict(extra="forbid")

    value: float = 0.0
    n: int = 0
    clipped: int = 0
    per_decision: list[float] = Field(default_factory=list)


def doubly_robust(
    decisions: Sequence[LoggedDecision],
    *,
    target: Mapping[str, Mapping[str, float]],
    logging: Mapping[str, Mapping[str, float]],
    model: RewardModel,
    clip: float = DEFAULT_WEIGHT_CLIP,
) -> DREstimate:
    """The DR value of ``target`` on ``decisions``.

    A class the target policy says nothing about contributes its model term
    only — with no action distribution there is no importance weight to
    correct by, and inventing one would be inventing evidence.
    """

    values: list[float] = []
    clipped = 0
    for decision in decisions:
        target_actions = target.get(decision.class_key, {})
        direct = sum(
            probability * model.predict(decision.class_key, step)
            for step, probability in sorted(target_actions.items())
        )
        behaviour = logging.get(decision.class_key, {}).get(decision.step_key, 0.0)
        correction = 0.0
        if behaviour > 0.0:
            weight = target_actions.get(decision.step_key, 0.0) / behaviour
            if weight > clip:
                weight = clip
                clipped += 1
            correction = weight * (
                decision.reward - model.predict(decision.class_key, decision.step_key)
            )
        values.append(direct + correction)
    return DREstimate(
        value=(sum(values) / len(values) if values else 0.0),
        n=len(values),
        clipped=clipped,
        per_decision=values,
    )


class PolicyComparison(BaseModel):
    """Candidate against the policy in force, as a distribution not a point."""

    model_config = ConfigDict(extra="forbid")

    candidate: DREstimate
    current: DREstimate
    difference: float = 0.0
    probability_of_improvement: float = 0.0
    bootstrap_samples: int = 0
    n_outcomes: int = 0
    seed: int = 0

    def summary(self) -> dict[str, float | int]:
        """The numbers a journal entry carries — no per-decision detail."""

        return {
            "candidate_dr": self.candidate.value,
            "current_dr": self.current.value,
            "difference": self.difference,
            "probability_of_improvement": self.probability_of_improvement,
            "n_outcomes": self.n_outcomes,
            "clipped_weights": self.candidate.clipped + self.current.clipped,
            "bootstrap_samples": self.bootstrap_samples,
            "seed": self.seed,
        }


def _probability_of_improvement(
    differences: Sequence[float], *, samples: int, seed: int
) -> float:
    """Share of bootstrapped mean differences above zero.

    Seeded, so the same log and the same seed give the same probability —
    an acceptance decision that moved between two runs of the same data
    would not be a decision anyone could audit.
    """

    if not differences:
        return 0.0
    rng = Random(seed)
    size = len(differences)
    above = 0
    for _ in range(samples):
        total = 0.0
        for _ in range(size):
            total += differences[rng.randrange(size)]
        if total > 0.0:
            above += 1
    return above / samples


def evaluate_candidate(
    records: Iterable[TaskRecord],
    *,
    candidate: RoutingPolicy,
    current: RoutingPolicy,
    clip: float = DEFAULT_WEIGHT_CLIP,
    bootstrap_samples: int = DEFAULT_BOOTSTRAP_SAMPLES,
    seed: int = 0,
) -> PolicyComparison:
    """Score ``candidate`` against ``current`` on the historical log."""

    decisions = logged_decisions(records)
    model = RewardModel.fit(decisions)
    behaviour = logging_probabilities(decisions)

    candidate_estimate = doubly_robust(
        decisions,
        target=policy_action_probabilities(candidate),
        logging=behaviour,
        model=model,
        clip=clip,
    )
    current_estimate = doubly_robust(
        decisions,
        target=policy_action_probabilities(current),
        logging=behaviour,
        model=model,
        clip=clip,
    )
    differences = [
        a - b
        for a, b in zip(
            candidate_estimate.per_decision,
            current_estimate.per_decision,
            strict=True,
        )
    ]
    return PolicyComparison(
        candidate=candidate_estimate,
        current=current_estimate,
        difference=candidate_estimate.value - current_estimate.value,
        probability_of_improvement=_probability_of_improvement(
            differences, samples=bootstrap_samples, seed=seed
        ),
        bootstrap_samples=bootstrap_samples,
        n_outcomes=len(decisions),
        seed=seed,
    )


def _changed_classes(
    candidate: RoutingPolicy, current: RoutingPolicy
) -> list[dict[str, str | None]]:
    """The ladders and first rungs the candidate would move."""

    changed: list[dict[str, str | None]] = []
    for key in sorted(set(candidate.classes) | set(current.classes)):
        before: ClassPolicy | None = current.classes.get(key)
        after: ClassPolicy | None = candidate.classes.get(key)
        if (
            before is not None
            and after is not None
            and (before.ladder_key, before.step_keys)
            == (after.ladder_key, after.step_keys)
        ):
            continue
        changed.append(
            {
                "class_key": key,
                "from_ladder": before.ladder_key if before else None,
                "to_ladder": after.ladder_key if after else None,
                "from_step": before.first_step if before and before.step_keys else None,
                "to_step": after.first_step if after and after.step_keys else None,
            }
        )
    return changed


def _difficulty_payload(
    policy: RoutingPolicy, replaced: RoutingPolicy
) -> dict[str, Any]:
    """The difficulty thresholds a journal record names, and their evidence.

    Empty when the version carries no thresholds — a project that states none
    journals none, rather than journalling a null nobody can read.

    @implements COM-340
    """

    thresholds = policy.difficulty
    if thresholds is None:
        return {}
    payload: dict[str, Any] = {
        "difficulty_thresholds_version": thresholds.thresholds_version,
        "difficulty_bands": {
            band.band.value: band.max_score for band in thresholds.bands
        },
        # The input aggregates of these thresholds, so the version can be
        # explained — and rolled back to — from the record itself.
        "difficulty_outcomes": {
            score: {"confirmed": value.confirmed, "successes": value.successes}
            for score, value in sorted(policy.difficulty_outcomes.items())
        },
    }
    before = replaced.difficulty
    if (
        before is not None
        and before.thresholds_version != thresholds.thresholds_version
    ):
        payload["difficulty_thresholds_source_version"] = before.thresholds_version
    return payload


class PolicyVersion(BaseModel):
    """One entry of the version journal.

    The aggregates travel inside :attr:`policy`, so a version is enough to
    recompute what it decided — which is what makes a rollback a restore and
    not a guess.
    """

    model_config = ConfigDict(extra="forbid")

    version: int
    policy: RoutingPolicy
    reason: str
    source_version: int | None = None
    comparison: PolicyComparison | None = None


class AcceptanceDecision(BaseModel):
    """Whether a candidate was applied, and the records that say so."""

    model_config = ConfigDict(extra="forbid")

    accepted: bool
    comparison: PolicyComparison
    threshold: float = DEFAULT_ACCEPTANCE_THRESHOLD
    version: int | None = None
    journal: list[RoutingJournalRecord] = Field(default_factory=list)


class PolicyVersionJournal:
    """Every policy version ever in force, and the one in force now.

    :meth:`propose` is the only way a new version is applied and
    :meth:`rollback` the only way an old one returns; both publish
    ``routing/updated``. A rejected candidate changes nothing and leaves a
    ``routing/rejected`` record with the numbers it was rejected on.
    """

    def __init__(self, initial: RoutingPolicy) -> None:
        self._versions: list[PolicyVersion] = [
            PolicyVersion(version=initial.version, policy=initial, reason="initial")
        ]

    # ── reading ──

    @property
    def active(self) -> RoutingPolicy:
        """The policy in force."""

        return self._versions[-1].policy

    @property
    def active_difficulty(self) -> DifficultyPolicy | None:
        """The difficulty thresholds in force — the accepted version's.

        A rejected candidate never reaches this: until the acceptance rule
        accepts a revision, the thresholds of the version already in force are
        the ones every estimate is computed with (COM-340).
        """

        return self.active.difficulty

    @property
    def versions(self) -> list[PolicyVersion]:
        return list(self._versions)

    def get(self, version: int) -> PolicyVersion | None:
        for entry in self._versions:
            if entry.version == version:
                return entry
        return None

    # ── writing ──

    def propose(
        self,
        candidate: RoutingPolicy,
        records: Iterable[TaskRecord],
        *,
        threshold: float = DEFAULT_ACCEPTANCE_THRESHOLD,
        clip: float = DEFAULT_WEIGHT_CLIP,
        bootstrap_samples: int = DEFAULT_BOOTSTRAP_SAMPLES,
        seed: int = 0,
    ) -> AcceptanceDecision:
        """Evaluate ``candidate`` on the log and apply it only if it clears
        ``threshold``."""

        current = self.active
        comparison = evaluate_candidate(
            records,
            candidate=candidate,
            current=current,
            clip=clip,
            bootstrap_samples=bootstrap_samples,
            seed=seed,
        )
        changed = _changed_classes(candidate, current)

        if comparison.probability_of_improvement < threshold:
            return AcceptanceDecision(
                accepted=False,
                comparison=comparison,
                threshold=threshold,
                version=current.version,
                journal=[
                    RoutingJournalRecord(
                        kind=ROUTING_REJECTED,
                        payload={
                            "candidate_version": candidate.version,
                            "active_version": current.version,
                            "threshold": threshold,
                            "changed": changed,
                            # The thresholds of the *rejected* candidate: the
                            # ones in force are the active version's, which
                            # this record deliberately leaves untouched.
                            **_difficulty_payload(candidate, current),
                            **comparison.summary(),
                        },
                    )
                ],
            )

        version = self._versions[-1].version + 1
        applied = candidate.model_copy(update={"version": version})
        self._versions.append(
            PolicyVersion(
                version=version,
                policy=applied,
                reason="accepted",
                source_version=current.version,
                comparison=comparison,
            )
        )
        return AcceptanceDecision(
            accepted=True,
            comparison=comparison,
            threshold=threshold,
            version=version,
            journal=[
                RoutingJournalRecord(
                    kind=ROUTING_UPDATED,
                    payload={
                        "version": version,
                        "source_version": current.version,
                        "reason": "accepted",
                        "threshold": threshold,
                        "changed": changed,
                        **_difficulty_payload(applied, current),
                        **comparison.summary(),
                    },
                )
            ],
        )

    def rollback(self, version: int) -> tuple[RoutingPolicy, RoutingJournalRecord]:
        """Put a previous version back in force, in one operation.

        The restored policy is appended as a new version rather than by
        truncating the journal: the history of what was in force when must
        stay readable, including the fact that it was rolled back.
        """

        source = self.get(version)
        if source is None:
            raise KeyError(f"no policy version {version}")

        replaced = self.active
        restored_version = self._versions[-1].version + 1
        restored = source.policy.model_copy(update={"version": restored_version})
        self._versions.append(
            PolicyVersion(
                version=restored_version,
                policy=restored,
                reason="rollback",
                source_version=version,
            )
        )
        record = RoutingJournalRecord(
            kind=ROUTING_UPDATED,
            payload={
                "version": restored_version,
                "source_version": version,
                "reason": "rollback",
                "replaced_version": replaced.version,
                "changed": _changed_classes(restored, replaced),
                **_difficulty_payload(restored, replaced),
            },
        )
        return restored, record
