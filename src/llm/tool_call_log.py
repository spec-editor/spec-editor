"""One call log per run — model calls *and* MCP tool calls, side by side.

An agent that reads the requirements model spends part of a run on tool
calls. Those calls are as much a part of what the run did (and cost) as
the generations are, so they go into the same per-run log the model calls
go into — :class:`~src.llm.llm_run_recorder.LlmRunRecorder`'s
``logs/llm-runs/<role>/<run_id>.jsonl`` — one line each, carrying the tool
name, its key arguments (sanitised), ok/error, and how long it took.

:meth:`RunCallLog.run_record` is the aggregate the run record keeps: how
many tool calls there were, the per-tool breakdown, and what the tool
calls cost — **separate from** the generation cost, so a run that read a
lot and wrote little is distinguishable from the reverse. It also carries
the tool-call limit and the budget-exhaustion flag of
:class:`~src.providers.mcp_access.ToolCallBudget` (COM-157), so one
aggregate answers both "what did this run call" and "was it cut short".

Nothing here fails a run: a broken log write or an unreachable journal is
swallowed (the run's work matters more than its bookkeeping), and a tool
call refused by the budget is recorded as a refused call rather than
raised.


"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any

from src.config import get_logger
from src.llm.llm_run_recorder import LlmRunRecorder
from src.providers.mcp_access import ToolCallBudget
from src.tracing import implements_module

implements_module("COM-156")


logger = get_logger(__name__)

#: Argument keys never written to the log, whatever their value — matched
#: as a substring of the lowercased key, so ``api_key``, ``AUTH_TOKEN``
#: and ``user.password`` are all caught.
SECRET_KEY_HINTS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "passwd",
    "apikey",
    "api_key",
    "credential",
    "authorization",
    "cookie",
    "private",
)

#: Stands in for a redacted value.
REDACTED = "***"

#: A logged argument value is cut to this many characters — the log holds
#: the *key* arguments of a call, not a copy of the model.
MAX_ARG_CHARS = 200

#: At most this many arguments per call are kept.
MAX_ARGS = 12


def sanitize_args(args: Any) -> dict[str, Any]:
    """The key arguments of a tool call, safe to write down.

    Secret-looking keys are redacted, long values truncated, the argument
    count capped. A non-mapping ``args`` is wrapped as ``{"value": ...}``
    so the field's shape never depends on the caller.
    """
    if args is None:
        return {}
    if not isinstance(args, Mapping):
        return {"value": _short(args)}

    clean: dict[str, Any] = {}
    for index, (key, value) in enumerate(args.items()):
        if index >= MAX_ARGS:
            clean["..."] = f"{len(args) - MAX_ARGS} more"
            break
        name = str(key)
        if _is_secret(name):
            clean[name] = REDACTED
        else:
            clean[name] = _short(value)
    return clean


def _is_secret(key: str) -> bool:
    lowered = key.lower()
    return any(hint in lowered for hint in SECRET_KEY_HINTS)


def _short(value: Any) -> Any:
    """Scalars as they are; anything longer/bigger as truncated text."""
    if isinstance(value, bool | int | float) or value is None:
        return value
    text = value if isinstance(value, str) else _dump(value)
    if len(text) <= MAX_ARG_CHARS:
        return text
    return text[:MAX_ARG_CHARS] + "…"


def _dump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


@dataclass
class ToolCall:
    """One in-flight tool call, as the caller reports on it.

    The body of :meth:`RunCallLog.tool_call` sets :attr:`ok`/:attr:`error`
    (and :attr:`cost_usd`, when the price is only known afterwards);
    :attr:`refused` is filled in *before* the body runs when the run's
    budget is already spent (COM-157) — a caller that honours it skips the
    call and works with what it has.
    """

    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    error: str = ""
    cost_usd: float = 0.0
    duration_ms: float = 0.0
    refused: str | None = None


class RunCallLog:
    """The call log of one agent run: model calls and tool calls together.

    ``budget`` is the run's :class:`~src.providers.mcp_access.ToolCallBudget`
    (a default one is created when none is given); ``recorder`` is the
    run recorder the lines are appended through.
    """

    def __init__(
        self,
        *,
        role: str,
        run_id: str,
        agent: str = "",
        task_id: str = "",
        recorder: LlmRunRecorder | None = None,
        budget: ToolCallBudget | None = None,
    ) -> None:
        self.role = role
        self.run_id = run_id
        self.agent = agent or role
        self.task_id = task_id
        self._recorder = recorder or LlmRunRecorder()
        self.budget = budget if budget is not None else ToolCallBudget()
        self.entries: list[ToolCall] = []
        self.model_calls = 0
        self.generation_cost_usd = 0.0

    # ── Model calls ──

    def record_model_call(self, **fields: Any) -> Any:
        """Append one model call (see
        :meth:`~src.llm.llm_run_recorder.LlmRunRecorder.record_attempt`)
        and add its cost to the *generation* side of the aggregate."""
        fields.setdefault("role", self.role)
        fields.setdefault("agent", self.agent)
        fields.setdefault("run_id", self.run_id)
        fields.setdefault("task_id", self.task_id)
        self.model_calls += 1
        with suppress(TypeError, ValueError):
            self.generation_cost_usd += float(fields.get("cost") or 0.0)
        return self._recorder.record_attempt(**fields)

    # ── Tool calls ──

    @contextmanager
    def tool_call(
        self, tool: str, args: Any = None, *, cost_usd: float = 0.0
    ) -> Iterator[ToolCall]:
        """Run one MCP tool call inside the log.

        Books the call against the run's budget first — when that is spent,
        :attr:`ToolCall.refused` carries the refusal message and it is the
        caller's job not to make the call. Times the body, records the
        line either way (a refused or failed call is part of what the run
        did), and lets an exception out after marking the call failed.
        """
        call = ToolCall(tool=tool, args=sanitize_args(args), cost_usd=cost_usd)
        call.refused = self.budget.request(tool, cost_usd=cost_usd)
        if call.refused:
            call.ok = False
            call.error = call.refused
        started = perf_counter()
        try:
            yield call
        except Exception as exc:
            call.ok = False
            call.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            call.duration_ms = round((perf_counter() - started) * 1000, 3)
            if not call.refused and call.cost_usd > cost_usd:
                self.budget.charge(call.cost_usd - cost_usd)
            self._append(call)

    def record_tool_call(
        self,
        tool: str,
        args: Any = None,
        *,
        ok: bool = True,
        error: str = "",
        duration_ms: float = 0.0,
        cost_usd: float = 0.0,
    ) -> ToolCall:
        """Append a tool call that already happened (nothing to time)."""
        refused = self.budget.request(tool, cost_usd=cost_usd)
        call = ToolCall(
            tool=tool,
            args=sanitize_args(args),
            ok=ok and not refused,
            error=error or (refused or ""),
            cost_usd=cost_usd,
            duration_ms=round(float(duration_ms), 3),
            refused=refused,
        )
        self._append(call)
        return call

    # ── Aggregate ──

    def by_tool(self) -> dict[str, int]:
        """How many calls each tool got, most-called first."""
        counter = Counter(call.tool for call in self.entries)
        return dict(counter.most_common())

    def run_record(self) -> dict[str, Any]:
        """The run record's call aggregate (COM-156).

        Tool-call cost is its own field and is never folded into
        ``generation_cost_usd``; ``tool_budget_exhausted`` comes straight
        from the run's budget (COM-157).
        """
        record = dict(self.budget.run_record())
        # Every logged call, refusals included — the budget counts only the
        # ones it let through (``self.budget.calls``).
        record["tool_calls"] = len(self.entries)
        record["tool_calls_by_tool"] = self.by_tool()
        record["tool_calls_failed"] = sum(1 for call in self.entries if not call.ok)
        record["tool_calls_refused"] = sum(1 for call in self.entries if call.refused)
        record["tool_duration_ms"] = round(
            sum(call.duration_ms for call in self.entries), 3
        )
        record["model_calls"] = self.model_calls
        record["generation_cost_usd"] = round(self.generation_cost_usd, 6)
        record["total_cost_usd"] = round(
            self.generation_cost_usd + float(record.get("tool_cost_usd") or 0.0), 6
        )
        return record

    # ── Internals ──

    def _append(self, call: ToolCall) -> None:
        self.entries.append(call)
        try:
            self._recorder.record_tool_call(
                role=self.role,
                agent=self.agent,
                run_id=self.run_id,
                task_id=self.task_id,
                tool=call.tool,
                args=call.args,
                ok=call.ok,
                error=call.error,
                duration_ms=call.duration_ms,
                cost=call.cost_usd,
            )
        except Exception as exc:  # bookkeeping must not fail the run
            logger.warning(
                "tool_call_log_write_failed",
                role=self.role,
                run_id=self.run_id,
                tool=call.tool,
                error=str(exc),
            )
