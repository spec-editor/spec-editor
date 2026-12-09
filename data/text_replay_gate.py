"""The text-role acceptance gate: verdict on a SOUL/skill candidate (COM-104).

:mod:`data.minibatch` builds the replay batch — a selection set and a
holdout set of past inputs, or ``awaiting_data`` when the journal does not
hold enough of the class yet — but decides nothing. This module is the
decision itself: given a built :class:`~data.minibatch.Minibatch` and a
:data:`Scorer` port that replays one input under the base version and the
candidate and grades both (COM-104's "deterministic validators plus
a judge"), :func:`evaluate_replay_gate` folds the per-instance scores into one
verdict.

Three rules, applied in the order COM-104 states them, and all three must
hold for a candidate to be accepted:

* **Pareto over instances.** No single instance may regress — a candidate
  that scores below the base on even one input of the batch (selection or
  holdout) is rejected outright, whatever the aggregates say.
* **Improvement on the selection set.** The candidate's mean score over
  :attr:`~data.minibatch.Minibatch.selection` must exceed the base's.
* **Confirmation on the holdout set.** The same must hold over
  :attr:`~data.minibatch.Minibatch.holdout` — inputs the candidate was not
  tuned against — so a candidate that only overfits the selection set is
  still rejected.

A batch that never reached ``ready`` (fewer than
:data:`~data.minibatch.MIN_LOGS` usable logs) is not evaluated at all: the
verdict is :attr:`ReplayGateVerdict.AWAITING_DATA` and the candidate stays
unapplied, per COM-104.

This module runs no validator and no judge itself, and it never writes
anything — applying an accepted candidate, or recording a rejected one, is
the caller's job.

@implements COM-104
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from data.minibatch import Minibatch, MinibatchInput

__all__ = [
    "InstanceScore",
    "ReplayGateDecision",
    "ReplayGateVerdict",
    "Scorer",
    "aggregate_scores",
    "evaluate_replay_gate",
]


class ReplayGateVerdict(StrEnum):
    """The three outcomes COM-104 names for a candidate."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"
    AWAITING_DATA = "awaiting_data"


class InstanceScore(BaseModel):
    """One minibatch input's base and candidate score.

    A single number per side, already folding together the deterministic
    validators and the judge COM-104 requires — this module compares the two
    numbers, it does not compute them.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    log_id: str
    base_score: float
    candidate_score: float

    @property
    def regressed(self) -> bool:
        """Whether the candidate scored strictly below the base here."""

        return self.candidate_score < self.base_score

    @property
    def delta(self) -> float:
        """The candidate's score minus the base's on this one instance."""

        return self.candidate_score - self.base_score


#: Scores one minibatch input under both versions. A port on purpose: this
#: module never runs a validator or a judge itself, so the accept/reject
#: logic below is exercised with a deterministic fake, no model call and no
#: real task execution.
Scorer = Callable[[MinibatchInput], InstanceScore]


class ReplayGateDecision(BaseModel):
    """The gate's verdict on one candidate, with the evidence it was read from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    verdict: ReplayGateVerdict
    reason: str = ""
    selection_scores: tuple[InstanceScore, ...] = Field(default_factory=tuple)
    holdout_scores: tuple[InstanceScore, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _reason_matches_verdict(self) -> ReplayGateDecision:
        if self.verdict is ReplayGateVerdict.ACCEPTED and self.reason:
            raise ValueError("an accepted decision carries no reason")
        if self.verdict is not ReplayGateVerdict.ACCEPTED and not self.reason:
            raise ValueError(f"a {self.verdict.value} decision must carry a reason")
        return self

    @property
    def accepted(self) -> bool:
        """Whether the candidate may be applied."""

        return self.verdict is ReplayGateVerdict.ACCEPTED


def _mean(scores: Sequence[InstanceScore], attr: str) -> float:
    values = [getattr(score, attr) for score in scores]
    return sum(values) / len(values) if values else 0.0


def aggregate_scores(scores: Sequence[InstanceScore]) -> dict[str, float]:
    """The mean base and candidate score over ``scores`` — ``0.0``/``0.0`` if empty.

    Shared by a caller that journals a gate decision (COM-106's audit trail)
    to report the same selection/holdout aggregates the gate itself decided
    on, rather than recomputing them differently.
    """

    return {
        "base": _mean(scores, "base_score"),
        "candidate": _mean(scores, "candidate_score"),
    }


def evaluate_replay_gate(minibatch: Minibatch, scorer: Scorer) -> ReplayGateDecision:
    """COM-104's verdict on the candidate ``scorer`` was built against.

    ``minibatch`` is expected to come from
    :func:`~data.minibatch.build_minibatch`. When it is not
    :attr:`~data.minibatch.Minibatch.ready` the candidate is not scored at
    all — the verdict is :attr:`ReplayGateVerdict.AWAITING_DATA` — since
    there is nothing yet to replay it on.

    Otherwise every input of ``minibatch`` (selection, then holdout) is
    scored once via ``scorer``, and the verdict follows COM-104's three
    rules in order: any single-instance regression rejects outright; short
    of that, the candidate must improve the mean score on the selection set
    and confirm the improvement on the holdout set. Only a candidate that
    clears all three is :attr:`ReplayGateVerdict.ACCEPTED`.
    """

    if not minibatch.ready:
        return ReplayGateDecision(
            verdict=ReplayGateVerdict.AWAITING_DATA,
            reason=(
                f"only {minibatch.provenance.candidates} log(s) of "
                f"{minibatch.provenance.class_key!r}; the candidate is not applied"
            ),
        )

    selection_scores = tuple(scorer(item) for item in minibatch.selection)
    holdout_scores = tuple(scorer(item) for item in minibatch.holdout)

    regressed = [
        score for score in (*selection_scores, *holdout_scores) if score.regressed
    ]
    if regressed:
        ids = ", ".join(score.log_id for score in regressed)
        return ReplayGateDecision(
            verdict=ReplayGateVerdict.REJECTED,
            reason=f"candidate regressed on {len(regressed)} instance(s): {ids}",
            selection_scores=selection_scores,
            holdout_scores=holdout_scores,
        )

    selection_base = _mean(selection_scores, "base_score")
    selection_candidate = _mean(selection_scores, "candidate_score")
    if selection_candidate <= selection_base:
        return ReplayGateDecision(
            verdict=ReplayGateVerdict.REJECTED,
            reason="no aggregate improvement over the base on the selection set",
            selection_scores=selection_scores,
            holdout_scores=holdout_scores,
        )

    if _mean(holdout_scores, "candidate_score") <= _mean(holdout_scores, "base_score"):
        return ReplayGateDecision(
            verdict=ReplayGateVerdict.REJECTED,
            reason="selection improvement not confirmed on the holdout set",
            selection_scores=selection_scores,
            holdout_scores=holdout_scores,
        )

    return ReplayGateDecision(
        verdict=ReplayGateVerdict.ACCEPTED,
        selection_scores=selection_scores,
        holdout_scores=holdout_scores,
    )
