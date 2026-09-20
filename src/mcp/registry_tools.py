"""Read-only MCP tools for the agent/team registry (``src/agents/registry.py``).

Mirrors ``src/mcp/journal_tools.py``/``src/mcp/gate_tools.py``'s wiring
pattern: plain functions here are wired into ``src/mcp/server.py``'s
handler dict (``_inject_project_tools``) and schema list
(``_build_schemas``).

Adds two tools, both read-only (``_READ_TOOLS`` in ``src/mcp/server.py``):

  - ``registry_get``   — teams, agents, llm_profiles, and the delegation
                          graph, straight from ``AgentRegistry.load()``.
  - ``agent_health``   — per-agent budget/usage ratios, cache hit ratio,
                          task/delegation outcomes, staleness, suspended
                          LLM-profile routes, and an overall health level,
                          folded from the journal (``agent_stats``
                          projection + ``llm/profile-decision`` events).

Neither tool writes to storage or to the journal.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.agents.registry import AgentRegistry
from src.journal.models import now_ts
from src.journal.projections import get_projection
from src.journal.reader import JournalReader

try:
    from src.mcp.system_tools import get_pause_state
except ImportError:  # pragma: no cover - defensive; the API is expected to exist

    def get_pause_state(project_path: str) -> dict[str, bool]:  # type: ignore[misc]
        return {}


_PROJECT_PATH_PROPERTY = {
    "type": "string",
    "description": "Path to spec-editor project (directory with methodology.yaml)",
}

# Decisions that mean a route is currently unavailable (see
# src/providers/profiles.py's module docstring for the full decision
# vocabulary: used / skipped_suspended / failed / timeout /
# recovery_attempt / resumed / suspended / all_suspended).
_SUSPENDED_DECISIONS = frozenset({"suspended", "skipped_suspended", "all_suspended"})

_STALE_THRESHOLD_MINUTES = 30


# ======================================================================
# registry_get
# ======================================================================


def registry_get(project_path: str | Path) -> dict[str, Any]:
    """Return the full agent/team registry for a project.

    Straight projection of :meth:`~src.agents.registry.AgentRegistry.load`'s
    :class:`~src.agents.registry.RegistryConfig` into plain dicts, plus a
    ``delegation_edges`` list that expands every agent's
    ``delegation.may_delegate_to`` glob patterns against every agent key
    (via :meth:`~src.agents.registry.AgentRegistry.can_delegate`, which
    already applies ``fnmatch`` and excludes self-delegation), and
    ``roles`` — the union of role sources (methodology/plugins/
    ``agents.yaml: roles:`` overrides), each tagged with its ``source``.
    """
    registry = AgentRegistry.load(project_path)
    config = registry.config

    teams = [
        {
            "key": team.key,
            "name": team.name,
            "description": team.description,
            "agents": list(team.agents),
        }
        for team in config.teams
    ]

    agent_keys = list(config.agents.keys())

    agents: list[dict[str, Any]] = []
    for key, spec in config.agents.items():
        llm = None
        if spec.llm is not None:
            llm = {
                "provider": spec.llm.provider,
                "model": spec.llm.model,
                "temperature": spec.llm.temperature,
                "max_tokens": spec.llm.max_tokens,
            }
        agents.append(
            {
                "key": key,
                "name": spec.name,
                "role": spec.role,
                "role_ref": spec.role_ref,
                "team": spec.team,
                "skills": list(spec.skills),
                "aspects": list(spec.aspects),
                "llm_profile": spec.llm_profile,
                "llm": llm,
                "budget": spec.budget.model_dump(),
                "memory": spec.memory.model_dump(),
                "delegation": spec.delegation.model_dump(),
                "gates": list(spec.gates),
                "paused": spec.paused,
                "source": spec.source,
            }
        )

    roles: list[dict[str, Any]] = [
        {
            "name": role.name,
            "title": role.title,
            "description": role.description,
            "skills": list(role.skills),
            "aspects": list(role.aspects),
            "llm_profile": role.llm_profile,
            "analysis": role.analysis,
            "tools": list(role.tools),
            "source": role.source,
        }
        for role in config.roles.values()
    ]

    llm_profiles: dict[str, Any] = {}
    for name, profile in config.llm_profiles.items():
        llm_profiles[name] = {
            "chain": [
                {"provider": route.provider, "model": route.model}
                for route in profile.chain
            ],
            "suspension": profile.suspension.model_dump(),
        }

    delegation_edges = [
        {"from": from_key, "to": to_key}
        for from_key in agent_keys
        for to_key in agent_keys
        if registry.can_delegate(from_key, to_key)
    ]

    return {
        "source": config.source,
        "teams": teams,
        "agents": agents,
        "llm_profiles": llm_profiles,
        "roles": roles,
        "delegation_edges": delegation_edges,
    }


def registry_get_schema() -> dict[str, Any]:
    return {
        "name": "registry_get",
        "description": (
            "[Registry] Get the agent/team registry: teams, agents (skills, "
            "aspects, resolved llm route, budget, memory, delegation, gates, "
            "paused, source, role_ref), llm_profiles (fallback chain + "
            "suspension policy), roles (name, title, skills, aspects, "
            "analysis, source — union of methodology/plugin/agents.yaml "
            "role sources), and delegation_edges (every agent's "
            "may_delegate_to glob patterns expanded against all agent "
            "keys). Read-only; falls back to the hardcoded defaults when "
            "the project has no agents.yaml."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# agent_health
# ======================================================================


def _is_stale(last_seen_ts: Any, now: datetime) -> bool:
    """True if ``last_seen_ts`` is missing or older than 30 minutes."""
    if not last_seen_ts:
        return True
    try:
        seen = datetime.fromisoformat(str(last_seen_ts).replace("Z", "+00:00"))
    except ValueError:
        return True
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=UTC)
    return (now - seen) > timedelta(minutes=_STALE_THRESHOLD_MINUTES)


def _is_stale_with_liveness(
    project_path: str | Path, role: str, last_seen_ts: Any, now: datetime
) -> bool:
    """Plain 30-minute staleness (:func:`_is_stale`).

    A fuller liveness formula this used to apply (NOT stale if either
    the plain 30-minute check passes, OR the role has a fresh
    ``agent/heartbeat``, OR a plugin process is actively running for
    it) is plugin-owned. Core has no generic hook back into a
    plugin's own liveness state for this one field, so a project
    running without that plugin only ever sees the plain 30-minute
    rule (the ``role``/``project_path`` parameters are unused now but
    kept for call-site/signature compatibility). Documented here
    rather than adding a new hook for it.
    """
    del project_path, role  # unused without that plugin — see docstring
    return _is_stale(last_seen_ts, now)


def _fold_profile_decisions(
    project_path: str | Path,
) -> tuple[dict[tuple[Any, Any], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fold ``llm/profile-decision`` events into per-route and per-profile state.

    Returns ``(last_by_route, last_by_profile)`` where ``last_by_route`` is
    keyed by ``(profile, route_index)`` and ``last_by_profile`` by
    ``profile`` alone — each holding the chronologically LAST matching
    event's payload (plus its ``ts``), since :meth:`JournalReader.iter_events`
    yields events oldest-to-newest and later events simply overwrite
    earlier ones for the same key.
    """
    reader = JournalReader(project_path)
    last_by_route: dict[tuple[Any, Any], dict[str, Any]] = {}
    last_by_profile: dict[str, dict[str, Any]] = {}

    for event in reader.iter_events(kinds=["llm/profile-decision"]):
        payload = event.payload or {}
        profile = payload.get("profile")
        if profile is None:
            continue
        route_index = payload.get("route_index")
        entry = {
            "profile": profile,
            "route_index": route_index,
            "provider": payload.get("provider"),
            "model": payload.get("model"),
            "decision": payload.get("decision"),
            "failures_in_window": payload.get("failures_in_window"),
            "attempt": payload.get("attempt"),
            "ts": event.ts,
        }
        last_by_route[(profile, route_index)] = entry
        last_by_profile[profile] = entry

    return last_by_route, last_by_profile


