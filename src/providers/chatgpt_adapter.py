"""ChatGPT / Codex subscription adapter implementing
:class:`~src.providers.subscriptions.SubscriptionAdapter`.

All ``chatgpt-subscription``-specific account validation, connection status,
per-turn Codex ``rate_limits`` normalization, model listing, and probing live
here in open-source core (``src/providers/``) rather than inside any optional
plugin or CLI command module.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.agents.constants import CHATGPT_SUBSCRIPTION
from src.providers.subscriptions import AccountValidation, HttpGetFn
from src.tracing import implements
from src.utils.timeutil import to_utc

#: A Codex window of at most this many minutes maps to the five-hour window.
_FIVE_HOUR_MAX_MINUTES = 300


def _codex_window(raw: Any, default_key: str) -> tuple[str, dict[str, Any]] | None:
    if not isinstance(raw, Mapping):
        return None
    try:
        used = float(raw["used_percent"])
        resets = raw["resets_at"]
        resets_at = (
            datetime.fromtimestamp(float(resets), UTC)
            if isinstance(resets, int | float)
            else to_utc(datetime.fromisoformat(str(resets).replace("Z", "+00:00")))
        )
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None
    minutes = raw.get("window_minutes")
    name = default_key
    if isinstance(minutes, int | float):
        name = "five_hour" if minutes <= _FIVE_HOUR_MAX_MINUTES else "seven_day"
    return name, {"utilization": used / 100.0, "resets_at": resets_at.isoformat()}


@implements("COM-1699")
def normalize_codex_rate_limits(
    snapshot: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Normalize a Codex turn's ``rate_limits`` (``primary`` / ``secondary``)
    into the provider-agnostic ``{"five_hour": ..., "seven_day": ...}`` shape."""
    found: dict[str, dict[str, Any]] = {}
    for key, default_target in (("primary", "five_hour"), ("secondary", "seven_day")):
        parsed = _codex_window(snapshot.get(key), default_target)
        if parsed is not None:
            found[parsed[0]] = parsed[1]
    return found


