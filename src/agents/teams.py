"""Team and agent registry facade for the VSCode Agents tree.

This module used to hold hardcoded ``TEAMS``/``AGENTS`` definitions. It is
now a thin facade over :mod:`src.agents.registry`, which reads a
data-driven ``agents.yaml`` (v2 schema — teams, agents, LLM profiles,
budgets, memory/delegation policy, gates) and falls back to the very same
hardcoded defaults when the project configuration is absent or empty.
See ``data/agents.example.yaml`` for the v2 schema.

Queries without a ``project_path`` use the built-in defaults.

Every agent carries metadata used by the Agents tree and the
Settings/Chat panels:
  - role:   backend queue role (analysis-coordinator, coding, devops, ...)
  - skills: skill names loaded from the SKILL.md catalogs
    (data/skills/, <project>/skills/)
  - aspects: aspects the agent focuses on (hardcoded; methodology's
    ``skills:`` list is currently flat and does not map skills→aspects)
  - system_prompt: resolved lazily via :func:`get_agent_details`
  - composed/source_role/task: the composed-agent marker and its
    provenance (WID-035) — see :func:`_agent_flat_dict`.

Agents composed on demand (``agents.composed.yaml``, merged in by
:meth:`~src.agents.registry.AgentRegistry.load` when a ``project_path``
is given) are returned by every query function here alongside the
methodology's regular agents, marked ``composed: True``.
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
from src.tracing import implements

__all__ = [
    "ALL_ASPECTS",
    "TEAMS",
    "AGENTS",
    "list_teams",
    "list_agents",
    "get_agent",
    "get_agent_details",
    "composed_provenance",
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


def _is_composed(agent: AgentSpec) -> bool:
    """Whether `agent` came from ``agents.composed.yaml`` — the registry
    force-tags those ``source="composed"`` on load; the record's own
    ``composed`` marker is honored too.
    """
    return agent.source == "composed" or (agent.extra or {}).get("composed") is True


def _composed_task(extra: dict[str, Any]) -> dict[str, Any] | None:
    """The task a composed agent was assembled for, as ``{id, title}``.

    ``task_id``/``task_title`` are stamped onto the composed record when
    the team is applied; a record that only accumulated ``for_tasks``
    falls back to its first entry. ``None`` when nothing names a task.
    """
    for_tasks = list(extra.get("for_tasks") or [])
    task_id = extra.get("task_id") or (for_tasks[0] if for_tasks else None)
    task_title = extra.get("task_title") or None
    if not task_id and not task_title:
        return None
    return {"id": task_id, "title": task_title}


@implements("WID-035")
def composed_provenance(agent: AgentSpec) -> dict[str, Any]:
    """The composed-agent triple for `agent`, as plain JSON values.

    ``composed`` (bool), ``source_role`` (the role the agent was
    instantiated from) and ``task`` (``{id, title}`` of the task it was
    assembled for). A regular agent has ``composed: False`` and ``None``
    for the other two.

    Shared by this module's flat dicts (the VS Code Agents tree) and by
    ``registry_get`` (the web UI's Agents screen), so both tell the same
    story about where a composed agent came from.


    """
    extra = agent.extra or {}
    composed = _is_composed(agent)
    return {
        "composed": composed,
        "source_role": (
            (extra.get("source_role") or agent.role_ref or agent.role or None)
            if composed
            else None
        ),
        "task": _composed_task(extra) if composed else None,
    }


@implements("WID-035")
def _agent_flat_dict(agent: AgentSpec) -> dict[str, Any]:
    """Flatten an AgentSpec back into the legacy dict shape.

    Legacy shape: name, team, role, skills, aspects, description,
    system_prompt_source (+ key/team_name added by callers below). Any
    other keys captured in ``agent.extra`` are also included so nothing
    is lost.

    On top of that every entry carries the composed-agent triple, so one
    uniform tree can mark the composed ones and show where they came
    from: ``composed`` (bool), ``source_role`` (the role the agent was
    instantiated from) and ``task`` (``{id, title}`` of the task it was
    assembled for). A regular agent has ``composed: False`` and ``None``
    for the other two.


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

    entry.update(composed_provenance(agent))
    return entry


# ──────────────────────────────────────────────────────────────────
# Query helpers
# ──────────────────────────────────────────────────────────────────

#: Team the tree falls back to for a composed agent whose own team — and
#: whose composer's team — is unknown. Never written to any yaml file.
COMPOSED_TEAM_KEY = "composed"
COMPOSED_TEAM_NAME = "Composed"


def _composed_team(
    registry: AgentRegistry, agent: AgentSpec, by_key: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The already-built team dict a composed agent belongs under: its own
    ``team`` when it declares one, else the team of the agent that
    composed it (``extra["composed_for"]``). ``None`` when neither is a
    known team — the caller groups those separately.
    """
    candidates = [agent.team or ""]
    parent_key = (agent.extra or {}).get("composed_for") or ""
    parent = registry.get_agent(parent_key) if parent_key else None
    if parent is not None:
        candidates.append(parent.team or "")
    for key in candidates:
        if key in by_key:
            return by_key[key]
    return None


@implements("WID-035")
def list_teams(project_path: str | Path = "") -> list[dict[str, Any]]:
    """Return teams with their agent keys resolved to agent dicts.

    Composed agents (``agents.composed.yaml``) are usually declared by no
    team at all — they are appended here so the Agents tree shows them
    alongside the methodology's regular agents: under their own team when
    they declare one, else under the team of the agent that composed
    them, else under a synthetic "Composed" team.


    """
    registry = _registry_for(project_path)
    result: list[dict[str, Any]] = []
    listed: set[str] = set()
    for team in registry.list_teams():
        agents: list[dict[str, Any]] = []
        for key in team.agents:
            agent = registry.get_agent(key)
            if agent is None:
                continue
            entry = _agent_flat_dict(agent)
            entry["key"] = key
            agents.append(entry)
            listed.add(key)
        result.append(
            {
                "key": team.key,
                "name": team.name,
                "description": team.description,
                "agents": agents,
            }
        )

    by_key = {team["key"]: team for team in result}
    for agent in registry.list_agents():
        if agent.key in listed or not _is_composed(agent):
            continue
        entry = _agent_flat_dict(agent)
        entry["key"] = agent.key
        composed = _composed_team(registry, agent, by_key)
        if composed is None:
            composed = by_key.get(COMPOSED_TEAM_KEY)
        if composed is None:
            composed = {
                "key": COMPOSED_TEAM_KEY,
                "name": COMPOSED_TEAM_NAME,
                "description": "Agents composed on demand for a task.",
                "agents": [],
            }
            by_key[COMPOSED_TEAM_KEY] = composed
            result.append(composed)
        composed["agents"].append(entry)
    return result


@implements("WID-035")
def list_agents(project_path: str | Path = "") -> list[dict[str, Any]]:
    """Return a flat list of all agents (with team info).

    Includes composed agents — the registry merges ``agents.composed.yaml``
    into its agent map at load time, and each entry says so via
    ``composed``/``source_role``/``task``.


    """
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
    source_skill = agent.get("system_prompt_source", "")
    wanted = skills + (
        [source_skill.split(":", 1)[1]] if source_skill.startswith("skill:") else []
    )
    prompt_map = _load_skill_prompts(project_path, wanted) if project_path else {}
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
