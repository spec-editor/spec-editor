"""Base agent class with LLM and smart context compaction."""

import hashlib
import json
import time
from typing import Any, Callable

from src.agents.compaction import ContextCompactor
from src.config import get_logger
from src.journal.context import emit as journal_emit
from src.journal.context import get_run_context
from src.memory.manager import MemoryManager
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolCall,
    ToolDef,
)
from src.providers.pricing import PriceTable

logger = get_logger(__name__)


def _format_tool_names(tool_calls: list[ToolCall]) -> list[str]:
    """Format tool names with key arguments for trace display."""
    result = []
    for tc in tool_calls:
        name = tc.name
        args = tc.arguments or {}
        if name == "read_source_document":
            fname = args.get("filename", "")
            result.append(f"read_raw({fname})" if fname else "read_raw")
        elif name == "read_element":
            eid = args.get("element_id", "")
            result.append(f"read_element({eid})" if eid else "read_element")
        elif name == "list_aspect":
            aname = args.get("aspect_name", "")
            result.append(f"list_aspect({aname})" if aname else "list_aspect")
        elif name == "search_elements":
            q = args.get("query", "")
            result.append(f"search_elements({q[:30]})" if q else "search_elements")
        elif name == "find_related":
            eid = args.get("element_id", "")
            result.append(f"find_related({eid})" if eid else "find_related")
        elif name == "request_helper":
            role = args.get("role", "")
            result.append(f"request_helper({role})" if role else "request_helper")
        else:
            result.append(name)
    return result


def _format_tool_result(tool_name: str, result: dict) -> str:
    """Format the result of a tool call for trace display."""
    if tool_name == "run_validate":
        passed = result.get("passed", False)
        n_errors = len(result.get("errors", []))
        n_warnings = len(result.get("warnings", []))
        n_fixed = result.get("fixed", 0)
        status = "✓" if passed else "✗"
        parts = [f"{status}"]
        if n_errors:
            parts.append(f"{n_errors} errors")
        if n_warnings:
            parts.append(f"{n_warnings} warnings")
        if n_fixed:
            parts.append(f"{n_fixed} fixed")
        return (
            f"validate: {'passed' if passed else 'FAILED'} ({', '.join(parts[1:])})"
            if parts[1:]
            else f"validate: {'passed' if passed else 'FAILED'}"
        )
    if tool_name == "run_metrics":
        total = result.get("total_elements", 0)
        rels = result.get("total_relationships", 0)
        ci = result.get("connectivity_index", 0)
        orphans = result.get("orphan_elements", 0)
        return f"metrics: {total} el, {rels} rel, CI={ci:.2f}, orphans={orphans}"
    return ""


