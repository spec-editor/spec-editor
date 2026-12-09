"""Smart context compaction: plan, result, token budget."""

import asyncio
from collections import Counter
from datetime import date

from src.providers.base import Message, MessageRole
from src.tracing import implements

OBSERVATION_BLOCK = "observations"


class ContextCompactor:
    """Observer-pattern context compaction with a stable, cacheable prefix.

    Both thresholds count characters:
    - ``observe_threshold``: size of the unobserved tail (messages after the
      observation block) that starts a background observation step.
    - ``prune_threshold``: size of the observation block that starts pruning.
      Higher than the observation threshold (default 3x).
    A manual ``compact_now`` request forces the next observation step.
    """

    def __init__(
        self,
        observe_threshold: int = 40000,
        prune_threshold: int | None = None,
    ) -> None:
        self._observe_threshold = observe_threshold
        self._prune_threshold = (
            prune_threshold if prune_threshold is not None else observe_threshold * 3
        )
        self._forced = False
        self._pending: asyncio.Task | None = None
        self._total_prompt_tokens = 0
        self._llm_call_count = 0
        self._total_completion_tokens = 0
        # Statistics for summary
        self._tool_counts: Counter[str] = Counter()
        self._aspect_counts: Counter[str] = Counter()
        self._first_plan: str = ""  # first agent "plan"
        self._last_metrics: dict | None = None  # last run_metrics result
        self._created_ids: list[str] = []  # IDs of created elements
        self._linked_pairs: list[str] = []  # "SRC --rel--> TGT" strings

    def record_llm_call(self, prompt_tokens: int, completion_tokens: int) -> None:
        """Record one LLM call."""
        self._llm_call_count += 1
        self._total_prompt_tokens += prompt_tokens
        self._total_completion_tokens += completion_tokens

    def record_plan(self, text: str) -> None:
        """Save the agent's "plan" from its message."""
        if not self._first_plan and text:
            self._first_plan = text[:300]

    def record_tool_call(
        self, tool_name: str, arguments: dict | None = None, result: dict | None = None
    ) -> None:
        """Record a tool call for statistics."""
        self._tool_counts[tool_name] += 1
        if tool_name == "write_element" and arguments:
            aspect = arguments.get("aspect", "?")
            self._aspect_counts[aspect] += 1
            eid = arguments.get("id", "") or (result or {}).get("element_id", "")
            if eid:
                self._created_ids.append(eid)
        elif tool_name == "add_relationship" and arguments:
            src = arguments.get("source_id", "?")
            rel = arguments.get("rel_type", "?")
            tgt = arguments.get("target_id", "?")
            self._linked_pairs.append(f"{src} --{rel}--> {tgt}")
        elif tool_name == "run_metrics" and result:
            self._last_metrics = result

    @property
    def total_tokens(self) -> int:
        return self._total_prompt_tokens + self._total_completion_tokens

    @property
    def calls(self) -> int:
        return self._llm_call_count

    def force(self) -> None:
        """Make the next :meth:`step` start an observation step."""
        self._forced = True

    def tail_size(self, messages: list[Message]) -> int:
        """Characters in the unobserved tail (everything after the block)."""
        return sum(
            len(m.content or "") + sum(len(tc.name) for tc in m.tool_calls or [])
            for m in messages
            if m.role != MessageRole.SYSTEM and m.name != OBSERVATION_BLOCK
        )

    def should_compact(self, messages: list[Message]) -> bool:
        """Has the unobserved tail passed the observation threshold?"""
        return self._forced or self.tail_size(messages) >= self._observe_threshold

    @implements("REQ-082")
    def step(
        self,
        messages: list[Message],
        reason: str = "",
        preserve: str = "",
        preserve_fn=None,
    ) -> list[Message]:
        """Non-blocking observer hook, called once per turn.



        Applies a finished background observation step (the messages after
        the snapshot are carried over untouched) and starts a new one when
        the unobserved tail passes the threshold. The observation itself
        runs in a worker thread, off the agent's turn path.
        """
        if self._pending is not None:
            if not self._pending.done():
                return messages
            task, self._pending = self._pending, None
            if task.exception() is not None:
                return messages
            block_text, keep_idx = task.result()
            return self._assemble(messages, block_text, keep_idx)
        if not self.should_compact(messages):
            return messages
        if preserve_fn is not None:
            preserve = preserve_fn()
        entries = self._summary_entries(reason, preserve)
        self._forced = False
        self.reset()
        snapshot = list(messages)
        self._pending = asyncio.get_running_loop().create_task(
            asyncio.to_thread(self._observe, snapshot, entries)
        )
        return messages

    @implements("REQ-082")
    def compact(
        self,
        messages: list[Message],
        reason: str = "Completed",
        preserve: str = "",
    ) -> list[Message]:
        """Synchronous observation step: append dated observations.



        Layout: ``[system, observation block, tail...]``. The unobserved
        tail (except the last two meaningful messages and what follows them)
        is turned into dated observations appended to the END of the block.
        The system prompt and the old block text stay byte-identical;
        earlier observations are never rewritten or reordered. Only when the
        block passes ``prune_threshold`` characters does :meth:`_prune` drop
        observations that no longer matter - the one step allowed to change
        the prefix.
        """
        entries = self._summary_entries(reason, preserve)
        self._forced = False
        self.reset()
        block_text, keep_idx = self._observe(messages, entries)
        return self._assemble(messages, block_text, keep_idx)

    @staticmethod
    def _assemble(
        messages: list[Message], block_text: str, keep_idx: int
    ) -> list[Message]:
        system = [m for m in messages if m.role == MessageRole.SYSTEM][:1]
        kept = [m for m in messages[keep_idx:] if m.role != MessageRole.SYSTEM]
        return [
            *system,
            Message(role=MessageRole.USER, content=block_text, name=OBSERVATION_BLOCK),
            *kept,
        ]

    def _summary_entries(self, reason: str, preserve: str) -> list[str]:
        today = date.today().isoformat()
        entries = [f"[{today}] {self._build_summary(reason)}"]
        if preserve:
            entries.append(f"[{today}] {' '.join(preserve.split())}")
        return entries

    def _observe(self, messages: list[Message], entries: list[str]) -> tuple[str, int]:
        """Pure step: new block text and the index where the raw tail starts."""
        block_idx = next(
            (i for i, m in enumerate(messages) if m.name == OBSERVATION_BLOCK), None
        )
        block_text = messages[block_idx].content if block_idx is not None else ""
        idx = [
            i
            for i, m in enumerate(messages)
            if m.role != MessageRole.SYSTEM and i != block_idx
        ]

        # Keep the last two meaningful messages (and anything after) raw
        keep_from = len(idx)
        seen = 0
        for pos in range(len(idx) - 1, -1, -1):
            m = messages[idx[pos]]
            if (
                m.role in (MessageRole.USER, MessageRole.ASSISTANT)
                and not m.tool_calls
                and m.name != "system"
            ):
                keep_from = pos
                seen += 1
                if seen == 2:
                    break
        keep_idx = idx[keep_from] if keep_from < len(idx) else len(messages)

        today = date.today().isoformat()
        entries = list(entries)
        for i in idx[:keep_from]:
            m = messages[i]
            text = " ".join((m.content or "").split())
            if m.tool_calls:
                text = (
                    (text + " " if text else "")
                    + "calls: "
                    + ", ".join(tc.name for tc in m.tool_calls)
                )
            if text:
                label = (
                    f"tool:{m.name}"
                    if m.role == MessageRole.TOOL
                    else (m.name or m.role.value)
                )
                entries.append(f"[{today}] {label}: {text[:300]}")
        block_text = "\n".join(([block_text] if block_text else []) + entries)
        return self._prune(block_text), keep_idx

    def _prune(self, block_text: str) -> str:
        """Drop observations that no longer matter once the block is too big.

        Superseded step statistics and raw tool output go first; if the
        block is still over the threshold, the oldest remaining lines go.
        """
        if len(block_text) < self._prune_threshold:
            return block_text
        lines = block_text.split("\n")

        def stale(line: str) -> bool:
            body = line.split("] ", 1)[-1]
            return body.startswith("[Context compacted") or body.startswith("tool:")

        target = self._prune_threshold // 2
        kept = [ln for ln in lines if not stale(ln)] or lines[-1:]
        while len(kept) > 1 and len("\n".join(kept)) > target:
            kept.pop(0)
        return "\n".join(kept)

    def reset(self) -> None:
        """Reset counters (after compaction)."""
        self._llm_call_count = 0
        self._total_prompt_tokens = 0
        self._total_completion_tokens = 0
        self._tool_counts.clear()
        self._aspect_counts.clear()
        self._first_plan = ""
        self._last_metrics = None
        self._created_ids.clear()
        self._linked_pairs.clear()

    def _build_summary(self, reason: str) -> str:
        """Build a readable summary of what was done."""
        parts = [f"[Context compacted: {reason}]"]  # one line: pruning works per line

        if self._first_plan:
            parts.append(f"Plan: {self._first_plan}")

        # Results by aspect
        if self._aspect_counts:
            aspects_str = ", ".join(
                f"{a} (+{c})" for a, c in self._aspect_counts.most_common()
            )
            parts.append(f"Created: {aspects_str}")

        # Recently created element IDs
        if self._created_ids:
            ids_str = ", ".join(self._created_ids[-30:])
            parts.append(f"Element IDs (last 30): {ids_str}")

        # Recent relationships
        if self._linked_pairs:
            rel_str = "; ".join(self._linked_pairs[-15:])
            parts.append(f"Relationships (last 15): {rel_str}")

        # Last metrics snapshot
        if self._last_metrics:
            m = self._last_metrics
            parts.append(
                f"Last metrics: {m.get('total_elements', '?')} elements, "
                f"{m.get('total_relationships', '?')} relationships, "
                f"connectivity={m.get('connectivity_index', '?')}, "
                f"orphans={m.get('orphan_elements', '?')}"
            )

        # Relationships and other
        other_tools = {
            k: v
            for k, v in self._tool_counts.items()
            if k
            not in (
                "write_element",
                "read_element",
                "list_all_elements",
                "list_aspect",
                "search_elements",
                "find_related",
            )
        }
        if other_tools:
            other_str = ", ".join(f"{k} x{v}" for k, v in other_tools.items())
            parts.append(f"Operations: {other_str}")

        # Tokens
        parts.append(
            f"Tokens: {self.total_tokens} "
            f"(prompt: {self._total_prompt_tokens}, completion: {self._total_completion_tokens})"
        )

        return " | ".join(" ".join(p.split()) for p in parts)
