"""Bounded back-off retry of a validator or manager decision call.

A call that ends before a parsed result (provider not found/not startable,
transport error, timeout, CLI exit != 0 with no JSON) is repeated after a
pause; every failed call is journalled as one ``llm/call-failed`` event with
the role and the reason. A later try's result is used as if it were the first.
When every try failed the task is re-queued as ``provider_unavailable`` and
the failures above a configured threshold raise one incident.



"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-1077", "COM-1078")


#: Pauses before the retries that follow a failed call (so 3 retries).
RETRY_PAUSES_SECONDS: tuple[float, ...] = (5.0, 15.0, 45.0)


#: The window in which more than the configured number of failed calls
#: raises one incident.
INCIDENT_WINDOW = timedelta(minutes=10)

#: Why a task whose manager decision call kept failing goes back to the queue.
PROVIDER_UNAVAILABLE = "provider_unavailable"


@implements("COM-2571", note="retry connectivity before task or route bookkeeping.")
async def retry_connection_call(
    call: Callable[[], Awaitable[Any]],
    *,
    project_path: str | Path | None,
    provider: str,
    task_id: str = "",
) -> Any:
    """"""
    from src.extensions.registry import get_extension

    retry = get_extension("plugin_symbols").resolve(
        "delivery.connection_failure", "retry_on_connection_failure"
    )
    if retry is None or project_path is None:
        return await call()
    return await retry(
        call, project_path=project_path, provider=provider, task_id=task_id
    )


@implements("COM-1078")
class ProviderUnavailableError(Exception):
    """Every try of a call failed: the provider stays unreachable."""

    def __init__(self, role: str | None, reason: str) -> None:
        super().__init__(reason)
        self.role = role
        self.reason = reason


@implements("COM-1078")
def raise_incident_if_flooded(project_path: str | Path, threshold: int) -> bool:
    """Raise one ``incident/provider-unavailable`` when more than
    ``threshold`` llm/call-failed events fall in the last 10 minutes and no
    such incident was raised in that window. Returns True when raised.


    """
    from src.journal.reader import JournalReader

    since = (datetime.now(UTC) - INCIDENT_WINDOW).isoformat()
    reader = JournalReader(Path(project_path))
    failures = sum(
        1 for _ in reader.iter_events(kinds=["llm/call-failed"], since_ts=since)
    )
    if failures <= threshold:
        return False
    if any(
        True
        for _ in reader.iter_events(
            kinds=["incident/provider-unavailable"], since_ts=since
        )
    ):
        return False
    emit_op_event(
        "incident/provider-unavailable",
        "error",
        "incident/provider-unavailable",
        {"failures": failures, "threshold": threshold, "window_minutes": 10},
        project_path=str(project_path),
        element_id="COM-1078",
        delivery=True,
        operation="incident/provider-unavailable",
        outcome="error",
    )
    return True


def _journal_failed_call(run: Any, exc: BaseException, try_no: int) -> None:
    try:
        emit_op_event(
            "llm/call-failed",
            "warning",
            "llm/call-failed",
            {
                "role": getattr(run, "role", None),
                "reason": f"{type(exc).__name__}: {exc}"[:500],
                "try": try_no,
                **({"transport": True} if getattr(exc, "transport", False) else {}),
            },
            run_id=getattr(run, "run_id", None),
            element_id="COM-1077",
            delivery=True,
            operation="llm/call-failed",
            outcome="error",
            duration_ms=0.0,
        )
    except Exception:  # bookkeeping must never fail a run
        pass


@implements("COM-2965")
def is_account_auth_error(exc: BaseException) -> bool:
    """True when ``exc`` is a provider account authorization error."""
    from src.providers.chatgpt_auth import ChatGPTAuthError
    from src.providers.errors import ProviderError, ProviderErrorCode

    return isinstance(exc, ChatGPTAuthError) or (
        isinstance(exc, ProviderError) and exc.code is ProviderErrorCode.AUTH
    )


@implements("COM-1077", "COM-2965")
async def complete_with_backoff(
    run: Any,
    messages: Sequence[Any],
    *,
    pauses: Sequence[float] | None = None,
    **params: Any,
) -> Any:
    """``run.complete`` with a bounded back-off retry; the last error is raised."""
    waits = RETRY_PAUSES_SECONDS if pauses is None else tuple(pauses)
    try_no = 0
    while True:
        try_no += 1
        try:
            return await run.complete(messages, **params)
        except Exception as exc:
            _journal_failed_call(run, exc, try_no)
            # A provider limit (COM-2429) or account authorization error
            # is not retried.
            if (
                try_no > len(waits)
                or getattr(exc, "limited", None) is not None
                or is_account_auth_error(exc)
            ):
                raise
            await asyncio.sleep(waits[try_no - 1])
