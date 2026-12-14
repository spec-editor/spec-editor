"""LLM provider implementation via LiteLLM."""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.extensions.registry import get_extension
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    ToolCall,
    ToolDef,
)
from src.providers.errors import (
    ProviderError,
    ProviderErrorCode,
    classify_status,
    retry_after_seconds,
    run_with_retry,
)
from src.tracing import implements

logger = get_logger(__name__)

# Timeout for a single LLM call (seconds)
_REQUEST_TIMEOUT = 90

#: The provider key of this provider in ``llm.models`` — what a
#: ``provider_limited`` result names as the provider that refused.
PROVIDER_KEY = "litellm"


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
    """LLM provider via LiteLLM — unified interface to 100+ models."""

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        request_timeout: int = _REQUEST_TIMEOUT,
        account_id: str = "",
        project_path: str | Path | None = None,
        **kwargs: Any,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._request_timeout = request_timeout
        self.account_id = account_id
        self._project_path = project_path
        self._extra_kwargs = kwargs

    @property
    def model(self) -> str:
        """This provider's model id (for cost-estimation lookups etc.)."""
        return self._model

    @property
    def provider_key(self) -> str:
        """What the run log calls this provider (COM-228)."""
        return PROVIDER_KEY

    @implements("COM-088")
    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        litellm_messages = self._convert_messages(messages)
        litellm_tools = self._convert_tools(tools) if tools else None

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

        # One owner retries: litellm's own retries are off (num_retries=0).
        kwargs["num_retries"] = 0

        async def attempt() -> LLMResponse:
            try:
                return await asyncio.wait_for(
                    self._call_litellm(kwargs),
                    timeout=self._request_timeout,
                )
            except ProviderError:
                raise
            except Exception as exc:
                raise self._map_error(exc) from exc

        try:
            return await run_with_retry(PROVIDER_KEY, attempt, model=self._model)
        except ProviderError as err:
            # A limit or a spent quota is a provider limit, not this run's
            # failure, and it is one for every role that calls a provider
            # (COM-088): the caller gets the typed ``provider_limited`` result
            # and the account is parked until its reset (REQ-229).

            if err.code in (ProviderErrorCode.RATE_LIMIT, ProviderErrorCode.QUOTA):
                get_extension("provider_selection").raise_for_provider_limit(
                    PROVIDER_KEY,
                    self._model,
                    message=str(err),
                    status_code=err.status_code,
                    headers=err.headers,
                    account_id=self.account_id,
                    project_path=self._project_path,
                )
            raise

    def _map_error(self, exc: Exception) -> ProviderError:
        """Map a litellm exception to the shared code by status and type."""
        status = getattr(exc, "status_code", None)
        headers = getattr(exc, "response_headers", None)
        name = type(exc).__name__
        error_type = str(getattr(exc, "code", None) or getattr(exc, "type", "") or "")
        code = classify_status(status, error_type)
        if code is None:
            if isinstance(exc, TimeoutError) or name == "Timeout":
                code = ProviderErrorCode.TIMEOUT
            elif name == "RateLimitError":
                code = ProviderErrorCode.RATE_LIMIT
            elif name == "AuthenticationError":
                code = ProviderErrorCode.AUTH
            elif name in ("BadRequestError", "ContextWindowExceededError"):
                code = ProviderErrorCode.INVALID_REQUEST
            elif name in ("InternalServerError", "ServiceUnavailableError"):
                code = ProviderErrorCode.SERVER
            else:
                code = ProviderErrorCode.TRANSPORT
        if isinstance(exc, TimeoutError):
            message = f"LLM request timed out after {self._request_timeout}s"
        else:
            message = f"LiteLLM {self._model}: {name}: {str(exc)[:200]}"
        return ProviderError(
            code,
            message,
            provider=PROVIDER_KEY,
            status_code=status,
            retry_after_s=retry_after_seconds(headers),
            headers=headers,
        )

    def supports_tools(self) -> bool:
        return True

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
                    arguments=_safe_json_loads(tc.get("function", {}).get("arguments")),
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

        from src.providers.text_stream import emit_text, text_observer

        if text_observer.get() is not None and not kwargs.get("tools"):
            stream = await litellm.acompletion(
                **{**kwargs, "stream": True, "stream_options": {"include_usage": True}}
            )
            text, reasoning, usage = [], [], LLMUsage()
            async for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage = extract_usage(chunk.usage)
                for choice in getattr(chunk, "choices", []) or []:
                    delta = choice.delta
                    content = getattr(delta, "content", None) or ""
                    text.append(content)
                    reasoning.append(getattr(delta, "reasoning_content", None) or "")
                    emit_text(content)
            return LLMResponse(
                content="".join(text), reasoning_content="".join(reasoning), usage=usage
            )

        start = time.monotonic()
        response = await litellm.acompletion(**kwargs)
        elapsed = time.monotonic() - start
        if not getattr(response, "choices", None):
            raise ProviderError(
                ProviderErrorCode.EMPTY_RESPONSE,
                f"LiteLLM {self._model}: response has no choices",
                provider=PROVIDER_KEY,
            )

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
        message_reasoning = getattr(message, "reasoning_content", None) or None

        return LLMResponse(
            content=message.content or "",
            tool_calls=tool_calls,
            usage=usage,
            reasoning_content=message_reasoning,
        )
