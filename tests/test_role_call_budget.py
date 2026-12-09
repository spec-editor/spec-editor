"""Input-sized call budget and fragment-based abort for analysis sub-role calls."""

from __future__ import annotations

from src.providers.analysis_call_budget import (
    ABORT_REASON,
    AbortStopRule,
    CallBudget,
    DraftStore,
    FragmentLivenessTracker,
    ShrinkingRetryError,
    aggregate_abort_stats,
    check_shrinking_retry,
    compute_call_budget,
)
from src.providers.role_timeout import RoleTimeoutConfig
from src.tracing import implements_module

implements_module(
    "COM-167", "COM-399", "COM-400", "COM-401", "COM-402", "COM-403", "COM-404"
)


CONFIG = RoleTimeoutConfig(analyst_base_s=100, other_base_s=50)


class Test_role_call_budget_input_size:
    def test_long_input_grows_budget_past_base(self) -> None:
        long_text = "x" * 100_000
        budget = compute_call_budget(
            "analyst", long_text, [], role_timeout_config=CONFIG
        )
        assert budget.budget_s > budget.base_s
        assert isinstance(budget, CallBudget)

    def test_short_input_falls_back_to_role_class_base(self) -> None:
        budget = compute_call_budget("analyst", "hi", [], role_timeout_config=CONFIG)
        assert budget.budget_s == budget.base_s == 100

    def test_candidates_count_toward_input_size(self) -> None:
        without = compute_call_budget(
            "analyst", "x" * 1000, [], role_timeout_config=CONFIG
        )
        with_candidates = compute_call_budget(
            "analyst", "x" * 1000, ["y" * 5000, "z" * 5000], role_timeout_config=CONFIG
        )
        assert with_candidates.budget_s > without.budget_s

    def test_repeated_identical_input_yields_identical_budget(self) -> None:
        first = compute_call_budget(
            "analyst", "same text", ["a", "b"], role_timeout_config=CONFIG
        )
        second = compute_call_budget(
            "analyst", "same text", ["a", "b"], role_timeout_config=CONFIG
        )
        assert first == second

    def test_log_fields_carry_measured_size_and_budget(self) -> None:
        budget = compute_call_budget(
            "analyst", "x" * 1000, [], role_timeout_config=CONFIG
        )
        fields = budget.log_fields()
        assert fields["input_chars"] == 1000
        assert fields["budget_s"] == budget.budget_s


class Test_role_call_budget_streaming:
    def test_continuously_streaming_call_stays_alive(self) -> None:
        tick = {"t": 0.0}
        tracker = FragmentLivenessTracker(clock=lambda: tick["t"])
        for _ in range(5):
            tick["t"] += 3.0
            tracker.record_fragment()
            assert tracker.is_aborted(budget_s=5.0) is False

    def test_silent_call_aborts_after_budget_from_last_fragment(self) -> None:
        tick = {"t": 0.0}
        tracker = FragmentLivenessTracker(clock=lambda: tick["t"])
        tracker.record_fragment()
        tick["t"] += 10.0
        assert tracker.is_aborted(budget_s=5.0) is True

    def test_abort_reason_is_the_fixed_message(self) -> None:
        assert ABORT_REASON == "no output longer than budget"


class Test_analysis_partial_draft:
    def test_round_trip(self) -> None:
        store = DraftStore()
        store.save("SRC-1", attempt=1, partial_output="partial text")
        assert store.load("SRC-1", attempt=1) == "partial text"
        assert store.load_latest("SRC-1") == "partial text"

    def test_load_latest_returns_most_recent_attempt(self) -> None:
        store = DraftStore()
        store.save("SRC-1", attempt=1, partial_output="first")
        store.save("SRC-1", attempt=2, partial_output="second")
        assert store.load_latest("SRC-1") == "second"

    def test_missing_source_returns_none(self) -> None:
        store = DraftStore()
        assert store.load_latest("unknown") is None


class Test_analysis_retry_reduced_input:
    def test_smaller_input_is_accepted(self) -> None:
        check_shrinking_retry(previous_input_chars=1000, next_input_chars=500)

    def test_equal_or_larger_input_is_rejected(self) -> None:
        try:
            check_shrinking_retry(previous_input_chars=1000, next_input_chars=1000)
        except ShrinkingRetryError:
            pass
        else:
            raise AssertionError("expected ShrinkingRetryError")

        try:
            check_shrinking_retry(previous_input_chars=1000, next_input_chars=1500)
        except ShrinkingRetryError:
            pass
        else:
            raise AssertionError("expected ShrinkingRetryError")


class Test_analysis_budget_exhausted_inbox:
    def test_two_consecutive_aborts_stop_the_source(self) -> None:
        rule = AbortStopRule()
        first = rule.record_abort("SRC-1")
        assert first.stopped is False
        assert rule.may_start("SRC-1") is True

        second = rule.record_abort("SRC-1")
        assert second.stopped is True
        assert second.question is not None
        assert "SRC-1" in second.question
        assert rule.may_start("SRC-1") is False

    def test_success_resets_the_consecutive_count(self) -> None:
        rule = AbortStopRule()
        rule.record_abort("SRC-1")
        rule.record_success("SRC-1")
        second = rule.record_abort("SRC-1")
        assert second.consecutive_aborts == 1
        assert second.stopped is False

    def test_release_frees_the_slot(self) -> None:
        rule = AbortStopRule()
        rule.record_abort("SRC-1")
        rule.record_abort("SRC-1")
        assert rule.may_start("SRC-1") is False
        rule.release("SRC-1")
        assert rule.may_start("SRC-1") is True


class TestAggregateAbortStats:
    def test_aggregates_totals_breakdowns_and_repeated_sources(self) -> None:
        events = [
            {
                "kind": "analysis/call_aborted",
                "ts": "2026-09-28T10:00:00.000Z",
                "payload": {
                    "sub_role": "analyst-2",
                    "role_class": "analyst",
                    "source_id": "SRC-1",
                    "duration_s": 42.0,
                    "budget_s": 40,
                },
            },
            {
                "kind": "analysis/call_aborted",
                "ts": "2026-09-28T11:00:00.000Z",
                "payload": {
                    "sub_role": "analyst-2",
                    "role_class": "analyst",
                    "source_id": "SRC-1",
                    "duration_s": 30.0,
                    "budget_s": 25,
                },
            },
            {
                "kind": "analysis/call_aborted",
                "ts": "2026-09-28T12:00:00.000Z",
                "payload": {
                    "sub_role": "judge-1",
                    "role_class": "judge",
                    "source_id": "SRC-2",
                    "duration_s": 12.0,
                    "budget_s": 10,
                },
            },
            {"kind": "run/start", "payload": {}},
        ]
        stats = aggregate_abort_stats(events)
        assert stats.total == 3
        assert stats.by_sub_role == {"analyst-2": 2, "judge-1": 1}
        assert stats.by_role_class == {"analyst": 2, "judge": 1}
        assert stats.repeated_sources == ["SRC-1"]
        assert len(stats.entries) == 3
        assert stats.as_dict()["total"] == 3
