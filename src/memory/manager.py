"""MemoryManager — assembles one agent's layered system-prompt memory and
fans out lifecycle hooks to its configured :class:`~src.memory.base.MemoryProvider`
instances.

Layer order (fixed): ``persona -> soul -> customer -> personal -> episodic
-> task``. ``persona``/``task`` are the literal strings the caller passes
in; ``soul`` is the caller-supplied, run-start-frozen text of the role's
SOUL identity file (see :mod:`src.roles.soul_loader`, COM-054) — a block
kept independent of the ``customer``/``personal`` MEMORY-snapshot layers
below it, since identity (human-edited, fixed) and MEMORY (agent-curated,
adapts with experience) are deliberately not the same block;
``customer``/``personal`` come from each provider's ``customer_block`` /
``system_prompt_block``; ``episodic`` comes from each provider's
``prefetch``. The concatenation of persona+soul+customer+personal is the
*stable prefix* — it does not change within a session (providers freeze
their snapshot in ``initialize``, and ``soul`` is frozen at construction),
which is what keeps LLM prompt caching effective; episodic/task vary every
turn.

Every :meth:`assemble` call emits a ``prompt/assembled`` journal event
with layer sizes and hashes only — never prompt text (see
``src/journal/models.py::check_privacy``).


"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel

from src.config import get_logger
from src.memory.base import MemoryProvider
from src.providers.base import Message, ToolDef
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-054")


logger = get_logger(__name__)

_LAYER_ORDER = ("persona", "soul", "customer", "personal", "episodic", "task")


def _hash16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class PromptLayer(BaseModel):
    """One row of the assembled-prompt layer table."""

    name: str
    chars: int
    hash16: str


class AssembledPrompt(BaseModel):
    """Result of :meth:`MemoryManager.assemble`."""

    text: str
    layers: list[PromptLayer]
    prefix_hash: str


class MemoryManager:
    """Owns the memory providers for one agent; assembles its prompt."""

    def __init__(
        self,
        project_path: str | Path,
        agent_key: str,
        providers: list[MemoryProvider],
        *,
        soul: str = "",
    ) -> None:
        self._project_path = Path(project_path)
        self.agent_key = agent_key
        self._providers = list(providers)
        # The role's SOUL identity text (COM-054), frozen at construction —
        # human-edited, never rewritten by an agent, and kept out of the
        # customer/personal MEMORY-snapshot layers it sits next to.
        self._soul = soul or ""
        for provider in self._providers:
            try:
                provider.initialize(agent_key)
            except Exception:
                logger.warning(
                    "memory_provider_init_failed",
                    provider=provider.name,
                    agent=agent_key,
                    exc_info=True,
                )

    # ── Assembly ──────────────────────────────────────────────────────

    @implements("COM-2085", note="@implements COM-2206")
    def assemble(
        self,
        persona: str,
        task_context: str = "",
        query: str = "",
        task_id: str = "",
    ) -> AssembledPrompt:
        """Build the layered system prompt in fixed order and journal it.

        Journal ``memory/read`` only for nonempty memory, carrying the task id
        when supplied.
        """
        sections: dict[str, str] = {"persona": persona or "", "soul": self._soul}

        customer_parts = [
            self._safe(
                provider, "customer_block", provider.customer_block, self.agent_key
            )
            for provider in self._providers
        ]
        personal_parts = [
            self._safe(
                provider,
                "system_prompt_block",
                provider.system_prompt_block,
                self.agent_key,
            )
            for provider in self._providers
        ]
        sections["customer"] = "\n\n".join(p for p in customer_parts if p)
        sections["personal"] = "\n\n".join(p for p in personal_parts if p)

        episodic_parts = [
            self._safe(provider, "prefetch", provider.prefetch, query, self.agent_key)
            for provider in self._providers
        ]
        sections["episodic"] = "\n\n".join(p for p in episodic_parts if p)
        sections["task"] = task_context or ""

        layers = [
            PromptLayer(
                name=name, chars=len(sections[name]), hash16=_hash16(sections[name])
            )
            for name in _LAYER_ORDER
        ]
        text = "\n\n".join(sections[name] for name in _LAYER_ORDER if sections[name])
        prefix_text = (
            sections["persona"]
            + sections["soul"]
            + sections["customer"]
            + sections["personal"]
        )
        prefix_hash = _hash16(prefix_text)

        emit_op_event(
            "prompt/assembled",
            "info",
            "prompt/assembled",
            {
                "agent": self.agent_key,
                "layers": [layer.model_dump() for layer in layers],
                "total_chars": len(text),
                "prefix_hash": prefix_hash,
            },
            project_path=self._project_path,
            agent=self.agent_key,
            element_id="COM-054",
            delivery=True,
            operation="prompt/assembled",
            outcome="ok",
        )

        memory_chars = sum(
            len(sections[name]) for name in ("customer", "personal", "episodic")
        )
        if memory_chars:
            emit_op_event(
                "memory/read",
                "info",
                "memory/read",
                {
                    "agent": self.agent_key,
                    "task_id": task_id,
                    "chars": memory_chars,
                },
                project_path=self._project_path,
                agent=self.agent_key,
                element_id="COM-2085",
                delivery=True,
                operation="read_role_memory_at_start",
                outcome="ok",
            )

        return AssembledPrompt(text=text, layers=layers, prefix_hash=prefix_hash)

    def _safe(self, provider: MemoryProvider, label: str, fn, *args) -> str:
        """Call a provider hook, logging (not raising) on failure."""
        try:
            return fn(*args) or ""
        except Exception:
            logger.warning(
                "memory_provider_hook_failed",
                hook=label,
                provider=provider.name,
                agent=self.agent_key,
                exc_info=True,
            )
            return ""

    # ── Tools ─────────────────────────────────────────────────────────

    def tool_schemas(self) -> list[ToolDef]:
        """Union of tool definitions across providers (first wins on name clash)."""
        tools: list[ToolDef] = []
        seen: set[str] = set()
        for provider in self._providers:
            for tool in provider.tool_schemas():
                if tool.name in seen:
                    continue
                seen.add(tool.name)
                tools.append(tool)
        return tools

    def handle_tool_call(self, name: str, args: dict) -> str:
        """Dispatch a tool call to whichever provider declares it."""
        for provider in self._providers:
            if any(tool.name == name for tool in provider.tool_schemas()):
                try:
                    return provider.handle_tool_call(name, args, self.agent_key)
                except Exception as exc:
                    logger.warning(
                        "memory_tool_call_failed",
                        tool=name,
                        agent=self.agent_key,
                        error=str(exc),
                    )
                    return json.dumps({"error": str(exc)})
        return json.dumps({"error": f"Unknown memory tool: {name}"})

    # ── Lifecycle fan-out ─────────────────────────────────────────────

    def sync_turn(self, user: str, assistant: str) -> None:
        for provider in self._providers:
            try:
                provider.sync_turn(user, assistant, self.agent_key)
            except Exception:
                logger.warning(
                    "memory_sync_turn_failed", provider=provider.name, exc_info=True
                )

    def on_pre_compress(self, messages: list[Message]) -> str:
        """Fan out to every provider; concatenate whatever they want kept."""
        notes: list[str] = []
        for provider in self._providers:
            try:
                note = provider.on_pre_compress(messages, self.agent_key)
            except Exception:
                note = ""
                logger.warning(
                    "memory_pre_compress_failed", provider=provider.name, exc_info=True
                )
            if note:
                notes.append(note)
        return "\n\n".join(notes)

    def on_delegation(
        self, task: str, result: str, child_agent: str, status: str = "ok"
    ) -> None:
        for provider in self._providers:
            try:
                provider.on_delegation(
                    task, result, self.agent_key, child_agent, status
                )
            except Exception:
                logger.warning(
                    "memory_on_delegation_failed", provider=provider.name, exc_info=True
                )

    def on_session_end(self) -> None:
        for provider in self._providers:
            try:
                provider.on_session_end(self.agent_key)
            except Exception:
                logger.warning(
                    "memory_on_session_end_failed",
                    provider=provider.name,
                    exc_info=True,
                )
