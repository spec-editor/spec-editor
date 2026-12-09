"""Tests for the per-run MCP tool-call budget (COM-157):
``src.providers.mcp_access.ToolCallBudget``.

The guard refuses calls, it never fails the run — so every test here
checks that the refusal comes back as a *message* and that the run record
carries the exhaustion flag afterwards.
"""

from __future__ import annotations

from src.providers.mcp_access import (
    DEFAULT_TOOL_CALL_LIMIT,
    TOOL_BUDGET_EXHAUSTED_MESSAGE,
    ToolCallBudget,
)


class TestCallLimit:
    def test_default_limit_is_thirty_calls(self) -> None:
        assert DEFAULT_TOOL_CALL_LIMIT == 30
        assert ToolCallBudget().max_calls == 30

    def test_calls_under_the_limit_are_allowed(self) -> None:
        budget = ToolCallBudget(max_calls=3, max_cost_usd=None)

        assert budget.request("read_element") is None
        assert budget.request("search_elements") is None
        assert budget.request("list_aspect") is None
        assert budget.calls == 3
        assert budget.exhausted is False

    def test_call_past_the_limit_is_refused_with_the_message(self) -> None:
        budget = ToolCallBudget(max_calls=DEFAULT_TOOL_CALL_LIMIT, max_cost_usd=None)

        for _ in range(DEFAULT_TOOL_CALL_LIMIT):
            assert budget.request("read_element") is None

        assert budget.request("read_element") == TOOL_BUDGET_EXHAUSTED_MESSAGE

    def test_refusal_does_not_raise_and_does_not_count_the_call(self) -> None:
        budget = ToolCallBudget(max_calls=1, max_cost_usd=None)
        budget.request("read_element")

        # Refused calls keep coming back as messages — the run stays alive.
        assert budget.request("read_element") == TOOL_BUDGET_EXHAUSTED_MESSAGE
        assert budget.request("search_elements") == TOOL_BUDGET_EXHAUSTED_MESSAGE
        assert budget.calls == 1


class TestCostBudget:
    def test_spent_cost_budget_exhausts_before_the_call_limit(self) -> None:
        budget = ToolCallBudget(max_calls=100, max_cost_usd=0.10)

        assert budget.request("search_elements", cost_usd=0.04) is None
        assert budget.request("read_element", cost_usd=0.07) is None
        assert budget.request("read_element") == TOOL_BUDGET_EXHAUSTED_MESSAGE
        assert budget.calls == 2

    def test_cost_charged_after_the_call_counts_too(self) -> None:
        budget = ToolCallBudget(max_calls=100, max_cost_usd=0.10)

        assert budget.request("run_validate") is None
        budget.charge(0.25)  # price only known once the call came back

        assert budget.request("run_validate") == TOOL_BUDGET_EXHAUSTED_MESSAGE

    def test_cost_budget_can_be_disabled(self) -> None:
        budget = ToolCallBudget(max_calls=2, max_cost_usd=None)

        assert budget.request("read_element", cost_usd=99.0) is None
        assert budget.request("read_element", cost_usd=99.0) is None
        assert budget.exhausted is False


class TestRunRecord:
    def test_exhaustion_flag_is_off_for_a_complete_run(self) -> None:
        budget = ToolCallBudget(max_calls=5, max_cost_usd=None)
        budget.request("read_element")

        record = budget.run_record()

        assert record["tool_budget_exhausted"] is False
        assert record["tool_calls"] == 1

    def test_exhaustion_flag_marks_a_truncated_run(self) -> None:
        budget = ToolCallBudget(max_calls=1, max_cost_usd=0.10)
        budget.request("read_element", cost_usd=0.02)
        budget.request("read_element")

        record = budget.run_record()

        assert record["tool_budget_exhausted"] is True
        assert record["tool_calls"] == 1
        assert record["tool_call_limit"] == 1
        assert record["tool_cost_usd"] == 0.02
        assert record["tool_cost_budget_usd"] == 0.10

    def test_limit_is_configurable_per_run(self) -> None:
        budget = ToolCallBudget(max_calls=2, max_cost_usd=None)

        budget.request("read_element")
        budget.request("read_element")

        assert budget.request("read_element") == TOOL_BUDGET_EXHAUSTED_MESSAGE
        assert budget.run_record()["tool_call_limit"] == 2
