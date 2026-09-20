"""LLM provider abstraction.

``create_provider_for_agent``/``create_provider_for_role`` are the
registry-aware entry points for building an LLM provider for a given
agent (or the first agent with a given role): they resolve the agent's
``llm_profile`` (if any) into a :class:`~src.providers.profiles.ProfileProvider`
with automatic suspension/fallback across its route chain, fall back to a
single plain provider for an agent with only a direct ``llm:`` route, and
otherwise preserve today's ``_get_provider_for_project`` behavior
(``src/agents/tools.py``) so existing callers keep working unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from src.providers.base import LLMProvider

if TYPE_CHECKING:
    from src.agents.registry import AgentRegistry


def create_provider_for_agent(
    project_path: str | Path,
    agent_key: str,
    *,
    registry: AgentRegistry | None = None,
) -> LLMProvider:
    """Build the LLM provider for a registry agent.

    Precedence:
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
    from src.providers.health import LLMHealthStore
    from src.providers.profiles import ProfileProvider

    reg = registry or AgentRegistry.load(project_path)
    agent = reg.get_agent(agent_key)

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
                    _create_provider_from_config(_route_to_config(route, agent.role)),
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
        return _create_provider_from_config(_route_to_config(route, role))

    from src.agents.tools import _get_provider_for_project

    return _get_provider_for_project(str(project_path))


def create_provider_for_role(
    project_path: str | Path,
    role: str,
    *,
    registry: AgentRegistry | None = None,
) -> LLMProvider:
    """Build the LLM provider for the first registry agent with ``role``.

    Falls back to ``_get_provider_for_project`` (same as
    :func:`create_provider_for_agent`'s last resort) when no agent has
    that role.
    """
    from src.agents.registry import AgentRegistry

    reg = registry or AgentRegistry.load(project_path)
    for agent in reg.list_agents():
        if agent.role == role:
            return create_provider_for_agent(project_path, agent.key, registry=reg)

    from src.agents.tools import _get_provider_for_project

    return _get_provider_for_project(str(project_path))
