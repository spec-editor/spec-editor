"""The difficulty thresholds: in the policy, recalibrated, versioned (COM-340)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from data.difficulty_policy import (
    SECTION,
    DifficultyPolicy,
    DifficultyPolicySchemaError,
    difficulty_section,
    load_difficulty_policy,
    write_difficulty_policy,
)
from data.routing_calibrator import (
    ROUTING_REJECTED,
    ROUTING_UPDATED,
    ClassPolicy,
    RoutingCalibrator,
    RoutingPolicy,
    difficulty_outcomes,
    recalibrate_difficulty,
)
from data.routing_policy_eval import DEFAULT_ACCEPTANCE_THRESHOLD, PolicyVersionJournal
from data.task_difficulty import estimate_difficulty
from data.task_record import DifficultyBand, TaskDifficulty
from tests.routing.conftest import FULL_LADDER, make_record

PROJECT = Path(__file__).resolve().parents[2]
CLASS = "role=coder|size=s|novelty=known|risk=low|domain=core"
CHEAP_STEP = "sonnet/medium"
DEAR_STEP = "opus/high"


def _shipped() -> DifficultyPolicy:
    """The thresholds the project actually ships, read from its policy file."""

    return load_difficulty_policy(PROJECT)


def _policy(step: str, *, version: int = 1, **fields) -> RoutingPolicy:
    return RoutingPolicy(
        version=version,
        classes={
            CLASS: ClassPolicy(class_key=CLASS, ladder_key=step, step_keys=[step])
        },
        **fields,
    )


def _history(**fields) -> list:
    """The log of test_policy_acceptance_dr: the cheap rung wins per dollar."""

    records = []
    for index in range(40):
        records.append(
            make_record(
                task_id=f"cheap-{index}",
                model="sonnet",
                effort="medium",
                verdict="confirmed" if index % 10 else "rejected",
                cost_usd=1.0,
                **fields,
            )
        )
    for index in range(40):
        records.append(
            make_record(
                task_id=f"dear-{index}",
                model="opus",
                effort="high",
                verdict="confirmed" if index % 2 else "rejected",
                cost_usd=10.0,
                **fields,
            )
        )
    return records


def _scored(score: int) -> TaskDifficulty:
    """An attempt that started at one difficulty score."""

    return TaskDifficulty(score=score, band=_shipped().band_of(score), incomplete=False)


def _outcomes(*, score: int, confirmed: int, successes: int, prefix: str) -> list:
    """``confirmed`` graded first attempts at ``score``, ``successes`` of them won."""

    return [
        make_record(
            task_id=f"{prefix}-{score}-{index}",
            verdict="confirmed" if index < successes else "rejected",
            difficulty=_scored(score),
        )
        for index in range(confirmed)
    ]


# ── the numbers live in the file, not in the code ──


def test_the_shipped_policy_states_every_number_the_estimate_needs():
    policy = _shipped()

    assert policy.thresholds_version == 1
    assert policy.size_weight("xl") == 3
    assert policy.size_weight("nothing-like-a-size") == 0
    assert policy.module_weight(1) == 0
    assert policy.module_weight(3) == 1
    assert policy.module_weight(9) == policy.module_weight_above
    assert policy.band_of(0) is DifficultyBand.LOW
    assert policy.band_of(policy.bands[-1].max_score + 1) is DifficultyBand.HIGH


def test_moving_a_boundary_in_the_file_moves_the_band_with_no_code_change(tmp_path):
    """The point of the section: an edit below re-bands a task on its own."""

    document = yaml.safe_load((PROJECT / "delivery" / "routing.yaml").read_text())
    section = dict(document[SECTION])
    section["bands"] = [
        {"band": "low", "max_score": 0, "success_floor": 0.9},
        {"band": "medium", "max_score": 1, "success_floor": 0.6},
    ]
    file = tmp_path / "routing.yaml"
    file.write_text(yaml.safe_dump({"version": 1, SECTION: section}))

    edited = load_difficulty_policy(file)
    sources = {
        "plan_task": {"approach": "do it", "acceptance": [{"command": "pytest -q"}]},
        "analyst_estimate": {"size": "l"},
        "fingerprint": {"modules": ["one"]},
    }

    assert (
        estimate_difficulty(policy=_shipped(), **sources).band is DifficultyBand.MEDIUM
    )
    assert estimate_difficulty(policy=edited, **sources).band is DifficultyBand.HIGH


def test_a_missing_or_mistyped_section_fails_the_load_instead_of_defaulting(tmp_path):
    empty = tmp_path / "no-section.yaml"
    empty.write_text(yaml.safe_dump({"version": 1, "policy_version": 1}))
    with pytest.raises(DifficultyPolicySchemaError, match=SECTION):
        load_difficulty_policy(empty)

    section = difficulty_section(_shipped())
    section["past_failure_wieght"] = section.pop("past_failure_weight")
    typo = tmp_path / "typo.yaml"
    typo.write_text(yaml.safe_dump({"version": 1, SECTION: section}))
    with pytest.raises(DifficultyPolicySchemaError, match="past_failure_wieght"):
        load_difficulty_policy(typo)


def test_a_band_may_not_claim_the_open_ended_top(tmp_path):
    section = difficulty_section(_shipped())
    section["bands"] = [
        *section["bands"],
        {"band": "high", "max_score": 9, "success_floor": 0.5},
    ]
    file = tmp_path / "high.yaml"
    file.write_text(yaml.safe_dump({"version": 1, SECTION: section}))

    with pytest.raises(DifficultyPolicySchemaError, match="high"):
        load_difficulty_policy(file)


def test_an_accepted_revision_can_be_written_back_without_touching_the_rest(tmp_path):
    file = tmp_path / "routing.yaml"
    file.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "policy_version": 7,
                "size_calibration": {"min_completed_tasks": 10},
                SECTION: difficulty_section(_shipped()),
            }
        )
    )

    revised = _shipped().with_boundaries([2, 5])
    write_difficulty_policy(revised, file)

    document = yaml.safe_load(file.read_text())
    assert document["policy_version"] == 7
    assert document["size_calibration"] == {"min_completed_tasks": 10}
    assert load_difficulty_policy(file) == revised
    assert revised.thresholds_version == 2


# ── recalibration: the outcomes of completed attempts, and nothing else ──


def test_only_graded_first_attempts_with_an_estimate_are_counted():
    counted = make_record(task_id="t1", verdict="confirmed", difficulty=_scored(1))
    ungraded = make_record(task_id="t2", verdict=None, difficulty=_scored(1))
    retry = make_record(
        task_id="t3", attempt=2, verdict="confirmed", difficulty=_scored(1)
    )
    unestimated = make_record(task_id="t4", verdict="confirmed")

    outcomes = difficulty_outcomes([counted, ungraded, retry, unestimated])

    assert list(outcomes) == ["1"]
    assert outcomes["1"].confirmed == 1
    assert outcomes["1"].successes == 1


def test_a_band_keeps_the_scores_whose_attempts_actually_succeeded():
    policy = _shipped()
    records = [
        # Score 0 and 1 hold up at the low band's floor…
        *_outcomes(score=0, confirmed=10, successes=10, prefix="a"),
        *_outcomes(score=1, confirmed=10, successes=10, prefix="b"),
        # …and so does 2, so the low band grows to hold it.
        *_outcomes(score=2, confirmed=10, successes=10, prefix="c"),
        # Score 3 fails half the time: below 0.9, above 0.6 — medium's.
        *_outcomes(score=3, confirmed=10, successes=7, prefix="d"),
        # Score 4 falls under the medium floor and ends that band.
        *_outcomes(score=4, confirmed=10, successes=2, prefix="e"),
    ]

    calibration = recalibrate_difficulty(policy, records)

    assert calibration.changed is True
    assert calibration.thresholds.thresholds_version == policy.thresholds_version + 1
    assert [band.max_score for band in calibration.thresholds.bands] == [2, 3]
    assert calibration.previous_thresholds_version == policy.thresholds_version
    # The input aggregates travel with the candidate.
    assert calibration.outcomes["2"].confirmed == 10
    assert calibration.outcomes["4"].successes == 2
    assert "version 1 → 2" in calibration.reason


def test_a_score_with_too_little_evidence_moves_nothing():
    policy = _shipped()
    thin = [
        *_outcomes(score=2, confirmed=policy.min_outcomes - 1, successes=0, prefix="a"),
        *_outcomes(score=3, confirmed=policy.min_outcomes - 1, successes=0, prefix="b"),
    ]

    calibration = recalibrate_difficulty(policy, thin)

    assert calibration.changed is False
    assert calibration.thresholds == policy
    assert [band.max_score for band in calibration.thresholds.bands] == [1, 4]
    assert "unchanged at version 1" in calibration.reason


def test_recalibration_is_deterministic_and_order_independent():
    policy = _shipped()
    records = [
        *_outcomes(score=0, confirmed=10, successes=10, prefix="a"),
        *_outcomes(score=1, confirmed=12, successes=6, prefix="b"),
    ]

    once = recalibrate_difficulty(policy, records)
    again = recalibrate_difficulty(policy, list(reversed(records)))

    assert once == again
    # Score 1 won half its attempts: below the low floor and below the medium
    # one, so both bands give it up — and they stay strictly ascending rather
    # than collapsing onto each other, which leaves medium holding just 1.
    assert [band.max_score for band in once.thresholds.bands] == [0, 1]


def test_the_bands_stay_ascending_when_the_evidence_would_squeeze_one_out():
    policy = _shipped()
    records = [
        *_outcomes(score=0, confirmed=10, successes=10, prefix="a"),
        *_outcomes(score=1, confirmed=10, successes=10, prefix="b"),
        *_outcomes(score=2, confirmed=10, successes=10, prefix="c"),
        *_outcomes(score=3, confirmed=10, successes=1, prefix="d"),
    ]

    boundaries = [
        band.max_score
        for band in recalibrate_difficulty(policy, records).thresholds.bands
    ]

    assert boundaries == [2, 3]
    assert boundaries[0] < boundaries[1]


# ── the calibrator proposes; the acceptance rule in force decides ──


def test_the_calibrator_carries_a_candidate_and_leaves_the_thresholds_in_force():
    shipped = _shipped()
    calibrator = RoutingCalibrator(
        ladders={CLASS: [FULL_LADDER]}, difficulty=shipped, recompute_every=1
    )
    records = [
        *_outcomes(score=0, confirmed=10, successes=10, prefix="a"),
        *_outcomes(score=1, confirmed=10, successes=10, prefix="b"),
        *_outcomes(score=2, confirmed=10, successes=10, prefix="c"),
    ]

    candidate = calibrator.recompute(records)

    assert candidate.difficulty is not None
    assert candidate.difficulty.thresholds_version == 2
    assert candidate.difficulty_outcomes["2"].confirmed == 10
    # Recomputing does not put the candidate in force; accepting it does.
    assert calibrator.difficulty_in_force == shipped
    calibrator.adopt_difficulty(candidate.difficulty)
    assert calibrator.difficulty_in_force == candidate.difficulty


def test_a_project_without_thresholds_gets_no_candidate_and_no_error():
    calibrator = RoutingCalibrator(ladders={CLASS: [FULL_LADDER]}, recompute_every=1)

    policy = calibrator.recompute(_history())

    assert policy.difficulty is None
    assert policy.difficulty_outcomes == {}
    assert calibrator.difficulty_in_force is None


def test_until_a_revision_is_accepted_the_previous_thresholds_apply():
    in_force = _shipped()
    revised = in_force.with_boundaries([3, 6])
    journal = PolicyVersionJournal(_policy(CHEAP_STEP, version=1, difficulty=in_force))

    # A candidate the log does not support: rejected, and with it its thresholds.
    decision = journal.propose(
        _policy(DEAR_STEP, difficulty=revised),
        _history(difficulty=_scored(2)),
        seed=1,
        bootstrap_samples=400,
    )

    assert decision.accepted is False
    assert journal.active_difficulty == in_force
    assert journal.active_difficulty.thresholds_version == 1
    (record,) = decision.journal
    assert record.kind == ROUTING_REJECTED
    # The refusal names the thresholds it refused, with their numbers.
    assert record.payload["difficulty_thresholds_version"] == 2
    assert record.payload["difficulty_bands"] == {"low": 3, "medium": 6}


def test_an_accepted_revision_is_journalled_with_its_input_aggregates():
    in_force = _shipped()
    revised = in_force.with_boundaries([2, 5])
    records = _history(difficulty=_scored(2))
    outcomes = difficulty_outcomes(records)
    journal = PolicyVersionJournal(_policy(DEAR_STEP, version=1, difficulty=in_force))

    decision = journal.propose(
        _policy(CHEAP_STEP, difficulty=revised, difficulty_outcomes=outcomes),
        records,
        seed=1,
        bootstrap_samples=400,
    )

    assert decision.accepted is True
    assert (
        decision.comparison.probability_of_improvement >= DEFAULT_ACCEPTANCE_THRESHOLD
    )
    assert journal.active_difficulty == revised
    (record,) = decision.journal
    assert record.kind == ROUTING_UPDATED
    assert record.payload["difficulty_thresholds_version"] == 2
    assert record.payload["difficulty_thresholds_source_version"] == 1
    assert record.payload["difficulty_outcomes"] == {
        "2": {"confirmed": 80, "successes": 56}
    }
    # The version kept in the journal carries the thresholds and the aggregates,
    # so what the revision was decided on is readable off the version itself.
    latest = journal.versions[-1]
    assert latest.policy.difficulty == revised
    assert latest.policy.difficulty_outcomes == outcomes


def test_rolling_back_restores_the_previous_thresholds_in_one_operation():
    in_force = _shipped()
    revised = in_force.with_boundaries([2, 5])
    journal = PolicyVersionJournal(_policy(DEAR_STEP, version=1, difficulty=in_force))
    journal.propose(
        _policy(CHEAP_STEP, difficulty=revised),
        _history(difficulty=_scored(2)),
        seed=1,
        bootstrap_samples=400,
    )
    assert journal.active_difficulty == revised

    restored, record = journal.rollback(1)

    assert restored.difficulty == in_force
    assert journal.active_difficulty == in_force
    assert record.kind == ROUTING_UPDATED
    assert record.payload["reason"] == "rollback"
    assert record.payload["source_version"] == 1
    assert record.payload["difficulty_thresholds_version"] == 1
    assert record.payload["difficulty_thresholds_source_version"] == 2
