"""Thompson sampling of the first step and its exploration budget (COM-098)."""

from __future__ import annotations

from random import Random

import pytest

from data.routing_calibrator import ClassAggregates, ClassPolicy, RoutingPolicy
from data.routing_first_step import (
    DEFAULT_EXPLORATION_SHARE,
    ExplorationBudget,
    FirstStepSelector,
    SelectionMode,
    StepPosterior,
    TaskBudget,
    posteriors_from_records,
    thompson_choice,
)
from tests.routing.conftest import CHEAP, MID, STRONG, make_record

CLASS = "role=coder|size=s|novelty=known|risk=low|domain=core"
STEPS = [CHEAP, MID, STRONG]
STEP_KEYS = [step.key for step in STEPS]


def _policy(*, confirmed: int = 100, first_step: str = MID.key) -> RoutingPolicy:
    return RoutingPolicy(
        version=3,
        seed=7,
        confirmed_outcomes=confirmed,
        classes={
            CLASS: ClassPolicy(
                class_key=CLASS,
                ladder_key="full",
                step_keys=[first_step, STRONG.key],
            )
        },
        aggregates={
            CLASS: ClassAggregates(class_key=CLASS, confirmed_outcomes=confirmed)
        },
    )


def _selector(records=(), **kwargs) -> FirstStepSelector:
    return FirstStepSelector(
        policy=kwargs.pop("policy", _policy()),
        steps={CLASS: STEPS},
        records=records,
        min_confirmed_outcomes=kwargs.pop("min_confirmed_outcomes", 20),
        **kwargs,
    )


def _budget(**kwargs) -> TaskBudget:
    return TaskBudget(
        **{
            "max_attempts": 3,
            "attempts_used": 0,
            "remaining_usd": 100.0,
            "wave_remaining_usd": 1000.0,
            **kwargs,
        }
    )


# ── posteriors ──


def test_only_confirmed_outcomes_move_the_posterior():
    records = [
        make_record(task_id="t1", model="sonnet", verdict="confirmed"),
        make_record(task_id="t2", model="sonnet", verdict="rejected"),
        make_record(task_id="t3", model="sonnet", verdict=None),
    ]

    posterior = posteriors_from_records(records, steps=STEP_KEYS)[CHEAP.key]

    # One win, one graded loss; the ungraded attempt is in neither count.
    assert (posterior.alpha, posterior.beta) == (2.0, 2.0)


def test_an_unverified_attempt_is_not_counted_as_a_failure():
    unverified = [make_record(task_id=f"t{i}", verdict=None) for i in range(5)]

    posterior = posteriors_from_records(unverified, steps=STEP_KEYS)[CHEAP.key]

    assert (posterior.alpha, posterior.beta) == (1.0, 1.0)


def test_cost_updates_only_the_spend_rate_half_and_only_when_measured():
    records = [
        make_record(task_id="t1", cost_usd=2.0),
        make_record(task_id="t2", cost_usd=None),
    ]

    posterior = posteriors_from_records(records, steps=STEP_KEYS)[CHEAP.key]

    assert posterior.shape == 2.0
    assert posterior.rate == pytest.approx(3.0)


def test_a_step_outside_the_allowed_set_is_ignored():
    records = [make_record(task_id="t1", model="haiku", effort="low")]

    posteriors = posteriors_from_records(records, steps=STEP_KEYS)

    assert set(posteriors) == set(STEP_KEYS)
    assert posteriors[CHEAP.key].alpha == 1.0


# ── sampling ──


def test_sampling_is_reproducible_under_a_fixed_seed():
    posteriors = {key: StepPosterior(step_key=key) for key in STEP_KEYS}

    first = [
        thompson_choice(posteriors, steps=STEP_KEYS, rng=Random(11)) for _ in range(5)
    ]
    second = [
        thompson_choice(posteriors, steps=STEP_KEYS, rng=Random(11)) for _ in range(5)
    ]

    assert first == second


def _walk(task_ids):
    """Route a sequence of tasks and report ``(mode, step)`` for each."""

    selector = _selector()
    return [
        (decision.mode, decision.step_key)
        for decision in (
            selector.select(
                class_key=CLASS, task_id=task_id, risk="low", budget=_budget()
            )
            for task_id in task_ids
        )
    ]


