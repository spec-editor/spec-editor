"""Doubly-robust evaluation, acceptance at 0.9 and rollback (COM-099)."""

from __future__ import annotations

import pytest

from data.routing_calibrator import (
    ROUTING_REJECTED,
    ROUTING_UPDATED,
    ClassPolicy,
    RoutingPolicy,
)
from data.routing_policy_eval import (
    DEFAULT_ACCEPTANCE_THRESHOLD,
    LoggedDecision,
    PolicyVersionJournal,
    RewardModel,
    doubly_robust,
    evaluate_candidate,
    logged_decisions,
    logging_probabilities,
    policy_action_probabilities,
)
from tests.routing.conftest import make_record

CLASS = "role=coder|size=s|novelty=known|risk=low|domain=core"
CHEAP_STEP = "sonnet/medium"
DEAR_STEP = "opus/high"


def _policy(step: str, *, version: int = 1) -> RoutingPolicy:
    return RoutingPolicy(
        version=version,
        classes={
            CLASS: ClassPolicy(class_key=CLASS, ladder_key=step, step_keys=[step])
        },
    )


def _history() -> list:
    """A log where the cheap rung wins often and cheaply, the dear one rarely.

    The logging policy took both, so both have importance weights to work
    with; the cheap rung is plainly the better reward per dollar.
    """

    records = []
    for index in range(40):
        records.append(
            make_record(
                task_id=f"cheap-{index}",
                model="sonnet",
                effort="medium",
                verdict="confirmed" if index % 10 else "rejected",
                cost_usd=1.0,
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
            )
        )
    return records


# ── reading the log ──


def test_only_confirmed_costed_first_attempts_enter_the_log():
    records = [
        make_record(task_id="t1", verdict="confirmed", cost_usd=2.0),
        make_record(task_id="t2", verdict=None, cost_usd=2.0),
        make_record(task_id="t3", verdict="confirmed", cost_usd=None),
        make_record(task_id="t4", attempt=2, verdict="confirmed", cost_usd=2.0),
    ]

    assert [decision.task_id for decision in logged_decisions(records)] == ["t1"]


def test_reward_is_success_over_cost():
    confirmed = logged_decisions(
        [make_record(task_id="t1", verdict="confirmed", cost_usd=4.0)]
    )[0]
    rejected = logged_decisions(
        [make_record(task_id="t2", verdict="rejected", cost_usd=4.0)]
    )[0]

    assert confirmed.reward == pytest.approx(0.25)
    assert rejected.reward == 0.0


def test_the_logging_policy_is_recovered_from_its_own_behaviour():
    probabilities = logging_probabilities(logged_decisions(_history()))

    assert probabilities[CLASS][CHEAP_STEP] == pytest.approx(0.5)
    assert probabilities[CLASS][DEAR_STEP] == pytest.approx(0.5)


def test_a_deterministic_policy_puts_all_its_mass_on_one_step():
    assert policy_action_probabilities(_policy(CHEAP_STEP)) == {
        CLASS: {CHEAP_STEP: 1.0}
    }


# ── the reward model ──


def test_the_reward_model_backs_off_from_cell_to_class_to_global():
    model = RewardModel.fit(logged_decisions(_history()))

    assert model.predict(CLASS, CHEAP_STEP) > model.predict(CLASS, DEAR_STEP)
    # A rung this class never took still gets the class's own mean.
    assert model.predict(CLASS, "haiku/low") == pytest.approx(model.by_class[CLASS])
    # An unseen class falls all the way back to the global mean.
    assert model.predict("role=other", "haiku/low") == pytest.approx(model.overall)


# ── the estimator ──


def test_importance_weights_are_clipped():
    decisions = [
        LoggedDecision(
            task_id="t1", class_key=CLASS, step_key=CHEAP_STEP, reward=1.0, cost_usd=1.0
        )
    ]
    model = RewardModel(overall=0.0)

    estimate = doubly_robust(
        decisions,
        target={CLASS: {CHEAP_STEP: 1.0}},
        logging={CLASS: {CHEAP_STEP: 0.001}},
        model=model,
        clip=10.0,
    )

    assert estimate.clipped == 1
    assert estimate.value == pytest.approx(10.0)


def test_a_class_the_target_policy_says_nothing_about_contributes_the_model_term():
    decisions = [
        LoggedDecision(
            task_id="t1", class_key=CLASS, step_key=CHEAP_STEP, reward=1.0, cost_usd=1.0
        )
    ]

    estimate = doubly_robust(
        decisions,
        target={},
        logging={CLASS: {CHEAP_STEP: 1.0}},
        model=RewardModel(overall=0.3),
        clip=10.0,
    )

    assert estimate.value == pytest.approx(0.0)
    assert estimate.clipped == 0


def test_evaluation_is_reproducible_under_a_fixed_seed():
    records = _history()

    one = evaluate_candidate(
        records,
        candidate=_policy(CHEAP_STEP),
        current=_policy(DEAR_STEP),
        seed=13,
        bootstrap_samples=200,
    )
    other = evaluate_candidate(
        records,
        candidate=_policy(CHEAP_STEP),
        current=_policy(DEAR_STEP),
        seed=13,
        bootstrap_samples=200,
    )

    assert one.model_dump() == other.model_dump()


def test_a_better_candidate_scores_above_the_policy_in_force():
    comparison = evaluate_candidate(
        _history(),
        candidate=_policy(CHEAP_STEP),
        current=_policy(DEAR_STEP),
        seed=1,
        bootstrap_samples=400,
    )

    assert comparison.difference > 0
    assert comparison.probability_of_improvement > DEFAULT_ACCEPTANCE_THRESHOLD
    assert comparison.n_outcomes == 80


