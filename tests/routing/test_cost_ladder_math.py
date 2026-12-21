"""The cascade E, the smoothing bounds and the ladder choice (COM-097)."""

from __future__ import annotations

import pytest

from data.routing_calibrator import (
    ROUTING_DEGRADED,
    ClassAggregates,
    Ladder,
    RoutingCalibrator,
    Step,
    StepStats,
    aggregate_class,
    form_candidate_ladders,
    ladder_expected_cost,
    ladder_success_probability,
    optimize_ladder_points,
    select_ladder,
    smoothed_success_probability,
)
from tests.routing.conftest import CHEAP, FULL_LADDER, MID, SHORT_LADDER, make_record

CLASS = "role=coder|size=s|novelty=known|risk=low|domain=core"


# ── the formula ──


def test_three_step_cascade_matches_the_written_formula():
    costs = [1.0, 4.0, 9.0]
    probabilities = [0.5, 0.6, 0.7]

    expected = 1.0 + 0.5 * (4.0 + 0.4 * 9.0) + 0.25 * 3.0 + 2.0

    assert ladder_expected_cost(
        costs,
        probabilities,
        attempt_cost_usd=0.25,
        attempts_expected=3.0,
        rework_cost_usd=2.0,
    ) == pytest.approx(expected)


def test_single_step_ladder_costs_its_only_step():
    assert ladder_expected_cost([2.5], [0.9]) == pytest.approx(2.5)


def test_success_probability_is_one_minus_the_product_of_failures():
    assert ladder_success_probability([0.5, 0.6, 0.7]) == pytest.approx(
        1.0 - 0.5 * 0.4 * 0.3
    )


def test_a_ladder_needs_one_probability_per_step():
    with pytest.raises(ValueError):
        ladder_expected_cost([1.0, 2.0], [0.5])


# ── smoothing ──


@pytest.mark.parametrize(
    ("successes", "trials"),
    [(0, 0), (0, 1), (1, 1), (0, 50), (50, 50), (3, 7)],
)
def test_smoothed_probability_is_strictly_inside_the_unit_interval(successes, trials):
    value = smoothed_success_probability(successes, trials, prior=0.5, strength=2.0)

    assert 0.0 < value < 1.0


@pytest.mark.parametrize("prior", [0.0, 1.0])
def test_a_degenerate_prior_still_yields_an_interior_probability(prior):
    assert 0.0 < smoothed_success_probability(0, 0, prior=prior) < 1.0
    assert 0.0 < smoothed_success_probability(9, 9, prior=prior) < 1.0


def test_smoothing_pulls_a_thin_step_towards_the_class_prior():
    prior = 0.4
    # One win out of one is not evidence of certainty.
    assert smoothed_success_probability(
        1, 1, prior=prior, strength=2.0
    ) == pytest.approx((1 + 2.0 * 0.4) / 3.0)


def test_more_observations_move_the_estimate_away_from_the_prior():
    thin = smoothed_success_probability(1, 1, prior=0.2)
    thick = smoothed_success_probability(40, 40, prior=0.2)

    assert thick > thin


def test_impossible_counts_are_rejected():
    with pytest.raises(ValueError):
        smoothed_success_probability(3, 2, prior=0.5)


def test_zero_strength_is_rejected_because_it_breaks_the_open_interval():
    with pytest.raises(ValueError):
        smoothed_success_probability(1, 1, prior=0.5, strength=0.0)


# ── selection ──


def _aggregates(**by_step: StepStats) -> ClassAggregates:
    return ClassAggregates(
        class_key=CLASS,
        risk="low",
        confirmed_outcomes=sum(stats.trials for stats in by_step.values()),
        by_step=dict(by_step),
        prior=0.5,
    )


def test_the_cheapest_ladder_over_the_threshold_wins():
    # The short ladder is cheap but its one rung is weak; the full ladder
    # clears the threshold and is the only eligible one.
    aggregates = _aggregates(
        **{
            "sonnet/medium": StepStats(
                successes=5, trials=10, cost_attempts=10, cost_usd_total=10.0
            ),
            "opus/medium": StepStats(
                successes=18, trials=20, cost_attempts=20, cost_usd_total=80.0
            ),
            "opus/high": StepStats(
                successes=19, trials=20, cost_attempts=20, cost_usd_total=180.0
            ),
        }
    )

    choice = select_ladder([SHORT_LADDER, FULL_LADDER], aggregates, threshold=0.9)

    assert choice.ladder_key == "full"
    assert choice.degraded is False
    assert choice.journal == []


