"""The safety invariants no policy may weaken (REQ-019)."""

from __future__ import annotations

import pytest

from data.routing_calibrator import (
    ROUTING_BLOCKED,
    ClassAggregates,
    ClassPolicy,
    RoutingPolicy,
)
from data.routing_first_step import (
    FirstStepSelector,
    Invariant,
    SelectionMode,
    TaskBudget,
)
from data.task_record import Outcome
from tests.routing.conftest import CHEAP, MID, STRONG

CLASS = "role=coder|size=s|novelty=known|risk=low|domain=core"
STEPS = [CHEAP, MID, STRONG]


def _policy(confirmed: int = 100, first_step: str = STRONG.key) -> RoutingPolicy:
    return RoutingPolicy(
        version=2,
        seed=1,
        confirmed_outcomes=confirmed,
        classes={
            CLASS: ClassPolicy(
                class_key=CLASS, ladder_key="full", step_keys=[first_step]
            )
        },
        aggregates={
            CLASS: ClassAggregates(class_key=CLASS, confirmed_outcomes=confirmed)
        },
    )


def _selector(**kwargs) -> FirstStepSelector:
    return FirstStepSelector(
        policy=kwargs.pop("policy", _policy()),
        steps={CLASS: STEPS},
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


# ── 1. the attempts ceiling ──


def test_at_the_attempts_ceiling_the_task_is_exhausted_and_nothing_is_launched():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="low",
        budget=_budget(max_attempts=3, attempts_used=3),
    )

    assert decision.blocked is True
    assert decision.step_key is None
    assert decision.outcome is Outcome.EXHAUSTED
    assert decision.violated is Invariant.ATTEMPTS_CEILING
    assert decision.mode is SelectionMode.BLOCKED


def test_the_exhausted_block_journals_the_invariant_with_its_numbers():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="low",
        budget=_budget(max_attempts=2, attempts_used=5),
    )

    (record,) = decision.journal
    assert record.kind == ROUTING_BLOCKED
    assert record.payload["invariant"] == "attempts_ceiling"
    assert record.payload["attempts_used"] == 5
    assert record.payload["max_attempts"] == 2
    assert record.payload["task_id"] == "t1"


def test_one_attempt_below_the_ceiling_still_launches():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="low",
        budget=_budget(max_attempts=3, attempts_used=2),
    )

    assert decision.blocked is False
    assert decision.step_key == STRONG.key


# ── 2. the task budget ──


def test_a_step_dearer_than_the_remaining_task_budget_is_blocked():
    decision = _selector().select(
        class_key=CLASS, task_id="t1", risk="low", budget=_budget(remaining_usd=5.0)
    )

    assert decision.blocked is True
    assert decision.violated is Invariant.TASK_BUDGET
    assert decision.step_key is None
    assert decision.outcome is None


def test_the_budget_block_journals_the_projection_against_the_remainder():
    decision = _selector().select(
        class_key=CLASS, task_id="t1", risk="low", budget=_budget(remaining_usd=5.0)
    )

    (record,) = decision.journal
    assert record.payload["invariant"] == "task_budget"
    assert record.payload["step_key"] == STRONG.key
    assert record.payload["projected_cost_usd"] == pytest.approx(STRONG.cost_usd)
    assert record.payload["remaining_usd"] == pytest.approx(5.0)


def test_a_step_that_exactly_fits_the_remainder_is_allowed():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="low",
        budget=_budget(remaining_usd=STRONG.cost_usd),
    )

    assert decision.blocked is False


# ── 3. the wave budget ──


def test_an_exhausted_wave_budget_forces_the_cheapest_allowed_step():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="low",
        budget=_budget(wave_remaining_usd=0.0),
    )

    assert decision.mode is SelectionMode.CHEAPEST_ONLY
    assert decision.step_key == CHEAP.key


def test_an_exhausted_wave_budget_turns_exploration_off():
    selector = _selector()

    decisions = [
        selector.select(
            class_key=CLASS,
            task_id=f"t{i}",
            risk="low",
            budget=_budget(wave_remaining_usd=-1.0),
        )
        for i in range(50)
    ]

    assert not any(decision.explored for decision in decisions)
    assert {decision.mode for decision in decisions} == {SelectionMode.CHEAPEST_ONLY}


def test_the_cheapest_step_is_still_checked_against_the_task_budget():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="low",
        budget=_budget(wave_remaining_usd=0.0, remaining_usd=0.5),
    )

    assert decision.blocked is True
    assert decision.violated is Invariant.TASK_BUDGET


# ── 4. risk high never explores ──


@pytest.mark.parametrize("share", [0.1, 0.5, 1.0])
def test_a_high_risk_class_explores_nothing_under_any_configuration(share):
    selector = _selector(exploration_share=share, exploration_window=10)

    decisions = [
        selector.select(class_key=CLASS, task_id=f"t{i}", risk="high", budget=_budget())
        for i in range(100)
    ]

    assert sum(decision.explored for decision in decisions) == 0
    assert {decision.mode for decision in decisions} == {SelectionMode.GREEDY}


def test_asking_for_exploration_on_a_high_risk_class_blocks_the_attempt():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="high",
        budget=_budget(),
        force_explore=True,
    )

    assert decision.blocked is True
    assert decision.violated is Invariant.EXPLORATION_FORBIDDEN
    (record,) = decision.journal
    assert record.payload["invariant"] == "exploration_forbidden"
    assert record.payload["exploration_share"] == 0.0


def test_forcing_exploration_creates_no_room_in_a_spent_budget():
    selector = _selector(exploration_share=0.0)

    decisions = [
        selector.select(
            class_key=CLASS,
            task_id=f"t{i}",
            risk="low",
            budget=_budget(),
            force_explore=True,
        )
        for i in range(30)
    ]

    assert sum(decision.explored for decision in decisions) == 0


# ── ordering of the guards ──


def test_the_attempts_ceiling_is_checked_before_anything_is_priced():
    decision = _selector().select(
        class_key=CLASS,
        task_id="t1",
        risk="low",
        budget=_budget(max_attempts=1, attempts_used=1, remaining_usd=0.0),
    )

    assert decision.violated is Invariant.ATTEMPTS_CEILING
    assert decision.outcome is Outcome.EXHAUSTED


def test_a_class_with_no_allowed_step_is_an_error_not_a_silent_launch():
    with pytest.raises(ValueError):
        _selector().select(
            class_key="role=unknown", task_id="t1", risk="low", budget=_budget()
        )
