"""Shared UTC time helpers: one ``_now`` and one ``_iso`` for core and plugins."""

from __future__ import annotations

from datetime import UTC, datetime

from src.tracing import implements_module

implements_module("REQ-068")


def to_utc(moment: datetime) -> datetime:
    """Coerce a datetime to UTC, reading a naive one as already UTC."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _now(now: datetime | None = None) -> datetime:
    """``now`` coerced to UTC, or the current UTC time when it is ``None``."""
    return to_utc(now) if now is not None else datetime.now(UTC)


def _iso(moment: datetime | None = None) -> str:
    """UTC ISO-8601 with milliseconds and a ``Z``, as journal timestamps are."""
    utc = _now(moment)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"