def test_among_eligible_ladders_the_minimal_expected_cost_wins():
    # Both ladders clear a low threshold; the cheap one must win on E.
    aggregates = _aggregates(
        **{
            "sonnet/medium": StepStats(
                successes=9, trials=10, cost_attempts=10, cost_usd_total=10.0
            ),
            "opus/medium": StepStats(
                successes=9, trials=10, cost_attempts=10, cost_usd_total=40.0
            ),
            "opus/high": StepStats(
                successes=9, trials=10, cost_attempts=10, cost_usd_total=90.0
            ),
        }
    )

    choice = select_ladder([SHORT_LADDER, FULL_LADDER], aggregates, threshold=0.5)

    assert choice.ladder_key == "short"
    assert choice.chosen.expected_cost < next(
        e.expected_cost for e in choice.evaluations if e.ladder_key == "full"
    )


def test_no_ladder_over_the_threshold_gives_a_degraded_max_probability_choice():
    aggregates = _aggregates(
        **{
            "sonnet/medium": StepStats(
                successes=1, trials=20, cost_attempts=20, cost_usd_total=20.0
            ),
            "opus/medium": StepStats(
                successes=2, trials=20, cost_attempts=20, cost_usd_total=80.0
            ),
            "opus/high": StepStats(
                successes=3, trials=20, cost_attempts=20, cost_usd_total=180.0
            ),
        }
    )

    choice = select_ladder([SHORT_LADDER, FULL_LADDER], aggregates, threshold=0.99)

    assert choice.degraded is True
    # The best chance available, not the cheapest: three rungs beat one.
    assert choice.ladder_key == "full"
    assert [record.kind for record in choice.journal] == [ROUTING_DEGRADED]
    payload = choice.journal[0].payload
    assert payload["threshold"] == 0.99
    assert payload["success_probability"] == pytest.approx(
        choice.chosen.success_probability
    )
    assert {entry["ladder_key"] for entry in payload["candidates"]} == {"short", "full"}


def test_selection_ignores_the_order_the_ladders_arrived_in():
    aggregates = _aggregates(**{"sonnet/medium": StepStats(successes=9, trials=10)})

    forward = select_ladder([SHORT_LADDER, FULL_LADDER], aggregates, threshold=0.5)
    backward = select_ladder([FULL_LADDER, SHORT_LADDER], aggregates, threshold=0.5)

    assert forward.ladder_key == backward.ladder_key
    assert forward.evaluations == backward.evaluations


def test_a_step_nobody_costed_is_priced_at_its_declared_cost():
    aggregates = _aggregates(**{"sonnet/medium": StepStats(successes=5, trials=10)})

    evaluation = select_ladder([SHORT_LADDER], aggregates, threshold=0.0).chosen

    assert evaluation.step_costs == [CHEAP.cost_usd]


def test_an_empty_allowed_set_is_an_error_not_an_empty_choice():
    with pytest.raises(ValueError):
        select_ladder([], _aggregates(), threshold=0.5)


# ── aggregation ──


def test_only_confirmed_outcomes_reach_the_aggregates():
    records = [
        make_record(task_id="t1", verdict="confirmed"),
        make_record(task_id="t2", verdict="rejected"),
        make_record(task_id="t3", verdict=None),
    ]

    aggregates = aggregate_class(records, key=CLASS)

    assert aggregates.confirmed_outcomes == 2
    assert aggregates.stats("sonnet/medium").trials == 2
    assert aggregates.stats("sonnet/medium").successes == 1
    assert aggregates.prior == pytest.approx(0.5)


