"""``FakeEchoProvider`` — a scripted, zero-dependency LLM provider for e2e
tests and demos only.

Selected via ``local.yaml``::

    llm:
      provider: fake
      model: echo

No network call, no subprocess, no API key: :meth:`FakeEchoProvider.complete`
deterministically replies ``"echo: <last user message>"`` (plus, by
default, a short note on how large the assembled system prompt was — useful
for asserting in a test that the caller actually built a non-trivial system
prompt without the journal privacy guard ever letting that text itself be
logged). Never used by real agent runs — see ``local.example.yaml``'s
documented provider list, which intentionally does not mention it.
"""

from __future__ import annotations

from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolDef,
)

_DEFAULT_MODEL = "echo"


class FakeEchoProvider(LLMProvider):
    """Echoes the last user message back, deterministically.

    No tool calling (:meth:`supports_tools` is always ``False``, mirroring
    :class:`~src.providers.claude_code_provider.ClaudeCodeProvider` — the
    other subscription-style provider with no function-calling support).
    ``temperature``/``max_tokens`` are accepted (interface compatibility)
    but ignored — there is nothing to vary.
    """

    def __init__(
        self, model: str = _DEFAULT_MODEL, *, include_system_size: bool = True
    ) -> None:
        self._model = model or _DEFAULT_MODEL
        self._include_system_size = include_system_size

    @property
    def model(self) -> str:
        """``fake/<model>`` — namespaced like every other provider's
        ``.model`` (see ``ClaudeCodeProvider.model``) so it's
        distinguishable in traces/logs and never collides with a real
        provider's price-table glob."""
        return f"fake/{self._model}"

    def supports_tools(self) -> bool:
        return False

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """Return ``"echo: <last user message>"`` — no I/O, always succeeds.

        ``tools``/``temperature``/``max_tokens`` are ignored. When no USER
        message is present, echoes an empty string (``"echo: "``).
        """
        last_user = ""
        system_chars = 0
        for m in messages:
            if m.role == MessageRole.SYSTEM:
                system_chars += len(m.content or "")
            elif m.role == MessageRole.USER:
                last_user = m.content or ""

        reply = f"echo: {last_user}"
        if self._include_system_size:
            reply += f" (system_prompt: {system_chars} chars)"

        from src.providers.text_stream import emit_text, text_observer

        if text_observer.get() is not None:
            import asyncio

            for offset in range(0, len(reply), 64):
                emit_text(reply[offset : offset + 64])
                await asyncio.sleep(0.02)

        usage = LLMUsage(
            prompt_tokens=system_chars,
            completion_tokens=len(reply),
            total_tokens=system_chars + len(reply),
        )
        return LLMResponse(content=reply, tool_calls=None, usage=usage, cost_usd=0.0)
