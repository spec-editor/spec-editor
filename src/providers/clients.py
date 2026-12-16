"""Where a concrete provider client is constructed — and nowhere else.

COM-133 keeps provider clients inside the provider layer: a role asks the
gateway (:mod:`src.llm.gateway`) for a run, and the gateway asks a factory
for the client, so that every attempt passes the recorder (COM-033). The
``claude-code`` client is built through the account pool
(:func:`~src.providers.factory.build_claude_code_provider`); the clients
that have no pool behind them are built here, so that no module outside
this layer names a client class or imports a provider SDK.

``scripts/check_llm_gateway_chokepoint.py`` is what makes that true rather
than intended: it walks the sources and fails on a client imported,
constructed or spawned outside ``src/providers`` and ``src/llm``.

Every builder imports its client lazily: a process that only ever talks to
``claude-code`` must not pay for (or require) ``litellm``.


"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.tracing import implements, implements_module

implements_module("COM-133")


if TYPE_CHECKING:  # pragma: no cover - typing only
    from src.providers.base import LLMProvider

__all__ = [
    "build_chatgpt_provider",
    "build_contribution_runner_provider",
    "build_fake_provider",
    "build_gemini_subscription_provider",
    "build_litellm_provider",
    "build_ollama_provider",
]


def build_cli_provider(project_path, *, model: str, role: str = ""):
    """Build the claude-code CLI provider through the account-pool factory."""
    from src.providers.factory import build_claude_code_provider

    return build_claude_code_provider(project_path, model=model, role=role)


def build_chatgpt_provider(
    model: str,
    *,
    account_id: str,
    effort: str = "",
    project_path=None,
    role: str = "",
):
    """Build an OAuth-backed provider without resolving an API key."""
    from src.providers.chatgpt_subscription_provider import ChatGPTSubscriptionProvider

    provider = ChatGPTSubscriptionProvider(
        model, account_id=account_id, effort=effort, project_path=project_path
    )
    from src.providers.mcp_access import is_single_turn_role

    if project_path and role and not is_single_turn_role(role):
        from src.providers.role_tools import RoleToolProvider

        return RoleToolProvider(provider, project_path, role)
    return provider


def build_gemini_subscription_provider(
    model: str,
    *,
    account_id: str = "",
    effort: str = "",
    project_path=None,
    role: str = "",
) -> LLMProvider:
    """The Antigravity CLI (``agy``) client on the user's own Google login.

    Never wrapped in ``RoleToolProvider``: agy runs its own tool loop and calls
    spec-editor's MCP tools itself (Google's terms forbid using the harness as
    a bare model behind another agent loop). The role's tool access is the
    same decision every provider gets from ``build_mcp_access``.
    """
    from src.providers.antigravity_cli_provider import AntigravityCliProvider

    return AntigravityCliProvider(
        model or "gemini-4-neon",
        role=role,
        project_path=project_path,
        account_id=account_id,
        effort=effort,
    )


def build_fake_provider(model: str = "echo") -> LLMProvider:
    """The echo client: no network, no subprocess, no secrets lookup.

    e2e/demo only — see :mod:`src.providers.fake_provider`.
    """
    from src.providers.fake_provider import FakeEchoProvider

    return FakeEchoProvider(model=model or "echo")


def build_litellm_provider(
    model: str,
    *,
    api_key: str | None = None,
    api_base: str | None = None,
    request_timeout: int | None = None,
    account_id: str = "",
    project_path: str | Path | None = None,
) -> LLMProvider:
    """The API-key client for every provider that is not ``claude-code``.

    The key is resolved by the caller (the
    provider factory in :mod:`src.config.settings`): this builds the client
    on them, it does not look a credential up.
    """
    from src.providers.litellm_provider import LiteLLMProvider

    kwargs: dict[str, Any] = {
        "api_key": api_key,
        "account_id": account_id,
        "project_path": project_path,
    }
    if api_base:
        kwargs["api_base"] = api_base
    if request_timeout is not None:
        kwargs["request_timeout"] = request_timeout
    return LiteLLMProvider(
        model=model,
        **kwargs,
    )


def build_ollama_provider(model: str = "") -> LLMProvider:
    """The local (Ollama) client — diagram layout, image analysis.

    Without ``model`` the client's own default is used. Raises whatever the
    client raises when the local server is unreachable; the caller decides
    whether that is a failure or a feature that degrades.
    """
    from src.providers.ollama_provider import OllamaProvider

    return OllamaProvider(model=model) if model else OllamaProvider()


@implements("COM-2989")
def build_contribution_runner_provider(
    provider_name: str,
    *,
    checkout_dir: str | Path,
    isolated_env: Mapping[str, str],
    model: str = "",
    allowed_tools: tuple[str, ...] = (),
    disallowed_tools: tuple[str, ...] = (),
    account_id: str = "",
    claude_binary: str = "claude",
    claude_config_dir: str | Path | None = None,
    claude_oauth_token: str = "",
    claude_home: str | Path | None = None,
    timeout_s: int | None = None,
    effort: str = "",
    chatgpt_token_source: Any = None,
    chatgpt_transport: Any = None,
) -> LLMProvider:
    """Build an isolated headless provider for an open-core contribution checkout.

    Supports ``claude-code`` (:class:`ClaudeCodeProvider`) and
    ``chatgpt-subscription`` (:class:`ChatGPTSubscriptionProvider`), reading no
    member project, setting, or ambient credential.
    """
    from src.providers.coder_tool_policy import (
        NON_INTERACTIVE_UNSAFE_TOOLS,
        assert_coder_toolset_safe,
    )

    assert_coder_toolset_safe(allowed_tools, context="contribution_runner")
    effective_disallowed = tuple(disallowed_tools or NON_INTERACTIVE_UNSAFE_TOOLS)
    resolved_checkout = Path(checkout_dir).resolve()
    key = provider_name.strip().lower().replace("_", "-")

    if key in {"claude-code", "claudecode", "claude"}:
        from src.providers.account import AccountIsolation, build_child_env
        from src.providers.claude_code_provider import ClaudeCodeProvider
        from src.providers.mcp_access import McpAccess
        from src.providers.role_timeout import RoleTimeoutConfig

        class _IsolatedCheckoutClaudeCodeProvider(ClaudeCodeProvider):
            def __init__(
                self, *args: Any, base_env: Mapping[str, str], **kwargs: Any
            ) -> None:
                super().__init__(*args, **kwargs)
                self._isolated_base_env = dict(base_env)
                self._session_dir = str(resolved_checkout)

            def open_session(self) -> bool:
                self._session_dir = str(resolved_checkout)
                return True

            def close_session(self) -> None:
                # Never delete the contribution checkout directory when closing session state.
                self._session_id = ""
                self._session_system_text = ""
                self._resumed_session_id = ""

            def call_env(self) -> dict[str, str]:
                env = build_child_env(self._account, base=self._isolated_base_env)
                for blocked in tuple(env):
                    if (
                        blocked.startswith("SPEC_EDITOR_")
                        and blocked != "SPEC_EDITOR_PLUGINS_PATH"
                    ):
                        env.pop(blocked, None)
                if "HOME" in self._isolated_base_env and (
                    self._account is None or self._account.home is None
                ):
                    env["HOME"] = self._isolated_base_env["HOME"]
                return env

        account: AccountIsolation | None = None
        if claude_config_dir is not None or claude_oauth_token:
            account = AccountIsolation(
                account_id=account_id or "member-isolated",
                config_dir=Path(claude_config_dir).resolve()
                if claude_config_dir is not None
                else None,
                home=Path(claude_home).resolve() if claude_home is not None else None,
                token=claude_oauth_token,
            )

        extra_args: list[str] = []
        if allowed_tools:
            extra_args.extend(["--allowed-tools", ",".join(allowed_tools)])
        if effective_disallowed:
            extra_args.extend(["--disallowed-tools", ",".join(effective_disallowed)])

        mcp_access = McpAccess(
            transport="none",
            config=None,
            allowed_tools=(),
            extra_allowed_tools=tuple(allowed_tools),
            warning="isolated_contribution_runner",
        )
        return _IsolatedCheckoutClaudeCodeProvider(
            model or "sonnet",
            binary=claude_binary,
            timeout_s=timeout_s,
            timeout_config=RoleTimeoutConfig(),
            extra_args=extra_args,
            role="coder",
            project_path=resolved_checkout,
            mcp_access=mcp_access,
            account=account,
            effort=effort,
            base_env=isolated_env,
        )

    if key in {"chatgpt-subscription", "chatgpt"}:
        from src.providers.chatgpt_subscription_provider import (
            ChatGPTSubscriptionProvider,
        )

        return ChatGPTSubscriptionProvider(
            model or "gpt-6.1-sol",
            account_id=account_id or "default",
            effort=effort,
            project_path=resolved_checkout,
            token_source=chatgpt_token_source,
            transport=chatgpt_transport,
        )

    raise ValueError(
        f"Unsupported open-core contribution provider {provider_name!r}; "
        f"expected 'claude-code' or 'chatgpt-subscription'."
    )
