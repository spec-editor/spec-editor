"""The one door every model call of every role goes through.

:class:`~src.llm.llm_run_recorder.LlmRunRecorder` says what one attempt's
line looks like; this module is what guarantees that a line exists at all.
Before COM-033's gateway, each role reached for a provider client itself
and then — or, far more often, did not — wrote its own record, so the run
log was a property of whoever remembered it. The chokepoint inverts that:

* a role asks the gateway for a *run* (:meth:`LlmGateway.run`), never for a
  provider. No role code constructs or calls a provider client of its own;
* the gateway mints the ``run_id`` **before the first attempt**, so every
  attempt of that run — including the one that fails on the very first
  request — is already filed under it;
* it stores that id on the task's context record (``TaskRecord.run_id``),
  which is what lets a stored attempt be joined back to the JSONL file the
  attempt was written to;
* it hands it to the recorder on *every* attempt, whatever the outcome, and
  to the ``run/transcript`` journal event the recorder publishes;
* and it installs it as the ambient journal run context for the duration of
  the run, so the role decision event the run produces — ``analysis/decision``
  and ``analysis/applied`` for the analyst manager, ``gate/decision`` for the
  project manager, ``evaluation/run`` for the tester/judge — is published
  with that same ``run_id`` without every emitter having to be handed it.

:meth:`GatewayRun.complete` is the whole contract for a text call: it sends
the messages, numbers the attempt, records it — success, refusal, provider
error or a format error the caller reports on the *next* call via
``validation_errors`` — and returns the provider's response. A provider
error is recorded and then re-raised, so the caller's own error handling is
unchanged by being logged.

A role whose stream produces many records per run (the coder) records them
itself through :meth:`GatewayRun.record`, suppressing the per-line journal
event and publishing one :meth:`GatewayRun.emit_transcript` event for the
run instead. The coder is otherwise not a special case: it gets its run log
from this gateway and the one recorder, in ``logs/llm-runs/coder/<run_id>``,
with the same line schema as every other role — no provider owns a log
format of its own any more (COM-134).

Which provider served the attempt, which account it was made as, and the
tool calls its stream reported are read off the provider and its response
here and handed to the recorder, so the provider-independent line schema of
COM-228 is filled in one place rather than per role.

A format/validation error belongs to the attempt that *produced* it: a
caller hands :meth:`GatewayRun.complete` a ``validate`` callback, the
gateway runs it on the response before recording, and the errors it returns
go on that attempt's own line (``outcome="validation_error"``) — the retry
is then a new line with a higher ``attempt``.

A run may keep its model conversation (:meth:`GatewayRun.open_session`):
the retry can then be a follow-up turn of the same session
(``complete(..., session_id=run.session_id)``) that sends only the new
message, and its line records only that message, marked
``session_resumed``. The session lives exactly as long as the run.








"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from src.agents.role_alias import fold_role
from src.journal.context import get_run_context, run_context
from src.llm.call_cost import equivalent_cost, price_call_cost
from src.llm.llm_run_recorder import (
    LlmRunRecorder,
    _normalise_usage,
    relative_log_path,
)
from src.providers.model_registry_service import canonical_model_id
from src.tracing import emit_op_event, implements, implements_module

implements_module(
    "COM-033", "COM-034", "COM-133", "COM-134", "COM-228", "COM-101", "COM-639"
)


if TYPE_CHECKING:  # pragma: no cover - typing only
    from src.task_data.task_record import TaskRecord

__all__ = [
    "GatewayRun",
    "LlmGateway",
    "ProviderFactory",
    "new_run_id",
]

#: How an attempt ended, for the line's ``outcome`` field (COM-228).
OUTCOME_OK = "ok"
OUTCOME_VALIDATION_ERROR = "validation_error"
OUTCOME_PROVIDER_ERROR = "provider_error"


class ProviderFactory(Protocol):
    """How the gateway obtains the client for a role — never the role itself."""

    def __call__(self, role: str) -> Any: ...


def new_run_id(role: str) -> str:
    """A fresh run id: the role it belongs to plus 12 random hex digits.

    Readable on sight in ``logs/llm-runs/<role>/<run_id>.jsonl`` and in a
    journal event, and unique without a clock — two runs of the same role
    started in the same second are still two files.
    """
    name = "".join(ch for ch in str(role or "role") if ch.isalnum() or ch in "-_")
    return f"{name or 'role'}-{uuid.uuid4().hex[:12]}"


def _emit(*args: Any, **kwargs: Any) -> Any:
    """Journal the gateway's own op events (resolved at call time)."""
    return emit_op_event(*args, **kwargs)


