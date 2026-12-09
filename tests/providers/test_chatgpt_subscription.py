"""Subscription scenarios at the HTTP boundary, without spending allowance."""

import json
import time

import httpx
import pytest

from src.config.settings import AgentConfig, create_provider
from src.providers.base import Message, MessageRole, ToolDef
from src.providers.chatgpt_auth import PLAN_SCOPE, ChatGPTAccounts, ChatGPTAuthError
from src.providers.chatgpt_subscription_provider import (
    ChatGPTSubscriptionProvider,
    SubscriptionResponseError,
)
from src.tracing import verifies


class Tokens:
    def access_token(self):
        return "test-oauth-access"


def stream(*events):
    return httpx.Response(
        200, text="".join("data: " + json.dumps(e) + "\n\n" for e in events)
    )


def completed(output, **extra):
    return {
        "type": "response.completed",
        "response": {"status": "completed", "output": output, **extra},
    }


@pytest.mark.asyncio
async def test_tool_roundtrip_replays_reasoning_and_uses_subscription_wire_format():
    requests = []
    output = [
        {
            "type": "reasoning",
            "id": "rs_1",
            "summary": [],
            "encrypted_content": "opaque",
        },
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_1",
            "name": "read_element",
            "namespace": "spec_editor",
            "arguments": '{"id":"REQ-1"}',
        },
    ]

    def handle(request):
        assert request.headers["authorization"] == "Bearer test-oauth-access"
        data = json.loads(request.content)
        requests.append(data)
        if len(requests) == 1:
            return stream(
                completed(
                    output,
                    usage={
                        "input_tokens": 100,
                        "output_tokens": 10,
                        "total_tokens": 110,
                        "input_tokens_details": {"cached_tokens": 40},
                    },
                )
            )
        assert data["input"][-3:-1] == output
        assert data["input"][-1] == {
            "type": "function_call_output",
            "call_id": "call_1",
            "output": "requirement",
        }
        return stream(
            completed(
                [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "Done"}],
                    }
                ]
            )
        )

    provider = ChatGPTSubscriptionProvider(
        "model",
        account_id="default",
        token_source=Tokens(),
        transport=httpx.MockTransport(handle),
        effort="medium",
    )
    messages = [
        Message(role=MessageRole.SYSTEM, content="Rules"),
        Message(role=MessageRole.USER, content="Read it"),
    ]
    tools = [
        ToolDef(name="read_element", description="Read", parameters={"type": "object"})
    ]
    first = await provider.complete(messages, tools, temperature=1, max_tokens=20)
    assert first.usage.cache_read_tokens == 40
    assert first.tool_calls[0].id == "call_1"
    messages.extend(
        [
            Message(
                role=MessageRole.ASSISTANT,
                tool_calls=first.tool_calls,
                response_items=first.response_items,
            ),
            Message(
                role=MessageRole.TOOL, tool_call_id="call_1", content="requirement"
            ),
        ]
    )
    assert (await provider.complete(messages, tools)).content == "Done"
    request = requests[0]
    assert request["instructions"] == "Rules"
    assert request["store"] is False and request["stream"] is True
    assert request["tools"][0]["type"] == "namespace"
    assert (
        not {
            "temperature",
            "max_tokens",
            "max_output_tokens",
            "previous_response_id",
            "messages",
        }
        & request.keys()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "events,code",
    [
        (
            [{"type": "response.output_text.delta", "delta": "Partial"}],
            "stream_interrupted",
        ),
        ([{"type": "response.incomplete"}], "response.incomplete"),
        (
            [
                {
                    "type": "response.failed",
                    "response": {
                        "error": {"code": "subscription_sharing_usage_unavailable"}
                    },
                }
            ],
            "subscription_sharing_usage_unavailable",
        ),
        (
            [{"type": "response.completed", "response": {"status": "failed"}}],
            "response_not_completed",
        ),
    ],
)
async def test_partial_and_failed_responses_never_succeed(events, code):
    provider = ChatGPTSubscriptionProvider(
        "model",
        account_id="default",
        token_source=Tokens(),
        transport=httpx.MockTransport(lambda _: stream(*events)),
    )
    with pytest.raises(SubscriptionResponseError) as error:
        await provider.complete([Message(role=MessageRole.USER, content="Go")])
    assert error.value.code == code


@pytest.mark.asyncio
async def test_usage_limit_after_partial_text_is_classified(monkeypatch):
    class Limit(Exception):
        pass

    class Selection:
        def raise_for_provider_limit(self, provider, model, **signal):
            assert provider == "chatgpt-subscription"
            assert signal["account_id"] == "account-a"
            assert signal["error_type"] == "subscription_sharing_usage_limit_exceeded"
            raise Limit

    monkeypatch.setattr(
        "src.providers.chatgpt_subscription_provider.get_extension",
        lambda _: Selection(),
    )
    provider = ChatGPTSubscriptionProvider(
        "model",
        account_id="account-a",
        token_source=Tokens(),
        transport=httpx.MockTransport(
            lambda _: stream(
                {"type": "response.output_text.delta", "delta": "partial"},
                {
                    "type": "response.failed",
                    "response": {
                        "error": {"code": "subscription_sharing_usage_limit_exceeded"}
                    },
                },
            )
        ),
    )
    with pytest.raises(Limit):
        await provider.complete([])


