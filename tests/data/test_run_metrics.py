"""The class × arm table and its class → role → global smoothing (COM-092)."""

from __future__ import annotations

from pathlib import Path

from data.difficulty_accuracy import StartRungVerdict, TaskOutcome, start_rung_verdict
from data.difficulty_policy import load_difficulty_policy
from data.routing_calibrator import is_success
from data.run_metrics import (
    PASSING_VERDICTS,
    EstimateLevel,
    attribution_category_counts,
    is_passing_verdict,
    manager_cost_by_class,
    role_model_metrics,
    run_metrics,
)
from data.task_class import class_key
from data.task_record import (
    Arm,
    DifficultyBand,
    ManagerRunReason,
    Outcome,
    TaskClass,
    TaskDifficulty,
    TaskRecord,
    VerifyResult,
)
from src.tracing import verifies

ARM_X = Arm(provider="claude-code", model="sonnet", effort="medium")
ARM_Y = Arm(provider="claude-code", model="opus", effort="high")

CLASS_A = TaskClass(size="s", novelty="known", risk="low", domain="backend")
CLASS_B = TaskClass(size="m", novelty="new", risk="low", domain="backend")
CLASS_C = TaskClass(size="l", novelty="new", risk="high", domain="frontend")


def _attempt(
    task_id, task_class, arm, attempt=1, *, role="coder", **overrides
) -> TaskRecord:
    fields = {
        "task_id": task_id,
        "plan_id": "P-1",
        "role": role,
        "attempt": attempt,
        "class": task_class,
        "arm": arm,
    }
    fields.update(overrides)
    return TaskRecord(**fields)


def _confirmed(task_id, task_class, arm, cost, **overrides):
    return _attempt(
        task_id,
        task_class,
        arm,
        outcome=Outcome.SUCCESS,
        cost_usd=cost,
        verify=VerifyResult(verdict="confirmed"),
        **overrides,
    )


def _dataset() -> list[TaskRecord]:
    """Three observations on B×X, one on A×X, one on C×Y."""

    records = [_confirmed(f"B-{n}", CLASS_B, ARM_X, 1.0 + n) for n in range(3)]
    records.append(_confirmed("A-0", CLASS_A, ARM_X, 9.0))
    records.append(
        _attempt("C-0", CLASS_C, ARM_Y, outcome=Outcome.PARTIAL, cost_usd=4.0)
    )
    return records


def test_a_cell_with_enough_observations_reports_its_own_numbers():
    table = run_metrics(_dataset(), min_observations=3)
    cell = table.get(class_key("coder", CLASS_B), ARM_X.key)

    assert cell.first_attempt_success_rate.level is EstimateLevel.CLASS
    assert cell.first_attempt_success_rate.n == 3
    assert cell.first_attempt_success_rate.value == 1.0
    assert cell.cost_usd_to_confirmed.value == 2.0
    assert cell.partial_share.value == 0.0


def test_a_thin_cell_smooths_to_the_role_arm_level():
    table = run_metrics(_dataset(), min_observations=3)
    cell = table.get(class_key("coder", CLASS_A), ARM_X.key)

    assert cell.first_attempt_success_rate.level is EstimateLevel.ROLE
    assert cell.first_attempt_success_rate.n == 4
    assert cell.cost_usd_to_confirmed.level is EstimateLevel.ROLE
    assert cell.cost_usd_to_confirmed.n == 4
    assert cell.cost_usd_to_confirmed.value == (1.0 + 2.0 + 3.0 + 9.0) / 4


def test_a_cell_thin_at_its_role_level_too_smooths_to_global():
    table = run_metrics(_dataset(), min_observations=3)
    cell = table.get(class_key("coder", CLASS_C), ARM_Y.key)

    assert cell.first_attempt_success_rate.level is EstimateLevel.GLOBAL
    assert cell.first_attempt_success_rate.n == 5
    assert cell.first_attempt_success_rate.value == 4 / 5
    assert cell.partial_share.value == 1 / 5


def test_each_estimate_carries_its_own_n_and_level():
    # C-0 never reached confirmed, so its cost has no class-level and no
    # role-level observation while its outcome has both.
    table = run_metrics(_dataset(), min_observations=1)
    cell = table.get(class_key("coder", CLASS_C), ARM_Y.key)

    assert cell.first_attempt_success_rate.level is EstimateLevel.CLASS
    assert cell.first_attempt_success_rate.n == 1
    assert cell.cost_usd_to_confirmed.level is EstimateLevel.GLOBAL
    assert cell.cost_usd_to_confirmed.n == 4


