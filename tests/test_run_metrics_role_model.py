"""run_metrics in the (role, model, effort) cut — the ladder, compared.

Acceptance of REQ-009: attempts, pass rate, cost and tokens per rung, and a
rung nobody measured a cost for flagged ``cost_missing`` rather than left
blank.
"""

from __future__ import annotations

import pytest

from src.providers.base import LLMUsage
from src.providers.pricing import PriceTable
from src.task_data.run_metrics import role_model_metrics, run_metrics
from src.task_data.task_class import class_key
from src.task_data.task_collector import run_log_metrics
from src.task_data.task_record import Arm, Outcome, TaskClass, TaskRecord

RUNG_1 = Arm(provider="claude-code", model="sonnet", effort="medium")
RUNG_2 = Arm(provider="claude-code", model="opus", effort="medium")
RUNG_3 = Arm(provider="claude-code", model="opus", effort="high")

CLASS = TaskClass(size="m", novelty="new", risk="low", domain="backend")


def _attempt(task_id, arm, attempt=1, *, role="coding", **overrides) -> TaskRecord:
    fields = {
        "task_id": task_id,
        "plan_id": "P-1",
        "role": role,
        "attempt": attempt,
        "class": CLASS,
        "arm": arm,
    }
    fields.update(overrides)
    return TaskRecord(**fields)


def _ladder() -> list[TaskRecord]:
    """One coding task climbing all three rungs, and two that stayed on rung 1.

    Rung 1: three attempts, one success -> pass rate 1/3.
    Rung 2: one attempt, failed.
    Rung 3: one attempt, success.
    """

    return [
        _attempt("T-1", RUNG_1, 1, outcome=Outcome.FAILED, cost_usd=0.10, tokens=1_000),
        _attempt("T-1", RUNG_2, 2, outcome=Outcome.FAILED, cost_usd=0.90, tokens=3_000),
        _attempt(
            "T-1", RUNG_3, 3, outcome=Outcome.SUCCESS, cost_usd=2.10, tokens=5_000
        ),
        _attempt(
            "T-2", RUNG_1, 1, outcome=Outcome.SUCCESS, cost_usd=0.20, tokens=2_000
        ),
        _attempt("T-3", RUNG_1, 1, outcome=Outcome.FAILED, cost_usd=0.30, tokens=3_000),
    ]


def test_every_rung_reports_attempts_pass_rate_cost_and_tokens():
    table = run_metrics(_ladder())

    first = table.rung("coding", "sonnet", "medium")
    assert (first.attempts, first.passes, first.graded) == (3, 1, 3)
    assert first.pass_rate == 1 / 3
    assert first.cost_usd_total == pytest.approx(0.60)
    assert first.cost_usd_avg == pytest.approx(0.20)
    assert first.tokens_total == 6_000
    assert first.cost_missing is False

    third = table.rung("coding", "opus", "high")
    assert third.attempts == 1
    assert third.pass_rate == 1.0
    assert third.cost_usd_total == 2.10
    assert third.tokens_total == 5_000


def test_the_rungs_of_one_role_are_comparable_side_by_side():
    rungs = run_metrics(_ladder()).rungs("coding")

    assert [row.rung for row in rungs] == ["opus/medium", "opus/high", "sonnet/medium"]
    # The point of the cut: rung 3 costs an order of magnitude more per
    # attempt than rung 1, and that is readable off one role's rows.
    by_rung = {row.rung: row for row in rungs}
    assert (
        by_rung["opus/high"].cost_usd_avg > by_rung["sonnet/medium"].cost_usd_avg * 10
    )


def test_escalated_attempts_count_on_the_rung_that_ran_them():
    """Unlike the class x arm table, every attempt counts, not just the first."""

    table = run_metrics(_ladder())

    assert sum(row.attempts for row in table.by_role_model) == 5
    # The class x arm table still speaks only of first attempts.
    cell = table.get(class_key("coding", CLASS), RUNG_1.key)
    assert cell.first_attempt_success_rate.n == 3


def test_one_role_never_shows_up_under_another():
    records = _ladder() + [
        _attempt("R-1", RUNG_3, 1, role="tester", outcome=Outcome.SUCCESS, cost_usd=1.0)
    ]
    table = run_metrics(records)

    assert [row.role for row in table.rungs("tester")] == ["tester"]
    assert table.rung("tester", "opus", "high").attempts == 1
    assert table.rung("coding", "opus", "high").attempts == 1


