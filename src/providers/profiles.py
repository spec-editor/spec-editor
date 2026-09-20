"""LLM profile provider: ordered route fallback with failure-driven suspension.

Modeled on Rivet 2's LLM Profile Suspension. A *profile* is an ordered
chain of routes (provider + model). :meth:`ProfileProvider.complete`
tries routes in order:

- A route with too many recent failures is **suspended** and skipped
  (never tried "as a last resort").
- Once a suspension elapses, exactly **one recovery attempt** is
  admitted on that route: success resumes it (failure window cleared),
  failure re-suspends it immediately.
- ``first_output_s`` bounds how long a single route call may take;
  exceeding it abandons the call and counts as one failure.
- Configuration/validation errors (see :class:`NonRetryableProviderError`
  and :func:`is_non_retryable`) and ``asyncio.CancelledError`` never
  count toward suspension.
- If every route is currently suspended (no recovery admitted),
  :class:`AllRoutesSuspended` is raised rather than trying a suspended
  route anyway. A profile that should always have an eligible final
  fallback should set ``suspension.enabled: false`` on itself — that
  routes never suspend for that profile at all.

Every decision (used / skipped / failed / timeout / recovery attempted /
resumed / suspended / all-suspended) is journaled as a
``llm/profile-decision`` event — metrics and ids only, never prompt or
response text (enforced by the journal's own privacy guard).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.journal.context import emit
from src.providers.base import LLMProvider, LLMResponse, Message, ToolDef

if TYPE_CHECKING:
    from src.agents.registry import LLMRoute, SuspensionPolicy

_EMPTY_STATE: dict[str, Any] = {
    "suspended": False,
    "recovery_admitted": False,
    "failures_in_window": 0,
}

# ──────────────────────────────────────────────────────────────────
# Errors
# ──────────────────────────────────────────────────────────────────


class NonRetryableProviderError(Exception):
    """A provider error that is a configuration/validation problem, not a
    transient one — must never count toward a route's suspension window.

    Provider code (or test fakes) that can already tell an error is a
    config/validation problem (bad request, auth failure, missing
    resource, unprocessable payload) should raise this directly. For
    errors from providers that raise their own heterogeneous exception
    types (LiteLLM/OpenAI-style SDK exceptions, raw HTTP client errors),
    :func:`is_non_retryable` applies a best-effort heuristic instead.
    """


# HTTP status codes that indicate a configuration/validation problem
# rather than a transient one.
_NON_RETRYABLE_STATUS_CODES = frozenset({400, 401, 403, 404, 422})

# Exception class name fragments used by common LLM SDKs (OpenAI,
# LiteLLM, Anthropic) for the same kind of non-retryable error.
_NON_RETRYABLE_CLASS_TOKENS = (
    "BadRequest",
    "AuthenticationError",
    "PermissionDenied",
    "NotFoundError",
    "UnprocessableEntity",
    "InvalidRequestError",
)

# Fallback: a standalone 400/401/403/404/422 in the stringified error.
# Needed because LiteLLMProvider.complete() wraps the underlying SDK
# exception in a generic RuntimeError ("... Last error: <original>")
# once its own retries are exhausted, losing the original exception type.
_NON_RETRYABLE_MESSAGE_PATTERN = re.compile(r"(?<!\d)(400|401|403|404|422)(?!\d)")


def is_non_retryable(exc: BaseException) -> bool:
    """Heuristic: does ``exc`` represent a configuration/validation error?

    Checks, in order, walking the exception's ``__cause__``/``__context__``
    chain:

    1. ``isinstance(exc, NonRetryableProviderError)``.
    2. A ``status_code`` or ``status`` attribute equal to one of
       400/401/403/404/422 (OpenAI/LiteLLM/httpx-style exceptions).
    3. The exception class name containing one of
       ``_NON_RETRYABLE_CLASS_TOKENS`` (SDK naming convention).
    4. As a last resort, a standalone 400/401/403/404/422 token anywhere
       in ``str(exc)`` — this is deliberately loose (providers don't
       consistently expose status codes to callers) and covers
       :class:`~src.providers.litellm_provider.LiteLLMProvider`'s
       "all retry attempts exhausted ... Last error: <exc>" wrapper.

    Never raises; an error while classifying is treated as retryable
    (``False``), which is the safer default (a real config error would
    then just get retried a few times harmlessly before the caller gives
    up, rather than a transient error being wrongly excluded from the
    suspension count).
    """
    try:
        seen: set[int] = set()
        current: BaseException | None = exc
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, NonRetryableProviderError):
                return True
            for attr in ("status_code", "status"):
                value = getattr(current, attr, None)
                if isinstance(value, int) and value in _NON_RETRYABLE_STATUS_CODES:
                    return True
            cls_name = type(current).__name__
            if any(token in cls_name for token in _NON_RETRYABLE_CLASS_TOKENS):
                return True
            current = current.__cause__ or current.__context__
        return bool(_NON_RETRYABLE_MESSAGE_PATTERN.search(str(exc)))
    except Exception:
        return False


class AllRoutesSuspended(Exception):  # noqa: N818 -- name fixed by spec
    """Raised when every route in a profile's chain is suspended and no
    recovery attempt was admitted on any of them.

    ``decisions`` is the list of per-route decision payloads (same shape
    as the journaled ``llm/profile-decision`` events) recorded during the
    failing :meth:`ProfileProvider.complete` call, for callers/tests that
    want to inspect why without re-reading the journal.
    """

    def __init__(self, profile: str, decisions: list[dict[str, Any]]) -> None:
        super().__init__(
            f"LLM profile '{profile}': all routes are currently suspended"
        )
        self.profile = profile
        self.decisions = decisions


# ──────────────────────────────────────────────────────────────────
# ProfileProvider
# ──────────────────────────────────────────────────────────────────


class ProfileProvider(LLMProvider):
    """LLM provider that fans out over an ordered chain of routes.

    Args:
        name: profile name (used as the health store's ``profile`` key
            and in journaled decisions).
        routes: ordered ``(LLMRoute, LLMProvider)`` pairs — the route's
            config alongside the already-constructed provider instance
            for it.
        policy: the profile's :class:`~src.agents.registry.SuspensionPolicy`.
        store: the health store backing suspension state, or ``None`` to
            disable suspension bookkeeping entirely (equivalent to
            ``policy.enabled=False``: every route is always eligible).
        project_path: project root, used only to route journal events to
            the right project's journal.
        clock: zero-arg callable returning the current epoch time (as
            ``time.time()`` does). Overridable so tests can drive the
            suspension window deterministically without sleeping.
    """

    def __init__(
        self,
        name: str,
        routes: list[tuple[LLMRoute, LLMProvider]],
        policy: SuspensionPolicy,
        store: Any | None,
        project_path: str | Path,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not routes:
            raise ValueError(f"LLM profile '{name}' has no routes")
        self._name = name
        self._routes = list(routes)
        self._policy = policy
        # Suspension bookkeeping only runs when both the policy opts in
        # and a store was actually provided — either alone disables it,
        # so every route is always eligible (never suspended).
        self._store = store if policy.enabled else None
        self._project_path = str(project_path)
        self._clock = clock
        self._last_used_index: int = 0
        self.last_decisions: list[dict[str, Any]] = []

    # ── LLMProvider interface ──

    @property
    def model(self) -> str:
        """Model of the most recently used route, else the chain's first."""
        return self._routes[self._last_used_index][0].model

    def supports_tools(self) -> bool:
        """True if any route in the chain supports tool calling."""
        return any(provider.supports_tools() for _, provider in self._routes)

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        self.last_decisions = []

        if tools and not self.supports_tools():
            raise RuntimeError(
                f"LLM profile '{self._name}': no route supports tool calling"
            )

        attempted_any = False
        last_error: Exception | None = None

        for idx, (route, provider) in enumerate(self._routes):
            # Routes that can't do function calling are silently skipped
            # when tools are requested — no health/journal implications,
            # this is a static capability mismatch, not a health signal.
            if tools and not provider.supports_tools():
                continue

            attempt = idx + 1
            now = self._clock()
            state = self._route_state(idx, now)

            if state["suspended"]:
                self._journal(idx, route, "skipped_suspended", state, attempt)
                continue

            attempted_any = True
            is_recovery = state["recovery_admitted"]
            if is_recovery:
                self._journal(idx, route, "recovery_attempt", state, attempt)

            try:
                response = await self._call_route(
                    provider, messages, tools, temperature, max_tokens
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError as exc:
                last_error = TimeoutError(
                    f"LLM profile '{self._name}': route {idx} "
                    f"({route.provider}/{route.model}) exceeded "
                    f"first_output_s={self._policy.first_output_s}s"
                )
                last_error.__cause__ = exc  # keep the original for tracebacks
                self._on_failure(idx, route, now, state, "timeout", attempt)
                continue
            except Exception as exc:
                last_error = exc
                if is_non_retryable(exc):
                    # Never touches the health store — doesn't count.
                    self._journal(idx, route, "failed", state, attempt)
                    continue
                self._on_failure(idx, route, now, state, "failed", attempt)
                continue
            else:
                # Only a *recovery* success clears the failure window —
                # an ordinary success on a route with a couple of stale
                # failures still in its window does not erase them; the
                # window is purely time-based otherwise (see module
                # docstring / SuspensionPolicy semantics).
                if is_recovery:
                    if self._store is not None:
                        self._store.record_success(self._name, idx, now)
                    state = {**state, "failures_in_window": 0}
                    self._journal(idx, route, "resumed", state, attempt)
                self._journal(idx, route, "used", state, attempt)
                self._last_used_index = idx
                return response

        if not attempted_any:
            placeholder = self._routes[0][0]
            self._journal(-1, placeholder, "all_suspended", _EMPTY_STATE, 0)
            raise AllRoutesSuspended(self._name, list(self.last_decisions))

        if last_error is not None:
            raise last_error
        raise RuntimeError(f"LLM profile '{self._name}': all eligible routes failed")

    # ── internals ──

    async def _call_route(
        self,
        provider: LLMProvider,
        messages: list[Message],
        tools: list[ToolDef] | None,
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        call = provider.complete(messages, tools, temperature, max_tokens)
        deadline = self._policy.first_output_s
        if deadline and deadline > 0:
            return await asyncio.wait_for(call, timeout=deadline)
        return await call

    def _route_state(self, idx: int, now: float) -> dict[str, Any]:
        if self._store is None:
            return dict(_EMPTY_STATE)
        return self._store.state(self._name, idx, now)

    def _on_failure(
        self,
        idx: int,
        route: LLMRoute,
        now: float,
        state_before: dict[str, Any],
        base_decision: str,
        attempt: int,
    ) -> None:
        """Record a real (suspension-eligible) failure and journal it.

        Computes the post-failure window count locally instead of
        re-querying the store, since re-querying via ``state()`` would
        risk incorrectly claiming a fresh recovery slot if the
        suspension window happens to elapse between the two calls.
        """
        if self._store is None:
            self._journal(idx, route, base_decision, state_before, attempt)
            return

        result = self._store.record_failure(
            self._name,
            idx,
            now,
            self._policy.window_s,
            self._policy.failures,
            self._policy.suspend_s,
        )
        if state_before["recovery_admitted"]:
            failures_after = 1  # a failed recovery attempt resets the window to [now]
        else:
            failures_after = state_before["failures_in_window"] + 1
        after_state = {**state_before, "failures_in_window": failures_after}

        self._journal(idx, route, base_decision, after_state, attempt)
        if result == "suspended":
            self._journal(idx, route, "suspended", after_state, attempt)

    def _journal(
        self,
        idx: int,
        route: LLMRoute,
        decision: str,
        state: dict[str, Any],
        attempt: int,
    ) -> None:
        payload = {
            "profile": self._name,
            "route_index": idx,
            "provider": route.provider,
            "model": route.model,
            "decision": decision,
            "failures_in_window": state["failures_in_window"],
            "attempt": attempt,
        }
        self.last_decisions.append(payload)
        emit("llm/profile-decision", payload, project_path=self._project_path)
