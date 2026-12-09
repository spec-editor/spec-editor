"""Acceptance tests for the ``reset_at`` utility of COM-087.

``reset_at`` must always be an absolute UTC instant: read from the
``resets [<date>] HH:MM[am|pm] (<TZ>)`` clause in every spelling the CLI uses —
12-hour and 24-hour, with a date and without it, rolling over into the next day
when an undated time has already passed — from ``Retry-After`` (seconds or
HTTP-date) or from ``x-ratelimit-reset`` (epoch); and otherwise estimated with
a backoff of at least five minutes, which is the flag WID-043 renders its "≈"
from.


"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.providers.reset_at import (
    DEFAULT_BACKOFF,
    ResetAt,
    default_reset_at,
    has_limit_headers,
    parse_ratelimit_reset,
    parse_resets_clause,
    parse_retry_after,
    resolve_reset_at,
)
from src.tracing import implements_module, verifies

implements_module("COM-087")


NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)


# ------------------------------------------------------------------
# "resets HH:MM[am|pm] (<TZ>)"
# ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        # 21:10 Europe/Moscow (UTC+3) today == 18:10 UTC today.
        ("resets 9:10pm (Europe/Moscow)", datetime(2026, 9, 24, 18, 10, tzinfo=UTC)),
        # The same instant spelled on a 24-hour clock.
        ("resets 21:10 (Europe/Moscow)", datetime(2026, 9, 24, 18, 10, tzinfo=UTC)),
        # 12:30 UTC is still ahead of 12:00 UTC -> today.
        ("resets 12:30 (UTC)", datetime(2026, 9, 24, 12, 30, tzinfo=UTC)),
        # A bare hour with no minutes.
        ("resets at 9pm (UTC)", datetime(2026, 9, 24, 21, 0, tzinfo=UTC)),
        # Midnight is spelled 12am, not 24:00.
        ("resets 12am (UTC)", datetime(2026, 9, 25, 0, 0, tzinfo=UTC)),
        # Numeric offsets are exact too: 20:00 UTC-4 == 00:00 UTC tomorrow.
        ("resets 8:00pm (UTC-4)", datetime(2026, 9, 25, 0, 0, tzinfo=UTC)),
    ],
)
def test_resets_clause_resolves_to_absolute_utc(clause, expected):
    parsed = parse_resets_clause(f"You've hit your session limit · {clause}", NOW)

    assert parsed == ResetAt(at=expected, estimated=False)


def test_resets_clause_past_today_rolls_over_midnight():
    """09:10 UTC already happened at 12:00 UTC, so the reset is tomorrow's."""
    parsed = parse_resets_clause("resets 9:10am (UTC)", NOW)

    assert parsed is not None
    assert parsed.at == datetime(2026, 9, 25, 9, 10, tzinfo=UTC)
    assert parsed.estimated is False


def test_unknown_timezone_keeps_the_time_but_marks_it_estimated():
    parsed = parse_resets_clause("resets 11:45pm (Narnia/Lantern)", NOW)

    assert parsed is not None
    assert parsed.at > NOW
    assert parsed.estimated is True


@pytest.mark.parametrize(
    "text",
    [
        "the agent could not find the module",
        "resets 25:99 (UTC)",
        # A date with no time at all is not a reset time.
        "resets 2026-09-27",
        "",
    ],
)
def test_text_without_a_usable_clause_is_not_parsed(text):
    assert parse_resets_clause(text, NOW) is None


# ------------------------------------------------------------------
# A clause that names a date
# ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        # An explicit day is used as it stands, three days out.
        ("resets 2026-09-27 09:10 (UTC)", datetime(2026, 9, 27, 9, 10, tzinfo=UTC)),
        # 12-hour clock with a date: 21:10 Europe/Moscow == 18:10 UTC.
        (
            "resets 2026-09-27 9:10pm (Europe/Moscow)",
            datetime(2026, 9, 27, 18, 10, tzinfo=UTC),
        ),
        # A full RFC 3339 instant, seconds and trailing offset included.
        ("resets 2026-09-27T09:10:30Z", datetime(2026, 9, 27, 9, 10, 30, tzinfo=UTC)),
        ("resets 2026-09-27T09:10:00+03:00", datetime(2026, 9, 27, 6, 10, tzinfo=UTC)),
        # The CLI's other spelling: the day trails the time.
        ("resets 9:10am (UTC) on Sep 27", datetime(2026, 9, 27, 9, 10, tzinfo=UTC)),
        (
            "resets 9:10am (UTC) on 27 September",
            datetime(2026, 9, 27, 9, 10, tzinfo=UTC),
        ),
        # A yearless day that has already gone by this year is next year's.
        ("resets 9:10am (UTC) on Jan 5", datetime(2027, 1, 5, 9, 10, tzinfo=UTC)),
    ],
)
def test_dated_clause_resolves_to_that_day(clause, expected):
    parsed = parse_resets_clause(f"You've hit your session limit · {clause}", NOW)

    assert parsed == ResetAt(at=expected, estimated=False)


def test_dated_clause_does_not_roll_over_to_the_next_day():
    """09:10 has passed at 12:00, but the clause named *today*, not tomorrow."""
    parsed = parse_resets_clause("resets 2026-09-24 09:10 (UTC)", NOW)

    assert parsed is not None
    assert parsed.at == datetime(2026, 9, 24, 9, 10, tzinfo=UTC)


def test_a_dated_clause_already_in_the_past_is_clamped_to_now():
    resolved = resolve_reset_at(message="resets 2026-09-24 09:10 (UTC)", now=NOW)

    assert resolved.at == NOW
    assert resolved.estimated is False