def test_cells_with_no_observation_anywhere_are_unknown_not_zero():
    records = [
        _attempt("T-0", CLASS_A, ARM_X),
        _attempt("T-1", CLASS_B, ARM_Y),
    ]
    table = run_metrics(records, min_observations=3)

    assert len(table.cells) == 2
    for cell in table.cells:
        for estimate in (
            cell.first_attempt_success_rate,
            cell.cost_usd_to_confirmed,
            cell.partial_share,
        ):
            assert estimate.unknown
            assert estimate.value is None
            assert estimate.value != 0.0
            assert estimate.n == 0
            assert estimate.level is None


def test_manager_cost_per_task_sums_cost_and_counts_runs():
    records = [
        _attempt(
            "B-0",
            CLASS_B,
            ARM_X,
            manager_runs=2,
            manager_cost_usd=1.5,
            manager_run_reasons=[ManagerRunReason.PLAN, ManagerRunReason.GATE_CD],
        )
    ]
    rows = manager_cost_by_class(records)

    assert len(rows) == 1
    row = rows[0]
    assert row.class_key == class_key("coder", CLASS_B)
    assert row.sum_cost_usd == 1.5
    assert row.median_cost_usd == 1.5
    assert row.n == 1


def test_manager_cost_per_task_is_zero_for_a_task_with_no_manager_runs():
    records = [_attempt("B-0", CLASS_B, ARM_X)]
    rows = manager_cost_by_class(records)

    assert len(rows) == 1
    row = rows[0]
    assert row.sum_cost_usd == 0.0
    assert row.median_cost_usd == 0.0
    assert row.n == 1


def test_manager_cost_per_task_mixes_zero_and_measured_tasks_by_class():
    records = [
        _attempt("B-0", CLASS_B, ARM_X, manager_runs=1, manager_cost_usd=3.0),
        _attempt("B-1", CLASS_B, ARM_X),
    ]
    rows = manager_cost_by_class(records)

    assert len(rows) == 1
    row = rows[0]
    assert row.sum_cost_usd == 3.0
    assert row.median_cost_usd == 1.5
    assert row.n == 2


def test_manager_cost_per_task_with_no_observations_is_unknown_not_zero():
    rows = manager_cost_by_class([])

    assert rows == []


def test_an_unmeasured_cost_is_not_a_free_task():
    records = [
        _attempt(
            "T-0",
            CLASS_A,
            ARM_X,
            outcome=Outcome.SUCCESS,
            verify=VerifyResult(verdict="confirmed"),
        )
    ]
    table = run_metrics(records, min_observations=1)
    cell = table.get(class_key("coder", CLASS_A), ARM_X.key)

    assert cell.first_attempt_success_rate.value == 1.0
    assert cell.cost_usd_to_confirmed.value is None


def test_cost_to_confirmed_spans_every_attempt_and_its_rework():
    records = [
        _attempt("T-0", CLASS_A, ARM_X, 1, outcome=Outcome.FAILED, cost_usd=1.0),
        _attempt(
            "T-0",
            CLASS_A,
            ARM_X,
            2,
            outcome=Outcome.SUCCESS,
            cost_usd=2.0,
            rework_cost_usd=0.5,
            verify=VerifyResult(verdict="confirmed"),
        ),
    ]
    table = run_metrics(records, min_observations=1)
    cell = table.get(class_key("coder", CLASS_A), ARM_X.key)

    assert cell.cost_usd_to_confirmed.value == 3.5
    # The rate is about the *first* attempt, which failed.
    assert cell.first_attempt_success_rate.value == 0.0


def test_an_empty_history_is_an_empty_table():
    table = run_metrics([])

    assert table.cells == []
    assert table.get("role=coder|size=s", "provider=x") is None


def test_the_cell_order_is_stable():
    first = run_metrics(_dataset())
    shuffled = run_metrics(list(reversed(_dataset())))

    assert [(c.class_key, c.arm_key) for c in first.cells] == [
        (c.class_key, c.arm_key) for c in shuffled.cells
    ]
    assert first.model_dump() == shuffled.model_dump()


