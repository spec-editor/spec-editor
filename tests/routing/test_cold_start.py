"""The cold-start heuristic below N confirmed outcomes (COM-100)."""

from __future__ import annotations

from data.routing_calibrator import (
    ClassAggregates,
    ClassPolicy,
    RoutingCalibrator,
    RoutingPolicy,
)
from data.routing_first_step import FirstStepSelector, SelectionMode, TaskBudget
from data.task_record import TaskRecordStore
from tests.routing.conftest import (
    CHEAP,
    FULL_LADDER,
    MID,
    SHORT_LADDER,
    STRONG,
    make_record,
)

CLASS = "role=coder|size=s|novelty=known|risk=low|domain=core"
HIGH_RISK_CLASS = "role=coder|size=s|novelty=known|risk=high|domain=core"
STEPS = [MID, STRONG, CHEAP]  # deliberately unordered: cheapest is not first
N = 20


def _policy(confirmed: int, *, class_key: str = CLASS) -> RoutingPolicy:
    return RoutingPolicy(
        version=1,
        seed=3,
        confirmed_outcomes=confirmed,
        classes={
            class_key: ClassPolicy(
                class_key=class_key, ladder_key="full", step_keys=[MID.key, STRONG.key]
            )
        },
        aggregates={
            class_key: ClassAggregates(
                class_key=class_key, confirmed_outcomes=confirmed
            )
        },
    )


def _selector(confirmed: int, *, class_key: str = CLASS) -> FirstStepSelector:
    return FirstStepSelector(
        policy=_policy(confirmed, class_key=class_key),
        steps={class_key: STEPS},
        records=[make_record(task_id=f"t{i}") for i in range(confirmed)],
        min_confirmed_outcomes=N,
    )


def _budget() -> TaskBudget:
    return TaskBudget(
        max_attempts=3, attempts_used=0, remaining_usd=100.0, wave_remaining_usd=100.0
    )


def test_below_n_outcomes_the_cheapest_allowed_step_is_chosen():
    decision = _selector(N - 1).select(
        class_key=CLASS, task_id="t1", risk="low", budget=_budget()
    )

    assert decision.mode is SelectionMode.COLD_START
    assert decision.step_key == CHEAP.key


def test_a_high_risk_class_starts_on_the_strongest_allowed_step():
    decision = _selector(0, class_key=HIGH_RISK_CLASS).select(
        class_key=HIGH_RISK_CLASS, task_id="t1", risk="high", budget=_budget()
    )

    assert decision.mode is SelectionMode.COLD_START
    assert decision.step_key == STRONG.key


def test_every_cold_start_choice_is_tagged_cold_start():
    decisions = [
        _selector(N - 1).select(
            class_key=CLASS, task_id=f"t{i}", risk="low", budget=_budget()
        )
        for i in range(30)
    ]

    assert all(decision.cold_start for decision in decisions)


def test_cold_start_never_samples_however_many_tasks_pass_through():
    selector = _selector(N - 1)

    decisions = [
        selector.select(class_key=CLASS, task_id=f"t{i}", risk="low", budget=_budget())
        for i in range(50)
    ]

    assert not any(decision.explored for decision in decisions)
    assert {decision.mode for decision in decisions} == {SelectionMode.COLD_START}


def test_the_cold_start_tag_reaches_the_task_record():
    decision = _selector(0).select(
        class_key=CLASS, task_id="t1", risk="low", budget=_budget()
    )
    record = make_record(task_id="t1")
    record.cold_start = decision.cold_start

    store = TaskRecordStore()
    store.upsert(record)

    assert store.get("t1", 1).cold_start is True


def test_the_cold_start_tag_is_frozen_at_the_start_of_the_attempt():
    store = TaskRecordStore()
    started = make_record(task_id="t1", verdict=None)
    started.cold_start = True
    store.upsert(started)

    store.upsert(make_record(task_id="t1", verdict="confirmed"))

    assert store.get("t1", 1).cold_start is True


def test_at_n_outcomes_the_statistical_mode_takes_over():
    decision = _selector(N).select(
        class_key=CLASS, task_id="t1", risk="medium", budget=_budget()
    )

    assert decision.cold_start is False
    assert decision.mode is SelectionMode.GREEDY
    assert decision.step_key == MID.key


def test_the_switch_happens_on_a_recompute_and_not_the_moment_the_outcome_lands():
    calibrator = RoutingCalibrator(
        ladders={CLASS: [SHORT_LADDER, FULL_LADDER]},
        default_threshold=0.5,
        recompute_every=1000,
    )
    thin = [make_record(task_id=f"t{i}") for i in range(N - 1)]
    calibrator.recompute(thin)
    selector = FirstStepSelector(
        policy=calibrator.serve(), steps={CLASS: STEPS}, min_confirmed_outcomes=N
    )
    assert selector.is_cold_start(CLASS) is True

    # N outcomes now exist, but no recompute has published them.
    thick = thin + [make_record(task_id="t-last")]
    assert (
        FirstStepSelector(
            policy=calibrator.serve(), steps={CLASS: STEPS}, min_confirmed_outcomes=N
        ).is_cold_start(CLASS)
        is True
    )

    calibrator.recompute(thick)
    assert (
        FirstStepSelector(
            policy=calibrator.serve(), steps={CLASS: STEPS}, min_confirmed_outcomes=N
        ).is_cold_start(CLASS)
        is False
    )


def test_a_class_the_policy_never_saw_is_in_cold_start():
    selector = FirstStepSelector(
        policy=RoutingPolicy(), steps={CLASS: STEPS}, min_confirmed_outcomes=N
    )

    assert selector.is_cold_start(CLASS) is True
    assert (
        selector.select(
            class_key=CLASS, task_id="t1", risk="low", budget=_budget()
        ).step_key
        == CHEAP.key
    )


# ── COM-100 acceptance scenario: one outcome short of N, rungs $1 and $9 ──


def test_com100_cheap_at_low_strong_at_high_and_no_sampling(monkeypatch):
    import data.routing_first_step as module

    def _boom(*args, **kwargs):
        raise AssertionError("cold start must not sample")

    monkeypatch.setattr(module, "thompson_choice", _boom)
    assert (CHEAP.cost_usd, STRONG.cost_usd) == (1.0, 9.0)

    low = _selector(N - 1).select(
        class_key=CLASS, task_id="t1", risk="low", budget=_budget()
    )
    high = _selector(N - 1, class_key=HIGH_RISK_CLASS).select(
        class_key=HIGH_RISK_CLASS, task_id="t1", risk="high", budget=_budget()
    )

    assert (low.step_key, low.cold_start, low.explored) == (CHEAP.key, True, False)
    assert (high.step_key, high.cold_start, high.explored) == (STRONG.key, True, False)


def test_com100_switch_happens_on_the_next_recompute_and_bumps_the_version():
    calibrator = RoutingCalibrator(
        ladders={CLASS: [SHORT_LADDER, FULL_LADDER]},
        default_threshold=0.5,
        recompute_every=1000,
    )
    before = calibrator.recompute([make_record(task_id=f"t{i}") for i in range(N - 1)])
    after = calibrator.recompute([make_record(task_id=f"t{i}") for i in range(N)])

    assert before.aggregates[CLASS].confirmed_outcomes == N - 1
    assert after.aggregates[CLASS].confirmed_outcomes == N
    assert after.version == before.version + 1
