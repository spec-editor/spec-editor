"""LLM provider abstraction.

``create_provider_for_agent``/``create_provider_for_role`` are the
registry-aware entry points for building an LLM provider for a given
agent (or the first agent with a given role): they resolve the agent's
``llm_profile`` (if any) into a :class:`~src.providers.profiles.ProfileProvider`
with automatic suspension/fallback across its route chain, fall back to a
single plain provider for an agent with only a direct ``llm:`` route, and
otherwise preserve today's ``_get_provider_for_project`` behavior
(``src/agents/tools.py``) so existing callers keep working unchanged.

A provider's failure path hands its error to the ``provider_selection`` extension point
(``raise_for_provider_limit``); the plugin classifies a provider limit into a typed
``provider_limited`` result. Without the plugin nothing is classified. The absolute-UTC
``reset_at`` is computed by :mod:`src.providers.reset_at`, which is also usable on its own.

:mod:`src.providers.mcp_access` builds, in one place for every agent role,
the ``--mcp-config`` payload that gives a role read-only access to the
requirements model through spec-editor's own MCP server — HTTP endpoint
first, stdio fallback, ``model access unavailable`` warning when neither
answers — together with the shared read-only tool allowlist
(:data:`~src.providers.mcp_access.READ_ONLY_TOOLS`) and the per-run
:class:`~src.providers.mcp_access.ToolCallBudget`.

:mod:`src.providers.coder_task` is the coder's side of that access: a
coding task names the model elements it implements, and
:func:`~src.providers.coder_task.read_task_elements` reads them (and their
acceptance criteria) through ``read_element`` before any code is touched —
reporting an unreadable id in the run result instead of coding from the
goal sentence alone.

:mod:`src.providers.role_llm` answers which model and which effort a role
calls at at all (``roles.<role>.llm`` in agents.yaml, overridden by
local.yaml — read through ``AgentRegistry.resolve_role_llm``), so no call
site picks a model of its own.

:mod:`src.providers.factory` is the core extension point for choosing the
provider of one call (COM-639). The account pool with its limits, the
attempt routing and the cost policy are a plugin's (the ``cycle`` plugin
fills the point); without one the factory builds the one configured
provider with its one account, no rotation and no cost accounting.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.tracing import implements

if TYPE_CHECKING:
    from src.agents.registry import AgentRegistry
    from src.providers.account import AccountIsolation
    from src.providers.base import LLMProvider
    from src.providers.coder_task import (
        CoderTask,
        CoderTaskContext,
        read_task_elements,
    )
    from src.providers.factory import (
        NoPoolAccountError,
        ProviderDecision,
        ProviderDecisionError,
        acquire_pool_account,
        build_claude_code_provider,
        build_provider_for_decision,
        build_provider_for_role,
        decide_provider,
        decide_provider_if_routed,
        forget_provider_decisions,
    )
    from src.providers.mcp_access import (
        DEFAULT_TOOL_CALL_LIMIT,
        READ_ONLY_TOOLS,
        TOOL_BUDGET_EXHAUSTED_MESSAGE,
        McpAccess,
        ToolCallBudget,
        build_mcp_access,
    )
    from src.providers.reset_at import DEFAULT_BACKOFF, ResetAt, resolve_reset_at
    from src.providers.role_llm import (
        DEFAULT_PROVIDER_SETTING,
        Effort,
        ResolvedRoleLLM,
        RoleLLM,
        RoleLLMConfig,
        RoleLLMConfigError,
        check_default_provider_configured,
        load_role_llm_config,
    )

# Lazy re-exports: importing any submodule (e.g. ``src.providers.base``) must
# not eagerly import sibling submodules like ``src.providers.factory`` while
# holding ``_ModuleLock('src.providers')``, which deadlocks when another thread
# imports ``src.providers.factory`` concurrently.
_LAZY_EXPORTS: dict[str, str] = {
    "AccountIsolation": "src.providers.account",
    "LLMProvider": "src.providers.base",
    "CoderTask": "src.providers.coder_task",
    "CoderTaskContext": "src.providers.coder_task",
    "read_task_elements": "src.providers.coder_task",
    "NoPoolAccountError": "src.providers.factory",
    "ProviderDecision": "src.providers.factory",
    "ProviderDecisionError": "src.providers.factory",
    "acquire_pool_account": "src.providers.factory",
    "build_claude_code_provider": "src.providers.factory",
    "build_provider_for_decision": "src.providers.factory",
    "build_provider_for_role": "src.providers.factory",
    "decide_provider": "src.providers.factory",
    "decide_provider_if_routed": "src.providers.factory",
    "forget_provider_decisions": "src.providers.factory",
    "DEFAULT_TOOL_CALL_LIMIT": "src.providers.mcp_access",
    "READ_ONLY_TOOLS": "src.providers.mcp_access",
    "TOOL_BUDGET_EXHAUSTED_MESSAGE": "src.providers.mcp_access",
    "McpAccess": "src.providers.mcp_access",
    "ToolCallBudget": "src.providers.mcp_access",
    "build_mcp_access": "src.providers.mcp_access",
    "DEFAULT_BACKOFF": "src.providers.reset_at",
    "ResetAt": "src.providers.reset_at",
    "resolve_reset_at": "src.providers.reset_at",
    "DEFAULT_PROVIDER_SETTING": "src.providers.role_llm",
    "Effort": "src.providers.role_llm",
    "ResolvedRoleLLM": "src.providers.role_llm",
    "RoleLLM": "src.providers.role_llm",
    "RoleLLMConfig": "src.providers.role_llm",
    "RoleLLMConfigError": "src.providers.role_llm",
    "check_default_provider_configured": "src.providers.role_llm",
    "load_role_llm_config": "src.providers.role_llm",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "DEFAULT_BACKOFF",
    "DEFAULT_PROVIDER_SETTING",
    "DEFAULT_TOOL_CALL_LIMIT",
    "READ_ONLY_TOOLS",
    "TOOL_BUDGET_EXHAUSTED_MESSAGE",
    "AccountIsolation",
    "Effort",
    "LLMProvider",
    "McpAccess",
    "NoPoolAccountError",
    "ProviderDecision",
    "ProviderDecisionError",
    "ResetAt",
    "ResolvedRoleLLM",
    "RoleLLM",
    "RoleLLMConfig",
    "RoleLLMConfigError",
    "ToolCallBudget",
    "acquire_pool_account",
    "build_claude_code_provider",
    "build_mcp_access",
    "build_provider_for_role",
    "build_provider_for_decision",
    "check_default_provider_configured",
    "create_provider_for_agent",
    "create_provider_for_role",
    "decide_provider",
    "decide_provider_if_routed",
    "forget_provider_decisions",
    "load_role_llm_config",
    "resolve_reset_at",
]


@implements("COM-194", "COM-2267")
def create_provider_for_agent(
    project_path: str | Path,
    agent_key: str,
    *,
    registry: AgentRegistry | None = None,
) -> LLMProvider:
    """Build the LLM provider for a registry agent.

    ``project_path`` is passed on to every provider built here — a
    ``claude-code`` role provider needs it to resolve MCP access at all
    (COM-162).

    The single provider factory decides registered roles before profile routes
    are built, so profile-bearing agents use the selected pool account too.




    Precedence (when the factory has no route):
      1. ``agent.llm_profile`` names a profile with a non-empty chain ->
         a :class:`~src.providers.profiles.ProfileProvider` wrapping one
         provider per chain route (built via
         ``src.config.settings.create_provider``). The health store
         (``<project_path>/.spec-editor/llm_health.sqlite``) is only
         attached when the profile's ``suspension.enabled`` is true —
         otherwise suspension bookkeeping is skipped and every route
         stays always-eligible.
      2. Else ``registry.resolve_llm(agent_key)`` returns a route (either
         a profile with an empty/missing chain falls through, or the
         agent has a direct ``llm:`` route) -> a single plain provider
         for that route.
      3. Else (unknown agent, or an agent with neither) -> today's
         ``src.agents.tools._get_provider_for_project`` behavior, so
         nothing regresses for agents/projects that don't use the v2
         registry's LLM configuration at all.
    """
    from src.agents.registry import AgentRegistry, LLMRoute
    from src.config.settings import AgentConfig
    from src.config.settings import create_provider as _create_provider_from_config
    from src.providers.factory import build_provider_for_role
    from src.providers.health import LLMHealthStore
    from src.providers.profiles import ProfileProvider

    reg = registry or AgentRegistry.load(project_path)
    agent = reg.get_agent(agent_key)
    if agent is not None:
        routed = build_provider_for_role(project_path, agent.role)
        if routed is not None:
            return routed

    def _route_to_config(route: LLMRoute, role: str) -> AgentConfig:
        return AgentConfig(
            provider=route.provider,
            model=route.model,
            temperature=route.temperature if route.temperature is not None else 0.7,
            max_tokens=route.max_tokens if route.max_tokens is not None else 4096,
            role=role,
        )

    if agent is not None and agent.llm_profile:
        profile = reg.llm_profile(agent.llm_profile)
        if profile is not None and profile.chain:
            routes: list[tuple[LLMRoute, LLMProvider]] = [
                (
                    route,
                    _create_provider_from_config(
                        _route_to_config(route, agent.role),
                        project_path=project_path,
                    ),
                )
                for route in profile.chain
            ]
            store: LLMHealthStore | None = None
            if profile.suspension.enabled:
                health_path = Path(project_path) / ".spec-editor" / "llm_health.sqlite"
                store = LLMHealthStore(health_path)
            return ProfileProvider(
                name=agent.llm_profile,
                routes=routes,
                policy=profile.suspension,
                store=store,
                project_path=project_path,
            )

    route = reg.resolve_llm(agent_key)
    if route is not None:
        role = agent.role if agent is not None else ""
        return _create_provider_from_config(
            _route_to_config(route, role), project_path=project_path
        )

    from src.agents.tools import _get_provider_for_project

    return _get_provider_for_project(str(project_path))


@implements("COM-194")
def create_provider_for_role(
    project_path: str | Path,
    role: str,
    *,
    registry: AgentRegistry | None = None,
    **decision: Any,
) -> LLMProvider:
    """Build the LLM provider for ``role`` — the factory's decision first.

    ``decision`` (``attempt``, ``risk``, ...) goes to the factory's decision unchanged.

    A project with an ``llm.models`` registry is routed by the provider
    factory and by nothing else (:func:`
    ~src.providers.factory.build_provider_for_role`, COM-194): ``provider``,
    ``model``, ``effort`` and ``account_id`` come from
    ``roles.<role>.llm`` read through that registry, not from the agent's own
    ``llm:`` block of ``agents.yaml`` and not from ``local.yaml: llm:``. A
    role the registry cannot route is refused there (no record, no such
    effort level, no account available) rather than built on some other
    model.

    Only a project with no registry at all reaches the registry-agent path
    below: ``agents.yaml``'s own route for the first agent with that role
    (:func:`create_provider_for_agent`), else
    ``_get_provider_for_project``. Which route a built-in default agent
    carries is decided by the registry loader: outside a v2 ``agents.yaml``
    it carries none, so the owner's general setting is what role-based
    helper calls (formulation, dialogues, reviews) end up using.


    """
    from src.agents.registry import AgentRegistry
    from src.providers.factory import build_provider_for_role

    routed = build_provider_for_role(project_path, role, **decision)
    if routed is not None:
        return routed

    reg = registry or AgentRegistry.load(project_path)
    from src.providers.model_registry import REGISTRY_FILE

    if (Path(project_path) / REGISTRY_FILE).is_file():
        from src.config.settings import AgentConfig, create_provider

        resolved = reg.resolve_role_llm(role)
        return create_provider(
            AgentConfig(
                provider=resolved.provider, model=resolved.provider_model, role=role
            ),
            project_path=Path(project_path),
        )
    for agent in reg.list_agents():
        if agent.role == role:
            return create_provider_for_agent(project_path, agent.key, registry=reg)

    from src.agents.tools import _get_provider_for_project

    return _get_provider_for_project(str(project_path))
