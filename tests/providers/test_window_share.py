"""Provider window shares remain used percentages through storage and checks."""

import pytest

from src.providers.chatgpt_auth import (
    PLAN_SCOPE,
    ChatGPTAccounts,
    normalize_window_share,
    parse_codex_rate_limits,
    should_park,
)
from src.tracing import implements_module

implements_module("COM-1700")


@pytest.mark.parametrize(
    "used,parked", [(3.0, False), (96.9, False), (97.0, True), (100.0, True)]
)
def test_codex_used_share_survives_recording_and_status(tmp_path, used, parked):
    store = ChatGPTAccounts(tmp_path)
    store.write("test", {"access_token": "test-token", "scopes": [PLAN_SCOPE]})
    windows = parse_codex_rate_limits(
        {
            "primary": {"used_percent": used, "resets_at": 1792540800},
            "secondary": None,
        }
    )
    store.record_windows("test", windows)

    status = store.status("test")
    assert status["windows"] == {
        "primary": {"used_percent": used, "resets_at": 1792540800},
    }
    assert status["allowance_percent"] == used
    assert should_park(status["windows"]) is parked


@pytest.mark.parametrize(
    "remaining,used,parked", [(97.0, 3.0, False), (3.0, 97.0, True)]
)
def test_remaining_share_is_converted_before_threshold_check(remaining, used, parked):
    window = normalize_window_share({"remaining_percent": remaining}, remaining=True)

    assert window == {"used_percent": used}
    assert should_park({"primary": window}) is parked


def test_any_window_at_threshold_parks_account():
    assert should_park(
        {"primary": {"used_percent": 3.0}, "secondary": {"used_percent": 97.0}}
    )
    assert not should_park({})