def test_aggregates_carry_the_mean_measured_cost_of_a_step():
    records = [
        make_record(task_id="t1", cost_usd=2.0),
        make_record(task_id="t2", cost_usd=4.0),
    ]

    assert aggregate_class(records, key=CLASS).stats(
        "sonnet/medium"
    ).mean_cost_usd == pytest.approx(3.0)


def test_a_step_nobody_measured_reports_no_mean_cost_rather_than_zero():
    records = [make_record(task_id="t1", cost_usd=None)]

    assert (
        aggregate_class(records, key=CLASS).stats("sonnet/medium").mean_cost_usd is None
    )


# ── recompute cadence ──


def _calibrator(every: int = 3) -> RoutingCalibrator:
    return RoutingCalibrator(
        ladders={CLASS: [SHORT_LADDER, FULL_LADDER]},
        default_threshold=0.5,
        recompute_every=every,
    )


def test_the_active_policy_is_served_unchanged_between_recomputes():
    calibrator = _calibrator()
    records = [make_record(task_id=f"t{i}") for i in range(6)]
    first = calibrator.recompute(records)

    assert calibrator.note_completed() is False
    assert calibrator.serve() is first
    assert calibrator.note_completed() is False
    assert calibrator.serve().version == first.version


def test_a_recompute_falls_due_after_n_completed_tasks_and_bumps_the_version():
    calibrator = _calibrator(every=3)
    records = [make_record(task_id=f"t{i}") for i in range(6)]
    first = calibrator.recompute(records)

    calibrator.note_completed(2)
    assert calibrator.due is False
    assert calibrator.note_completed() is True

    second = calibrator.recompute(records)
    assert second.version == first.version + 1
    assert calibrator.completed_since_recompute == 0
    assert calibrator.due is False


def test_recompute_is_deterministic_over_the_same_history():
    records = [make_record(task_id=f"t{i}") for i in range(6)]

    one = _calibrator().recompute(records)
    other = _calibrator().recompute(list(reversed(records)))

    assert one.model_dump() == other.model_dump()


def test_a_class_with_no_allowed_ladder_is_not_invented():
    calibrator = RoutingCalibrator(ladders={}, recompute_every=1)

    policy = calibrator.recompute([make_record(task_id="t1")])

    assert policy.classes == {}
    assert CLASS in policy.aggregates


def test_the_policy_records_the_ladder_and_its_first_step():
    calibrator = _calibrator()
    policy = calibrator.recompute([make_record(task_id=f"t{i}") for i in range(6)])

    class_policy = policy.classes[CLASS]
    assert class_policy.step_keys[0] == class_policy.first_step
    assert class_policy.ladder_key in {"short", "full"}


def test_recompute_every_must_count_at_least_one_task():
    with pytest.raises(ValueError):
        RoutingCalibrator(ladders={}, recompute_every=0)


def test_declared_step_costs_survive_a_ladder_with_one_unmeasured_rung():
    ladder = Ladder(key="pair", steps=[CHEAP, Step(key="opus/medium", cost_usd=4.0)])
    aggregates = _aggregates(
        **{
            "sonnet/medium": StepStats(
                successes=5, trials=10, cost_attempts=10, cost_usd_total=30.0
            ),
        }
    )

    evaluation = select_ladder([ladder], aggregates, threshold=0.0).chosen

    assert evaluation.step_costs == [3.0, MID.cost_usd]


# ── COM-097 acceptance numbers ──


def test_com097_expected_cost_and_success_probability_for_the_reference_ladder():
    costs, probabilities = [1.0, 3.0, 9.0], [0.5, 0.6, 0.9]

    assert ladder_expected_cost(
        costs, probabilities, attempt_cost_usd=0.0, rework_cost_usd=0.0
    ) == pytest.approx(4.3)
    assert ladder_success_probability(probabilities) == pytest.approx(0.98)


@pytest.mark.parametrize(("successes", "trials"), [(0, 0), (5, 5)])
def test_com097_smoothed_p_is_strictly_inside_zero_one(successes, trials):
    assert 0.0 < smoothed_success_probability(successes, trials) < 1.0


def _fixed_evaluation(key: str, cost: float, probability: float, threshold: float):
    from data.routing_calibrator import LadderEvaluation

    return LadderEvaluation(
        ladder_key=key,
        step_keys=[key],
        expected_cost=cost,
        success_probability=probability,
        meets_threshold=probability >= threshold,
    )