def test_the_same_task_sequence_always_routes_the_same_way():
    task_ids = [f"t{i}" for i in range(1, 31)]

    one = _walk(task_ids)
    other = _walk(task_ids)

    assert one == other
    # Something was actually sampled, or the run proves nothing.
    assert any(mode is SelectionMode.EXPLORE for mode, _ in one)


def test_the_sampled_step_is_seeded_from_the_task_and_not_from_call_order():
    def sampled_after(prefix: str):
        selector = _selector()
        # Nine tasks of filler get the budget to its one exploration slot.
        for index in range(9):
            selector.select(
                class_key=CLASS,
                task_id=f"{prefix}{index}",
                risk="low",
                budget=_budget(),
            )
        return selector.select(
            class_key=CLASS, task_id="t-42", risk="low", budget=_budget()
        )

    one = sampled_after("a")
    other = sampled_after("b")

    assert one.mode is SelectionMode.EXPLORE
    assert one.step_key == other.step_key


def test_a_rung_that_wins_cheaply_dominates_the_samples():
    posteriors = {
        CHEAP.key: StepPosterior(
            step_key=CHEAP.key, alpha=90.0, beta=10.0, shape=100.0, rate=100.0
        ),
        MID.key: StepPosterior(
            step_key=MID.key, alpha=10.0, beta=90.0, shape=100.0, rate=400.0
        ),
    }
    rng = Random(5)

    picks = [
        thompson_choice(posteriors, steps=[CHEAP.key, MID.key], rng=rng)
        for _ in range(50)
    ]

    assert picks.count(CHEAP.key) == 50


def test_sampling_without_an_allowed_step_is_an_error():
    with pytest.raises(ValueError):
        thompson_choice({}, steps=[], rng=Random(1))


# ── the exploration budget ──


def test_exploration_stays_at_or_below_the_share_over_every_prefix():
    selector = _selector()

    explored = 0
    for index in range(1, 101):
        decision = selector.select(
            class_key=CLASS, task_id=f"t{index}", risk="low", budget=_budget()
        )
        explored += int(decision.explored)
        assert explored <= DEFAULT_EXPLORATION_SHARE * index

    assert explored == 10


def test_a_class_above_low_risk_never_explores():
    selector = _selector()

    decisions = [
        selector.select(
            class_key=CLASS, task_id=f"t{i}", risk="medium", budget=_budget()
        )
        for i in range(50)
    ]

    assert not any(decision.explored for decision in decisions)
    assert {decision.mode for decision in decisions} == {SelectionMode.GREEDY}


def test_an_exhausted_budget_window_falls_back_to_greedy():
    budget_window = ExplorationBudget(window_tasks=10, share=0.1)
    selector = _selector(exploration_window=10, exploration_share=0.1)
    assert budget_window.cap == 0

    modes = [
        selector.select(
            class_key=CLASS, task_id=f"t{i}", risk="low", budget=_budget()
        ).mode
        for i in range(1, 11)
    ]

    # One exploration in ten tasks, the remaining nine greedy — and greedy is
    # the active policy's first step, not a sample.
    assert modes.count(SelectionMode.EXPLORE) == 1
    assert modes.count(SelectionMode.GREEDY) == 9


def test_greedy_is_the_active_policys_minimal_e_first_step():
    selector = _selector(policy=_policy(first_step=STRONG.key))

    decision = selector.select(
        class_key=CLASS, task_id="t1", risk="medium", budget=_budget()
    )

    assert decision.mode is SelectionMode.GREEDY
    assert decision.step_key == STRONG.key


def test_greedy_falls_back_to_the_cheapest_step_for_an_unknown_class():
    policy = _policy()
    policy.classes.clear()
    selector = _selector(policy=policy)

    decision = selector.select(
        class_key=CLASS, task_id="t1", risk="medium", budget=_budget()
    )

    assert decision.step_key == CHEAP.key


def test_the_budget_window_rolls_over():
    window = ExplorationBudget(window_tasks=3, share=1.0)
    for _ in range(3):
        window.count_task()
        window.count_exploration()

    window.count_task()

    assert (window.tasks_in_window, window.explored_in_window) == (1, 0)
