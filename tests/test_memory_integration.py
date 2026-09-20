"""Integration tests: BaseAgent wired to a MemoryManager.

Covers: the system message BaseAgent sends equals the manager's
assembled text, a memory tool call round-trips to disk through
BaseAgent's normal tool-execution path, and the pre-compaction hook
preserves a note across ContextCompactor.compact().
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.agents.base import BaseAgent
from src.agents.compaction import ContextCompactor
from src.agents.registry import MemoryPolicy
from src.journal import reset_journal_cache
from src.journal.reader import JournalReader
from src.memory.base import MemoryProvider
from src.memory.file_provider import FileMemoryProvider
from src.memory.manager import MemoryManager
from src.providers.base import (
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolCall,
    ToolDef,
)


@pytest.fixture(autouse=True)
def _clean_journal_cache():
    reset_journal_cache()
    yield
    reset_journal_cache()


def _policy_for(agent_key: str) -> MemoryPolicy:
    return MemoryPolicy(personal=True, customer="write", episodic=True)


def _usage() -> LLMUsage:
    return LLMUsage(prompt_tokens=1, completion_tokens=1)


def _text_response(content: str) -> LLMResponse:
    return LLMResponse(content=content, usage=_usage())


class _ScriptedProvider:
    """Fake LLM provider that plays back a fixed list of responses."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._model = "fake-scripted"
        self._responses = list(responses)
        self.seen_messages: list[list[Message]] = []
        self.seen_tools: list[list[ToolDef] | None] = []

    async def complete(self, messages, tools=None, **kwargs):
        self.seen_messages.append(list(messages))
        self.seen_tools.append(tools)
        return self._responses.pop(0)

    def supports_tools(self) -> bool:
        return True


class TestBaseAgentSystemMessageMatchesAssembled:
    async def test_system_message_equals_assembled_text(self, tmp_path: Path):
        provider_llm = _ScriptedProvider([_text_response("done")])
        file_provider = FileMemoryProvider(tmp_path, policy_for=_policy_for)
        file_provider.handle_tool_call(
            "memory",
            {"action": "add", "target": "personal", "content": "remembered fact"},
            "a1",
        )
        # Rebuild so the write above is picked up by initialize()'s snapshot.
        file_provider = FileMemoryProvider(tmp_path, policy_for=_policy_for)
        memory = MemoryManager(tmp_path, "a1", [file_provider])

        agent = BaseAgent(
            name="a1",
            provider=provider_llm,
            system_prompt="You are a helpful agent.",
            tools=[],
            tool_handlers={},
            memory=memory,
        )
        response = await agent.run("hello")
        assert response.content == "done"

        expected = memory.assemble(persona="You are a helpful agent.", query="hello")
        sent_messages = provider_llm.seen_messages[0]
        system_msg = next(m for m in sent_messages if m.role == MessageRole.SYSTEM)
        assert system_msg.content == expected.text
        assert "remembered fact" in system_msg.content


class TestBaseAgentMemoryToolRoundTrip:
    async def test_memory_tool_call_writes_to_disk(self, tmp_path: Path):
        add_call = ToolCall(
            id="call-1",
            name="memory",
            arguments={"action": "add", "target": "personal", "content": "new note"},
        )
        provider_llm = _ScriptedProvider(
            [
                LLMResponse(content=None, tool_calls=[add_call], usage=_usage()),
                _text_response("done"),
            ]
        )
        file_provider = FileMemoryProvider(tmp_path, policy_for=_policy_for)
        memory = MemoryManager(tmp_path, "a1", [file_provider])

        agent = BaseAgent(
            name="a1",
            provider=provider_llm,
            system_prompt="SYS",
            tools=[],
            tool_handlers={},
            memory=memory,
        )
        response = await agent.run("please remember this")
        assert response.content == "done"

        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        assert path.read_text(encoding="utf-8") == "new note"

        # The tool result message BaseAgent fed back to the LLM is the
        # provider's own return value (already-JSON string), unmodified.
        second_call_messages = provider_llm.seen_messages[1]
        tool_msg = next(m for m in second_call_messages if m.role == MessageRole.TOOL)
        parsed = json.loads(tool_msg.content)
        assert parsed["ok"] is True
        assert parsed["target"] == "personal"

        reader = JournalReader(tmp_path)
        writes = list(reader.iter_events(kinds=["memory/write"]))
        assert len(writes) == 1

    async def test_memory_tools_included_alongside_agent_tools(self, tmp_path: Path):
        own_tool = ToolDef(
            name="own_tool",
            description="An agent-owned tool",
            parameters={"type": "object"},
        )
        provider_llm = _ScriptedProvider([_text_response("done")])
        file_provider = FileMemoryProvider(tmp_path, policy_for=_policy_for)
        memory = MemoryManager(tmp_path, "a1", [file_provider])

        agent = BaseAgent(
            name="a1",
            provider=provider_llm,
            system_prompt="SYS",
            tools=[own_tool],
            tool_handlers={"own_tool": lambda: {"ok": True}},
            memory=memory,
        )
        await agent.run("hi")
        sent_tools = provider_llm.seen_tools[0]
        tool_names = {t.name for t in sent_tools}
        assert "own_tool" in tool_names
        assert "memory" in tool_names


class TestBaseAgentPreCompressHook:
    async def test_compaction_preserves_memory_note(self, tmp_path: Path):
        class NotePreservingProvider(MemoryProvider):
            @property
            def name(self) -> str:
                return "note-provider"

            def on_pre_compress(self, messages, agent_key):
                return "IMPORTANT: remember element IMP-999 was in progress."

        memory = MemoryManager(tmp_path, "a1", [NotePreservingProvider()])

        # Force should_compact() to fire on the very first LLM call.
        responses = [
            LLMResponse(
                content=None,
                tool_calls=[ToolCall(id="1", name="noop", arguments={})],
                usage=_usage(),
            ),
            _text_response("done"),
        ]
        provider_llm = _ScriptedProvider(responses)

        agent = BaseAgent(
            name="a1",
            provider=provider_llm,
            system_prompt="SYS",
            tools=[],
            tool_handlers={"noop": lambda: {"ok": True}},
            memory=memory,
            max_llm_calls=1,
        )
        response = await agent.run("go")
        assert response.content == "done"

        # The compactor should have been invoked; verify by calling the
        # same code path directly and checking the preserve note lands.
        compactor = ContextCompactor(max_llm_calls=1, token_budget=99999)
        compactor.record_llm_call(10, 5)
        messages = [Message(role=MessageRole.SYSTEM, content="SYS")]
        preserve = memory.on_pre_compress(messages)
        assert preserve == "IMPORTANT: remember element IMP-999 was in progress."
        compacted = compactor.compact(messages, reason="", preserve=preserve)
        contents = [m.content for m in compacted]
        assert any("IMP-999" in c for c in contents)


class TestBaseAgentBackwardCompatibleWithoutMemory:
    async def test_no_memory_behaves_as_before(self, tmp_path: Path):
        provider_llm = _ScriptedProvider([_text_response("done")])
        agent = BaseAgent(
            name="a1",
            provider=provider_llm,
            system_prompt="PLAIN SYSTEM PROMPT",
            tools=[],
            tool_handlers={},
        )
        response = await agent.run("hello")
        assert response.content == "done"
        sent_messages = provider_llm.seen_messages[0]
        system_msg = next(m for m in sent_messages if m.role == MessageRole.SYSTEM)
        assert system_msg.content == "PLAIN SYSTEM PROMPT"
