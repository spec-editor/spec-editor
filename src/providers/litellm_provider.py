"""LLM provider implementation via LiteLLM."""

import asyncio
import json
import time
from typing import Any

from src.config import get_logger
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    ToolCall,
    ToolDef,
)

logger = get_logger(__name__)

# Timeout for a single LLM call (seconds)
_REQUEST_TIMEOUT = 90


def _get_field(raw: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` from ``raw``, which may be a dict or an object (attribute access).

    litellm returns response/usage objects; the cloud-proxy HTTP path
    hands back plain dicts. Never raises — missing/odd shapes just fall
    back to ``default``.
    """
    try:
        if isinstance(raw, dict):
            return raw.get(key, default)
        return getattr(raw, key, default)
    except Exception:
        return default


def extract_usage(raw: Any) -> LLMUsage:
    """Parse a provider "usage" object/dict into :class:`LLMUsage`.

    Accepts several shapes (dict or attribute access on both ``raw`` and
    any nested field), and never raises — an unrecognized or partially
    missing shape just yields zeros for the fields it lacks:

    - Base (all providers): ``prompt_tokens`` / ``completion_tokens`` /
      ``total_tokens``.
    - Anthropic-style: ``cache_read_input_tokens`` (→ cache_read) and
      ``cache_creation_input_tokens`` (→ cache_write).
    - OpenAI-style: ``prompt_tokens_details.cached_tokens`` (→ cache_read).
    - DeepSeek-style: ``prompt_cache_hit_tokens`` (→ cache_read) and
      ``prompt_cache_miss_tokens`` (→ cache_write, only when no other
      cache-write info was found — a cache miss is not really a cache
      write, it's the best signal DeepSeek gives us when nothing else is
      available).
    """
    if raw is None:
        return LLMUsage()

    try:
        prompt_tokens = int(_get_field(raw, "prompt_tokens", 0) or 0)
        completion_tokens = int(_get_field(raw, "completion_tokens", 0) or 0)
        total_tokens = int(_get_field(raw, "total_tokens", 0) or 0)
    except Exception:
        prompt_tokens = completion_tokens = total_tokens = 0

    cache_read_tokens = 0
    cache_write_tokens = 0

    try:
        # Anthropic-style top-level fields.
        anthropic_read = _get_field(raw, "cache_read_input_tokens")
        anthropic_write = _get_field(raw, "cache_creation_input_tokens")
        if anthropic_read:
            cache_read_tokens = int(anthropic_read)
        if anthropic_write:
            cache_write_tokens = int(anthropic_write)

        # OpenAI-style nested details.
        if not cache_read_tokens:
            details = _get_field(raw, "prompt_tokens_details")
            if details is not None:
                cached = _get_field(details, "cached_tokens")
                if cached:
                    cache_read_tokens = int(cached)

        # DeepSeek-style hit/miss counters.
        if not cache_read_tokens:
            hit = _get_field(raw, "prompt_cache_hit_tokens")
            if hit:
                cache_read_tokens = int(hit)
        if not cache_write_tokens:
            miss = _get_field(raw, "prompt_cache_miss_tokens")
            if miss:
                cache_write_tokens = int(miss)
    except Exception:
        pass  # cache fields are best-effort; base usage above still stands

    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )


def _safe_json_loads(text: str | None) -> dict[str, Any]:
    """Parse tool-call arguments JSON, tolerating truncation/malformation.

    DeepSeek V4 Pro (thinking mode) occasionally emits tool calls whose
    ``arguments`` field is malformed JSON (truncated mid-string, or with
    stray text around the object). Instead of crashing the whole agent run
    with a JSONDecodeError, recover a JSON object or fall back to ``{}``.
    """
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        pass
    # Best effort: extract the outer JSON object (first "{" to last "}").
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            pass
    logger.warning("tool_call_json_parse_failed", arguments=text[:200])
    return {}


class LiteLLMProvider(LLMProvider):
    """LLM provider via LiteLLM — unified interface to 100+ models.

    Supports cloud token proxy: if cloud_proxy_url and cloud_token are
    provided, routes requests through the Spec Editor Cloud Proxy for
    metered usage instead of calling the LLM provider directly.
    """

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        max_retries: int = 3,
        request_timeout: int = _REQUEST_TIMEOUT,
        cloud_proxy_url: str = "",
        cloud_token: str = "",
        **kwargs: Any,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._max_retries = max_retries
        self._request_timeout = request_timeout
        self._cloud_proxy_url = cloud_proxy_url
        self._cloud_token = cloud_token
        self._extra_kwargs = kwargs

    @property
    def model(self) -> str:
        """This provider's model id (for cost-estimation lookups etc.)."""
        return self._model

    @property
    def uses_cloud_proxy(self) -> bool:
        """Whether this provider routes through the cloud token proxy."""
        return bool(self._cloud_proxy_url and self._cloud_token)

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        litellm_messages = self._convert_messages(messages)
        litellm_tools = self._convert_tools(tools) if tools else None

        # If cloud proxy is configured, route through it instead of
        # calling the LLM provider directly. The proxy handles metering.
        if self._cloud_proxy_url and self._cloud_token:
            return await self._complete_via_cloud_proxy(
                messages, tools, temperature, max_tokens,
            )

        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": litellm_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            **self._extra_kwargs,
        }
        if litellm_tools:
            kwargs["tools"] = litellm_tools
        if self._api_key:
            kwargs["api_key"] = self._api_key

        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                return await asyncio.wait_for(
                    self._call_litellm(kwargs),
                    timeout=_REQUEST_TIMEOUT,
                )
            except asyncio.TimeoutError:
                last_error = TimeoutError(
                    f"LLM request timed out after {_REQUEST_TIMEOUT}s"
                )
                logger.warning(
                    "llm_timeout_retry",
                    model=self._model,
                    attempt=attempt + 1,
                    max_retries=self._max_retries,
                )
                wait = min(2**attempt, 30)
            except Exception as exc:
                last_error = exc
                wait = min(2**attempt, 30)
                if "429" in str(exc) or "rate_limit" in str(exc).lower():
                    wait = max(wait, 15)
                logger.warning(
                    "litellm_retry",
                    model=self._model,
                    attempt=attempt + 1,
                    wait=wait,
                    error=str(exc)[:200],
                )

            if attempt < self._max_retries - 1:
                await asyncio.sleep(wait)

        raise RuntimeError(
            f"LiteLLM: all retry attempts exhausted for model {self._model} "
            f"after {self._max_retries} attempts. "
            f"Last error: {last_error}"
        )

    def supports_tools(self) -> bool:
        return True

    async def _complete_via_cloud_proxy(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """Route the LLM request through the cloud token proxy.

        The proxy meters token usage against the user's cloud token
        balance, forwards to the real LLM provider, and returns the
        response. Uses httpx for async HTTP with retry support.
        """
        import httpx

        litellm_messages = self._convert_messages(messages)
        litellm_tools = self._convert_tools(tools) if tools else None

        body: dict[str, Any] = {
            "model": self._model,
            "messages": litellm_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if litellm_tools:
            body["tools"] = litellm_tools

        headers = {
            "Content-Type": "application/json",
            "X-Cloud-Token": self._cloud_token,
        }

        # If user also has a direct API key, pass it through so the
        # proxy can forward it to the LLM provider (hybrid mode:
        # proxy for metering, user's own key for LLM access).
        if self._api_key:
            headers["X-LLM-API-Key"] = self._api_key

        url = self._cloud_proxy_url.rstrip("/") + "/v1/chat/completions"

        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                async with httpx.AsyncClient(timeout=self._request_timeout) as client:
                    response = await client.post(url, json=body, headers=headers)

                if response.status_code == 402:
                    # Insufficient cloud tokens — don't retry
                    detail = response.json() if response.text else {}
                    msg = detail.get("detail", {}).get("error", "Insufficient cloud tokens")
                    purchase_url = detail.get("detail", {}).get(
                        "purchase_url",
                        "https://gumroad.com/l/spec-editor-cloud",
                    )
                    raise RuntimeError(
                        f"Cloud token balance exhausted. {msg} "
                        f"Top up at: {purchase_url}"
                    )

                if response.status_code == 401:
                    raise RuntimeError(
                        "Invalid cloud token. Check your license key "
                        "or purchase cloud tokens."
                    )

                if response.status_code != 200:
                    error_msg = response.text[:500]
                    logger.warning(
                        "cloud_proxy_error",
                        status=response.status_code,
                        attempt=attempt + 1,
                        error=error_msg,
                    )
                    last_error = RuntimeError(
                        f"Cloud proxy returned {response.status_code}: {error_msg}"
                    )
                    wait = min(2**attempt, 30)
                    if attempt < self._max_retries - 1:
                        await asyncio.sleep(wait)
                    continue

                # Parse the response — it's the raw LLM provider response
                # forwarded by the proxy
                data = response.json()
                return self._parse_response_data(data)

            except (httpx.HTTPError, OSError) as exc:
                last_error = exc
                wait = min(2**attempt, 30)
                logger.warning(
                    "cloud_proxy_retry",
                    attempt=attempt + 1,
                    wait=wait,
                    error=str(exc)[:200],
                )
                if attempt < self._max_retries - 1:
                    await asyncio.sleep(wait)

        raise RuntimeError(
            f"Cloud proxy: all retry attempts exhausted for {url}. "
            f"Last error: {last_error}"
        )

    def _parse_response_data(self, data: dict[str, Any]) -> LLMResponse:
        """Parse LLM response data (from proxy or direct) into LLMResponse."""
        choices = data.get("choices", [])
        if not choices:
            raise RuntimeError("LLM response has no choices")

        choice = choices[0]
        message = choice.get("message", {})

        tool_calls: list[ToolCall] | None = None
        if message.get("tool_calls"):
            tool_calls = [
                ToolCall(
                    id=tc.get("id", ""),
                    name=tc.get("function", {}).get("name", ""),
                    arguments=_safe_json_loads(
                        tc.get("function", {}).get("arguments")
                    ),
                )
                for tc in message["tool_calls"]
            ]

        usage_data = data.get("usage", {})
        usage = extract_usage(usage_data)

        reasoning = message.get("reasoning_content", None)

        logger.info(
            "litellm_call",
            model=self._model,
            has_tool_calls=bool(tool_calls),
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
        )

        return LLMResponse(
            content=message.get("content", "") or "",
            tool_calls=tool_calls,
            usage=usage,
            reasoning_content=reasoning,
        )

    @staticmethod
    def _convert_messages(messages: list[Message]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for msg in messages:
            # Skip assistant messages that have literally nothing:
            # no content, no tool_calls, no reasoning_content.
            # content="" (empty string) is NOT skipped — it's a valid response.
            if (
                msg.role.value == "assistant"
                and msg.content is None
                and not msg.tool_calls
                and msg.reasoning_content is None
            ):
                continue
            entry: dict[str, Any] = {"role": msg.role.value}
            # Always include content field — DeepSeek API requires it even when empty
            entry["content"] = msg.content or ""
            if msg.tool_call_id is not None:
                entry["tool_call_id"] = msg.tool_call_id
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for tc in msg.tool_calls
                ]
            if msg.name is not None:
                entry["name"] = msg.name
            if msg.reasoning_content is not None:
                entry["reasoning_content"] = msg.reasoning_content
            result.append(entry)
        return result

    @staticmethod
    def _convert_tools(tools: list[ToolDef]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in tools
        ]

    async def _call_litellm(self, kwargs: dict[str, Any]) -> LLMResponse:
        import litellm

        start = time.monotonic()
        response = await litellm.acompletion(**kwargs)
        elapsed = time.monotonic() - start

        choice = response.choices[0]
        message = choice.message

        tool_calls: list[ToolCall] | None = None
        if hasattr(message, "tool_calls") and message.tool_calls:
            tool_calls = [
                ToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=_safe_json_loads(tc.function.arguments),
                )
                for tc in message.tool_calls
            ]

        usage = LLMUsage()
        if hasattr(response, "usage") and response.usage:
            usage = extract_usage(response.usage)

        logger.info(
            "litellm_call",
            model=self._model,
            elapsed_ms=round(elapsed * 1000),
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            has_tool_calls=bool(tool_calls),
        )

        # Extract reasoning_content (DeepSeek V4 Pro thinking mode)
        reasoning = getattr(message, "reasoning_content", None) or None

        return LLMResponse(
            content=message.content or "",
            tool_calls=tool_calls,
            usage=usage,
            reasoning_content=reasoning,
        )