def test_a_worse_candidate_scores_below_the_policy_in_force():
    comparison = evaluate_candidate(
        _history(),
        candidate=_policy(DEAR_STEP),
        current=_policy(CHEAP_STEP),
        seed=1,
        bootstrap_samples=400,
    )

    assert comparison.difference < 0
    assert comparison.probability_of_improvement < DEFAULT_ACCEPTANCE_THRESHOLD


# ── acceptance, at 0.9 and not below ──


def test_a_candidate_over_the_threshold_is_applied_and_published():
    journal = PolicyVersionJournal(_policy(DEAR_STEP, version=1))

    decision = journal.propose(
        _policy(CHEAP_STEP), _history(), seed=1, bootstrap_samples=400
    )

    assert decision.accepted is True
    assert journal.active.classes[CLASS].first_step == CHEAP_STEP
    (record,) = decision.journal
    assert record.kind == ROUTING_UPDATED
    payload = record.payload
    assert payload["version"] == journal.active.version
    assert payload["n_outcomes"] == 80
    assert payload["candidate_dr"] > payload["current_dr"]
    assert payload["probability_of_improvement"] >= DEFAULT_ACCEPTANCE_THRESHOLD
    assert payload["changed"] == [
        {
            "class_key": CLASS,
            "from_ladder": DEAR_STEP,
            "to_ladder": CHEAP_STEP,
            "from_step": DEAR_STEP,
            "to_step": CHEAP_STEP,
        }
    ]


def test_a_candidate_under_the_threshold_changes_nothing():
    journal = PolicyVersionJournal(_policy(CHEAP_STEP, version=1))

    decision = journal.propose(
        _policy(DEAR_STEP), _history(), seed=1, bootstrap_samples=400
    )

    assert decision.accepted is False
    assert journal.active.classes[CLASS].first_step == CHEAP_STEP
    assert journal.active.version == 1
    assert len(journal.versions) == 1


def test_a_refusal_is_journalled_with_its_numbers():
    journal = PolicyVersionJournal(_policy(CHEAP_STEP, version=1))

    decision = journal.propose(
        _policy(DEAR_STEP), _history(), seed=1, bootstrap_samples=400
    )

    (record,) = decision.journal
    assert record.kind == ROUTING_REJECTED
    assert record.payload["threshold"] == DEFAULT_ACCEPTANCE_THRESHOLD
    assert record.payload["candidate_version"] == 1
    assert record.payload["probability_of_improvement"] < DEFAULT_ACCEPTANCE_THRESHOLD
    assert record.payload["n_outcomes"] == 80


def test_the_threshold_is_the_only_thing_standing_between_the_two_outcomes():
    records = _history()
    strict = PolicyVersionJournal(_policy(CHEAP_STEP, version=1)).propose(
        _policy(DEAR_STEP), records, threshold=0.9, seed=1, bootstrap_samples=400
    )
    lenient = PolicyVersionJournal(_policy(CHEAP_STEP, version=1)).propose(
        _policy(DEAR_STEP), records, threshold=0.0, seed=1, bootstrap_samples=400
    )

    assert strict.accepted is False
    assert lenient.accepted is True


# ── versions and rollback ──


def test_every_accepted_version_is_kept_with_the_comparison_behind_it():
    journal = PolicyVersionJournal(_policy(DEAR_STEP, version=1))
    journal.propose(_policy(CHEAP_STEP), _history(), seed=1, bootstrap_samples=400)

    latest = journal.versions[-1]
    assert latest.reason == "accepted"
    assert latest.source_version == 1
    assert latest.comparison is not None


def test_rollback_restores_the_earlier_choice_and_publishes_routing_updated():
    journal = PolicyVersionJournal(_policy(DEAR_STEP, version=1))
    journal.propose(_policy(CHEAP_STEP), _history(), seed=1, bootstrap_samples=400)
    assert journal.active.classes[CLASS].first_step == CHEAP_STEP

    restored, record = journal.rollback(1)

    assert restored.classes[CLASS].first_step == DEAR_STEP
    assert journal.active.classes[CLASS].first_step == DEAR_STEP
    assert record.kind == ROUTING_UPDATED
    assert record.payload["reason"] == "rollback"
    assert record.payload["source_version"] == 1
    assert record.payload["version"] == journal.active.version


def test_a_rollback_is_appended_rather_than_truncating_the_history():
    journal = PolicyVersionJournal(_policy(DEAR_STEP, version=1))
    journal.propose(_policy(CHEAP_STEP), _history(), seed=1, bootstrap_samples=400)

    journal.rollback(1)

    assert [entry.reason for entry in journal.versions] == [
        "initial",
        "accepted",
        "rollback",
    ]
    assert [entry.version for entry in journal.versions] == [1, 2, 3]


def test_rolling_back_to_a_version_that_never_existed_is_an_error():
    journal = PolicyVersionJournal(_policy(CHEAP_STEP, version=1))

    with pytest.raises(KeyError):
        journal.rollback(99)


def test_an_empty_log_leaves_a_candidate_unaccepted():
    journal = PolicyVersionJournal(_policy(CHEAP_STEP, version=1))

    decision = journal.propose(_policy(DEAR_STEP), [], seed=1, bootstrap_samples=100)

    assert decision.accepted is False
    assert decision.comparison.n_outcomes == 0
    assert decision.comparison.probability_of_improvement == 0.0
