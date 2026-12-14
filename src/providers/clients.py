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

from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.tracing import implements_module

implements_module("COM-133")


if TYPE_CHECKING:  # pragma: no cover - typing only
    from src.providers.base import LLMProvider

__all__ = [
    "build_chatgpt_provider",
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