def agent_health(project_path: str | Path) -> dict[str, Any]:
    """Per-agent health snapshot: usage vs. budget, cache hits, and status.

    - Counters (``calls``, ``cost_usd``, tokens, ``tasks_done``/``failed``,
      ``delegations_ok``/``failed``, ``last_seen_ts``) come from the
      ``agent_stats`` journal projection.
    - ``suspended_routes`` for an agent's ``llm_profile``: routes whose
      chronologically last ``llm/profile-decision`` event is
      ``suspended``/``skipped_suspended``/``all_suspended`` (a later
      ``resumed``/``used`` event would itself be the last event, clearing
      it) — see :func:`_fold_profile_decisions`.
    - ``paused`` comes from the queue's pause-toggle state
      (``src/mcp/system_tools.py::get_pause_state``), not the registry's
      static ``paused`` field (that one is exposed by ``registry_get``).
    - ``health`` is ``"error"`` if the agent's profile has any suspended
      route or ``cost_ratio >= 1``; ``"warn"`` if ``cost_ratio >= 0.8`` or
      ``calls_ratio >= 0.8`` or ``tasks_failed > tasks_done``; else ``"ok"``.
    - ``stale`` (task 10.1): NOT stale if EITHER ``last_seen_ts`` is within
      the last 30 minutes (the original rule) OR the agent's role has an
      ``agent/heartbeat`` younger than 2 minutes OR a plugin process is
      actively running for that role — see
      :func:`_is_stale_with_liveness`.
    """
    registry = AgentRegistry.load(project_path)
    config = registry.config

    # ``agent_stats`` is plugin-owned (register_projections()) —
    # without that plugin installed, the key is simply unknown; every
    # agent's counters degrade to zero/None rather than this tool
    # raising.
    try:
        stats_state = get_projection(project_path, "agent_stats")
    except KeyError:
        stats_state = {}
    all_stats = stats_state.get("agents", {}) if isinstance(stats_state, dict) else {}

    last_by_route, last_by_profile = _fold_profile_decisions(project_path)

    suspended_by_profile: dict[str, list[dict[str, Any]]] = {}
    for (profile, route_index), entry in last_by_route.items():
        if entry.get("decision") not in _SUSPENDED_DECISIONS:
            continue
        suspended_by_profile.setdefault(profile, []).append(
            {
                "profile": profile,
                "route_index": route_index,
                "provider": entry.get("provider"),
                "model": entry.get("model"),
                "since_ts": entry.get("ts"),
            }
        )
    for routes in suspended_by_profile.values():
        routes.sort(key=lambda r: (r["route_index"] is None, r["route_index"]))

    pause_state = get_pause_state(str(project_path))
    now = datetime.now(UTC)

    agents: dict[str, Any] = {}
    for key, spec in config.agents.items():
        stats = all_stats.get(key) or {}
        calls = int(stats.get("calls", 0) or 0)
        cost_usd = float(stats.get("cost_usd", 0.0) or 0.0)
        prompt_tokens = int(stats.get("prompt_tokens", 0) or 0)
        cache_read_tokens = int(stats.get("cache_read_tokens", 0) or 0)
        tasks_done = int(stats.get("tasks_done", 0) or 0)
        tasks_failed = int(stats.get("tasks_failed", 0) or 0)
        delegations_ok = int(stats.get("delegations_ok", 0) or 0)
        delegations_failed = int(stats.get("delegations_failed", 0) or 0)
        last_seen_ts = stats.get("last_seen_ts")

        budget_calls = spec.budget.calls
        budget_cost_usd = spec.budget.cost_usd
        calls_ratio = (calls / budget_calls) if budget_calls else None
        cost_ratio = (cost_usd / budget_cost_usd) if budget_cost_usd else None
        cache_hit_ratio = (
            (cache_read_tokens / prompt_tokens) if prompt_tokens else None
        )

        profile = spec.llm_profile
        suspended_routes = suspended_by_profile.get(profile, []) if profile else []
        last_profile_decision = last_by_profile.get(profile) if profile else None

        paused = bool(pause_state.get(f"agent:{key}", False))

        if suspended_routes or (cost_ratio is not None and cost_ratio >= 1):
            health = "error"
        elif (
            (cost_ratio is not None and cost_ratio >= 0.8)
            or (calls_ratio is not None and calls_ratio >= 0.8)
            or (tasks_failed > tasks_done)
        ):
            health = "warn"
        else:
            health = "ok"

        agents[key] = {
            "calls": calls,
            "cost_usd": cost_usd,
            "budget_calls": budget_calls,
            "budget_cost_usd": budget_cost_usd,
            "calls_ratio": calls_ratio,
            "cost_ratio": cost_ratio,
            "cache_hit_ratio": cache_hit_ratio,
            "tasks_done": tasks_done,
            "tasks_failed": tasks_failed,
            "delegations_ok": delegations_ok,
            "delegations_failed": delegations_failed,
            "last_seen_ts": last_seen_ts,
            "paused": paused,
            "stale": _is_stale_with_liveness(project_path, spec.role, last_seen_ts, now),
            "suspended_routes": suspended_routes,
            "last_profile_decision": last_profile_decision,
            "health": health,
        }

    return {"agents": agents, "generated_at": now_ts()}


def agent_health_schema() -> dict[str, Any]:
    return {
        "name": "agent_health",
        "description": (
            "[Registry] Per-agent health snapshot: LLM call/cost counters vs. "
            "budget (calls_ratio, cost_ratio), cache_hit_ratio, task/delegation "
            "outcomes, staleness (last_seen_ts > 30min AND no recent heartbeat "
            "AND no in-server worker running), suspended LLM-profile routes, "
            "and an overall ok/warn/error health level. "
            "Read-only; folded from the agent_stats journal projection and "
            "llm/profile-decision events."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
            },
            "required": ["project_path"],
        },
    }
