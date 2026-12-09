"""Tests for the candidate plugin check refusals (COM-1693)."""

from src.agents.operator_on_duty import check_candidate_plugins


def test_allows_when_all_blue_plugins_loaded():
    assert check_candidate_plugins({"a", "b"}, {"a", "b", "c"}, {}) is None


def test_refuses_missing_plugin():
    out = check_candidate_plugins({"a", "b"}, {"a"}, {})
    assert out is not None and "b: missing from candidate plugins/loaded" in out


def test_refuses_load_error_with_error_text():
    out = check_candidate_plugins(
        {"a"}, {"a"}, {"a": "ImportError: no register_catalog"}
    )
    assert out is not None and "a: ImportError: no register_catalog" in out


def test_load_error_not_reported_twice_as_missing():
    out = check_candidate_plugins({"a"}, set(), {"a": "boom"})
    assert out is not None and "missing" not in out and "boom" in out


def test_refuses_without_sweep_profile():
    out = check_candidate_plugins({"a"}, {"a"}, {}, sweep_profile_journaled=False)
    assert out is not None and "engine/sweep-profile" in out


def test_screen_call_p95_over_2s_refuses_and_names_blue():
    slow = {"pool_records_get": [100.0] * 18 + [6000.0, 6100.0]}
    out = check_candidate_plugins(
        {"a"}, {"a"}, {}, blue_durations_ms=slow, candidate_durations_ms=slow
    )
    assert "pool_records_get: p95 6000 ms on candidate (blue 6000 ms)" in out


def test_screen_call_p95_within_2s_allows():
    fast = {"run_metrics": [500.0, 900.0, 1500.0]}
    assert (
        check_candidate_plugins(
            {"a"}, {"a"}, {}, blue_durations_ms=fast, candidate_durations_ms=fast
        )
        is None
    )


def test_live_sweep_gate():
    from src.agents.operator_on_duty import verify_live_sweep_gate

    assert verify_live_sweep_gate([], 10000.0)[0] is False
    assert verify_live_sweep_gate([(9000.0, 1.0), (9500.0, 2.5)], 10000.0)[0] is True
    assert verify_live_sweep_gate([(9000.0, 3.0)], 10000.0)[0] is False
    assert verify_live_sweep_gate([(1.0, 0.5)], 10000.0)[0] is False
