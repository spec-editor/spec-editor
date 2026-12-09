"""Shared provider error codes and the per-provider retry policy table.

Every provider adapter maps a failure to one :class:`ProviderErrorCode` from
structured signals (HTTP status, exception type, error type, exit state) and
raises :class:`ProviderError`; nothing downstream classifies by message text.
:data:`RETRY_POLICIES` says, per provider, which codes retry, how often and
with what backoff. Only :data:`RETRYABLE_CODES` can appear in it. A provider's
``Retry-After`` is honoured, and library-level retries are switched off in the
adapters, so :func:`run_with_retry` is the only owner of retrying.




"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, TypeVar

from src.config import get_logger
from src.providers.reset_at import (
    RETRY_AFTER_HEADERS,
    normalize_headers,
    parse_retry_after,
)
from src.tracing import implements, implements_module

implements_module("REQ-228", "REQ-229", "REQ-231")


logger = get_logger(__name__)

T = TypeVar("T")


class ProviderErrorCode(StrEnum):
    """The one code set every provider adapter maps its failures to."""

    RATE_LIMIT = "RATE_LIMIT"
    SERVER = "SERVER"
    TIMEOUT = "TIMEOUT"
    TRANSPORT = "TRANSPORT"
    EMPTY_RESPONSE = "EMPTY_RESPONSE"
    QUOTA = "QUOTA"
    AUTH = "AUTH"
    INVALID_REQUEST = "INVALID_REQUEST"


#: The only codes that retry; QUOTA, AUTH and INVALID_REQUEST never do.
RETRYABLE_CODES: frozenset[ProviderErrorCode] = frozenset(
    {
        ProviderErrorCode.RATE_LIMIT,
        ProviderErrorCode.SERVER,
        ProviderErrorCode.TIMEOUT,
        ProviderErrorCode.TRANSPORT,
        ProviderErrorCode.EMPTY_RESPONSE,
    }
)


class ProviderError(RuntimeError):
    """A provider failure with its shared code.

    ``retry_after_s`` is the provider's ``Retry-After`` in seconds, ``reset_at``
    the instant a QUOTA error lifts (``None`` when the provider did not say),
    ``headers`` the failed response's headers for the limit classifier,
    ``detail`` the provider's own safe error code (never request content).
    """

    def __init__(
        self,
        code: ProviderErrorCode,
        message: str,
        *,
        provider: str = "",
        status_code: int | None = None,
        retry_after_s: float | None = None,
        reset_at: datetime | None = None,
        headers: Any = None,
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.provider = provider
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.reset_at = reset_at
        self.headers = headers

    @property
    def retryable(self) -> bool:
        return self.code in RETRYABLE_CODES


@implements("COM-2875")
def provider_unavailable_message(error: BaseException) -> str | None:
    """Describe a stopped provider call using core types and structured limits."""
    from src.providers.factory import NoPoolAccountError
    from src.providers.reset_at import resolve_reset_at

    if isinstance(error, NoPoolAccountError):
        return (
            f"No account is usable: {error}. Add one with: "
            "spec-editor account setup ALIAS --provider claude-code"
        )
    limited = getattr(error, "limited", None)
    if limited is not None and getattr(limited, "status", None) == "provider_limited":
        return (
            f"Account {limited.account_id or limited.provider}: {limited.reason}; "
            f"resets {limited.reset_at.isoformat()}"
        )
    if isinstance(error, ProviderError) and error.code in (
        ProviderErrorCode.RATE_LIMIT,
        ProviderErrorCode.QUOTA,
    ):
        reset = (
            error.reset_at
            or resolve_reset_at(message=str(error), headers=error.headers).at
        )
        return (
            f"Account {getattr(error, 'account_id', '') or error.provider}: "
            f"{error.code}; resets {reset.isoformat()}"
        )
    return None


@dataclass(frozen=True, slots=True)
class CodePolicy:
    """Retries of one code: ``max_retries`` after the first try, exponential
    backoff ``base_s * factor**n`` capped at ``max_s``."""

    max_retries: int
    base_s: float
    factor: float = 2.0
    max_s: float = 60.0

    def backoff(self, retry: int) -> float:
        return min(self.base_s * self.factor**retry, self.max_s)


_C = ProviderErrorCode

#: provider key -> code -> policy. A code that is absent is not retried.
RETRY_POLICIES: dict[str, dict[ProviderErrorCode, CodePolicy]] = {
    "claude-code": {
        _C.RATE_LIMIT: CodePolicy(2, 5, 2, 60),
        _C.SERVER: CodePolicy(2, 5, 2, 60),
        # No TIMEOUT: a call killed at its role-computed limit (COM-167) is
        # reported with its resolution, not run again.
        _C.TRANSPORT: CodePolicy(1, 0, 1, 0),
        _C.EMPTY_RESPONSE: CodePolicy(1, 2, 2, 30),
    },
    "chatgpt-subscription": {
        _C.RATE_LIMIT: CodePolicy(3, 2, 2, 60),
        _C.SERVER: CodePolicy(3, 2, 2, 30),
        _C.TIMEOUT: CodePolicy(2, 2, 2, 30),
        _C.TRANSPORT: CodePolicy(2, 1, 2, 15),
        _C.EMPTY_RESPONSE: CodePolicy(1, 1, 2, 10),
    },
    # The Antigravity CLI (agy) already waits out per-minute rate limits itself
    # (up to ~4 min) and reports an individual quota at once, so RATE_LIMIT is
    # not retried here: what reaches us has outlasted agy's own retries. No
    # TIMEOUT either — a call stopped at its role-computed limit is reported.
    "gemini-subscription": {
        _C.SERVER: CodePolicy(2, 5, 2, 60),
        _C.TRANSPORT: CodePolicy(1, 1, 2, 10),
        _C.EMPTY_RESPONSE: CodePolicy(1, 2, 2, 30),
    },
    "litellm": {
        _C.RATE_LIMIT: CodePolicy(2, 15, 2, 60),
        _C.SERVER: CodePolicy(2, 1, 2, 30),
        _C.TIMEOUT: CodePolicy(2, 1, 2, 30),
        _C.TRANSPORT: CodePolicy(2, 1, 2, 30),
        _C.EMPTY_RESPONSE: CodePolicy(2, 1, 2, 30),
    },
}

#: A ``Retry-After`` longer than this is not waited out inside one attempt:
#: the error is raised and the limit pause (the account's reset) takes over.
MAX_INLINE_WAIT_S = 120.0

assert all(
    code in RETRYABLE_CODES for table in RETRY_POLICIES.values() for code in table
)


def classify_status(
    status: int | None, error_type: str = ""
) -> ProviderErrorCode | None:
    """Map an HTTP status (and the provider's structured ``error.type``/``code``)
    to a shared code; ``None`` when neither says anything."""
    if error_type == "insufficient_quota":
        return _C.QUOTA
    if status is None:
        return None
    if status in (401, 403):
        return _C.AUTH
    if status == 402:
        return _C.QUOTA
    if status == 408:
        return _C.TIMEOUT
    if status == 429:
        return _C.RATE_LIMIT
    if status >= 500:
        return _C.SERVER
    if 400 <= status < 500:
        return _C.INVALID_REQUEST
    return None


def retry_after_seconds(headers: Any, now: datetime | None = None) -> float | None:
    """The ``Retry-After`` of a failed response in seconds, or ``None``."""
    header_map = normalize_headers(headers)
    now_utc = now or datetime.now(UTC)
    for name in RETRY_AFTER_HEADERS:
        value = header_map.get(name.lower())
        if value is None:
            continue
        at = parse_retry_after(value, now_utc)
        if at is not None:
            return max((at - now_utc).total_seconds(), 0.0)
    return None


def retry_delay(
    policy: CodePolicy, retry: int, retry_after_s: float | None
) -> float | None:
    """Seconds to pause before retry number ``retry`` (0-based), or ``None``
    when the provider asked for a wait too long to hold the attempt for."""
    if retry_after_s is not None:
        if retry_after_s > MAX_INLINE_WAIT_S:
            return None
        return max(retry_after_s, policy.backoff(retry))
    return policy.backoff(retry)


@implements("REQ-231")
async def run_with_retry(  # noqa: UP047
    provider: str,
    call: Callable[[], Awaitable[T]],
    *,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    account: str = "",
    **log_fields: Any,
) -> T:
    """Run ``call``, retrying a :class:`ProviderError` the provider's policy
    table allows. The one owner of retrying: the adapters' libraries are
    configured not to retry on their own. Retries run inside the caller's
    task attempt and each is journaled before its pause (REQ-231).


    """
    policy_table = RETRY_POLICIES.get(provider, {})
    used: dict[ProviderErrorCode, int] = {}
    while True:
        try:
            return await call()
        except ProviderError as exc:
            policy = policy_table.get(exc.code) if exc.retryable else None
            retry = used.get(exc.code, 0)
            if policy is None or retry >= policy.max_retries:
                raise
            delay = retry_delay(policy, retry, exc.retry_after_s)
            if delay is None:
                raise
            used[exc.code] = retry + 1
            logger.warning(
                "provider_retry",
                provider=provider,
                code=exc.code.value,
                retry=retry + 1,
                max_retries=policy.max_retries,
                wait_s=delay,
                **log_fields,
            )
            _journal_retry(provider, account, exc.code, retry + 1, delay)
            if delay > 0:
                await (sleep or asyncio.sleep)(delay)


@implements("REQ-231")
def _journal_retry(
    provider: str,
    account: str,
    code: ProviderErrorCode,
    retry: int,
    delay: float,
) -> None:
    """Write the ``provider/retry`` event before the pause. A journal failure
    never blocks the retry.


    """
    try:
        from src.tracing import emit_op_event

        emit_op_event(
            "provider/retry",
            "warn",
            f"{provider} {code.value} retry {retry} in {delay:g}s",
            {
                "code": code.value,
                "provider": provider,
                "account": account,
                "retry": retry,
                "delay_s": delay,
            },
            element_id="REQ-231",
            operation="provider_retry",
            telemetry=True,
        )
    except Exception:
        logger.warning("provider_retry_event_failed", provider=provider)