def test_a_spelled_but_unreal_date_keeps_the_time_and_marks_it_estimated():
    parsed = parse_resets_clause("resets 2026-02-30 09:10 (UTC)", NOW)

    assert parsed is not None
    assert parsed.at == datetime(2026, 9, 25, 9, 10, tzinfo=UTC)
    assert parsed.estimated is True


# ------------------------------------------------------------------
# Retry-After
# ------------------------------------------------------------------


def test_retry_after_accepts_a_delay_in_seconds():
    assert parse_retry_after("90", NOW) == NOW + timedelta(seconds=90)


def test_retry_after_accepts_an_http_date():
    moment = parse_retry_after("Thu, 24 Sep 2026 12:45:00 GMT", NOW)

    assert moment == datetime(2026, 9, 24, 12, 45, tzinfo=UTC)


def test_retry_after_garbage_yields_no_time():
    assert parse_retry_after("soon", NOW) is None


# ------------------------------------------------------------------
# x-ratelimit-reset
# ------------------------------------------------------------------


def test_ratelimit_reset_accepts_epoch_seconds():
    epoch = datetime(2026, 9, 24, 12, 30, tzinfo=UTC)

    assert parse_ratelimit_reset(str(int(epoch.timestamp())), NOW) == epoch


def test_ratelimit_reset_accepts_a_small_number_as_a_delay():
    assert parse_ratelimit_reset("120", NOW) == NOW + timedelta(seconds=120)


def test_ratelimit_reset_accepts_rfc_3339():
    assert parse_ratelimit_reset("2026-09-24T12:30:00Z", NOW) == datetime(
        2026, 9, 24, 12, 30, tzinfo=UTC
    )


# ------------------------------------------------------------------
# resolve_reset_at: precedence, clamping and the fallback
# ------------------------------------------------------------------


def test_message_clause_wins_over_headers():
    resolved = resolve_reset_at(
        message="You've hit your session limit · resets 9:10pm (Europe/Moscow)",
        headers={"retry-after": "30"},
        now=NOW,
    )

    assert resolved.at == datetime(2026, 9, 24, 18, 10, tzinfo=UTC)
    assert resolved.estimated is False


def test_retry_after_wins_over_ratelimit_reset():
    resolved = resolve_reset_at(
        headers={"Retry-After": "90", "x-ratelimit-reset": "600"},
        now=NOW,
    )

    assert resolved.at == NOW + timedelta(seconds=90)
    assert resolved.estimated is False


def test_a_reset_time_in_the_past_is_clamped_to_now():
    """A limit whose stated reset has already passed is retryable now."""
    resolved = resolve_reset_at(
        headers={"retry-after": "Thu, 24 Sep 2026 11:00:00 GMT"},
        now=NOW,
    )

    assert resolved.at == NOW
    assert resolved.estimated is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"message": "internal server error"},
        {"headers": {"retry-after": "whenever"}},
        {"headers": {"x-ratelimit-reset": "not-a-time"}},
    ],
)
def test_unextractable_time_falls_back_to_a_five_minute_backoff(kwargs):
    resolved = resolve_reset_at(now=NOW, **kwargs)

    assert resolved.estimated is True
    assert resolved.at == NOW + DEFAULT_BACKOFF
    assert resolved.at - NOW >= timedelta(minutes=5)


def test_default_backoff_is_at_least_five_minutes():
    assert timedelta(minutes=5) <= DEFAULT_BACKOFF
    assert default_reset_at(NOW) == ResetAt(at=NOW + DEFAULT_BACKOFF, estimated=True)


def test_a_naive_now_is_read_as_utc():
    resolved = resolve_reset_at(now=datetime(2026, 9, 24, 12, 0))

    assert resolved.at == NOW + DEFAULT_BACKOFF


# ------------------------------------------------------------------
# Header detection
# ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Retry-After": "90"}, True),
        ({"x-ratelimit-reset": "120"}, True),
        ({"anthropic-ratelimit-requests-reset": "2026-09-24T12:30:00Z"}, True),
        ({"retry-after": "  "}, False),
        ({"content-type": "application/json"}, False),
        ({}, False),
        (None, False),
    ],
)
def test_limit_headers_are_detected(headers, expected):
    assert has_limit_headers(headers) is expected


@verifies("COM-294", note="'resets Sep 30 at 9pm (Europe/Moscow)' is 18:00 UTC.")
def test_weekly_limit_clause_is_read_in_the_stated_timezone():
    """"""
    result = resolve_reset_at(
        message="Weekly limit reached · resets Sep 30 at 9pm (Europe/Moscow)",
        now=NOW,
    )
    assert result == ResetAt(
        at=datetime(2026, 9, 30, 18, 0, tzinfo=UTC), estimated=False
    )


def test_iso_reset_field_from_agy_json_error():
    """Structured RFC 3339 reset fields in AGY_ERROR/usage JSON are parsed exact."""
    resolved = resolve_reset_at(
        message='AGY_ERROR: {"status":"RESOURCE_EXHAUSTED","reset_time":"2026-09-24T17:32:51Z"}',
        now=NOW,
    )
    assert resolved == ResetAt(
        at=datetime(2026, 9, 24, 17, 32, 51, tzinfo=UTC), estimated=False
    )

    camel = resolve_reset_at(
        message='{"resetTime":"2026-09-25T08:00:00+02:00"}',
        now=NOW,
    )
    assert camel == ResetAt(
        at=datetime(2026, 9, 25, 6, 0, 0, tzinfo=UTC), estimated=False
    )