@pytest.mark.asyncio
async def test_top_level_stream_error_preserves_provider_limit_code(monkeypatch):
    signals = []

    class Selection:
        def raise_for_provider_limit(self, provider, model, **signal):
            signals.append(signal)

    monkeypatch.setattr(
        "src.providers.chatgpt_subscription_provider.get_extension",
        lambda _: Selection(),
    )
    provider = ChatGPTSubscriptionProvider(
        "model",
        account_id="default",
        token_source=Tokens(),
        transport=httpx.MockTransport(
            lambda _: stream(
                {
                    "type": "error",
                    "code": "subscription_sharing_usage_limit_exceeded",
                    "message": "private request content must not enter the exception",
                }
            )
        ),
    )
    with pytest.raises(SubscriptionResponseError) as error:
        await provider.complete([])
    assert error.value.code == "subscription_sharing_usage_limit_exceeded"
    assert signals[0]["error_type"] == error.value.code
    assert "private request" not in str(error.value)


@pytest.mark.asyncio
async def test_models_are_account_catalog_not_api_key_catalog():
    def handle(request):
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "slug": "visible",
                        "display_name": "Visible",
                        "visibility": "list",
                    },
                    {"slug": "hidden", "visibility": "hide"},
                ]
            },
        )

    provider = ChatGPTSubscriptionProvider(
        "",
        account_id="default",
        token_source=Tokens(),
        transport=httpx.MockTransport(handle),
    )
    assert await provider.models() == [{"id": "visible", "name": "Visible"}]


@pytest.mark.asyncio
async def test_live_route_stream_items_survive_empty_terminal_output():
    reasoning = {
        "type": "reasoning",
        "id": "rs",
        "encrypted_content": "opaque",
        "summary": [],
    }
    call = {
        "type": "function_call",
        "id": "fc",
        "call_id": "call",
        "name": "probe",
        "namespace": "spec_editor",
        "arguments": '{"value":"ok"}',
    }
    provider = ChatGPTSubscriptionProvider(
        "model",
        account_id="default",
        token_source=Tokens(),
        transport=httpx.MockTransport(
            lambda _: stream(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": reasoning,
                },
                {"type": "response.output_item.done", "output_index": 1, "item": call},
                completed(
                    [],
                    usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                ),
            )
        ),
    )
    response = await provider.complete([])
    assert response.tool_calls[0].arguments == {"value": "ok"}
    assert response.response_items == [reasoning, call]
    provider._transport = httpx.MockTransport(
        lambda _: stream(
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "ok"}],
                },
            },
            completed([]),
        )
    )
    assert (await provider.complete([])).content == "ok"


@pytest.mark.asyncio
async def test_auth_errors_do_not_fall_back_to_api_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "paid-key-must-not-be-used")
    provider = ChatGPTSubscriptionProvider(
        "model",
        account_id="default",
        token_source=Tokens(),
        transport=httpx.MockTransport(lambda _: httpx.Response(401)),
    )
    with pytest.raises(ChatGPTAuthError):
        await provider.complete([])


def test_factory_skips_api_key_resolution(monkeypatch):
    monkeypatch.setattr(
        "src.secrets.create_secret_provider",
        lambda *_: pytest.fail("API-key resolution"),
    )
    provider = create_provider(
        AgentConfig(provider="chatgpt-subscription", model="selected")
    )
    assert provider.account_id == "default" and provider.model == "selected"


def test_status_never_exposes_tokens(tmp_path):
    store = ChatGPTAccounts(tmp_path)
    store.write(
        "default",
        {
            "access_token": "secret",
            "refresh_token": "secret-refresh",
            "scopes": [PLAN_SCOPE],
            "email": "user@example.test",
            "expires_at": time.time() + 100,
        },
    )
    status = store.status("default")
    assert status["connected"] and status["allowance_percent"] is None
    assert "secret" not in json.dumps(status)
    assert store._path("default").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ChatGPTAuthError):
        store.read("../../escape")


@verifies("COM-1701")
def test_chatgpt_status_windows(tmp_path):
    """"""
    store = ChatGPTAccounts(tmp_path)
    store.write(
        "default",
        {"access_token": "t", "scopes": [PLAN_SCOPE]},
    )
    windows = {"weekly": {"used_percent": 42.0, "reset_at": "2026-10-27T00:00:00Z"}}
    store.record_windows("default", windows)
    status = store.status("default")
    assert status["allowance_percent"] == 42.0
    assert status["windows"] == windows