class ChatGPTSubscriptionAdapter:
    """Subscription adapter backed by Spec Editor's Sign in with ChatGPT OAuth."""

    provider_key: str = CHATGPT_SUBSCRIPTION
    aliases: tuple[str, ...] = ()
    display_name: str = "ChatGPT"
    render_mode: str = "remote_mcp"
    default_reasoning_model: str = "gpt-6.1-sol"
    default_chat_model: str = "gpt-6-luna"
    login_hint: str = "spec-editor account login --account ALIAS"
    init_hint: str = (
        "Uses your ChatGPT plan. Run `spec-editor account login`, then "
        "`spec-editor account models` to check available models."
    )
    login_notice: str = ""
    logout_notice: str = ""
    supports_browser_auth: bool = True
    cli_selectable: bool = True
    uses_account_isolation: bool = False
    tracks_call_replay: bool = True
    supports_coding: bool = True

    def configured_account(self, project_path: str | Path | None) -> str:
        return "default"

    def build_provider(
        self,
        model: str,
        *,
        account_id: str = "",
        effort: str | None = None,
        project_path: str | Path | None = None,
        role: str = "",
        **kwargs: Any,
    ) -> Any:
        from src.providers.clients import build_chatgpt_provider

        return build_chatgpt_provider(
            model,
            account_id=account_id or "default",
            effort=effort or "",
            project_path=project_path,
            role=role,
        )

    def build_coding_client(
        self,
        project_path: str | Path,
        *,
        account_id: str,
        workspace_path: str | Path | None = None,
        binary: str | None = None,
        timeout_s: int = 600,
        limits: Any = None,
        tool_policy: dict[str, Any] | None = None,
        on_spawn: Any = None,
        on_exit: Any = None,
        on_item: Any = None,
    ) -> Any:
        from src.providers.codex_subscription_client import CodexSubscriptionClient

        return CodexSubscriptionClient(
            Path(project_path),
            account_id=account_id,
            binary=binary or "codex",
            workspace_path=Path(workspace_path) if workspace_path else None,
            on_spawn=on_spawn,
            on_exit=on_exit,
            on_item=on_item,
            limits=limits,
            tool_policy=tool_policy,
        )

    def default_pool_record(self, *, model: str | None = None) -> dict[str, Any]:
        return {"model": model} if model else {}

    def validate_pool_config(
        self, entries: Sequence[Any], registry_path: Path
    ) -> list[str]:
        return []

    @implements("COM-2783", note="the suggested command parses as written.")
    def validate_account(
        self,
        entry: Any,
        *,
        secrets: Any = None,
        claimed: dict[str, str] | None = None,
    ) -> AccountValidation:
        from src.providers.chatgpt_auth import ChatGPTAccounts

        status = ChatGPTAccounts().status(entry.account_id)
        if not status.get("connected"):
            return AccountValidation(
                usable=False,
                reason="no_login",
                detail="Run spec-editor account login --account " + entry.account_id,
            )
        declared_login = getattr(entry, "login", "")
        if declared_login and declared_login != status.get("email"):
            return AccountValidation(
                usable=False,
                reason="account_mismatch",
                detail="ChatGPT connection identity differs from declared login",
            )
        return AccountValidation(usable=True)

    def connection_status(
        self,
        account_id: str = "",
        *,
        model: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        from src.providers.chatgpt_auth import ChatGPTAccounts

        status = dict(ChatGPTAccounts().status(account_id or "default"))
        status.setdefault("label", self.display_name)
        return status

    def poll_usage(
        self,
        entries: Sequence[Any],
        *,
        secrets: Any = None,
        http_get: HttpGetFn | None = None,
        timeout_s: float = 10.0,
    ) -> dict[str, Mapping[str, Any]]:
        # ChatGPT reports rate limits push-style per turn (normalize_rate_limits).
        return {}

    def normalize_rate_limits(
        self, snapshot: Mapping[str, Any]
    ) -> dict[str, dict[str, Any]]:
        return normalize_codex_rate_limits(snapshot)

    def maintain(self) -> None:
        return None

    def list_models(self, account_id: str = "default") -> list[dict[str, str]]:
        from src.providers.clients import build_chatgpt_provider

        provider = build_chatgpt_provider("", account_id=account_id)
        return asyncio.run(provider.models())

    def probe(
        self,
        account_id: str = "default",
        *,
        model: str | None = None,
        strength: str = "low",
    ) -> dict[str, Any]:
        from src.llm.gateway import LlmGateway
        from src.providers.base import Message, MessageRole, ToolDef
        from src.providers.chatgpt_auth import ChatGPTAccounts
        from src.providers.clients import build_chatgpt_provider

        async def run() -> dict[str, Any]:
            catalog = await build_chatgpt_provider("", account_id=account_id).models()
            ids = [item["id"] for item in catalog]
            if not ids:
                raise RuntimeError("ChatGPT did not advertise an available model.")
            selected = model or next((item for item in ids if "luna" in item), ids[0])
            provider = build_chatgpt_provider(selected, account_id=account_id)
            tools = [
                ToolDef(
                    name="subscription_probe",
                    description="Echoes a harmless connectivity value.",
                    parameters={
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                )
            ]
            messages = [
                Message(
                    role=MessageRole.USER,
                    content="Call subscription_probe exactly once with value subscription-ok. After receiving the tool result reply exactly subscription-ok.",
                )
            ]
            with tempfile.TemporaryDirectory(
                prefix="spec-editor-subscription-probe-"
            ) as directory:
                with LlmGateway(project_path=Path(directory)).run(
                    "subscription-probe", provider=provider
                ) as gateway_run:
                    first = await gateway_run.complete(messages, tools=tools)
                    if not first.tool_calls or any(
                        call.name != "subscription_probe" for call in first.tool_calls
                    ):
                        raise RuntimeError(
                            "The subscription model did not invoke the probe tool."
                        )
                    messages.append(
                        Message(
                            role=MessageRole.ASSISTANT,
                            content=first.content or "",
                            tool_calls=first.tool_calls,
                            response_items=first.response_items,
                        )
                    )
                    messages.extend(
                        Message(
                            role=MessageRole.TOOL,
                            tool_call_id=call.id,
                            content=json.dumps(call.arguments),
                        )
                        for call in first.tool_calls
                    )
                    second = await gateway_run.complete(messages, tools=tools)
                    if (
                        second.tool_calls
                        or (second.content or "").strip() != "subscription-ok"
                    ):
                        raise RuntimeError(
                            "The subscription model did not complete the probe round trip."
                        )
                    return {
                        "ok": True,
                        "model": selected,
                        "tokens": first.usage.total_tokens + second.usage.total_tokens,
                        "allowance_percent": ChatGPTAccounts()
                        .status(account_id)
                        .get("allowance_percent"),
                    }

        return asyncio.run(run())

    def setup_account(
        self,
        project_path: str | Path,
        alias: str,
        *,
        login: str = "",
        model: str | None = None,
        enable: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return {}

    def status_summary(
        self, project_path: str | Path, account_id: str = "default"
    ) -> dict[str, Any]:
        from src.providers.chatgpt_auth import ChatGPTAccounts

        return ChatGPTAccounts().status(account_id)