def _ladders(*keys: str) -> list[Ladder]:
    return [Ladder(key=key, steps=[Step(key=f"{key}/x", cost_usd=1.0)]) for key in keys]


def test_com097_select_ladder_picks_c_at_threshold_09(monkeypatch):
    import data.routing_calibrator as module

    table = {"A": (5.0, 0.95), "B": (3.0, 0.85), "C": (4.0, 0.92)}
    monkeypatch.setattr(
        module,
        "evaluate_ladder",
        lambda ladder, aggregates, *, threshold, prior_strength: _fixed_evaluation(
            ladder.key, *table[ladder.key], threshold
        ),
    )

    choice = select_ladder(_ladders("A", "B", "C"), _aggregates(), threshold=0.9)

    assert choice.ladder_key == "C"
    assert choice.degraded is False


def test_com097_select_ladder_degrades_to_max_probability_when_none_clears(
    monkeypatch,
):
    import data.routing_calibrator as module

    table = {"A": (5.0, 0.7), "B": (3.0, 0.6), "C": (4.0, 0.8)}
    monkeypatch.setattr(
        module,
        "evaluate_ladder",
        lambda ladder, aggregates, *, threshold, prior_strength: _fixed_evaluation(
            ladder.key, *table[ladder.key], threshold
        ),
    )

    choice = select_ladder(_ladders("A", "B", "C"), _aggregates(), threshold=0.9)

    assert choice.ladder_key == "C"
    assert choice.degraded is True
    assert [record.kind for record in choice.journal] == [ROUTING_DEGRADED]


def test_optimize_ladder_points_prunes_low_roi_helium_high():
    steps = [
        Step(key="gemini-helium/medium", cost_usd=0.15),
        Step(key="gemini-helium/high", cost_usd=1.20),
        Step(key="gemini-neon/medium", cost_usd=0.40),
        Step(key="gemini-carbon/high", cost_usd=4.40),
    ]
    assert len(form_candidate_ladders(steps)) == 15

    aggregates = _aggregates(
        **{
            "gemini-helium/medium": StepStats(
                successes=11, trials=20, cost_attempts=20, cost_usd_total=3.0
            ),
            "gemini-helium/high": StepStats(
                successes=4, trials=20, cost_attempts=20, cost_usd_total=24.0
            ),
            "gemini-neon/medium": StepStats(
                successes=11, trials=20, cost_attempts=20, cost_usd_total=8.0
            ),
            "gemini-carbon/high": StepStats(
                successes=19, trials=20, cost_attempts=20, cost_usd_total=88.0
            ),
        }
    )

    choice = optimize_ladder_points(steps, aggregates, threshold=0.9)
    assert not choice.degraded
    assert "gemini-helium/high" not in choice.ladder_key
    assert "gemini-helium/medium" in choice.ladder_key


def test_optimize_ladder_points_prunes_weak_helium_medium():
    steps = [
        Step(key="gemini-helium/medium", cost_usd=0.40),
        Step(key="gemini-helium/high", cost_usd=0.35),
        Step(key="gemini-neon/medium", cost_usd=0.60),
        Step(key="gemini-carbon/high", cost_usd=4.40),
    ]
    aggregates = _aggregates(
        **{
            "gemini-helium/medium": StepStats(
                successes=0, trials=20, cost_attempts=20, cost_usd_total=8.0
            ),
            "gemini-helium/high": StepStats(
                successes=16, trials=20, cost_attempts=20, cost_usd_total=7.0
            ),
            "gemini-neon/medium": StepStats(
                successes=12, trials=20, cost_attempts=20, cost_usd_total=12.0
            ),
            "gemini-carbon/high": StepStats(
                successes=19, trials=20, cost_attempts=20, cost_usd_total=88.0
            ),
        }
    )

    choice = optimize_ladder_points(steps, aggregates, threshold=0.9)
    assert not choice.degraded
    assert choice.ladder_key.startswith("gemini-helium/high")
    assert "gemini-helium/medium" not in choice.ladder_key