#: Per run id (a gateway run and the outer run it is made inside): wall-clock
#: time of its newest LLM call and its transcript files. Liveness that never
#: goes through the journal, so a dropped event cannot hide it (COM-998).
_run_activity: dict[str, tuple[float, set[Path]]] = {}


@implements("COM-998")
def note_run_activity(
    run_ids: Sequence[str | None], transcript: Path | None = None
) -> None:
    """Record an LLM call of a run now, for each of ``run_ids``."""
    now = time.time()
    for run_id in filter(None, run_ids):
        _, paths = _run_activity.get(run_id, (0.0, set()))
        if transcript is not None:
            paths.add(transcript)
        _run_activity[run_id] = (now, paths)


@implements("COM-998")
def run_activity(run_id: str) -> tuple[float | None, list[Path]]:
    """Newest LLM call time recorded for ``run_id`` and its transcript files."""
    ts, paths = _run_activity.get(run_id, (None, set()))
    return ts, sorted(paths)


#: The failure reason of a task whose run the gateway stopped over budget.
BUDGET_EXCEEDED = "budget_exceeded"


class RunBudgetExceededError(RuntimeError):
    """The run went over its per-role token or cost budget and makes no further call."""

    def __init__(
        self,
        message: str,
        *,
        run_id: str | None = None,
        role: str | None = None,
        tokens: int = 0,
        cost: float = 0.0,
    ) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.role = role
        self.tokens = tokens
        self.cost = cost


