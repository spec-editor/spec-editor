"""Tests for the OpenAI <-> agent runtime format adapter (src/mcp/openai_adapter.py)."""

from __future__ import annotations

import pytest

from src.mcp.openai_adapter import (
    OpenAIAdapterError,
    agent_response_to_openai,
    agent_stream_to_openai_chunks,
    agents_to_openai_models_list,
    openai_messages_to_agent_messages,
)
from src.providers.base import LLMResponse, LLMUsage, MessageRole
from src.tracing import implements_module

implements_module("COM-124")


def test_openai_messages_to_agent_messages_maps_roles_and_content() -> None:
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there"},
    ]

    result = openai_messages_to_agent_messages(messages)

    assert [m.role for m in result] == [
        MessageRole.SYSTEM,
        MessageRole.USER,
        MessageRole.ASSISTANT,
    ]
    assert [m.content for m in result] == ["You are helpful.", "Hello", "Hi there"]


def test_openai_messages_to_agent_messages_handles_multipart_text_content() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "part one "},
                {"type": "image_url", "image_url": {"url": "data:..."}},
                {"type": "text", "text": "part two"},
            ],
        }
    ]

    result = openai_messages_to_agent_messages(messages)

    assert result[0].content == "part one part two"


def test_openai_messages_to_agent_messages_defaults_missing_content_to_empty_string() -> (
    None
):
    result = openai_messages_to_agent_messages([{"role": "user", "content": None}])

    assert result[0].content == ""


def test_openai_messages_to_agent_messages_rejects_empty_list() -> None:
    with pytest.raises(OpenAIAdapterError):
        openai_messages_to_agent_messages([])


def test_openai_messages_to_agent_messages_rejects_unknown_role() -> None:
    with pytest.raises(OpenAIAdapterError):
        openai_messages_to_agent_messages([{"role": "bogus", "content": "hi"}])


def test_openai_messages_to_agent_messages_rejects_bad_content_type() -> None:
    with pytest.raises(OpenAIAdapterError):
        openai_messages_to_agent_messages([{"role": "user", "content": 42}])


def test_agent_response_to_openai_shapes_chat_completion() -> None:
    response = LLMResponse(
        content="Hello back",
        usage=LLMUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5),
    )

    result = agent_response_to_openai(response, model="spec-editor")

    assert result["object"] == "chat.completion"
    assert result["model"] == "spec-editor"
    assert result["choices"][0]["message"] == {
        "role": "assistant",
        "content": "Hello back",
    }
    assert result["choices"][0]["finish_reason"] == "stop"
    assert result["usage"] == {
        "prompt_tokens": 3,
        "completion_tokens": 2,
        "total_tokens": 5,
    }
    assert result["id"].startswith("chatcmpl-")


def test_agent_response_to_openai_none_content_becomes_empty_string() -> None:
    response = LLMResponse(content=None)

    result = agent_response_to_openai(response, model="spec-editor")

    assert result["choices"][0]["message"]["content"] == ""


async def _tokens(*parts: str):
    for part in parts:
        yield part


@pytest.mark.asyncio
async def test_agent_stream_to_openai_chunks_emits_role_then_deltas_then_stop() -> None:
    chunks = [
        chunk
        async for chunk in agent_stream_to_openai_chunks(
            _tokens("Hel", "lo"), model="spec-editor"
        )
    ]

    assert len(chunks) == 3
    assert chunks[0]["object"] == "chat.completion.chunk"
    assert chunks[0]["choices"][0]["delta"] == {"role": "assistant", "content": "Hel"}
    assert chunks[1]["choices"][0]["delta"] == {"content": "lo"}
    assert chunks[1]["choices"][0]["finish_reason"] is None
    assert chunks[2]["choices"][0]["delta"] == {}
    assert chunks[2]["choices"][0]["finish_reason"] == "stop"
    # Same completion id/model across the whole stream.
    ids = {c["id"] for c in chunks}
    assert len(ids) == 1


@pytest.mark.asyncio
async def test_agent_stream_to_openai_chunks_handles_empty_stream() -> None:
    chunks = [
        chunk
        async for chunk in agent_stream_to_openai_chunks(_tokens(), model="spec-editor")
    ]

    assert len(chunks) == 1
    assert chunks[0]["choices"][0]["finish_reason"] == "stop"


def test_agents_to_openai_models_list_shapes_response() -> None:
    result = agents_to_openai_models_list(["spec-editor", "analyst"])

    assert result["object"] == "list"
    assert [m["id"] for m in result["data"]] == ["spec-editor", "analyst"]
    for model in result["data"]:
        assert model["object"] == "model"
        assert isinstance(model["created"], int)


def test_agents_to_openai_models_list_handles_empty_list() -> None:
    assert agents_to_openai_models_list([]) == {"object": "list", "data": []}
