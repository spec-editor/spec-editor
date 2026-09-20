"""Tests for src/providers/fake_provider.py (FakeEchoProvider) and its
wiring into src/config/settings.py::create_provider (``provider: fake``).

FakeEchoProvider exists purely for e2e tests/demos (task 9.4) — the
`spec_editor_system chat` command needs to work end-to-end (system prompt +
skills + history -> reply) in Playwright without any real LLM credentials.
"""

from __future__ import annotations

import asyncio

import pytest

from src.config.settings import AgentConfig, create_provider
from src.providers.base import Message, MessageRole
from src.providers.fake_provider import FakeEchoProvider


def test_supports_tools_is_false() -> None:
    assert FakeEchoProvider().supports_tools() is False


def test_model_property_is_namespaced() -> None:
    assert FakeEchoProvider(model="echo").model == "fake/echo"
    assert FakeEchoProvider().model == "fake/echo"


def test_complete_echoes_last_user_message() -> None:
    provider = FakeEchoProvider()
    messages = [
        Message(role=MessageRole.SYSTEM, content="You are agent coder-1."),
        Message(role=MessageRole.USER, content="hello"),
        Message(role=MessageRole.ASSISTANT, content="hi there"),
        Message(role=MessageRole.USER, content="ping"),
    ]
    response = asyncio.run(provider.complete(messages=messages))
    assert response.content is not None
    assert response.content.startswith("echo: ping")
    assert response.cost_usd == 0.0
    assert response.tool_calls is None


def test_complete_reports_system_prompt_size() -> None:
    provider = FakeEchoProvider()
    system_text = "x" * 42
    messages = [
        Message(role=MessageRole.SYSTEM, content=system_text),
        Message(role=MessageRole.USER, content="ping"),
    ]
    response = asyncio.run(provider.complete(messages=messages))
    assert f"system_prompt: {len(system_text)} chars" in (response.content or "")


def test_complete_with_no_user_message() -> None:
    provider = FakeEchoProvider()
    response = asyncio.run(
        provider.complete(messages=[Message(role=MessageRole.SYSTEM, content="sys")])
    )
    assert (response.content or "").startswith("echo: ")


def test_complete_never_leaks_raises() -> None:
    """No I/O at all — never raises regardless of message shape."""
    provider = FakeEchoProvider()
    response = asyncio.run(provider.complete(messages=[]))
    assert response.content == "echo:  (system_prompt: 0 chars)"


@pytest.mark.parametrize("provider_name", ["fake"])
def test_create_provider_dispatches_to_fake(provider_name: str) -> None:
    provider = create_provider(AgentConfig(provider=provider_name, model="echo"))
    assert isinstance(provider, FakeEchoProvider)
    assert provider.model == "fake/echo"


def test_create_provider_fake_default_model() -> None:
    # AgentConfig.model defaults to "gpt-4o" — a real provider's model
    # name is meaningless for "fake", but create_provider must not choke
    # on it: it's simply namespaced through as given.
    provider = create_provider(AgentConfig(provider="fake"))
    assert isinstance(provider, FakeEchoProvider)
