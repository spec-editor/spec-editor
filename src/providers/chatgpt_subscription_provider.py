"""ChatGPT plan inference over the documented public Responses API."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, NoReturn

import httpx

from src.extensions.registry import get_extension
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    ToolCall,
    ToolDef,
)
from src.providers.chatgpt_auth import (
    PROVIDER_KEY,
    RESOURCE,
    ChatGPTAuthError,
    LocalChatGPTTokenSource,
    TokenSource,
)
from src.providers.errors import (
    ProviderError,
    ProviderErrorCode,
    classify_status,
    retry_after_seconds,
    run_with_retry,
)
from src.tracing import implements


class SubscriptionResponseError(RuntimeError):
    """Incomplete inference, with a safe provider code for callers."""

    def __init__(self, code: str, error_code: ProviderErrorCode | None = None) -> None:
        self.code = code
        self.error_code = error_code
        super().__init__(f"ChatGPT subscription response failed ({code}).")


#: The provider's own structured error codes (stream ``error.code``) -> shared
#: code. A code that is not listed is not retried.
_STREAM_ERROR_CODES: dict[str, ProviderErrorCode] = {
    "rate_limit_exceeded": ProviderErrorCode.RATE_LIMIT,
    "server_error": ProviderErrorCode.SERVER,
    "service_unavailable": ProviderErrorCode.SERVER,
    "serverOverloaded": ProviderErrorCode.SERVER,
    "insufficient_quota": ProviderErrorCode.QUOTA,
    "subscription_sharing_usage_limit_exceeded": ProviderErrorCode.QUOTA,
    "usageLimitExceeded": ProviderErrorCode.QUOTA,
    "quotaExceeded": ProviderErrorCode.QUOTA,
    "token_expired": ProviderErrorCode.AUTH,
    "invalid_api_key": ProviderErrorCode.AUTH,
    "invalid_prompt": ProviderErrorCode.INVALID_REQUEST,
    "context_length_exceeded": ProviderErrorCode.INVALID_REQUEST,
    "invalid_request_error": ProviderErrorCode.INVALID_REQUEST,
    "stream_interrupted": ProviderErrorCode.TRANSPORT,
    "response_not_completed": ProviderErrorCode.EMPTY_RESPONSE,
    "response.incomplete": ProviderErrorCode.EMPTY_RESPONSE,
}


class ChatGPTSubscriptionProvider(LLMProvider):
    def __init__(
        self,
        model: str,
        *,
        account_id: str,
        effort: str = "",
        project_path: str | Path | None = None,
        token_source: TokenSource | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self.account_id = account_id
        self._project_path = project_path
        self._effort = effort
        self._tokens = token_source or LocalChatGPTTokenSource(account_id)
        self._transport = transport

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider_key(self) -> str:
        return PROVIDER_KEY

    def supports_tools(self) -> bool:
        return True

    async def models(self) -> list[dict[str, str]]:
        token = await asyncio.to_thread(self._tokens.access_token)
        async with httpx.AsyncClient(transport=self._transport, timeout=30) as client:
            response = await client.get(
                f"{RESOURCE}/models", headers={"Authorization": f"Bearer {token}"}
            )
            if response.status_code != 200:
                self._fail(
                    "model_catalog_unavailable", response.status_code, response.headers
                )
            return [
                {"id": item["slug"], "name": item.get("display_name", item["slug"])}
                for item in response.json().get("models", [])
                if item.get("visibility") == "list" and item.get("slug")
            ]

    def _fail(
        self, code: str, status: int | None = None, headers: Any = None
    ) -> NoReturn:
        """Raise the failure as a :class:`ProviderError` with its shared code.

        The code comes from the HTTP status or the provider's structured
        error code, never from message text.
        """
        mapped = classify_status(status, code) or _STREAM_ERROR_CODES.get(
            code, ProviderErrorCode.INVALID_REQUEST
        )
        raise ProviderError(
            mapped,
            f"ChatGPT subscription response failed ({code}).",
            provider=PROVIDER_KEY,
            status_code=status,
            retry_after_s=retry_after_seconds(headers),
            headers=headers,
            detail=code,
        )

    @implements("REQ-228", "REQ-229")
    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """One call, retried per the policy table; AUTH refreshes the token once."""
        refreshed = False
        while True:
            try:
                return await run_with_retry(
                    PROVIDER_KEY,
                    lambda: self._complete_once(messages, tools),
                    model=self._model,
                )
            except ProviderError as err:
                if err.code is ProviderErrorCode.AUTH and not refreshed:
                    refreshed = True
                    refresh = getattr(self._tokens, "refresh", None)
                    if refresh is not None:
                        await asyncio.to_thread(refresh)
                        continue
                self._raise_final(err)

    def _raise_final(self, err: ProviderError) -> None:
        """Surface a failure no retry could clear.

        AUTH goes to the caller's account switch; QUOTA (and a RATE_LIMIT that
        outlasted its retries) parks the account until its reset.
        """
        if err.code is ProviderErrorCode.AUTH:
            raise ChatGPTAuthError(
                "ChatGPT access was denied. Sign in again or select an available model."
            ) from err
        if err.code in (ProviderErrorCode.QUOTA, ProviderErrorCode.RATE_LIMIT):
            get_extension("provider_selection").raise_for_provider_limit(
                PROVIDER_KEY,
                self._model,
                message=err.detail,
                error_type=err.detail,
                status_code=err.status_code,
                headers=err.headers,
                account_id=self.account_id,
                project_path=self._project_path,
            )
        raise SubscriptionResponseError(err.detail, err.code) from err

    async def _complete_once(
        self, messages: list[Message], tools: list[ToolDef] | None
    ) -> LLMResponse:
        # temperature/max_tokens are part of the common interface, but this
        # subscription route currently rejects both controls on the wire.
        payload = self._payload(messages, tools)
        token = await asyncio.to_thread(self._tokens.access_token)
        try:
            return await self._stream_response(payload, token)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                ProviderErrorCode.TIMEOUT,
                "ChatGPT subscription request timed out.",
                provider=PROVIDER_KEY,
                detail="timeout",
            ) from exc
        except httpx.TransportError as exc:
            raise ProviderError(
                ProviderErrorCode.TRANSPORT,
                "ChatGPT subscription transport failed.",
                provider=PROVIDER_KEY,
                detail="transport",
            ) from exc

    async def _stream_response(
        self, payload: dict[str, Any], token: str
    ) -> LLMResponse:
        async with httpx.AsyncClient(
            transport=self._transport, timeout=httpx.Timeout(180, connect=30)
        ) as client:
            async with client.stream(
                "POST",
                f"{RESOURCE}/responses",
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                },
            ) as response:
                if response.status_code != 200:
                    # Don't log the response body, which can echo request data.
                    self._fail(
                        f"http_{response.status_code}",
                        response.status_code,
                        response.headers,
                    )
                data_lines: list[str] = []
                completed: dict[str, Any] | None = None
                output_items: dict[int, dict[str, Any]] = {}
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                    elif not line and data_lines:
                        event = self._event("\n".join(data_lines))
                        data_lines.clear()
                        if event.get("type") == "response.output_text.delta":
                            from src.providers.text_stream import emit_text

                            emit_text(event.get("delta", ""))
                        if event.get("type") == "response.output_item.done":
                            output_items[int(event["output_index"])] = event["item"]
                        terminal = self._terminal(event)
                        if terminal is not None:
                            completed = terminal
                            break
                if completed is None and data_lines:
                    completed = self._terminal(self._event("\n".join(data_lines)))
                if completed is None:
                    self._fail("stream_interrupted")
                # The ChatGPT route can send output only in item.done events;
                # its terminal response has an empty output array. Keep those
                # items (including encrypted reasoning) in original order.
                if not completed.get("output") and output_items:
                    completed = {
                        **completed,
                        "output": [output_items[i] for i in sorted(output_items)],
                    }
                return self._response(completed)

    @staticmethod
    def _event(data: str) -> dict[str, Any]:
        try:
            event = json.loads(data)
            if not isinstance(event, dict):
                raise ValueError
            return event
        except ValueError:
            raise SubscriptionResponseError("invalid_stream_event") from None

    def _terminal(self, event: dict[str, Any]) -> dict[str, Any] | None:
        kind = event.get("type")
        if kind in ("response.failed", "response.incomplete", "error"):
            error = (
                event.get("response", {}).get("error")
                or event.get("error")
                or (event if kind == "error" else {})
            )
            self._fail(str(error.get("code") or kind))
        if kind == "response.completed":
            response = event.get("response", {})
            if response.get("status") != "completed":
                self._fail("response_not_completed")
            return response
        return None

    def _payload(
        self, messages: list[Message], tools: list[ToolDef] | None
    ) -> dict[str, Any]:
        inputs: list[dict[str, Any]] = []
        instructions: list[str] = []
        for message in messages:
            role = message.role.value
            if role == "system":
                instructions.append(message.content)
            elif role == "tool":
                inputs.append(
                    {
                        "type": "function_call_output",
                        "call_id": message.tool_call_id,
                        "output": message.content,
                    }
                )
            elif role == "assistant" and message.response_items:
                # Encrypted reasoning and function call items must be replayed
                # verbatim with stateless Responses; text alone loses context.
                inputs.extend(message.response_items)
            else:
                if message.content:
                    inputs.append({"role": role, "content": message.content})
                for call in message.tool_calls or []:
                    inputs.append(
                        {
                            "type": "function_call",
                            "call_id": call.id,
                            "name": call.name,
                            "arguments": json.dumps(call.arguments),
                        }
                    )
        payload: dict[str, Any] = {
            "model": self._model,
            "input": inputs,
            "store": False,
            "stream": True,
            "include": ["reasoning.encrypted_content"],
        }
        if instructions:
            payload["instructions"] = "\n\n".join(instructions)
        if self._effort:
            payload["reasoning"] = {"effort": self._effort}
        if tools:
            payload["tools"] = [
                {
                    "type": "namespace",
                    "name": "spec_editor",
                    "description": "Spec Editor tools",
                    "tools": [
                        {
                            "type": "function",
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": tool.parameters,
                            "strict": False,
                        }
                        for tool in tools
                    ],
                }
            ]
        return payload

    @staticmethod
    def _response(response: dict[str, Any]) -> LLMResponse:
        output = response.get("output", [])
        text: list[str] = []
        calls: list[ToolCall] = []
        for item in output:
            if item.get("type") == "message":
                text.extend(
                    part.get("text", "")
                    for part in item.get("content", [])
                    if part.get("type") == "output_text"
                )
            elif item.get("type") == "function_call":
                try:
                    arguments = json.loads(item.get("arguments", "{}"))
                    if not isinstance(arguments, dict) or not item.get("call_id"):
                        raise ValueError
                except ValueError:
                    raise SubscriptionResponseError("invalid_tool_arguments") from None
                calls.append(
                    ToolCall(id=item["call_id"], name=item["name"], arguments=arguments)
                )
        usage = response.get("usage") or {}
        return LLMResponse(
            content="".join(text),
            tool_calls=calls or None,
            response_items=output,
            usage=LLMUsage(
                prompt_tokens=usage.get("input_tokens", 0),
                completion_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
                cache_read_tokens=(usage.get("input_tokens_details") or {}).get(
                    "cached_tokens", 0
                ),
            ),
        )
