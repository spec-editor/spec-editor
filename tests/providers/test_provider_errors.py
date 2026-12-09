"""Shared provider error codes and the retry policy table (REQ-228, REQ-229)."""

import httpx
import pytest

from src.providers import errors
from src.providers.base import Message, MessageRole
from src.providers.chatgpt_auth import ChatGPTAuthError
from src.providers.chatgpt_subscription_provider import ChatGPTSubscriptionProvider
from src.providers.errors import (
    RETRY_POLICIES,
    RETRYABLE_CODES,
    ProviderError,
    ProviderErrorCode,
    classify_status,
    retry_after_seconds,
    run_with_retry,
)
from src.tracing import verifies

C = ProviderErrorCode


@pytest.fixture
def sleeps(monkeypatch):
    waited = []

    async def fake(delay):
        waited.append(delay)

    monkeypatch.setattr(errors.asyncio, "sleep", fake)
    return waited


def test_only_the_five_codes_retry_and_the_tables_hold_nothing_else():
    assert {
        C.RATE_LIMIT,
        C.SERVER,
        C.TIMEOUT,
        C.TRANSPORT,
        C.EMPTY_RESPONSE,
    } == RETRYABLE_CODES
    assert set(RETRY_POLICIES) == {
        "claude-code",
        "chatgpt-subscription",
        "gemini-subscription",
        "litellm",
    }
    for table in RETRY_POLICIES.values():
        assert set(table) <= RETRYABLE_CODES


@pytest.mark.parametrize(
    "status,code",
    [
        (429, C.RATE_LIMIT),
        (500, C.SERVER),
        (503, C.SERVER),
        (401, C.AUTH),
        (403, C.AUTH),
        (402, C.QUOTA),
        (400, C.INVALID_REQUEST),
        (408, C.TIMEOUT),
    ],
)
def test_status_maps_to_a_code(status, code):
    assert classify_status(status) is code


def test_retry_after_is_read_from_headers():
    assert retry_after_seconds({"Retry-After": "7"}) == 7
    assert retry_after_seconds({}) is None


@pytest.mark.asyncio
async def test_retry_after_is_honoured_and_attempts_are_bounded(sleeps):
    calls = []

    async def call():
        calls.append(1)
        raise ProviderError(C.RATE_LIMIT, "x", retry_after_s=40)

    with pytest.raises(ProviderError):
        await run_with_retry("chatgpt-subscription", call)
    assert (
        len(calls)
        == 1 + RETRY_POLICIES["chatgpt-subscription"][C.RATE_LIMIT].max_retries
    )
    assert all(w >= 40 for w in sleeps)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [C.QUOTA, C.AUTH, C.INVALID_REQUEST])
async def test_quota_auth_and_invalid_request_never_retry(code, sleeps):
    calls = []

    async def call():
        calls.append(1)
        raise ProviderError(code, "x")

    with pytest.raises(ProviderError):
        await run_with_retry("litellm", call)
    assert calls == [1] and sleeps == []


@pytest.mark.asyncio
async def test_a_transient_failure_then_success(sleeps):
    results = [ProviderError(C.SERVER, "x"), "ok"]

    async def call():
        item = results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    assert await run_with_retry("litellm", call) == "ok"
    assert len(sleeps) == 1


class Tokens:
    def __init__(self):
        self.refreshed = 0

    def access_token(self):
        return "t"

    def refresh(self):
        self.refreshed += 1


def _provider(handler, tokens=None):
    return ChatGPTSubscriptionProvider(
        "model",
        account_id="a",
        token_source=tokens or Tokens(),
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_chatgpt_429_retries_with_retry_after_then_succeeds(sleeps):
    n = []

    def handle(request):
        n.append(1)
        if len(n) == 1:
            return httpx.Response(429, headers={"Retry-After": "9"})
        body = '{"type":"response.completed","response":{"status":"completed","output":[]}}'
        return httpx.Response(200, text=f"data: {body}\n\n")

    await _provider(handle).complete([Message(role=MessageRole.USER, content="x")])
    assert len(n) == 2 and sleeps[0] >= 9


@pytest.mark.asyncio
async def test_chatgpt_auth_refreshes_the_token_once_and_is_not_retried(sleeps):
    tokens = Tokens()
    n = []

    def handle(request):
        n.append(1)
        return httpx.Response(401)

    with pytest.raises(ChatGPTAuthError):
        await _provider(handle, tokens).complete([])
    assert tokens.refreshed == 1 and len(n) == 2 and sleeps == []


@pytest.mark.asyncio
@verifies("REQ-231")
async def test_retry_event_is_written_before_the_pause(monkeypatch):
    """"""
    order = []
    import src.tracing as tracing

    def fake_emit(event, level, message, payload=None, **kw):
        order.append(("event", event, payload))

    async def fake_sleep(delay):
        order.append(("sleep", delay))

    monkeypatch.setattr(tracing, "emit_op_event", fake_emit)
    state = {"n": 0}

    async def call():
        state["n"] += 1
        if state["n"] == 1:
            raise ProviderError(C.SERVER, "x")
        return "ok"

    assert (
        await run_with_retry("litellm", call, sleep=fake_sleep, account="acc1") == "ok"
    )
    assert [o[0] for o in order] == ["event", "sleep"]
    payload = order[0][2]
    assert order[0][1] == "provider/retry"
    assert payload["code"] == "SERVER" and payload["provider"] == "litellm"
    assert payload["account"] == "acc1" and payload["retry"] == 1
    assert payload["delay_s"] == order[1][1]
