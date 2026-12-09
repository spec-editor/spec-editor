"""Absolute-UTC reset time for a provider limit signal.

The typed ``provider_limited`` result carries a ``reset_at`` the caller may
retry after. This module is the single place that computes it, so that the
classifier (the plugin's ``provider_pipeline.limits``) only has to decide *whether* a signal
is a limit, not *when* it lifts.

Sources of a reset time, in the order they are tried:

1. the ``resets HH:MM[am|pm] (<TZ>)`` clause of a CLI message, in both the
   12-hour and the 24-hour spelling. Without a date it is a bare wall-clock
   time, so it resolves to the next occurrence of that time in the timezone
   the message names (rolling over midnight when the time has already passed
   today); with one — ``resets 2026-09-27 09:10 (UTC)``,
   ``resets 2026-09-27T09:10:00Z``, ``resets 9:10pm (UTC) on Sep 27`` or the
   weekly limit's day-first ``resets Sep 30 at 9pm (Europe/Moscow)`` — the
   named day is used as it stands and nothing rolls over;
2. the ``Retry-After`` header — a delay in seconds or an HTTP-date;
3. the ``x-ratelimit-reset`` family of headers — epoch seconds, a delay in
   seconds, or an RFC 3339 instant.

When none of them yields a time, the result is :data:`DEFAULT_BACKOFF` from
now — never less than five minutes — and is marked ``estimated=True``. An
extracted time that already lies in the past means the limit has lifted, so it
is clamped to now rather than handed back as a past instant.



"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.tracing import implements_module
from src.utils.timeutil import to_utc  # noqa: F401  (re-exported)

implements_module("COM-087", "COM-294")


#: Backoff used when no reset time can be extracted from the signal. The
#: requirement floors it at five minutes; every estimated ``reset_at`` is at
#: least this far in the future.
DEFAULT_BACKOFF = timedelta(minutes=5)

#: Headers that state a reset time. Their presence is itself a limit signal —
#: see :func:`has_limit_headers`.
RETRY_AFTER_HEADERS = ("retry-after",)
RESET_HEADERS = (
    "x-ratelimit-reset",
    "x-ratelimit-reset-requests",
    "x-ratelimit-reset-tokens",
    "anthropic-ratelimit-requests-reset",
    "anthropic-ratelimit-tokens-reset",
)

# Undated: "· resets 9:10pm (Europe/Moscow)", "resets 14:30",
# "resets at 9pm (UTC+3)". Dated: "resets 2026-09-27 09:10 (UTC)",
# "resets 2026-09-27T09:10:00Z", "resets 9:10pm (Europe/Moscow) on Sep 27",
# and the weekly limit's own spelling, which names the day *first*:
# "resets Sep 30 at 9pm (Europe/Moscow)".
# The ``(?!\d)`` after the clock keeps a bare date ("resets 2026-09-27") from
# being read as an hour.
_RESETS_PATTERN = re.compile(
    r"resets?\s+(?:at\s+)?"
    r"(?:(?P<lead_date>[A-Za-z]{3,9}\s+\d{1,2}|\d{1,2}\s+[A-Za-z]{3,9})"
    r"\s*,?\s*(?:at\s+)?)?"
    r"(?:(?P<date>\d{4}-\d{2}-\d{2})[T\s]+)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?(?::(?P<second>\d{2}))?(?!\d)\s*"
    r"(?P<ampm>am|pm)?\s*"
    r"(?:\((?P<tz>[^)]+)\)|(?P<offset>Z\b|[+-]\d{2}:?\d{2}))?"
    r"(?:\s*,?\s*on\s+(?P<named_date>[A-Za-z]{3,9}\s+\d{1,2}|\d{1,2}\s+[A-Za-z]{3,9}))?",
    re.IGNORECASE,
)
_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ),
        start=1,
    )
}
_UTC_OFFSET_PATTERN = re.compile(
    r"^(?:UTC|GMT)?(?P<sign>[+-])(?P<hours>\d{1,2})(?::?(?P<minutes>\d{2}))?$",
    re.IGNORECASE,
)
_UTC_ALIASES = frozenset({"utc", "gmt", "z", "zulu", "utc+0", "gmt+0"})

# Structured JSON reset fields (e.g. `"reset_time": "2026-12-11T08:32:51Z"`).
_ISO_RESET_FIELD_PATTERN = re.compile(
    r'"(?:reset_time|resetTime|resets_at|resetsAt)"\s*:\s*"'
    r'(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))"'
)

#: Anything above this is read as epoch seconds rather than a delay.
_EPOCH_THRESHOLD = 1_000_000_000


@dataclass(frozen=True, slots=True)
class ResetAt:
    """When the limit lifts, and whether that was extracted or guessed.

    ``at`` is always an aware UTC instant. ``estimated`` is ``False`` only when
    the signal itself carried a usable reset time; it is ``True`` for the
    :data:`DEFAULT_BACKOFF` fallback and for a ``resets`` clause whose timezone
    could not be resolved.
    """

    at: datetime
    estimated: bool


def resolve_reset_at(
    *,
    message: str | None = None,
    headers: Any = None,
    now: datetime | None = None,
) -> ResetAt:
    """Compute the reset instant for one limit signal.

    Args:
        message: CLI output / response text the limit was reported in.
        headers: response headers of the failed call (case-insensitive mapping,
            or anything with ``.items()``).
        now: reference instant, for deterministic tests. Defaults to
            ``datetime.now(UTC)``.

    Never raises: an unparsable signal falls back to :data:`DEFAULT_BACKOFF`.
    """
    now_utc = to_utc(now) if now is not None else datetime.now(UTC)
    header_map = normalize_headers(headers)

    parsed = parse_resets_clause(message or "", now_utc)
    if parsed is not None:
        # A dated clause can name a day that has already gone by; an undated
        # one never can, because it rolls over midnight.
        return ResetAt(at=max(parsed.at, now_utc), estimated=parsed.estimated)

    iso_reset = parse_iso_reset_field(message or "")
    if iso_reset is not None:
        return ResetAt(at=max(iso_reset, now_utc), estimated=False)

    retry_after = _first_header(header_map, RETRY_AFTER_HEADERS)
    if retry_after is not None:
        moment = parse_retry_after(retry_after, now_utc)
        if moment is not None:
            return ResetAt(at=max(moment, now_utc), estimated=False)

    reset_header = _first_header(header_map, RESET_HEADERS)
    if reset_header is not None:
        moment = parse_ratelimit_reset(reset_header, now_utc)
        if moment is not None:
            return ResetAt(at=max(moment, now_utc), estimated=False)

    return default_reset_at(now_utc)


def default_reset_at(now_utc: datetime) -> ResetAt:
    """The estimated fallback: :data:`DEFAULT_BACKOFF` from ``now_utc``."""
    return ResetAt(at=now_utc + DEFAULT_BACKOFF, estimated=True)


def parse_resets_clause(text: str, now_utc: datetime) -> ResetAt | None:
    """Parse a ``resets [<date>] HH:MM[am|pm] (<TZ>)`` clause, or ``None``.

    The clock is read in either the 12-hour (``9:10pm``) or the 24-hour
    (``21:10``) spelling. A clause without a date names a bare wall-clock time,
    so it resolves to the next occurrence of that time in the timezone it names
    — rolling over into the next day when the time has already passed there. A
    clause that does name a day (``2026-09-27 09:10``, ``09:10 on Sep 27``,
    ``Sep 30 at 9pm``) uses that day as it stands, so nothing rolls over.

    When the timezone is missing or unknown the host's local zone is assumed;
    the same goes for a date that is spelled but not a real one. Either way the
    result is marked estimated, because the instant is then this host's guess
    rather than what the message stated.
    """
    match = _RESETS_PATTERN.search(text or "")
    if match is None:
        return None

    hour = int(match["hour"])
    minute = int(match["minute"] or 0)
    second = int(match["second"] or 0)
    ampm = (match["ampm"] or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None

    zone, exact = _resolve_timezone(match["tz"] or match["offset"])
    local_now = now_utc.astimezone(zone)

    named = match["named_date"] or match["lead_date"]
    day = _clause_date(match["date"], named, local_now)
    if day is not None:
        candidate = datetime.combine(day, time(hour, minute, second), tzinfo=zone)
    else:
        exact = exact and not (match["date"] or named)
        candidate = local_now.replace(
            hour=hour, minute=minute, second=second, microsecond=0
        )
        if candidate <= local_now:
            candidate += timedelta(days=1)
    return ResetAt(at=candidate.astimezone(UTC), estimated=not exact)


def parse_iso_reset_field(text: str) -> datetime | None:
    """Extract an RFC 3339 reset timestamp from a JSON field such as
    ``"reset_time": "2026-12-11T08:32:51Z"``."""
    match = _ISO_RESET_FIELD_PATTERN.search(text or "")
    if match is None:
        return None
    try:
        return to_utc(datetime.fromisoformat(match["ts"].replace("Z", "+00:00")))
    except ValueError:
        return None


def parse_retry_after(value: str, now_utc: datetime) -> datetime | None:
    """``Retry-After``: a delay in seconds, or an HTTP-date."""
    seconds = _to_int(value)
    if seconds is not None:
        return now_utc + timedelta(seconds=max(seconds, 0))
    try:
        return to_utc(parsedate_to_datetime(value))
    except (TypeError, ValueError):
        return None


def parse_ratelimit_reset(value: str, now_utc: datetime) -> datetime | None:
    """``x-ratelimit-reset``: epoch seconds, a delay in seconds, or RFC 3339."""
    number = _to_float(value)
    if number is not None:
        if number > _EPOCH_THRESHOLD:
            return datetime.fromtimestamp(number, tz=UTC)
        return now_utc + timedelta(seconds=max(number, 0.0))
    try:
        return to_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return None


def has_limit_headers(headers: Any) -> bool:
    """Whether the headers carry a ``Retry-After`` / ``x-ratelimit-reset``."""
    header_map = normalize_headers(headers)
    return _first_header(header_map, RETRY_AFTER_HEADERS + RESET_HEADERS) is not None


def normalize_headers(headers: Any) -> dict[str, str]:
    """Lower-case a header mapping (or any pairs iterable) into a plain dict."""
    if not headers:
        return {}
    items = headers.items() if hasattr(headers, "items") else headers
    return {str(key).lower(): str(value) for key, value in items}


# ------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------


def _clause_date(
    iso: str | None, named: str | None, local_now: datetime
) -> date | None:
    """The day a ``resets`` clause names, or ``None`` when it names none.

    ``None`` also covers a day that is spelled but is not a real date — the
    caller then falls back to the next occurrence of the bare time and marks
    the answer estimated.
    """
    if iso:
        try:
            return date.fromisoformat(iso)
        except ValueError:
            return None
    if not named:
        return None
    return _named_date(named, local_now)


def _named_date(token: str, local_now: datetime) -> date | None:
    """``Sep 27`` / ``27 Sep`` — a yearless day, read as the next such day."""
    parts = token.replace(",", " ").split()
    if len(parts) != 2:
        return None
    month_token, day_token = parts if parts[0].isalpha() else parts[::-1]
    month = _MONTHS.get(month_token[:3].lower())
    if month is None or not day_token.isdigit():
        return None

    for year in (local_now.year, local_now.year + 1):
        try:
            candidate = date(year, month, int(day_token))
        except ValueError:
            continue
        if candidate >= local_now.date():
            return candidate
    return None


def _resolve_timezone(name: str | None) -> tuple[tzinfo, bool]:
    """Resolve a timezone token to ``(tzinfo, exact)``."""
    token = (name or "").strip()
    if not token:
        return _local_timezone(), False
    if token.lower() in _UTC_ALIASES:
        return UTC, True

    offset = _UTC_OFFSET_PATTERN.match(token)
    if offset is not None:
        delta = timedelta(
            hours=int(offset["hours"]),
            minutes=int(offset["minutes"] or 0),
        )
        if offset["sign"] == "-":
            delta = -delta
        return timezone(delta), True

    try:
        return ZoneInfo(token), True
    except (ZoneInfoNotFoundError, ValueError):
        return _local_timezone(), False


def _local_timezone() -> tzinfo:
    return datetime.now().astimezone().tzinfo or UTC


def _first_header(headers: dict[str, str], names: tuple[str, ...]) -> str | None:
    for name in names:
        value = headers.get(name)
        if value is not None and value.strip():
            return value.strip()
    return None


def _to_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _to_float(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None
