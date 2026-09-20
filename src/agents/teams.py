"""Team and agent registry facade for the VSCode Agents tree.

This module used to hold hardcoded ``TEAMS``/``AGENTS`` definitions. It is
now a thin facade over :mod:`src.agents.registry`, which reads a
data-driven ``agents.yaml`` (v2 schema — teams, agents, LLM profiles,
budgets, memory/delegation policy, gates) and falls back to the very same
hardcoded defaults when no project ``agents.yaml`` is given, or when it is
absent/legacy. See ``data/agents.example.yaml`` for the v2 schema.

Every public function here keeps its historical signature and dict shape
for backward compatibility with existing callers (``src/mcp/system_tools.py``
in particular, whose output feeds the VS Code "Agents" tree). An optional
trailing ``project_path`` parameter was added to ``list_teams``,
``list_agents`` and ``get_agent`` (they did not take one before) — when
omitted, behavior is identical to before (hardcoded defaults only).

Every agent carries metadata used by the Agents tree and the
Settings/Chat panels:
  - role:   backend queue role (analyst-manager, coding, devops, ...)
  - skills: skill names loaded from skills.yaml / data/skills/*.yaml
  - aspects: aspects the agent focuses on (hardcoded; methodology's
    ``skills:`` list is currently flat and does not map skills→aspects)
  - system_prompt: resolved lazily via :func:`get_agent_details`
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from src.agents.registry import (
    ALL_ASPECTS,
    DEFAULT_AGENTS,
    DEFAULT_TEAMS,
    AgentRegistry,
    AgentSpec,
)
from src.agents.registry import load_prompt_templates as _load_prompt_templates
from src.agents.registry import load_skill_prompts as _load_skill_prompts
from src.agents.registry import read_usage as _read_usage

__all__ = [
    "ALL_ASPECTS",
    "TEAMS",
    "AGENTS",
    "list_teams",
    "list_agents",
    "get_agent",
    "get_agent_details",
]

# ──────────────────────────────────────────────────────────────────
# Backward-compatible module-level constants.
#
# Built from the registry's hardcoded defaults (src/agents/registry.py:
# DEFAULT_TEAMS / DEFAULT_AGENTS) — deep-copied so nothing here shares
# mutable state with the registry module.
# ──────────────────────────────────────────────────────────────────

TEAMS: list[dict[str, Any]] = copy.deepcopy(DEFAULT_TEAMS)
AGENTS: dict[str, dict[str, Any]] = copy.deepcopy(DEFAULT_AGENTS)

# The registry used when no (or an empty) project_path is supplied —
# identical in content to the pre-refactor hardcoded TEAMS/AGENTS.
_DEFAULT_REGISTRY = AgentRegistry.from_dict({})


def _registry_for(project_path: str | Path = "") -> AgentRegistry:
    """Return the registry for a project, or the hardcoded-default registry.

    When ``project_path`` is falsy, or the project's agents.yaml fails to
    load/validate, falls back to the default registry so these query
    functions never raise.
    """
    if not project_path:
        return _DEFAULT_REGISTRY
    try:
        return AgentRegistry.load(project_path)
    except Exception:
        return _DEFAULT_REGISTRY


def _agent_flat_dict(agent: AgentSpec) -> dict[str, Any]:
    """Flatten an AgentSpec back into the legacy dict shape.

    Legacy shape: name, team, role, skills, aspects, description,
    system_prompt_source (+ key/team_name added by callers below). Any
    other keys captured in ``agent.extra`` are also included so nothing
    is lost.
    """
    entry: dict[str, Any] = {
        "name": agent.name,
        "team": agent.team,
        "role": agent.role,
        "skills": list(agent.skills),
        "aspects": list(agent.aspects),
    }
    extra = agent.extra or {}
    entry["description"] = extra.get("description", "")
    entry["system_prompt_source"] = extra.get("system_prompt_source", "")
    for k, v in extra.items():
        if k not in ("description", "system_prompt_source"):
            entry[k] = v
    return entry


# ──────────────────────────────────────────────────────────────────
# Query helpers
# ──────────────────────────────────────────────────────────────────

def list_teams(project_path: str | Path = "") -> list[dict[str, Any]]:
    """Return teams with their agent keys resolved to agent dicts."""
    registry = _registry_for(project_path)
    result: list[dict[str, Any]] = []
    for team in registry.list_teams():
        agents: list[dict[str, Any]] = []
        for key in team.agents:
            agent = registry.get_agent(key)
            if agent is None:
                continue
            entry = _agent_flat_dict(agent)
            entry["key"] = key
            agents.append(entry)
        result.append({
            "key": team.key,
            "name": team.name,
            "description": team.description,
            "agents": agents,
        })
    return result


def list_agents(project_path: str | Path = "") -> list[dict[str, Any]]:
    """Return a flat list of all agents (with team info)."""
    registry = _registry_for(project_path)
    result: list[dict[str, Any]] = []
    for agent in registry.list_agents():
        entry = _agent_flat_dict(agent)
        entry["key"] = agent.key
        team = registry.get_team(agent.team) if agent.team else None
        entry["team_name"] = team.name if team else agent.team
        result.append(entry)
    return result


def get_agent(key: str, project_path: str | Path = "") -> dict[str, Any] | None:
    """Return a single agent dict (with team name) or None."""
    registry = _registry_for(project_path)
    agent = registry.get_agent(key)
    if agent is None:
        return None
    entry = _agent_flat_dict(agent)
    entry["key"] = agent.key
    team = registry.get_team(agent.team) if agent.team else None
    entry["team_name"] = team.name if team else agent.team
    return entry


# ──────────────────────────────────────────────────────────────────
# Detail resolvers (system prompt, skills, stats)
# ──────────────────────────────────────────────────────────────────
#
# _load_skill_prompts, _load_prompt_templates and _read_usage are
# implemented in src.agents.registry and re-exported here (unchanged
# names/signatures) so existing importers keep working.


def get_agent_details(key: str, project_path: str | Path = "") -> dict[str, Any] | None:
    """Return full agent details for the Settings panel.

    Includes: skills (with prompts), aspects, system prompt (resolved),
    and usage stats (from tasks/{role}/usage.json — empty if absent).
    """
    agent = get_agent(key, project_path)
    if agent is None:
        return None

    skills = list(agent.get("skills", []))
    prompt_map = _load_skill_prompts(project_path) if project_path else {}
    prompt_templates = _load_prompt_templates(project_path) if project_path else {}

    # Resolve system prompt
    system_prompt = ""
    source = agent.get("system_prompt_source", "")
    if source.startswith("skill:"):
        skill_name = source.split(":", 1)[1]
        system_prompt = prompt_map.get(skill_name, "")
    elif source.startswith("prompts:"):
        tmpl_key = source.split(":", 1)[1]
        system_prompt = prompt_templates.get(tmpl_key, "")

    # Usage stats (from task queue usage.json)
    stats = _read_usage(project_path, agent["role"]) if project_path else {}

    return {
        **agent,
        "skills": [
            {
                "name": s,
                "prompt": prompt_map.get(s, ""),
                "loaded": s in prompt_map,
            }
            for s in skills
        ],
        "system_prompt": system_prompt,
        "stats": {
            "tasks_done": stats.get("tasks_done", 0),
            "tokens_in": stats.get("tokens_in", 0),
            "tokens_out": stats.get("tokens_out", 0),
            "llm_calls": stats.get("llm_calls", 0),
            "started_at": stats.get("started_at"),
            "updated_at": stats.get("updated_at"),
        },
    }
