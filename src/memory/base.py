"""MemoryProvider — abstract base for one layer/source of agent memory.

See ``docs/ARCHITECTURE.md`` ("Memory") for the full layered design:
persona -> customer -> personal -> episodic -> task, assembled by
:class:`src.memory.manager.MemoryManager`. Every method below has a safe
no-op default except :attr:`name`, so a concrete provider only needs to
override what it actually implements.

All methods are synchronous by design (mirrors
:class:`src.agents.compaction.ContextCompactor`): providers only ever do
local file or SQLite I/O, so there is no real async I/O to gain from
``async def`` here, and it keeps call sites in ``BaseAgent``/``Agent``
simple (no ``await`` needed to read a memory layer).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from src.providers.base import ToolDef


class MemoryProvider(ABC):
    """One source/layer of an agent's memory."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Stable identifier for this provider (used for logging/dispatch)."""
        ...

    def initialize(self, agent_key: str) -> None:
        """Load/refresh this provider's snapshot state for ``agent_key``.

        Called once per session (by :class:`MemoryManager`, at
        construction time). Providers whose ``system_prompt_block``/
        ``customer_block`` output must stay byte-for-byte stable for
        prefix-cache purposes should snapshot their backing store here
        and not re-read it until the next ``initialize`` call.
        """
        return None

    def system_prompt_block(self, agent_key: str) -> str:
        """Static snapshot text for this provider's *personal* layer."""
        return ""

    def customer_block(self, agent_key: str) -> str:
        """Static snapshot text for this provider's shared *customer* layer.

        Kept separate from :meth:`system_prompt_block` because the two are
        distinct layers (different writers, different limits, shared vs.
        per-agent) even when — as with :class:`FileMemoryProvider` — a
        single provider instance backs both.
        """
        return ""

    def prefetch(self, query: str, agent_key: str) -> str:
        """Fast recall for the upcoming turn, computed fresh on every call."""
        return ""

    def sync_turn(self, user: str, assistant: str, agent_key: str) -> None:
        """Observe one completed user/assistant turn."""
        return None

    def on_pre_compress(self, messages: list[Any], agent_key: str) -> str:
        """Return text worth preserving across context compaction, or ""."""
        return ""

    def on_delegation(
        self,
        task: str,
        result: str,
        agent_key: str,
        child_agent: str,
        status: str = "ok",
    ) -> None:
        """Observe a completed delegation from ``agent_key`` to ``child_agent``.

        ``status`` is one of ``"ok"``/``"failed"``/``"rejected"`` (additive
        parameter with a default, so existing overrides that predate it
        keep working unchanged).
        """
        return None

    def on_session_end(self, agent_key: str) -> None:
        """Called once when the agent's session ends (flush/cleanup)."""
        return None

    def tool_schemas(self) -> list[ToolDef]:
        """Tool definitions this provider contributes to the LLM's toolset."""
        return []

    def handle_tool_call(self, name: str, args: dict, agent_key: str) -> str:
        """Execute a tool call this provider owns. Returns the result text."""
        return ""