class BaseAgent:
    """Agent with LLM and smart context compaction (ContextCompactor)."""

    def __init__(
        self,
        name: str,
        provider: LLMProvider,
        system_prompt: str,
        tools: list[ToolDef],
        tool_handlers: dict[str, Callable],
        max_llm_calls: int = 30,
        token_budget: int = 50000,
        memory: MemoryManager | None = None,
        price_table: PriceTable | None = None,
    ) -> None:
        self.name = name
        self._provider = provider
        self._system_prompt = system_prompt
        self._tools = tools
        self._tool_handlers = tool_handlers
        self._compactor = ContextCompactor(
            max_llm_calls=max_llm_calls, token_budget=token_budget
        )
        self._max_llm_calls = max_llm_calls
        self._memory = memory
        # Optional: caller-supplied price table (e.g. one built with a
        # specific LLMRoute's own price override — see
        # src.providers.pricing.PriceTable.load). When None, run() lazily
        # loads one from the ambient run context's project_path (falling
        # back to the bundled data/llm_prices.yaml defaults when no
        # project_path is set) — once per run() call, not per LLM call.
        self._price_table = price_table

    async def run(
        self,
        user_message: str,
        conversation_history: list[Message] | None = None,
        trace_callback: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """Send a message to the agent and get a response."""
        messages: list[Message] = []

        if self._memory is not None:
            assembled = self._memory.assemble(
                persona=self._system_prompt, query=user_message
            )
            system_text = assembled.text
            prefix_hash = assembled.prefix_hash
        else:
            system_text = self._system_prompt
            prefix_hash = hashlib.sha256(system_text.encode("utf-8")).hexdigest()[:16]
            system_chars = len(system_text)
            journal_emit(
                "prompt/assembled",
                {
                    "layers": [
                        {"name": "system", "chars": system_chars, "hash": prefix_hash}
                    ],
                    "total_chars": system_chars,
                },
                agent=self.name,
            )

        if not conversation_history:
            messages.append(Message(role=MessageRole.SYSTEM, content=system_text))
            if trace_callback:
                trace_callback(f"[{self.name}] SYSTEM PROMPT:\n{system_text}")
        else:
            has_system = any(m.role == MessageRole.SYSTEM for m in conversation_history)
            if not has_system:
                messages.append(Message(role=MessageRole.SYSTEM, content=system_text))

            for msg in conversation_history:
                if msg.role == MessageRole.TOOL:
                    # Skip tool results — too many tokens. Progress is summarized
                    # in the prompt via _format_tool_summary in dialogue_manager.
                    continue
                elif msg.tool_calls:
                    messages.append(
                        Message(
                            role=msg.role,
                            content=msg.content or "(executed tools)",
                            name=msg.name,
                            reasoning_content=msg.reasoning_content,
                        )
                    )
                else:
                    messages.append(msg)

        messages.append(
            Message(role=MessageRole.USER, content=user_message, name="user")
        )
        if trace_callback:
            trace_callback(f"[{self.name}] TASK:\n{user_message}")

        all_tools = (
            [*self._tools, *self._memory.tool_schemas()]
            if self._memory is not None
            else self._tools
        )
        tools = all_tools if self._provider.supports_tools() else None
        _total_calls = 0
        _hard_limit = self._max_llm_calls * 3  # hard limit per single run() call
        _total_writes = 0  # total elements + relationships created
        _cost_per_write_limit = 0.02  # $0.02 — raised for early rounds
        _consecutive_noop = 0  # consecutive calls without productive actions
        _cumulative_prompt = 0  # accumulated prompt tokens (not reset)
        _cumulative_completion = 0  # accumulated completion tokens

        # Resolved once per run() call (not per LLM call — avoids re-reading
        # YAML on every loop iteration): caller-supplied price_table, else
        # lazily loaded from the ambient run context's project_path (falls
        # back to the bundled data/llm_prices.yaml defaults when no
        # project_path is set).
        price_table = self._price_table
        if price_table is None:
            price_table = PriceTable.load(get_run_context().get("project_path"))

        while True:
            if _total_calls >= _hard_limit:
                logger.warning(
                    "llm_call_limit_reached",
                    agent=self.name,
                    calls=_total_calls,
                    limit=_hard_limit,
                )
                # Force stop — return last response
                return LLMResponse(
                    content="(LLM call limit reached — ending turn)",
                    usage=LLMUsage(),
                )

            _call_start = time.monotonic()
            try:
                response = await self._provider.complete(messages=messages, tools=tools)
            except Exception as exc:
                journal_emit(
                    "llm/call-finished",
                    {
                        "model": getattr(self._provider, "_model", None),
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "cache_read_tokens": 0,
                        "cache_write_tokens": 0,
                        "cost_usd": 0.0,
                        "duration_ms": round((time.monotonic() - _call_start) * 1000),
                        "status": "error",
                        "error_type": exc.__class__.__name__,
                        "has_tool_calls": False,
                        "prefix_hash": prefix_hash,
                        "attempt": 1,
                    },
                    agent=self.name,
                )
                raise

            # Model of the route that actually served this call (for
            # ProfileProvider, the last-used route — see its `.model`
            # property) — used both for the persisted cost_usd and for the
            # trace-display rates below.
            model_name = getattr(self._provider, "model", None)
            price_entry = price_table.entry_for(model_name)
            input_rate = price_entry.input_per_m if price_entry else 0.0
            output_rate = price_entry.output_per_m if price_entry else 0.0
            # A provider that reports its own cost (Claude Code's total_cost_usd)
            # is authoritative; the price table is the estimate for the rest.
            _reported_cost = getattr(response, "cost_usd", None)
            cost_usd = (
                float(_reported_cost)
                if _reported_cost is not None
                else (price_table.estimate_cost(model_name, response.usage) or 0.0)
            )

            journal_emit(
                "llm/call-finished",
                {
                    "model": getattr(self._provider, "_model", None),
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "cache_read_tokens": response.usage.cache_read_tokens,
                    "cache_write_tokens": response.usage.cache_write_tokens,
                    "cost_usd": cost_usd,
                    "duration_ms": round((time.monotonic() - _call_start) * 1000),
                    "status": "ok",
                    "has_tool_calls": bool(response.tool_calls),
                    "prefix_hash": prefix_hash,
                    "attempt": 1,
                },
                agent=self.name,
            )
            _total_calls += 1  # count only successful API calls

            # Record tokens and plan
            self._compactor.record_llm_call(
                response.usage.prompt_tokens, response.usage.completion_tokens
            )
            _cumulative_prompt += response.usage.prompt_tokens
            _cumulative_completion += response.usage.completion_tokens
            _cumulative_cost = (
                _cumulative_prompt * input_rate + _cumulative_completion * output_rate
            ) / 1_000_000
            if response.content and not response.tool_calls:
                self._compactor.record_plan(response.content)

            if not response.tool_calls:
                # Final response without tools
                total_all = (
                    self._compactor._total_prompt_tokens
                    + self._compactor._total_completion_tokens
                )
                cost = (
                    self._compactor._total_prompt_tokens * input_rate
                    + self._compactor._total_completion_tokens * output_rate
                ) / 1_000_000
                if response.content:
                    print(
                        f"[{self.name}] Response ({total_all} tok, ~${cost:.4f}): {response.content[:150]}...",
                        flush=True,
                    )
                return response

            # Show what the agent is doing
            tool_names = [tc.name for tc in response.tool_calls]
            writes = [tc for tc in response.tool_calls if tc.name == "write_element"]
            rels = [
                tc
                for tc in response.tool_calls
                if tc.name in ("add_relationship", "remove_relationship")
            ]
            parts = []
            if writes:
                ids = [tc.arguments.get("id", "?") for tc in writes]
                parts.append(
                    f"+{len(writes)} elements ({', '.join(ids[:3])}{'...' if len(ids) > 3 else ''})"
                )
            if rels:
                parts.append(f"{len(rels)} relationships")
            reads = [
                tc
                for tc in response.tool_calls
                if tc.name in ("read_element", "list_aspect", "search_elements")
            ]
            if reads and not writes and not rels:
                parts.append(f"reads {len(reads)} elements")
            # Format remaining tool names with arguments
            other = [
                n
                for n in tool_names
                if n
                not in (
                    "write_element",
                    "add_relationship",
                    "remove_relationship",
                    "read_element",
                    "list_aspect",
                    "search_elements",
                    "list_all_elements",
                    "find_related",
                )
            ]
            if other:
                # Use formatted names for key tools
                pretty_other = _format_tool_names(
                    [tc for tc in response.tool_calls if tc.name in other]
                )
                parts.append(", ".join(pretty_other))
            total_all = (
                self._compactor._total_prompt_tokens
                + self._compactor._total_completion_tokens
            )
            cost = (
                self._compactor._total_prompt_tokens * input_rate
                + self._compactor._total_completion_tokens * output_rate
            ) / 1_000_000
            cper = (
                f", ${_cumulative_cost / max(_total_writes, 1):.4f}/write"
                if _total_writes
                else ""
            )
            ctotal = (
                f", total ${_cumulative_cost:.4f}" if _cumulative_cost > 0.01 else ""
            )
            display = (
                "; ".join(parts)
                if parts
                else ", ".join(_format_tool_names(response.tool_calls)[:6])
            )
            msg = f"[{self.name}] call #{_total_calls} ({total_all} tok, ~${cost:.4f}{cper}{ctotal}): {display}"
            print(msg, flush=True)

            # Show agent's reasoning text (what it plans to do and why)
            if response.content and response.content.strip():
                text = response.content.strip()[:300]
                print(f"[{self.name}]   💬 {text}", flush=True)
                if trace_callback:
                    trace_callback(f"[{self.name}]   💬 {text}")

            if trace_callback:
                trace_callback(msg)

            assistant_msg = Message(
                role=MessageRole.ASSISTANT,
                content=response.content or "",
                tool_calls=response.tool_calls,
                name=self.name,
                reasoning_content=response.reasoning_content,
            )
            messages.append(assistant_msg)

            # Count writes in this batch
            batch_writes = sum(
                1
                for tc in response.tool_calls
                if tc.name
                in ("write_element", "add_relationship", "remove_relationship")
            )
            _total_writes += batch_writes
            if batch_writes > 0:
                _consecutive_noop = 0
            else:
                _consecutive_noop += 1

            tool_results = await self._execute_tools(response.tool_calls)
            messages.extend(tool_results)

            # Show run_validate / run_metrics results
            for i, tc in enumerate(response.tool_calls):
                if tc.name in ("run_validate", "run_metrics"):
                    try:
                        result = json.loads(tool_results[i].content)
                        res_msg = _format_tool_result(tc.name, result)
                        if res_msg:
                            line = f"[{self.name}]   ↳ {res_msg}"
                            print(line, flush=True)
                            if trace_callback:
                                trace_callback(line)
                    except (json.JSONDecodeError, IndexError, KeyError):
                        pass

            # Check cost threshold
            if _total_writes > 0:
                cost_per_write = _cumulative_cost / _total_writes
                if _total_calls >= 5 and cost_per_write > _cost_per_write_limit:
                    print(
                        f"[{self.name}] ⚠ STOP: cost ${_cumulative_cost:.4f} / {_total_writes} writes = "
                        f"${cost_per_write:.4f}  write ( ${_cost_per_write_limit:.4f})",
                        flush=True,
                    )
                    return LLMResponse(
                        content=f"(:  ${cost_per_write:.4f}/write >  ${_cost_per_write_limit:.4f})",
                        usage=LLMUsage(),
                    )

            # Check "empty" cycle: >20 consecutive calls without writes
            if _consecutive_noop >= 40 and _cumulative_cost > 0.05:
                msg_stop = (
                    f"[{self.name}] ⚠ Idle timeout: {_consecutive_noop} calls "
                    f"without productive output (${_cumulative_cost:.4f} spent)"
                )
                print(msg_stop, flush=True)
                if trace_callback:
                    trace_callback(msg_stop)
                return LLMResponse(
                    content=(
                        f"IDLE_TIMEOUT — {_consecutive_noop} consecutive calls "
                        f"without creating elements or relationships. "
                        f"Stopping to save costs (${_cumulative_cost:.4f} total)."
                    ),
                    usage=LLMUsage(),
                )

            # Check: time to compact context?
            if self._compactor.should_compact():
                preserve = ""
                if self._memory is not None:
                    try:
                        preserve = self._memory.on_pre_compress(messages)
                    except Exception:
                        preserve = ""
                messages = self._compactor.compact(
                    messages, reason="", preserve=preserve
                )
                logger.info(
                    "context_compacted",
                    agent=self.name,
                    calls=self._compactor.calls,
                    tokens=self._compactor.total_tokens,
                )

    def compact_now(self, reason: str = "") -> None:
        """Manual compaction (called by the compact_context tool)."""
        # This method is called externally via _execute_tools
        # Actual compaction happens in run()
        self._compactor._llm_call_count = self._compactor._max_llm_calls  # force

    async def _execute_tools(self, tool_calls: list[ToolCall]) -> list[Message]:
        tool_messages: list[Message] = []
        memory_tool_names = (
            {t.name for t in self._memory.tool_schemas()}
            if self._memory is not None
            else set()
        )

        for tc in tool_calls:
            logger.debug("tool_call", agent=self.name, tool=tc.name)

            if tc.name in memory_tool_names and self._memory is not None:
                try:
                    content = self._memory.handle_tool_call(tc.name, tc.arguments)
                except Exception as exc:
                    content = json.dumps({"error": str(exc)})
                    logger.error(
                        "memory_tool_error",
                        agent=self.name,
                        tool=tc.name,
                        error=str(exc),
                    )
                self._compactor.record_tool_call(tc.name, tc.arguments, None)
                tool_messages.append(
                    Message(
                        role=MessageRole.TOOL, content=content, tool_call_id=tc.id
                    )
                )
                continue

            handler = self._tool_handlers.get(tc.name)
            if handler is None:
                result = {"error": f"Unknown tool: {tc.name}"}
            else:
                try:
                    result = await _call_handler(handler, tc.arguments)
                except Exception as exc:
                    result = {"error": str(exc)}
                    logger.error(
                        "tool_error", agent=self.name, tool=tc.name, error=str(exc)
                    )

            # Record in summary
            self._compactor.record_tool_call(
                tc.name, tc.arguments, result if isinstance(result, dict) else None
            )

            tool_messages.append(
                Message(
                    role=MessageRole.TOOL,
                    content=json.dumps(result, ensure_ascii=False, default=str),
                    tool_call_id=tc.id,
                )
            )

        return tool_messages


async def _call_handler(handler: Callable, arguments: dict) -> Any:
    import inspect

    result = handler(**arguments)
    if inspect.isawaitable(result):
        result = await result
    return result