def test_attribution_categories_count_completed_attempts_by_category():
    records = [
        _attempt(
            "T-0",
            CLASS_A,
            ARM_X,
            outcome=Outcome.FAILED,
            attribution_category="model_capability",
        ),
        _attempt(
            "T-1",
            CLASS_A,
            ARM_X,
            outcome=Outcome.FAILED,
            attribution_category="model_capability",
        ),
        _attempt(
            "T-2",
            CLASS_A,
            ARM_X,
            outcome=Outcome.FAILED,
            attribution_category="brief_spec",
        ),
        _attempt(
            "T-3",
            CLASS_A,
            ARM_X,
            outcome=Outcome.SUCCESS,
            attribution_category="infrastructure",
        ),
    ]
    counts = attribution_category_counts(records)

    assert [(c.category, c.count) for c in counts] == [
        ("brief_spec", 1),
        ("infrastructure", 1),
        ("model_capability", 2),
    ]


def test_attribution_categories_skip_uncompleted_or_unattributed_attempts():
    records = [
        # No outcome yet: the attempt has not completed.
        _attempt("T-0", CLASS_A, ARM_X, attribution_category="model_capability"),
        # Completed, but the event has not been folded in yet.
        _attempt("T-1", CLASS_A, ARM_X, outcome=Outcome.FAILED),
    ]
    counts = attribution_category_counts(records)

    assert counts == []


def test_run_metrics_carries_the_attribution_category_breakdown():
    records = [
        _attempt(
            "T-0",
            CLASS_A,
            ARM_X,
            outcome=Outcome.FAILED,
            attribution_category="prompt_skill",
        ),
    ]
    table = run_metrics(records, min_observations=1)

    assert [(c.category, c.count) for c in table.attribution_categories] == [
        ("prompt_skill", 1)
    ]


@verifies("COM-092")
def test_passing_verdict_and_xhigh_effort():
    assert frozenset({"confirmed", "pass"}) == PASSING_VERDICTS
    assert is_passing_verdict("confirmed") is True
    assert is_passing_verdict("pass") is True
    assert is_passing_verdict("fail") is False
    assert is_passing_verdict("rejected") is False
    assert is_passing_verdict("") is False
    assert is_passing_verdict(None) is False

    confirmed_rec = _attempt(
        "T-confirmed",
        CLASS_A,
        ARM_X,
        outcome=Outcome.SUCCESS,
        cost_usd=2.0,
        verify=VerifyResult(verdict="confirmed"),
        difficulty=TaskDifficulty(score=1, band=DifficultyBand.LOW, incomplete=False),
    )
    pass_rec = _attempt(
        "T-pass",
        CLASS_A,
        ARM_X,
        outcome=Outcome.SUCCESS,
        cost_usd=4.0,
        verify=VerifyResult(verdict="pass"),
        difficulty=TaskDifficulty(score=1, band=DifficultyBand.LOW, incomplete=False),
    )
    failed_rec = _attempt(
        "T-fail",
        CLASS_A,
        ARM_X,
        outcome=Outcome.FAILED,
        cost_usd=10.0,
        verify=VerifyResult(verdict="fail"),
        difficulty=TaskDifficulty(score=1, band=DifficultyBand.LOW, incomplete=False),
    )

    # run_metrics accumulates cost_usd_to_confirmed for both confirmed and pass
    table = run_metrics([confirmed_rec, pass_rec, failed_rec], min_observations=1)
    cell = table.get(class_key("coder", CLASS_A), ARM_X.key)
    assert cell is not None
    assert cell.cost_usd_to_confirmed.n == 2
    assert cell.cost_usd_to_confirmed.value == 3.0

    # routing_calibrator.is_success accepts both confirmed and pass
    assert is_success(confirmed_rec) is True
    assert is_success(pass_rec) is True
    assert is_success(failed_rec) is False

    # difficulty_accuracy treats both confirmed and pass as confirmed
    policy = load_difficulty_policy(Path(__file__).resolve().parents[2])
    assert (
        start_rung_verdict(
            TaskOutcome(attempts=(confirmed_rec,), age_days=0.0), policy=policy
        )
        is StartRungVerdict.HIT
    )
    assert (
        start_rung_verdict(
            TaskOutcome(attempts=(pass_rec,), age_days=0.0), policy=policy
        )
        is StartRungVerdict.HIT
    )
    assert (
        start_rung_verdict(
            TaskOutcome(attempts=(failed_rec,), age_days=0.0), policy=policy
        )
        is StartRungVerdict.UNCONFIRMED
    )

    # _EFFORT_ORDER includes xhigh after high and before unladdered efforts
    effort_records = [
        _attempt(
            f"E-{effort}",
            CLASS_A,
            Arm(provider="claude-code", model="opus", effort=effort),
        )
        for effort in ("custom", "xhigh", "high", "low", "medium")
    ]
    rows = role_model_metrics(effort_records)
    assert [row.effort for row in rows] == ["low", "medium", "high", "xhigh", "custom"]
