"""OpenAI Chat Completions <-> spec-editor agent runtime adapter.



Pure format conversion, no transport concerns: converts an incoming OpenAI
``messages[]`` array into ``list[src.providers.base.Message]`` (the agent
runtime's own input type), and converts an agent's ``LLMResponse`` or a
stream of text deltas back into OpenAI ``chat.completion`` /
``chat.completion.chunk`` objects (plain dicts). Callers own HTTP routing,
JSON (de)serialization, and SSE framing (``data: ...\\n\\n`` +
``data: [DONE]\\n\\n``).
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from src.providers.base import LLMResponse, Message, MessageRole
from src.tracing import implements_module

implements_module("COM-124")


_ROLE_TO_AGENT = {
    "system": MessageRole.SYSTEM,
    "user": MessageRole.USER,
    "assistant": MessageRole.ASSISTANT,
    "tool": MessageRole.TOOL,
}


class OpenAIAdapterError(ValueError):
    """Raised when an incoming OpenAI-format request is malformed."""


def openai_messages_to_agent_messages(messages: list[dict[str, Any]]) -> list[Message]:
    """Convert an OpenAI ``messages[]`` array into agent runtime messages."""
    if not messages:
        raise OpenAIAdapterError("messages[] must not be empty")

    result: list[Message] = []
    for i, raw in enumerate(messages):
        role = raw.get("role")
        if role not in _ROLE_TO_AGENT:
            raise OpenAIAdapterError(
                f"messages[{i}].role is missing or unsupported: {role!r}"
            )
        content = raw.get("content")
        if content is None:
            content = ""
        elif isinstance(content, list):
            # OpenAI multi-part content: keep text parts, drop the rest
            # (images, audio, ...) — the agent runtime is text-only.
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        elif not isinstance(content, str):
            raise OpenAIAdapterError(
                f"messages[{i}].content has unsupported type: {type(content).__name__}"
            )
        result.append(Message(role=_ROLE_TO_AGENT[role], content=content))
    return result


def agents_to_openai_models_list(agents: list[str]) -> dict[str, Any]:
    """Convert a list of agent ids into an OpenAI ``GET /v1/models`` response."""
    created = int(time.time())
    return {
        "object": "list",
        "data": [
            {
                "id": agent_id,
                "object": "model",
                "created": created,
                "owned_by": "spec-editor",
            }
            for agent_id in agents
        ],
    }


def agent_response_to_openai(
    response: LLMResponse,
    *,
    model: str,
    completion_id: str | None = None,
    created: int | None = None,
) -> dict[str, Any]:
    """Convert a complete agent ``LLMResponse`` into an OpenAI ``chat.completion`` object."""
    return {
        "id": completion_id or f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": created if created is not None else int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": response.content or ""},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "total_tokens": response.usage.total_tokens,
        },
    }


async def agent_stream_to_openai_chunks(
    token_stream: AsyncIterator[str],
    *,
    model: str,
) -> AsyncIterator[dict[str, Any]]:
    """Convert a stream of agent text deltas into OpenAI ``chat.completion.chunk`` objects.

    Yields one dict per chunk, ending with a ``finish_reason: "stop"`` chunk.
    The transport layer is responsible for SSE-framing each yielded dict and
    emitting the terminal ``[DONE]`` line — this generator never emits it.
    """
    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())
    sent_role = False

    async for token in token_stream:
        delta: dict[str, str] = {"content": token}
        if not sent_role:
            delta["role"] = "assistant"
            sent_role = True
        yield {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }

    yield {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