def test_a_rung_with_no_cost_measured_is_flagged_not_blanked():
    rows = role_model_metrics(
        [
            _attempt("T-9", RUNG_2, 1, outcome=Outcome.SUCCESS, tokens=100),
            _attempt("T-9", RUNG_2, 2, outcome=Outcome.FAILED),
        ]
    )

    (row,) = rows
    assert row.cost_missing is True
    assert row.cost_attempts == 0
    # Unmeasured is not free: no zero is invented for either total.
    assert row.cost_usd_total is None
    assert row.cost_usd_avg is None
    # The rest of the row is still reported.
    assert row.attempts == 2
    assert row.pass_rate == 0.5
    assert row.tokens_total == 100


def test_a_partly_measured_rung_averages_over_what_was_measured():
    (row,) = role_model_metrics(
        [
            _attempt("T-8", RUNG_1, 1, outcome=Outcome.FAILED, cost_usd=1.0),
            _attempt("T-8", RUNG_1, 2, outcome=Outcome.SUCCESS),
        ]
    )

    assert row.cost_missing is False
    assert (row.cost_attempts, row.cost_usd_total, row.cost_usd_avg) == (1, 1.0, 1.0)
    assert row.token_attempts == 0
    assert row.tokens_total is None


def test_an_ungraded_attempt_is_not_counted_as_a_failure():
    (row,) = role_model_metrics(
        [
            _attempt("T-7", RUNG_1, 1, outcome=Outcome.SUCCESS),
            _attempt("T-7", RUNG_1, 2),
        ]
    )

    assert (row.attempts, row.graded) == (2, 1)
    assert row.pass_rate == 1.0


def test_an_attempt_without_an_arm_belongs_to_no_rung():
    assert role_model_metrics([_attempt("T-6", None)]) == []
    assert run_metrics([]).by_role_model == []


def test_an_arm_with_no_effort_is_its_own_rung():
    (row,) = role_model_metrics(
        [_attempt("T-5", Arm(provider="claude-code", model="opus"))]
    )

    assert row.effort == "unknown"
    assert row.rung == "opus/unknown"


def test_tokens_are_collected_from_the_run_log():
    assert run_log_metrics({"usage": {"total_tokens": 4_200}})["tokens"] == 4_200
    assert (
        run_log_metrics({"usage": {"prompt_tokens": 1_000, "completion_tokens": 200}})[
            "tokens"
        ]
        == 1_200
    )
    assert (
        run_log_metrics(
            {"modelUsage": {"opus": {"inputTokens": 10, "outputTokens": 5}}}
        )["tokens"]
        == 15
    )
    # Not measured is not zero.
    assert run_log_metrics({})["tokens"] is None


def test_the_price_table_prices_every_rung_of_the_ladder(tmp_path):
    """REQ-009, ENT-008: each rung reads its price from the project's registry."""

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(
        "version: 1\nproviders:\n  claude-code: {}\n"
        "default_provider:\n  provider: claude-code\nmodels:\n"
        "  - id: opus\n    provider: claude-code\n    model: opus\n"
        "    price: {input_per_m: 5.0, output_per_m: 25.0}\n"
        "    efforts: {medium: 1.0, high: 1.0}\n    vision: true\n    max_cost_usd: 1.0\n"
        "  - id: sonnet\n    provider: claude-code\n    model: sonnet\n"
        "    price: {input_per_m: 3.0, output_per_m: 15.0}\n"
        "    efforts: {medium: 1.0}\n    vision: true\n    max_cost_usd: 1.0\n",
        encoding="utf-8",
    )
    prices = PriceTable.load(tmp_path)
    assert prices.entry_for("a-model-nobody-has-heard-of") is None

    rungs = {("opus", "medium"), ("opus", "high"), ("sonnet", "medium")}
    for model, effort in sorted(rungs):
        for model_id in (model, f"{model}/{effort}"):
            entry = prices.entry_for(model_id)
            assert entry is not None, model_id

    # The rung is priced as its family, and effort does not change the tariff.
    usage = LLMUsage(prompt_tokens=1_000_000, completion_tokens=0)
    assert prices.estimate_cost("opus", usage) == prices.estimate_cost(
        "opus/high", usage
    )
    assert prices.estimate_cost("opus", usage) > prices.estimate_cost("sonnet", usage)
