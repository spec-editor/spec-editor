"""Tests for :mod:`data.text_replay_gate` — the text-role acceptance gate (COM-104)."""

from __future__ import annotations

import pytest

from data.minibatch import MIN_LOGS, build_minibatch
from data.task_record import TaskClass, TaskRecord, TaskRecordStore
from data.text_replay_gate import (
    InstanceScore,
    ReplayGateDecision,
    ReplayGateVerdict,
    evaluate_replay_gate,
)

CLASS = TaskClass(size="s", novelty="known", risk="low", domain="requirements")


def _record(task_id: str) -> TaskRecord:
    return TaskRecord(
        task_id=task_id,
        plan_id="P-1",
        role="analyst",
        attempt=1,
        **{"class": CLASS},
        goal=f"analyse {task_id}",
    )


def _store(count: int) -> TaskRecordStore:
    store = TaskRecordStore()
    for index in range(count):
        store.upsert(_record(f"T-{index:02d}"))
    return store


def _ready_batch(count: int = MIN_LOGS):
    return build_minibatch("analyst", CLASS, _store(count))


def _uniform_scorer(base: float, candidate: float):
    def scorer(item) -> InstanceScore:
        return InstanceScore(
            log_id=item.log_id, base_score=base, candidate_score=candidate
        )

    return scorer


def _validator_and_judge_scorer(
    validator_pass: dict[str, tuple[bool, bool]],
    judge_scores: dict[str, tuple[float, float]],
):
    """A :data:`Scorer` built from a deterministic validator plus a mock judge.

    ``validator_pass`` and ``judge_scores`` are keyed by log id, each mapping
    to a ``(base, candidate)`` pair — the validator's pass/fail and the
    judge's 0..1 grade for that input under each version. The per-side score
    is the mean of the two, mirroring COM-104's "deterministic
    validators plus a judge" without calling either for real.
    """

    def scorer(item) -> InstanceScore:
        base_pass, candidate_pass = validator_pass[item.log_id]
        base_judge, candidate_judge = judge_scores[item.log_id]
        return InstanceScore(
            log_id=item.log_id,
            base_score=(float(base_pass) + base_judge) / 2,
            candidate_score=(float(candidate_pass) + candidate_judge) / 2,
        )

    return scorer


def test_evaluator_accepts_on_fixtures_from_a_validator_and_a_mock_judge() -> None:
    batch = _ready_batch()
    log_ids = [item.log_id for item in batch.selection + batch.holdout]
    validator_pass = {
        log_id: (index % 2 == 0, True) for index, log_id in enumerate(log_ids)
    }
    judge_scores = dict.fromkeys(log_ids, (0.4, 0.9))

    decision = evaluate_replay_gate(
        batch, _validator_and_judge_scorer(validator_pass, judge_scores)
    )

    assert decision.verdict is ReplayGateVerdict.ACCEPTED
    assert all(
        not score.regressed
        for score in (*decision.selection_scores, *decision.holdout_scores)
    )


def test_evaluator_rejects_when_the_mock_judge_regresses_one_instance() -> None:
    batch = _ready_batch()
    log_ids = [item.log_id for item in batch.selection + batch.holdout]
    validator_pass = dict.fromkeys(log_ids, (True, True))
    judge_scores = dict.fromkeys(log_ids, (0.5, 0.9))
    regressed_id = log_ids[0]
    judge_scores[regressed_id] = (0.9, 0.1)

    decision = evaluate_replay_gate(
        batch, _validator_and_judge_scorer(validator_pass, judge_scores)
    )

    assert decision.verdict is ReplayGateVerdict.REJECTED
    assert regressed_id in decision.reason


def test_awaiting_data_batch_is_not_scored_at_all() -> None:
    batch = build_minibatch("analyst", CLASS, _store(MIN_LOGS - 1))
    calls: list[str] = []

    def scorer(item) -> InstanceScore:
        calls.append(item.log_id)
        return InstanceScore(log_id=item.log_id, base_score=0.0, candidate_score=1.0)

    decision = evaluate_replay_gate(batch, scorer)

    assert decision.verdict is ReplayGateVerdict.AWAITING_DATA
    assert not decision.accepted
    assert calls == []
    assert decision.reason


def test_improvement_on_both_sets_with_no_regression_is_accepted() -> None:
    batch = _ready_batch()

    decision = evaluate_replay_gate(batch, _uniform_scorer(base=0.5, candidate=0.8))

    assert decision.verdict is ReplayGateVerdict.ACCEPTED
    assert decision.accepted
    assert decision.reason == ""
    assert len(decision.selection_scores) == len(batch.selection)
    assert len(decision.holdout_scores) == len(batch.holdout)


def test_single_instance_regression_rejects_despite_aggregate_improvement() -> None:
    batch = _ready_batch()
    regressed_id = batch.selection[0].log_id

    def scorer(item) -> InstanceScore:
        if item.log_id == regressed_id:
            return InstanceScore(
                log_id=item.log_id, base_score=0.9, candidate_score=0.1
            )
        return InstanceScore(log_id=item.log_id, base_score=0.5, candidate_score=0.95)

    decision = evaluate_replay_gate(batch, scorer)

    assert decision.verdict is ReplayGateVerdict.REJECTED
    assert regressed_id in decision.reason


def test_no_improvement_on_selection_set_rejects() -> None:
    batch = _ready_batch()

    decision = evaluate_replay_gate(batch, _uniform_scorer(base=0.7, candidate=0.7))

    assert decision.verdict is ReplayGateVerdict.REJECTED
    assert "selection" in decision.reason


def test_selection_improvement_not_confirmed_on_holdout_rejects() -> None:
    batch = _ready_batch()
    holdout_ids = {item.log_id for item in batch.holdout}

    def scorer(item) -> InstanceScore:
        if item.log_id in holdout_ids:
            return InstanceScore(
                log_id=item.log_id, base_score=0.6, candidate_score=0.6
            )
        return InstanceScore(log_id=item.log_id, base_score=0.4, candidate_score=0.9)

    decision = evaluate_replay_gate(batch, scorer)

    assert decision.verdict is ReplayGateVerdict.REJECTED
    assert "holdout" in decision.reason


def test_every_batch_input_is_scored_exactly_once() -> None:
    batch = _ready_batch(20)
    calls: list[str] = []

    def scorer(item) -> InstanceScore:
        calls.append(item.log_id)
        return InstanceScore(log_id=item.log_id, base_score=0.5, candidate_score=0.9)

    evaluate_replay_gate(batch, scorer)

    expected = [item.log_id for item in batch.selection] + [
        item.log_id for item in batch.holdout
    ]
    assert calls == expected


def test_accepted_decision_rejects_a_reason() -> None:
    with pytest.raises(ValueError, match="accepted decision carries no reason"):
        ReplayGateDecision(
            verdict=ReplayGateVerdict.ACCEPTED, reason="should not be here"
        )


def test_rejected_decision_requires_a_reason() -> None:
    with pytest.raises(ValueError, match="rejected decision must carry a reason"):
        ReplayGateDecision(verdict=ReplayGateVerdict.REJECTED)


def test_awaiting_data_decision_requires_a_reason() -> None:
    with pytest.raises(ValueError, match="awaiting_data decision must carry a reason"):
        ReplayGateDecision(verdict=ReplayGateVerdict.AWAITING_DATA)