class GatewayRun:
    """One role's run against one task: a stable ``run_id`` and its attempts.

    Created by :meth:`LlmGateway.run` and never directly — the point of the
    gateway is that the id exists before anything is sent.
    """

    _role_mechanisms: Any

    def __init__(
        self,
        *,
        gateway: LlmGateway,
        role: str,
        run_id: str,
        agent: str,
        task_id: str | None,
        provider: Any,
        model: str | None = None,
    ) -> None:
        self._gateway = gateway
        self.role = str(role)
        self.run_id = str(run_id)
        self.agent = str(agent or role)
        self.task_id = task_id
        self.provider = provider
        self._model = model
        self.attempts = 0
        self.total_tokens = 0
        self.total_cost = 0.0
        self.budget_exceeded = False
        self.path: Path = gateway.recorder.path_for(self.role, self.run_id)
        self._session_opened = False
        # The worker's own run (its queue task id) this run is made inside,
        # captured before the run installs its own id -- what lets
        # attach_run_log (COM-699) find a role's calls whatever ``task_id``
        # the role filed them under.
        outer = get_run_context()["run_id"]
        self.parent_run_id = outer if outer and outer != self.run_id else None

    # ── Session continuation ──

    def open_session(self) -> bool:
        """Keep this run's model conversation resumable, for its whole life.

        ``True`` when the run's provider can keep one (see
        :meth:`src.providers.base.LLMProvider.open_session`); the run then
        reports the session its last call left on :attr:`session_id`, a
        :meth:`complete` given that id is a follow-up turn of it, and the
        session is closed when the run ends. ``False`` leaves every call of
        the run a fresh one.
        """
        opener = getattr(self.provider, "open_session", None)
        self._session_opened = bool(callable(opener) and opener())
        return self._session_opened

    @property
    def session_id(self) -> str:
        """The session the run's last call left, ``""`` when there is none
        to resume (no session opened, the provider reported none, or that
        call failed)."""
        if not self._session_opened:
            return ""
        return _opt_str(getattr(self.provider, "session_id", None)) or ""

    def close_session(self) -> None:
        """Close the session :meth:`open_session` opened (never raises)."""
        if not self._session_opened:
            return
        self._session_opened = False
        closer = getattr(self.provider, "close_session", None)
        if callable(closer):
            with suppress(Exception):  # cleanup must never fail a run
                closer()

    # ── The call ──

    @property
    @implements("REQ-376", "COM-2267")
    def model(self) -> str | None:
        """The model this attempt's provider reports.

        Only a non-empty string counts, as for ``provider_key``: a provider
        that reports no model name leaves the model unset (REQ-376).



        """
        if self._model is None:
            for attribute in ("model", "_model"):
                model = getattr(self.provider, attribute, None)
                if isinstance(model, str) and model:
                    return model
        return self._model

    @property
    def provider_key(self) -> str | None:
        """Which provider serves this run (``claude-code``, ``litellm``, …).

        Asked of the provider itself (``provider_key``/``PROVIDER_KEY``) and
        otherwise derived from its class name, so a provider that never
        heard of the run log still ends up named on the line (COM-228).
        """
        return _provider_key(self.provider)

    @property
    def account(self) -> str | None:
        """The account this run's calls are made as, ``null`` when it has none."""
        return _opt_str(getattr(self.provider, "account_id", None))

    @implements(
        "REQ-374",
        "COM-2206",
        "COM-2571",
        "COM-3124",
        note="every caller uses the same frozen role layers.; retain the run, account and messages during an outage.; non-mutating session fork support for inheriting an analyst prefix.",
    )
    async def complete(
        self,
        messages: Sequence[Any],
        *,
        method: str = "complete",
        validate: Any = None,
        validation_errors: Any = None,
        timeout: Any = None,
        extra: dict[str, Any] | None = None,
        session_id: str = "",
        fork_session: bool = False,
        **params: Any,
    ) -> Any:
        """Send one attempt and record it, whatever it comes back as.

        ``session_id`` (from :attr:`session_id`) makes the attempt a
        follow-up turn of that session: ``messages`` are only the new turn,
        so they are also all the attempt's line records as its prompt, and
        the line carries ``session_resumed: true`` and the id beside the
        usage the turn cost. When ``fork_session=True``, the provider's
        :meth:`~src.providers.base.LLMProvider.fork_provider_session` is
        called instead of ``resume_session`` so parallel callers share the
        prefix without mutating the source session or sibling forks, role
        mechanisms still apply for the target role, and the line records
        ``session_forked: true`` alongside ``session_resumed: true``. If the
        provider reports fork unsupported (returns ``False``), the call
        falls back cleanly to a fresh cold session.

        ``validate`` is the caller's own check of the response — anything
        callable returning the violations it found (empty/``None`` when the
        response is good). It runs before the line is written, so a format
        error is recorded on the line of the attempt that produced it, with
        ``outcome="validation_error"``; the retry is the next attempt of the
        same run and a line of its own. ``validation_errors`` is the same
        thing for a caller that has already validated the response itself.
        A provider error is recorded with ``response=None`` and
        ``outcome="provider_error"``, and then re-raised.

        ``method`` names the provider method that reaches the model, for the
        modality whose method is not ``complete``
        (:meth:`src.providers.ollama_provider.OllamaProvider.complete_with_image`
        is the one such call in the tree). The attempt is numbered and
        recorded identically either way, so a vision call cannot be the one
        model call that leaves no line behind.


        """

        mechanisms = getattr(self, "_role_mechanisms", None)
        if mechanisms is not None and (not session_id or fork_session):
            messages = mechanisms.prepare_messages(messages)
        if self.provider is None:
            raise RuntimeError(
                f"run {self.run_id!r} of role {self.role!r} has no provider: "
                "the gateway was built without a provider factory"
            )
        send = getattr(self.provider, method, None)
        if not callable(send):
            raise RuntimeError(
                f"provider {type(self.provider).__name__} of run {self.run_id!r} "
                f"has no {method!r} method to reach the model with"
            )
        if self.budget_exceeded:
            raise RunBudgetExceededError(
                f"run {self.run_id!r} of role {self.role!r} is over its budget "
                f"({self.total_tokens} tokens, ${self.total_cost:.4f})",
                run_id=self.run_id,
                role=self.role,
                tokens=self.total_tokens,
                cost=self.total_cost,
            )
        self.attempts += 1
        note_run_activity(
            (self.run_id, self.parent_run_id, self.task_id), self.path
        )  # COM-998
        prompt = _prompt_of(messages)
        fork_armed = False
        started = time.monotonic()
        try:
            if session_id:
                if fork_session:
                    forker = getattr(self.provider, "fork_provider_session", None)
                    if callable(forker) and forker(session_id):
                        self._session_opened = True
                        fork_armed = True
                        extra = {
                            **(extra or {}),
                            "session_forked": True,
                            "session_resumed": True,
                            "session_id": session_id,
                        }
                else:
                    self.provider.resume_session(session_id)
                    extra = {
                        **(extra or {}),
                        "session_resumed": True,
                        "session_id": session_id,
                    }
            from src.llm.call_retry import retry_connection_call

            response = await retry_connection_call(
                lambda: send(list(messages), **params),
                project_path=self._gateway.project_path,
                provider=self.provider_key or type(self.provider).__name__,
                task_id=self.task_id or self.parent_run_id or self.run_id,
            )
        except Exception as exc:
            self.record(
                duration_ms=(time.monotonic() - started) * 1000,
                prompt=prompt,
                response=None,
                outcome=OUTCOME_PROVIDER_ERROR,
                validation_errors=[
                    *_as_list(validation_errors),
                    f"{type(exc).__name__}: {exc}",
                ],
                timeout=timeout,
                extra=extra,
            )
            raise
        errors = [*_as_list(validation_errors), *_validate(validate, response)]
        extra = {
            **(extra or {}),
            "has_tool_calls": bool(getattr(response, "tool_calls", None)),
        }
        if fork_armed and self.session_id and self.session_id != session_id:
            extra["forked_session_id"] = self.session_id
        self.record(
            duration_ms=(time.monotonic() - started) * 1000,
            prompt=prompt,
            response=response,
            usage=getattr(response, "usage", None),
            cost=price_call_cost(
                response,
                canonical_model_id(
                    self.model, self._gateway.project_path, provider=self.provider_key
                ),
                self._gateway.project_path,
            ),
            tool_calls=getattr(response, "tool_trace", None),
            outcome=OUTCOME_VALIDATION_ERROR if errors else OUTCOME_OK,
            validation_errors=errors,
            timeout=timeout,
            extra=(
                {**extra, "transport_retry": response.transport_retry}
                if getattr(response, "transport_retry", 0)
                else extra
            ),
        )
        return response

    # ── Recording without a call of our own ──

    def record(
        self,
        *,
        prompt: Any = None,
        response: Any = None,
        usage: Any = None,
        cost: Any = None,
        tool_calls: Any = None,
        outcome: Any = None,
        validation_errors: Any = None,
        timeout: Any = None,
        extra: dict[str, Any] | None = None,
        emit_event: bool = True,
        count_attempt: bool = False,
        duration_ms: float | None = None,
        event_usage: Any = None,
        call_finished: bool = True,
        correction: dict[str, Any] | None = None,
    ) -> Path:
        """Append one attempt's line of this run (never raises).

        Used directly by a role whose provider streams its own records
        (the coder): ``count_attempt=True`` makes this call the next
        attempt, ``emit_event=False`` suppresses the per-line
        ``run/transcript`` event in favour of one per run
        (:meth:`emit_transcript`). ``event_usage`` is the usage the
        ``llm/call-finished`` event is built from when it differs from the
        line's own ``usage`` (a provider's raw keys on the line, the
        normalised ``prompt_tokens``/``completion_tokens``/``cache_*_tokens``
        names on the event). ``call_finished=False`` is for a line that is
        not a model call (a tool result): it publishes no event.
        """
        if count_attempt:
            self.attempts += 1
        try:
            self.path = self._gateway.recorder.record_attempt(
                role=self.role,
                agent=self.agent,
                run_id=self.run_id,
                task_id=self.task_id,
                model=self.model,
                prompt=prompt,
                response=response,
                provider=self.provider_key,
                account=self.account,
                tool_calls=tool_calls,
                outcome=outcome,
                usage=usage,
                cost=cost,
                attempt=max(1, self.attempts),
                validation_errors=validation_errors,
                timeout=timeout,
                extra=extra,
                emit_event=emit_event,
            )
        except Exception:  # bookkeeping must never fail a run
            return self.path
        if call_finished:
            self._publish_call_finished(
                usage if event_usage is None else event_usage,
                cost,
                duration_ms,
                correction,
                (extra or {}).get("prompt_sections"),
                outcome,
                extra,
            )
        return self.path

    @implements("COM-700", "ENT-008", "COM-2337", note="list price of the same tokens.")
    def _publish_call_finished(
        self,
        usage: Any,
        cost: Any,
        duration_ms: Any,
        correction: dict[str, Any] | None = None,
        sections: Any = None,
        outcome: Any = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """One ``llm/call-finished`` event per recorded call (never raises).

        The single place it is published: right after the transcript row.
        A metric the provider did not report is ``None``, not ``0``.



        """
        try:
            fields = _call_usage(_normalise_usage(usage) or {})
            cache = [
                fields.get("cache_read_tokens"),
                fields.get("cache_write_tokens"),
            ]
            cache_tokens = (
                None
                if all(v is None for v in cache)
                else sum(v for v in cache if v is not None)
            )
            missing: dict[str, Any] = {}
            if (
                fields.get("prompt_tokens") is None
                and fields.get("completion_tokens") is None
            ):
                text = str(outcome or "").lower()
                missing = {
                    "usage_missing": True,
                    "usage_missing_reason": (
                        "cancelled"
                        if "cancel" in text
                        else "parse_failure"
                        if "parse" in text
                        else "provider"
                    ),
                }
            model_id = canonical_model_id(
                self.model,
                self._gateway.project_path,
                provider=self.provider_key,
            )
            effort = _opt_str(getattr(self.provider, "effort", None))
            _emit(
                "llm/call-finished",
                "info",
                "llm/call-finished",
                {
                    "provider": self.provider_key,
                    **missing,
                    "agent": self.agent,
                    "run_id": self.run_id,
                    "task_id": self.task_id,
                    "model": model_id,
                    "effort": effort,
                    **(
                        {"effort_applied": applied}
                        if isinstance(
                            applied := getattr(self.provider, "effort_applied", None),
                            bool,
                        )
                        else {}
                    ),
                    "role": fold_role(self.role),
                    "attempt": max(1, self.attempts),
                    "account_id": self.account,
                    "prompt_tokens": fields.get("prompt_tokens"),
                    "completion_tokens": fields.get("completion_tokens"),
                    "cache_tokens": cache_tokens,
                    "cache_read_tokens": fields.get("cache_read_tokens"),
                    "cache_write_tokens": fields.get("cache_write_tokens"),
                    "cost_usd": cost,
                    "equivalent_cost_usd": equivalent_cost(
                        model_id,
                        fields,
                        self._gateway.project_path,
                        effort=effort,
                    ),
                    "duration_ms": duration_ms,
                    **({"correction": correction} if correction else {}),
                    **(
                        {"transport_retry": retry}
                        if (retry := (extra or {}).get("transport_retry"))
                        else {}
                    ),
                    **{
                        key: (extra or {})[key]
                        for key in ("prefix_hash", "has_tool_calls")
                        if key in (extra or {})
                    },
                },
                run_id=self.run_id,
                parent_run_id=self.parent_run_id,
                agent=self.agent,
                element_id="COM-700",
                delivery=True,
                operation="llm/call-finished",
            )
            self.publish_prompt_over_budget(fields.get("prompt_tokens"), sections)
            self.enforce_run_budget(fields.get("prompt_tokens"), cost)
        except Exception:  # bookkeeping must never fail a run
            pass

    @implements("COM-1261")
    def enforce_run_budget(self, tokens: Any, cost: Any) -> bool:
        """Add the call to the run's totals; stop the run once a budget is exceeded.

        Journals one ``llm/budget-exceeded {run, role, tokens, cost}`` and
        every later :meth:`complete` of this run raises
        :class:`RunBudgetExceededError`. Other runs and roles are untouched.


        """
        if isinstance(tokens, (int, float)):
            self.total_tokens += int(tokens)
        if isinstance(cost, (int, float)):
            self.total_cost += float(cost)
        if self.budget_exceeded:
            return False
        token_cap = self._gateway.run_token_budgets.get(self.role)
        cost_cap = self._gateway.run_cost_budgets.get(self.role)
        if not (
            (token_cap and self.total_tokens > token_cap)
            or (cost_cap and self.total_cost > cost_cap)
        ):
            return False
        self.budget_exceeded = True
        emit_op_event(
            "llm/budget-exceeded",
            "warning",
            "llm/budget-exceeded",
            {
                "run": self.run_id,
                "role": self.role,
                "tokens": self.total_tokens,
                "cost": self.total_cost,
                "run_id": self.run_id,
                "task_id": self.task_id,
            },
            run_id=self.run_id,
            parent_run_id=self.parent_run_id,
            agent=self.agent,
            element_id="COM-1261",
            delivery=True,
            operation="llm/budget-exceeded",
            outcome="refused",
            duration_ms=0.0,
        )
        return True

    @implements("COM-853")
    def publish_prompt_over_budget(self, tokens: Any, sections: Any = None) -> bool:
        """Journal one ``llm/prompt-over-budget`` when the call's prompt exceeds the role's budget.

        Nothing is journaled for a call within budget, without a budget for
        the role, or without a measured ``prompt_tokens``.


        """
        budget = self._gateway.prompt_budgets.get(self.role)
        if not isinstance(tokens, (int, float)) or not budget or tokens <= budget:
            return False
        emit_op_event(
            "llm/prompt-over-budget",
            "warning",
            "llm/prompt-over-budget",
            {
                "role": self.role,
                "tokens": tokens,
                "budget": budget,
                "sections": list(sections or []),
                "run_id": self.run_id,
                "task_id": self.task_id,
            },
            run_id=self.run_id,
            parent_run_id=self.parent_run_id,
            agent=self.agent,
            element_id="COM-853",
            delivery=True,
            operation="llm/prompt-over-budget",
            outcome="refused",
            duration_ms=0.0,
        )
        return True

    def emit_transcript(self, **payload: Any) -> None:
        """One ``run/transcript`` event for a run that recorded its own lines."""
        emit_op_event(
            "run/transcript",
            "info",
            "run/transcript",
            {
                "role": self.role,
                "run_id": self.run_id,
                "task_id": self.task_id,
                "attempt": max(1, self.attempts),
                "path": relative_log_path(self.role, self.run_id),
                **payload,
            },
            run_id=self.run_id,
            agent=self.agent,
            element_id="COM-033",
            delivery=True,
            operation="run/transcript",
            outcome="ok",
        )


class LlmGateway:
    """The chokepoint: roles get runs from here, not providers.

    ``provider_factory`` is how the gateway itself reaches a client for a
    role (``create_provider_for_role``-shaped). A run may also be opened
    against an already-built ``provider`` — that is how a call site is moved
    onto the gateway without its provider wiring changing in the same step —
    but the role never calls that client itself: every request goes through
    :meth:`GatewayRun.complete`.
    """

    def __init__(
        self,
        provider_factory: ProviderFactory | None = None,
        *,
        recorder: LlmRunRecorder | None = None,
        project_path: str | Path | None = None,
        prompt_budgets: Mapping[str, int] | None = None,
        run_token_budgets: Mapping[str, int] | None = None,
        run_cost_budgets: Mapping[str, float] | None = None,
    ) -> None:
        #: Prompt budget in tokens per role (``<role>.prompt_budget_tokens``).
        self.prompt_budgets: Mapping[str, int] = dict(prompt_budgets or {})
        #: Per-run prompt-token and cost budgets per role (COM-1261).
        self.run_token_budgets: Mapping[str, int] = dict(run_token_budgets or {})
        self.run_cost_budgets: Mapping[str, float] = dict(run_cost_budgets or {})
        self._provider_factory = provider_factory
        self.project_path = str(project_path) if project_path is not None else None
        if recorder is not None:
            self.recorder = recorder
        else:
            # REQ-007: the recorder is built with the logging setting
            from src.config.settings import Settings

            cap = Settings().log_max_field_bytes
            if project_path is not None:
                self.recorder = LlmRunRecorder(
                    Path(project_path) / "logs" / "llm-runs", max_field_bytes=cap
                )
            else:
                self.recorder = LlmRunRecorder(max_field_bytes=cap)

    @contextmanager
    @implements("COM-2206", note="callers using the bound project get the same layer.")
    def run(
        self,
        role: str,
        *,
        agent: str = "",
        task_id: str | None = None,
        run_id: str | None = None,
        provider: Any = None,
        model: str | None = None,
        task_record: TaskRecord | None = None,
        prompt_variant: str = "default",
        memory_hits: int = 0,
    ) -> Iterator[GatewayRun]:
        """Open one role run — the id exists before the first attempt.

        The id is minted here (or taken from ``run_id`` when the caller
        already runs under one), written onto ``task_record`` so the stored
        attempt points at its own run log, and installed as the ambient
        journal run context for the body, so the decision event the role
        publishes inside carries it too.
        Every run goes through the shared role layer: one config/version
        event at start, outcome/labeled at the end.
        """

        project_path = (
            self.project_path
            or get_run_context()["project_path"]
            or os.environ.get("SPEC_EDITOR_PROJECT")
        )
        resolved_id = run_id or new_run_id(role)
        if provider is None and self._provider_factory is not None:
            provider = self._provider_factory(role)
        if task_record is not None:
            task_record.run_id = resolved_id
            if task_record.arm is not None:
                soul_version = _current_soul_version(role)
                if soul_version is not None:
                    task_record.arm.soul_version = soul_version
        current = GatewayRun(
            gateway=self,
            role=role,
            run_id=resolved_id,
            agent=agent or role,
            task_id=task_id,
            provider=provider,
            model=model,
        )
        from src.providers.mcp_access import mcp_task_scope

        with (
            mcp_task_scope(current.task_id or current.parent_run_id or ""),
            run_context(
                project_path=project_path, run_id=resolved_id, agent=current.agent
            ),
        ):
            layer_cm: Any = nullcontext()
            if project_path is not None:
                from src.roles.self_improvement import role_layer

                layer_cm = role_layer(
                    project_path,
                    role,
                    run_id=resolved_id,
                    decision_id=task_id or f"{role}-run",
                    soul_version=_current_soul_version(role),
                    prompt_variant=prompt_variant,
                    memory_hits=memory_hits,
                )
            with layer_cm as layer:
                if layer is not None:
                    current._role_mechanisms = layer.mechanisms
                try:
                    yield current
                    if layer is not None:
                        layer.positive = True
                finally:
                    current.close_session()


@implements("REQ-374")
def configured_provider(config: Any, *, project_path: str | Path | None = None) -> Any:
    """Resolve a configured client on the gateway side."""
    from src.config.settings import create_provider

    return create_provider(config, project_path=project_path)


@implements("REQ-374")
def pool_account(project_path: str | Path, role: str, **options: Any) -> Any:
    """Resolve launch account isolation on the gateway side."""
    from src.providers.factory import acquire_pool_account

    return acquire_pool_account(project_path, role, **options)


@implements("COM-133")
def role_provider(
    project_path: str | Path, role: str, *, registry: Any = None, **decision: Any
) -> Any:
    """The client the gateway would open ``role``'s run on, for a caller that must hold it.

    ``decision`` (``attempt``, ``risk``) is the routing context of the call.


    """
    from src.providers import create_provider_for_role

    return create_provider_for_role(
        str(project_path), role, registry=registry, **decision
    )


@implements("COM-133")
def agent_provider(
    project_path: str | Path, agent_key: str, *, registry: Any = None
) -> Any:
    """The client of one registry agent, resolved by the gateway's side of the wall."""
    from src.providers import create_provider_for_agent

    return create_provider_for_agent(project_path, agent_key, registry=registry)


@implements("COM-133")
def routed_role_provider(project_path: str | Path, role: str) -> Any:
    """The factory's routed provider for ``role``; ``None`` when nothing routes the project."""
    from src.providers.factory import build_provider_for_role

    return build_provider_for_role(project_path, role)


@implements("COM-133", "COM-2989")
def contribution_runner_provider(
    provider_name: str,
    *,
    checkout_dir: str | Path,
    isolated_env: Mapping[str, str],
    **options: Any,
) -> Any:
    """Resolve an isolated headless contribution provider on the gateway side."""
    from src.providers.clients import build_contribution_runner_provider

    return build_contribution_runner_provider(
        provider_name,
        checkout_dir=checkout_dir,
        isolated_env=isolated_env,
        **options,
    )


@implements("COM-133")
async def gateway_complete(
    role: str,
    messages: Sequence[Any],
    *,
    project_path: str | Path | None = None,
    provider: Any = None,
    agent: str = "",
    agent_key: str | None = None,
    **params: Any,
) -> Any:
    """One recorded model call of ``role`` — the shortcut for a single-turn call site.

    Opens a gateway run (``run_id`` minted before the attempt), sends
    ``messages`` through :meth:`GatewayRun.complete` and returns the response.
    ``provider`` is only for a caller that was handed a client it must keep;
    without one the gateway resolves the role's provider itself — or, for an
    ``agent_key``, the provider of that registry agent.


    """
    if provider is None and project_path is not None:
        provider = (
            agent_provider(project_path, agent_key)
            if agent_key is not None
            else role_provider(project_path, role)
        )
    with LlmGateway(project_path=project_path).run(
        role, agent=agent, provider=provider
    ) as run:
        return await run.complete(messages, **params)


@implements("COM-700")
def _call_usage(raw: dict[str, Any]) -> dict[str, Any]:
    """One call's usage under the event's names; a missing metric stays ``None``.

    A provider's raw keys (``input_tokens``/``output_tokens``/
    ``cache_read_input_tokens``/``cache_creation_input_tokens``) are folded
    so that ``prompt_tokens`` = input + cache read + cache write.


    """
    if "input_tokens" not in raw:
        return raw
    read = raw.get("cache_read_input_tokens", raw.get("cache_read_tokens"))
    write = raw.get("cache_creation_input_tokens", raw.get("cache_write_tokens"))
    parts = [raw.get("input_tokens"), read, write]
    return {
        "prompt_tokens": (
            None
            if all(v is None for v in parts)
            else sum(v for v in parts if v is not None)
        ),
        "completion_tokens": raw.get("output_tokens", raw.get("completion_tokens")),
        "cache_read_tokens": read,
        "cache_write_tokens": write,
    }


@implements("COM-101")
def _current_soul_version(role: str) -> str | None:
    """The version currently on disk for ``role``'s SOUL file (COM-101).

    Read fresh on every run rather than cached, so a SOUL edited between two
    runs of the same role is picked up by the very next one. ``None`` when
    the role's SOUL cannot be resolved (missing or ambiguous) — the caller
    then leaves whatever ``arm.soul_version`` it already had rather than
    clobbering it with an unknown value.


    """
    from src.extensions.symbols import PluginUnavailableError, plugin_symbol
    from src.roles.soul_loader import SoulAccessError, find_soul_file

    try:
        read_version = plugin_symbol("skills_memory.soul_version", "read_version")
        soul_version_path = plugin_symbol(
            "skills_memory.soul_version", "soul_version_path"
        )
    except PluginUnavailableError:
        return None  # no skills-memory plugin: no SOUL version to report
    try:
        soul_path = find_soul_file(role)
    except SoulAccessError:
        return None
    return str(read_version(soul_version_path(soul_path)))


def _prompt_of(messages: Sequence[Any]) -> dict[str, Any]:
    """The ``{system, user}`` prompt of a message list, for the run log.

    The recorder's schema has one field for each; several messages of the
    same kind are joined, so nothing a call actually sent is dropped from
    the line.
    """
    parts: dict[str, list[str]] = {"system": [], "user": []}
    for message in messages:
        role = getattr(getattr(message, "role", None), "value", None) or getattr(
            message, "role", ""
        )
        content = getattr(message, "content", None) or ""
        if str(role) == "system":
            parts["system"].append(str(content))
        elif str(role) == "user":
            parts["user"].append(str(content))
    return {
        "system": "\n\n".join(parts["system"]) or None,
        "user": "\n\n".join(parts["user"]) or None,
    }


def _provider_key(provider: Any) -> str | None:
    """The provider's own key, or one derived from its class name.

    ``ClaudeCodeProvider`` → ``claude-code``, ``LiteLLMProvider`` →
    ``litellm``, ``OpencodeProvider`` → ``opencode``: the same line schema
    names the provider whether or not the client bothered to say so.
    """
    if provider is None:
        return None
    for attribute in ("provider_key", "PROVIDER_KEY"):
        key = getattr(provider, attribute, None)
        if isinstance(key, str) and key:
            return key
    name = type(provider).__name__.removesuffix("Provider")
    if not name:
        return None
    words: list[str] = []
    for char in name:
        if char.isupper() and words and not words[-1].isupper():
            words.append(char)
        else:
            words[-1:] = [words[-1] + char] if words else [char]
    return "-".join(word.lower() for word in words)


def _opt_str(value: Any) -> str | None:
    """``null`` for an absent value — never an empty string."""
    text = "" if value is None else str(value)
    return text or None


def _validate(validate: Any, response: Any) -> list[Any]:
    """The caller's own verdict on a response, as a list of violations.

    A validator that raises is itself a violation of this attempt: the line
    is written either way, which is the whole point of the chokepoint.
    """
    if validate is None:
        return []
    try:
        return _as_list(validate(response))
    except Exception as exc:
        return [f"{type(exc).__name__}: {exc}"]


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str | dict):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]
