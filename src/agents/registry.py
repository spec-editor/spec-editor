"""Data-driven agent/team registry.

Reads a v2 ``agents.yaml`` (teams, agents, LLM profiles, budgets, memory and
delegation policy, gates) when the project provides one in that shape, and
falls back to today's hardcoded defaults (previously hardcoded directly in
``src/agents/teams.py``) when the file is absent or uses the legacy (v1)
schema — ``agents.agent_1/agent_2/orchestrator`` with provider/model/
temperature/max_tokens.

See ``data/agents.example.yaml`` for a fully documented v2 example.

``src/agents/teams.py`` is a thin facade over this module kept for backward
compatibility (identical function signatures / dict shapes for existing
callers such as ``src/mcp/system_tools.py``).
"""

from __future__ import annotations

import fnmatch
import json
import logging
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from src.hooks import get_plugins

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────
# Methodology aspects (order matches methodology.yaml)
# ──────────────────────────────────────────────────────────────────

ALL_ASPECTS: list[str] = [
    "sources",
    "modules",
    "user_scenarios",
    "user_interface",
    "data_entities",
    "non_functional",
    "implementation",
    "metrics",
]

# ──────────────────────────────────────────────────────────────────
# Legacy (v1) agents.yaml key -> default agent key mapping
#
# Legacy schema (see ``agents.yaml`` at repo root and
# ``src/config/settings.py::AgentsConfig``) only knows three agent slots:
# ``agent_1``, ``agent_2`` and ``orchestrator``, each with
# provider/model/temperature/max_tokens. We map those onto the hardcoded
# default agents whose ``role`` matches the same slot:
#   agent_1      -> analytic-1   (role "agent-1",  primary analyst)
#   agent_2      -> analytic-2   (role "agent-2",  cross-aspect linker)
#   orchestrator -> product-mgr  (role "analyst-manager", coordinates
#                                 analysts — the closest default equivalent
#                                 of the legacy "orchestrator" slot)
# ──────────────────────────────────────────────────────────────────

LEGACY_KEY_MAP: dict[str, str] = {
    "agent_1": "analytic-1",
    "agent_2": "analytic-2",
    "orchestrator": "product-mgr",
}


# ──────────────────────────────────────────────────────────────────
# Hardcoded defaults (copied verbatim from the former teams.py TEAMS/AGENTS)
# ──────────────────────────────────────────────────────────────────

DEFAULT_TEAMS: list[dict[str, Any]] = [
    {
        "key": "product",
        "name": "Product Team",
        "description": "Requirements analysis and specification creation.",
        "agents": ["product-mgr", "analytic-1", "analytic-2"],
    },
    {
        "key": "project",
        "name": "Project Team",
        "description": "Implementation, testing, and delivery.",
        "agents": ["project-mgr", "coder", "qa", "devops"],
    },
    {
        "key": "vscode",
        "name": "VSCode",
        "description": "Editor-integrated agents capturing requirements from chat.",
        "agents": ["vscode-copilot"],
    },
]

DEFAULT_AGENTS: dict[str, dict[str, Any]] = {
    # ── Product Team ──
    "product-mgr": {
        "name": "Product Mgr",
        "team": "product",
        "role": "analyst-manager",
        "skills": [],
        "aspects": ALL_ASPECTS,
        "description": "Coordinates analysts and reviews confirmed bugs against the spec.",
        "system_prompt_source": "",
    },
    "analytic-1": {
        "name": "Analytic 1",
        "team": "product",
        "role": "agent-1",
        "skills": ["system_analyst"],
        "aspects": ["sources", "modules", "user_scenarios", "user_interface",
                    "data_entities", "non_functional"],
        "description": "Primary analyst — creates specification elements from sources.",
        "system_prompt_source": "prompts:spec_agent",
    },
    "analytic-2": {
        "name": "Analytic 2",
        "team": "product",
        "role": "agent-2",
        "skills": ["cross_aspect_agent"],
        "aspects": ALL_ASPECTS,
        "description": "Cross-aspect linker — creates relationships between elements.",
        "system_prompt_source": "prompts:cross_aspect_agent",
    },
    # ── Project Team ──
    "project-mgr": {
        "name": "Project Mgr",
        "team": "project",
        "role": "project-manager",
        "skills": ["project_manager"],
        "aspects": ALL_ASPECTS,
        "description": "Coordinates the feedback loop: collect → analyse → ingest → update → code.",
        "system_prompt_source": "skill:project_manager",
    },
    "coder": {
        "name": "Coder",
        "team": "project",
        "role": "coding",
        "skills": ["coding_agent"],
        "aspects": ["implementation"],
        "description": "Implements requirements and fixes bugs.",
        "system_prompt_source": "skill:coding_agent",
    },
    "qa": {
        "name": "QA",
        "team": "project",
        "role": "tester",
        "skills": [],
        "aspects": ["implementation", "user_scenarios"],
        "description": "Tests implementation against requirements.",
        "system_prompt_source": "role:tester",
    },
    "devops": {
        "name": "DevOps",
        "team": "project",
        "role": "devops",
        "skills": ["devops"],
        "aspects": ["implementation", "non_functional"],
        "description": "Builds and deploys artifacts; diagnoses build errors.",
        "system_prompt_source": "skill:devops",
    },
    # ── VSCode Team ──
    "vscode-copilot": {
        "name": "VSCode",
        "team": "vscode",
        "role": "vscode-copilot",
        "skills": [],
        "aspects": ["sources"],
        "description": "Listens to Copilot chat and auto-captures requirements.",
        "system_prompt_source": "extension:chat-watcher",
    },
}


# ──────────────────────────────────────────────────────────────────
# Pydantic models
# ──────────────────────────────────────────────────────────────────


class LLMRoute(BaseModel):
    """A single provider/model route in an LLM profile's fallback chain."""

    provider: str
    model: str
    temperature: float | None = None
    max_tokens: int | None = None
    price: dict[str, float | None] | None = Field(
        default=None,
        description=(
            "Optional per-route cost-estimation override: "
            "{input_per_m, output_per_m, cache_read_per_m?}. Takes "
            "precedence over data/llm_prices.yaml and local.yaml's "
            "llm_prices: — see src.providers.pricing.PriceTable.load. Kept "
            "as a plain dict (not ModelPrice) to avoid a registry -> "
            "providers.pricing import for what is otherwise just schema."
        ),
    )


class SuspensionPolicy(BaseModel):
    """Failure-driven suspension policy for an LLM profile."""

    enabled: bool = False
    failures: int = 3
    window_s: int = 300
    suspend_s: int = 300
    first_output_s: int = 30


class LLMProfile(BaseModel):
    """A named LLM profile: an ordered fallback chain plus suspension policy."""

    name: str
    chain: list[LLMRoute] = Field(default_factory=list)
    suspension: SuspensionPolicy = Field(default_factory=SuspensionPolicy)


class Budget(BaseModel):
    """Per-agent resource budget (all optional / unlimited when None)."""

    calls: int | None = None
    cost_usd: float | None = None
    time_min: int | None = None


class MemoryPolicy(BaseModel):
    """Per-agent memory access policy."""

    personal: bool = True
    customer: Literal["none", "read", "write"] = "read"
    episodic: bool = True


class DelegationPolicy(BaseModel):
    """Per-agent delegation policy.

    ``may_delegate_to`` entries are ``fnmatch`` glob patterns matched
    against agent keys (e.g. ``"qa-*"``, ``"coder-1"``).
    """

    may_delegate_to: list[str] = Field(default_factory=list)
    max_depth: int = 1
    max_children: int = 2


class RoleSpec(BaseModel):
    """A role, as seen by the registry: mirrors
    ``src.config.methodology.RoleDef`` plus a ``source`` marker recording
    where it came from (see :func:`_build_roles`'s union-of-sources
    loading order — methodology < plugins < ``agents.yaml: roles:``, each
    later source overriding an earlier one on a name collision).
    """

    name: str
    title: str
    description: str = ""
    skills: list[str] = Field(default_factory=list)
    aspects: list[str] = Field(default_factory=list)
    llm_profile: str | None = None
    analysis: bool = False
    tools: list[str] = Field(default_factory=list)
    source: Literal["methodology", "plugin", "yaml"] = "yaml"


class AgentSpec(BaseModel):
    """Full specification for a single agent."""

    key: str
    name: str
    role: str = ""
    role_ref: str | None = Field(
        default=None,
        description=(
            "Name of the RoleSpec this agent was composed from/declares "
            "itself against — set explicitly via a v2 agent's `role_ref:`, "
            "auto-inferred when `role` matches a known role name, or set "
            "directly by `instantiate_role`."
        ),
    )
    team: str | None = None
    skills: list[str] = Field(default_factory=list)
    aspects: list[str] = Field(default_factory=list)
    llm_profile: str | None = None
    llm: LLMRoute | None = None  # legacy / direct per-agent LLM settings
    budget: Budget = Field(default_factory=Budget)
    memory: MemoryPolicy = Field(default_factory=MemoryPolicy)
    delegation: DelegationPolicy = Field(default_factory=DelegationPolicy)
    gates: list[str] = Field(default_factory=list)
    paused: bool = False
    source: Literal["yaml", "default", "composed"] = "yaml"
    extra: dict[str, Any] = Field(default_factory=dict)


class TeamSpec(BaseModel):
    """A team: a named, ordered group of agent keys."""

    key: str
    name: str
    description: str = ""
    agents: list[str] = Field(default_factory=list)


class RegistryConfig(BaseModel):
    """Fully parsed/validated agent+team registry configuration."""

    version: int = 1
    teams: list[TeamSpec] = Field(default_factory=list)
    agents: dict[str, AgentSpec] = Field(default_factory=dict)
    llm_profiles: dict[str, LLMProfile] = Field(default_factory=dict)
    roles: dict[str, RoleSpec] = Field(default_factory=dict)
    max_rounds: int = 20
    max_time_minutes: int = 30
    source: Literal["v2", "legacy", "default"] = "default"


# Fields of AgentSpec that are recognized per-agent keys; anything else in a
# raw agent dict (hardcoded default metadata or a v2 YAML mapping) is kept
# verbatim in ``AgentSpec.extra`` so nothing is lost.
_KNOWN_AGENT_FIELDS = {
    "name", "role", "role_ref", "team", "skills", "aspects", "llm_profile", "llm",
    "budget", "memory", "delegation", "gates", "paused",
}


def _build_agent_spec(
    key: str, raw: dict[str, Any], *, source: Literal["yaml", "default", "composed"] = "yaml"
) -> AgentSpec:
    """Build an :class:`AgentSpec` from a raw dict, preserving unknown keys."""
    if not isinstance(raw, dict):
        raw = {}
    known: dict[str, Any] = {k: v for k, v in raw.items() if k in _KNOWN_AGENT_FIELDS}
    extra: dict[str, Any] = {k: v for k, v in raw.items() if k not in _KNOWN_AGENT_FIELDS}
    known.setdefault("name", key)
    if isinstance(known.get("llm"), dict):
        known["llm"] = LLMRoute(**known["llm"])
    if isinstance(known.get("budget"), dict):
        known["budget"] = Budget(**known["budget"])
    if isinstance(known.get("memory"), dict):
        known["memory"] = MemoryPolicy(**known["memory"])
    if isinstance(known.get("delegation"), dict):
        known["delegation"] = DelegationPolicy(**known["delegation"])
    return AgentSpec(key=key, extra=extra, source=source, **known)


def _build_default_config() -> RegistryConfig:
    """Build the RegistryConfig for the hardcoded defaults (source='default')."""
    teams = [TeamSpec(**t) for t in DEFAULT_TEAMS]
    agents = {
        key: _build_agent_spec(key, meta, source="default")
        for key, meta in DEFAULT_AGENTS.items()
    }
    return RegistryConfig(
        version=1,
        teams=teams,
        agents=agents,
        llm_profiles={},
        max_rounds=20,
        max_time_minutes=30,
        source="default",
    )


def _is_v2(data: dict[str, Any]) -> bool:
    """Detect whether a parsed agents.yaml dict uses the v2 schema.

    A file is v2 if ``version == 2`` OR it has a top-level ``teams:`` list OR
    ``agents:`` is a mapping whose values contain a non-empty ``role``
    value. Otherwise it is treated as legacy.

    The ``role`` check deliberately requires a *truthy* value, not merely
    the key's presence: ``spec-editor init``'s legacy path (no
    methodology ``roles:`` — see ``src/cli/commands_init.py``) writes each
    agent slot via ``AgentConfig.model_dump()``, and ``AgentConfig`` always
    has a ``role: str = ""`` field, so every real legacy-shaped
    ``agents.yaml`` this codebase itself produces already carries a
    (empty) ``"role"`` key. Treating mere key-presence as "v2" would
    misdetect that real output as v2 and silently drop the user's chosen
    provider/model (``_parse_v2`` has no ``LEGACY_KEY_MAP`` remapping) —
    this is not a hypothetical: it is exactly what a fresh ``init`` on any
    methodology without ``roles:`` produces.
    """
    if not isinstance(data, dict):
        return False
    if data.get("version") == 2:
        return True
    if isinstance(data.get("teams"), list):
        return True
    agents = data.get("agents")
    if isinstance(agents, dict):
        for v in agents.values():
            if isinstance(v, dict) and v.get("role"):
                return True
    return False


def _parse_v2(data: dict[str, Any]) -> RegistryConfig:
    """Parse a v2 agents.yaml dict into a validated RegistryConfig.

    Raises:
        ValueError: unknown llm_profile reference, team referencing an
            unknown agent key, or duplicate agent keys.
    """
    # LLM profiles
    llm_profiles: dict[str, LLMProfile] = {}
    for name, prof in (data.get("llm_profiles") or {}).items():
        if not isinstance(prof, dict):
            prof = {}
        chain = [LLMRoute(**r) for r in (prof.get("chain") or [])]
        suspension_raw = prof.get("suspension") or {}
        suspension = SuspensionPolicy(**suspension_raw) if isinstance(suspension_raw, dict) else SuspensionPolicy()
        llm_profiles[name] = LLMProfile(name=name, chain=chain, suspension=suspension)

    # Agents
    agents: dict[str, AgentSpec] = {}
    agents_raw = data.get("agents") or {}
    if isinstance(agents_raw, dict):
        for key, raw in agents_raw.items():
            if key in agents:
                raise ValueError(f"Duplicate agent key: '{key}'")
            agents[key] = _build_agent_spec(key, raw if isinstance(raw, dict) else {})

    # Teams
    teams: list[TeamSpec] = []
    teams_raw = data.get("teams") or []
    if isinstance(teams_raw, list):
        for t in teams_raw:
            if not isinstance(t, dict) or "key" not in t:
                continue
            teams.append(TeamSpec(
                key=t["key"],
                name=t.get("name", t["key"]),
                description=t.get("description", ""),
                agents=list(t.get("agents", [])),
            ))

    # Validation
    for agent_key, agent in agents.items():
        if agent.llm_profile and agent.llm_profile not in llm_profiles:
            raise ValueError(
                f"Agent '{agent_key}' references unknown llm_profile '{agent.llm_profile}'"
            )
    for team in teams:
        for agent_key in team.agents:
            if agent_key not in agents:
                raise ValueError(
                    f"Team '{team.key}' references unknown agent '{agent_key}'"
                )

    return RegistryConfig(
        version=int(data.get("version") or 2),
        teams=teams,
        agents=agents,
        llm_profiles=llm_profiles,
        max_rounds=int(data.get("max_rounds", 20)),
        max_time_minutes=int(data.get("max_time_minutes", 30)),
        source="v2",
    )


def _build_legacy_config(data: dict[str, Any]) -> RegistryConfig:
    """Build a RegistryConfig from a legacy (v1) agents.yaml dict.

    Starts from the hardcoded defaults and overlays legacy per-agent LLM
    settings (provider/model/temperature/max_tokens) onto the mapped
    default agents (see ``LEGACY_KEY_MAP``). Default agents *not* covered
    by ``LEGACY_KEY_MAP`` (e.g. ``project-mgr``, ``coder``, ``qa``,
    ``devops``, ``vscode-copilot``) have no legacy slot of their own, so —
    when the legacy file configures ``agent_1`` — they inherit *that*
    route rather than being left with ``llm=None`` (which would otherwise
    make ``create_provider_for_role``/``create_provider_for_agent`` fall
    all the way back to a hardcoded default provider/model instead of the
    project's actual configured model). Never raises — falls back to
    plain defaults (still tagged 'legacy') on any parsing problem.
    """
    config = _build_default_config()
    try:
        agents_data = data.get("agents", {})
        if not isinstance(agents_data, dict):
            agents_data = {}

        new_agents = dict(config.agents)
        for legacy_key, default_key in LEGACY_KEY_MAP.items():
            raw = agents_data.get(legacy_key)
            if not isinstance(raw, dict):
                continue
            spec = new_agents.get(default_key)
            if spec is None:
                continue
            route = LLMRoute(
                provider=str(raw.get("provider", "openai")),
                model=str(raw.get("model", "gpt-4o")),
                temperature=raw.get("temperature"),
                max_tokens=raw.get("max_tokens"),
            )
            new_agents[default_key] = spec.model_copy(update={"llm": route})

        agent_1_raw = agents_data.get("agent_1")
        if isinstance(agent_1_raw, dict):
            agent_1_route = LLMRoute(
                provider=str(agent_1_raw.get("provider", "openai")),
                model=str(agent_1_raw.get("model", "gpt-4o")),
                temperature=agent_1_raw.get("temperature"),
                max_tokens=agent_1_raw.get("max_tokens"),
            )
            covered_keys = set(LEGACY_KEY_MAP.values())
            for key, spec in new_agents.items():
                if key in covered_keys or spec.llm is not None:
                    continue
                new_agents[key] = spec.model_copy(update={"llm": agent_1_route})

        max_rounds = int(data.get("max_rounds", config.max_rounds))
        max_time_minutes = int(data.get("max_time_minutes", config.max_time_minutes))

        return config.model_copy(update={
            "agents": new_agents,
            "source": "legacy",
            "max_rounds": max_rounds,
            "max_time_minutes": max_time_minutes,
        })
    except Exception:
        # Legacy parsing must never raise — fall back to plain defaults,
        # still tagged as 'legacy' since a legacy-shaped file was found.
        return config.model_copy(update={"source": "legacy"})


def _load_yaml_dict(path: Path) -> dict[str, Any] | None:
    """Load and parse a YAML file into a dict; returns None on any failure."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


class _DuplicateKeyLoader(yaml.SafeLoader):
    """YAML loader that raises on duplicate mapping keys.

    Plain ``yaml.safe_load`` silently keeps the last value for a repeated
    mapping key, so a duplicate agent key (e.g. two ``coder-1:`` entries
    under ``agents:``) would otherwise disappear before Python even sees a
    dict. This loader is used only for files already detected as v2 (see
    :func:`_is_v2`), so that "duplicate agent keys -> error" can actually
    be enforced; the legacy/default path never needs it and must never
    raise regardless of what a legacy file contains.
    """


def _no_duplicates_construct_mapping(loader: yaml.SafeLoader, node, deep: bool = False):
    mapping: dict[Any, Any] = {}
    loader.flatten_mapping(node)
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate key in agents.yaml: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_DuplicateKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _no_duplicates_construct_mapping,
)


def _load_yaml_dict_strict(path: Path) -> dict[str, Any] | None:
    """Parse YAML raising ``ValueError`` on any duplicate mapping key.

    Used only for files already known to be v2-shaped (re-parses the same
    text with :class:`_DuplicateKeyLoader`). Returns ``None`` if the result
    isn't a dict; a genuine duplicate key propagates as ``ValueError``.
    """
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=_DuplicateKeyLoader)
    return data if isinstance(data, dict) else None


def _config_from_data(data: dict[str, Any] | None) -> RegistryConfig:
    """Detect schema version and build the corresponding RegistryConfig."""
    if not data:
        return _build_default_config()
    try:
        if _is_v2(data):
            return _parse_v2(data)
        return _build_legacy_config(data)
    except ValueError:
        # v2 validation errors are real errors — propagate them.
        raise
    except Exception:
        return _build_default_config()


# ──────────────────────────────────────────────────────────────────
# Roles — union of three sources (contract 6.3c):
#   methodology (<project>/methodology.yaml: roles:) <
#   plugins (SpecEditorPlugin.register_agent_roles(), finally consumed) <
#   agents.yaml: roles: (explicit overrides)
# Each later source wins on a role-name collision. Kept entirely separate
# from _config_from_data/_parse_v2/_build_legacy_config (which have no
# project_path to consult a project's methodology.yaml with) — roles are
# resolved by AgentRegistry.load()/from_dict() and attached afterward.
# ──────────────────────────────────────────────────────────────────


def _roles_from_methodology(project_path: str | Path | None) -> dict[str, RoleSpec]:
    """Roles declared by ``<project_path>/methodology.yaml``'s ``roles:``
    list, if the project has one. Never raises — an absent or invalid
    methodology.yaml simply contributes no methodology-sourced roles.
    """
    if not project_path:
        return {}
    method_path = Path(project_path) / "methodology.yaml"
    if not method_path.exists():
        return {}
    try:
        from src.config.methodology import load_methodology

        methodology = load_methodology(method_path)
    except Exception:
        logger.warning(
            "Could not load methodology.yaml for role resolution at %s",
            method_path,
            exc_info=True,
        )
        return {}

    return {
        role.name: RoleSpec(
            name=role.name,
            title=role.title,
            description=role.description,
            skills=list(role.skills),
            aspects=list(role.aspects),
            llm_profile=role.llm_profile,
            analysis=role.analysis,
            tools=list(role.tools),
            source="methodology",
        )
        for role in methodology.roles
    }


def _role_from_plugin_dict(raw: Any) -> RoleSpec | None:
    """Best-effort conversion of one ``register_agent_roles()`` dict into
    a :class:`RoleSpec`. A plugin is third-party/development code — a
    malformed entry is logged and skipped, never allowed to break
    registry loading for the whole project. Also accepts the shape
    documented in ``SpecEditorPlugin.register_agent_roles`` before it was
    consumed (``{name, writable, prompt, allowed_tools}``): ``prompt`` ->
    ``description`` and ``allowed_tools`` -> ``tools`` when the
    role-native field names aren't present.
    """
    if not isinstance(raw, dict) or not raw.get("name"):
        logger.warning("Ignoring malformed plugin role (missing 'name'): %r", raw)
        return None
    try:
        name = str(raw["name"])
        tools = raw.get("tools")
        if tools is None:
            tools = raw.get("allowed_tools") or []
        description = raw.get("description")
        if description is None:
            description = raw.get("prompt") or ""
        return RoleSpec(
            name=name,
            title=str(raw.get("title") or name),
            description=str(description),
            skills=list(raw.get("skills") or []),
            aspects=list(raw.get("aspects") or []),
            llm_profile=raw.get("llm_profile"),
            analysis=bool(raw.get("analysis", False)),
            tools=list(tools),
            source="plugin",
        )
    except Exception:
        logger.warning("Ignoring malformed plugin role %r", raw, exc_info=True)
        return None


def _roles_from_plugins() -> dict[str, RoleSpec]:
    """Roles contributed by every discovered plugin's
    ``register_agent_roles()``. A plugin whose discovery or whose
    ``register_agent_roles()`` call raises is logged and skipped —
    never allowed to break registry loading for the whole project.
    """
    result: dict[str, RoleSpec] = {}
    try:
        plugins = get_plugins()
    except Exception:
        logger.warning("Failed to discover plugins for role registration", exc_info=True)
        return result

    for plugin in plugins:
        try:
            raw_roles = plugin.register_agent_roles() or []
        except Exception:
            logger.warning(
                "Plugin %s.register_agent_roles() raised",
                type(plugin).__name__,
                exc_info=True,
            )
            continue
        for raw in raw_roles:
            role = _role_from_plugin_dict(raw)
            if role is not None:
                result[role.name] = role
    return result


def _roles_from_yaml(data: dict[str, Any] | None) -> dict[str, RoleSpec]:
    """Roles from ``agents.yaml``'s top-level ``roles:`` mapping
    (``{role_name: {title?, description?, skills?, aspects?,
    llm_profile?, analysis?, tools?}}``) — explicit overrides, the
    highest-precedence role source. A malformed entry is logged and
    skipped rather than failing the whole load (roles are additive
    metadata, not something a broken entry should be able to take the
    rest of the registry down over).
    """
    result: dict[str, RoleSpec] = {}
    if not data:
        return result
    raw_roles = data.get("roles")
    if not isinstance(raw_roles, dict):
        return result
    for name, raw in raw_roles.items():
        if not isinstance(raw, dict):
            raw = {}
        try:
            result[name] = RoleSpec(
                name=name,
                title=str(raw.get("title") or name),
                description=str(raw.get("description", "")),
                skills=list(raw.get("skills") or []),
                aspects=list(raw.get("aspects") or []),
                llm_profile=raw.get("llm_profile"),
                analysis=bool(raw.get("analysis", False)),
                tools=list(raw.get("tools") or []),
                source="yaml",
            )
        except Exception:
            logger.warning("Ignoring malformed agents.yaml role '%s'", name, exc_info=True)
    return result


def _build_roles(
    data: dict[str, Any] | None, project_path: str | Path | None
) -> dict[str, RoleSpec]:
    """Union of role sources, in increasing precedence: methodology ->
    plugins -> ``agents.yaml: roles:``. Later sources overwrite earlier
    ones on a role-name collision.
    """
    roles: dict[str, RoleSpec] = {}
    roles.update(_roles_from_methodology(project_path))
    roles.update(_roles_from_plugins())
    roles.update(_roles_from_yaml(data))
    return roles


def _infer_role_refs(
    agents: dict[str, AgentSpec], roles: dict[str, RoleSpec]
) -> dict[str, AgentSpec]:
    """Auto-set ``AgentSpec.role_ref`` to ``agent.role`` when that name
    matches a known role and the agent didn't already declare an explicit
    ``role_ref:`` of its own.
    """
    if not roles:
        return agents
    result: dict[str, AgentSpec] = {}
    for key, agent in agents.items():
        if agent.role_ref is None and agent.role in roles:
            result[key] = agent.model_copy(update={"role_ref": agent.role})
        else:
            result[key] = agent
    return result


def _load_composed_config(
    project_path: str | Path,
) -> tuple[dict[str, AgentSpec], list[TeamSpec]]:
    """Load ``<project_path>/agents.composed.yaml`` — the machine-owned
    file :meth:`AgentRegistry.save_composed` writes to and
    :meth:`AgentRegistry.remove_composed` edits. Same top-level shape as
    a v2 ``agents:``/``teams:`` (optional). Every agent loaded from this
    file is force-tagged ``source="composed"`` regardless of its own
    content, since this file only ever holds agents the registry itself
    composed via :meth:`AgentRegistry.instantiate_role`. Never raises —
    an absent or unreadable file simply contributes nothing.
    """
    path = Path(project_path) / "agents.composed.yaml"
    if not path.exists():
        return {}, []
    data = _load_yaml_dict(path)
    if not data:
        return {}, []

    agents: dict[str, AgentSpec] = {}
    agents_raw = data.get("agents") or {}
    if isinstance(agents_raw, dict):
        for key, raw in agents_raw.items():
            agents[key] = _build_agent_spec(
                key, raw if isinstance(raw, dict) else {}, source="composed"
            )

    teams: list[TeamSpec] = []
    teams_raw = data.get("teams") or []
    if isinstance(teams_raw, list):
        for t in teams_raw:
            if not isinstance(t, dict) or "key" not in t:
                continue
            teams.append(
                TeamSpec(
                    key=t["key"],
                    name=t.get("name", t["key"]),
                    description=t.get("description", ""),
                    agents=list(t.get("agents", [])),
                )
            )
    return agents, teams


# ──────────────────────────────────────────────────────────────────
# Skill / usage helpers (moved here from teams.py; teams.py re-exports them)
# ──────────────────────────────────────────────────────────────────


def load_skill_prompts(project_path: str | Path) -> dict[str, str]:
    """Load skill prompts from all known skill sources.

    Uses SkillsRegistry to match the agent's own loading logic:
      - data/skills/ (individual skill files, e.g. coding.yaml, reengineer.yaml)
      - data/skills.yaml (flat list, shipped with the package)
      - <project>/skills.yaml + <project>/skills/ (project overrides)
    """
    from src.config.skills import SkillsRegistry

    root = Path(__file__).resolve().parent.parent.parent  # src/agents → src → root
    sources: list[Path] = []
    pkg_skills_dir = root / "data" / "skills"
    pkg_skills_file = root / "data" / "skills.yaml"
    proj_skills_dir = Path(project_path) / "skills"
    proj_skills_file = Path(project_path) / "skills.yaml"

    if pkg_skills_dir.is_dir():
        sources.append(pkg_skills_dir)
    if pkg_skills_file.exists():
        sources.append(pkg_skills_file)
    if proj_skills_dir.is_dir():
        sources.append(proj_skills_dir)
    if proj_skills_file.exists():
        sources.append(proj_skills_file)

    registry = SkillsRegistry(sources if sources else None)
    return {
        skill.name: skill.prompt
        for skill in registry.list()
    }


def load_prompt_templates(project_path: str | Path) -> dict[str, str]:
    """Load spec_agent / cross_aspect_agent prompt templates from data/prompts/en.yaml."""
    root = Path(__file__).resolve().parent.parent.parent
    prompts_file = root / "data" / "prompts" / "en.yaml"
    if not prompts_file.exists():
        return {}
    try:
        data = yaml.safe_load(prompts_file.read_text()) or {}
        return {k: v for k, v in data.items() if isinstance(v, str)}
    except Exception:
        return {}


def read_usage(project_path: str | Path, role: str) -> dict[str, Any]:
    """Read agent usage stats from tasks/{role}/usage.json (if present)."""
    usage_file = Path(project_path) / "tasks" / role / "usage.json"
    if not usage_file.exists():
        return {}
    try:
        data = json.loads(usage_file.read_text())
        return {
            "tokens_in": int(data.get("tokens_in", 0)),
            "tokens_out": int(data.get("tokens_out", 0)),
            "tasks_done": int(data.get("tasks_done", 0)),
            "started_at": data.get("started_at"),
            "updated_at": data.get("updated_at"),
        }
    except Exception:
        return {}


# ──────────────────────────────────────────────────────────────────
# AgentRegistry
# ──────────────────────────────────────────────────────────────────


class AgentRegistry:
    """Data-driven registry of teams, agents, LLM profiles and policies."""

    def __init__(self, config: RegistryConfig, project_path: str | Path | None = None) -> None:
        self.config = config
        self.project_path = Path(project_path) if project_path else None

    # -- construction --------------------------------------------------

    @classmethod
    def load(cls, project_path: str | Path) -> "AgentRegistry":
        """Load the registry from ``<project_path>/agents.yaml``.

        Missing file → defaults with ``source="default"``. Legacy-schema
        file → defaults overlaid with legacy per-agent model settings,
        ``source="legacy"``. v2 file → fully parsed config, ``source="v2"``
        (raises ``ValueError`` on validation errors).

        Also resolves ``roles`` (union of methodology/plugins/agents.yaml
        overrides — see :func:`_build_roles`), auto-infers
        ``AgentSpec.role_ref`` where an agent's ``role`` matches a known
        role name, and merges in ``agents.composed.yaml`` (agents/teams
        this registry itself composed via :meth:`instantiate_role` and
        persisted via :meth:`save_composed` — never the hand-edited
        ``agents.yaml``).
        """
        path = Path(project_path) / "agents.yaml"
        data: dict[str, Any] | None = None
        if path.exists():
            data = _load_yaml_dict(path)
            if data is not None and _is_v2(data):
                # Re-parse strictly so a literal duplicate key in the YAML
                # text (which plain yaml.safe_load silently collapses) is
                # caught and raised, rather than silently disappearing.
                # Only done for v2-shaped files — the legacy/default path
                # must never raise.
                strict_data = _load_yaml_dict_strict(path)
                if strict_data is not None:
                    data = strict_data

        config = _config_from_data(data)
        roles = _build_roles(data, project_path)
        agents = _infer_role_refs(config.agents, roles)
        config = config.model_copy(update={"agents": agents, "roles": roles})

        composed_agents, composed_teams = _load_composed_config(project_path)
        if composed_agents:
            merged_agents = dict(config.agents)
            merged_agents.update(composed_agents)
            config = config.model_copy(update={"agents": merged_agents})
        if composed_teams:
            team_map = {t.key: t for t in config.teams}
            for t in composed_teams:
                team_map[t.key] = t
            config = config.model_copy(update={"teams": list(team_map.values())})

        return cls(config, project_path=project_path)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentRegistry":
        """Build a registry directly from a parsed agents.yaml-shaped dict.

        Intended for tests. Same detection/validation rules as :meth:`load`.
        No ``project_path`` — methodology-sourced roles and
        ``agents.composed.yaml`` are never consulted, but plugin roles and
        ``data["roles"]`` overrides still are (they don't need a project).
        """
        config = _config_from_data(data)
        roles = _build_roles(data, None)
        agents = _infer_role_refs(config.agents, roles)
        config = config.model_copy(update={"agents": agents, "roles": roles})
        return cls(config)

    # -- queries ----------------------------------------------------------

    def list_teams(self) -> list[TeamSpec]:
        return list(self.config.teams)

    def list_agents(self) -> list[AgentSpec]:
        return list(self.config.agents.values())

    def get_agent(self, key: str) -> AgentSpec | None:
        return self.config.agents.get(key)

    def get_team(self, key: str) -> TeamSpec | None:
        for team in self.config.teams:
            if team.key == key:
                return team
        return None

    def llm_profile(self, name: str) -> LLMProfile | None:
        return self.config.llm_profiles.get(name)

    def resolve_llm(self, agent_key: str) -> LLMRoute | None:
        """Resolve the effective LLM route for an agent.

        Precedence: llm_profile's first chain entry, else the agent's own
        direct ``llm`` (legacy) setting, else None. Does not consult
        local.yaml — callers keep their existing fallback chains.
        """
        agent = self.get_agent(agent_key)
        if agent is None:
            return None
        if agent.llm_profile:
            profile = self.llm_profile(agent.llm_profile)
            if profile is not None and profile.chain:
                return profile.chain[0]
        if agent.llm is not None:
            return agent.llm
        return None

    def can_delegate(self, from_key: str, to_key: str) -> bool:
        """Whether ``from_key`` may delegate to ``to_key``.

        An agent can never delegate to itself. Two ways to qualify:

        1. ``to_key`` matches one of ``from_key``'s
           ``delegation.may_delegate_to`` ``fnmatch`` glob patterns (the
           original rule — comes from the user's hand-edited
           ``agents.yaml``).
        2. ``to_key``'s :class:`AgentSpec` has ``source == "composed"`` and
           ``extra["composed_for"] == from_key`` (contract 6.4's
           ``compose_team`` — see ``src/agents/compose.py``'s module
           docstring, "Delegation wiring"). A freshly composed agent lives
           only in the machine-owned ``agents.composed.yaml``, which has
           no delegation policy of its own and must never cause a rewrite
           of the user's ``agents.yaml`` just to grant its own composer
           access to it — so that access is instead granted here,
           directly, to exactly the one parent that composed it (the key
           stamped into ``extra["composed_for"]`` when the team was
           proposed), regardless of that parent's own
           ``may_delegate_to`` patterns. This is deliberately the
           smallest rule that makes ``plan_change`` -> approve -> compose
           -> ``delegate_task`` work end to end, not a general "any
           manager may delegate to any composed agent" grant.
        """
        if from_key == to_key:
            return False
        agent = self.get_agent(from_key)
        if agent is None:
            return False
        if any(
            fnmatch.fnmatch(to_key, pattern)
            for pattern in agent.delegation.may_delegate_to
        ):
            return True
        to_agent = self.get_agent(to_key)
        return (
            to_agent is not None
            and to_agent.source == "composed"
            and to_agent.extra.get("composed_for") == from_key
        )

    def available_skills(self, project_path: str | Path) -> dict[str, str]:
        """Union of skill prompts from skills.yaml/data/skills/*.yaml, the
        methodology's ``skills:`` list, and skills referenced by any known
        role (prompt "" for anything only declared in one of the latter
        two — actual prompts only ever come from skills.yaml/data/skills/).
        """
        result = dict(load_skill_prompts(project_path))
        method_path = Path(project_path) / "methodology.yaml"
        if method_path.exists():
            try:
                from src.config.methodology import load_methodology

                methodology = load_methodology(method_path)
                for name in methodology.skills:
                    result.setdefault(name, "")
            except Exception:
                pass
        for role in self.config.roles.values():
            for name in role.skills:
                result.setdefault(name, "")
        return result

    def usage(self, agent_key: str, project_path: str | Path) -> dict[str, Any]:
        """Return usage stats for an agent (same shape as legacy _read_usage)."""
        agent = self.get_agent(agent_key)
        role = agent.role if agent is not None else agent_key
        return read_usage(project_path, role)

    # -- roles --------------------------------------------------------

    def list_roles(self) -> list[RoleSpec]:
        return list(self.config.roles.values())

    def get_role(self, name: str) -> RoleSpec | None:
        return self.config.roles.get(name)

    def instantiate_role(
        self, role_name: str, key: str | None = None, **overrides: Any
    ) -> AgentSpec:
        """Compose a new :class:`AgentSpec` from a role definition.

        Deterministic, no LLM involved (contract 6.4a's ``compose_team``
        builds on top of this). ``key`` defaults to ``<role_name>-<n>``,
        made unique against the registry's current agent keys (including
        already-composed ones); an explicitly given `key` that already
        exists raises. Any of ``AgentSpec``'s fields can be overridden via
        `overrides` (e.g. ``name=...``, ``llm_profile=...``).

        The result is **not persisted** — call
        :meth:`save_composed` with it to write it into
        ``agents.composed.yaml``.
        """
        role = self.get_role(role_name)
        if role is None:
            raise KeyError(f"Unknown role: '{role_name}'")

        if key is None:
            n = 1
            while f"{role_name}-{n}" in self.config.agents:
                n += 1
            key = f"{role_name}-{n}"
        elif key in self.config.agents:
            raise ValueError(f"Agent key already exists: '{key}'")

        fields: dict[str, Any] = {
            "key": key,
            "name": role.title,
            "role": role_name,
            "role_ref": role_name,
            "skills": list(role.skills),
            "aspects": list(role.aspects),
            "llm_profile": role.llm_profile,
            "source": "composed",
        }
        fields.update(overrides)
        return AgentSpec(**fields)

    def save_composed(self, specs: list[AgentSpec], origin: str) -> None:
        """Append/update `specs` in ``<project_path>/agents.composed.yaml``
        (keyed by ``spec.key``) and refresh this registry's in-memory
        ``config.agents`` to match.

        Unlike ``methodology.yaml``/``agents.yaml`` (hand-edited, patched
        insert-only elsewhere in this codebase), ``agents.composed.yaml``
        is machine-owned — it only ever holds agents this registry itself
        composed — so loading, updating, and ``yaml.safe_dump``-ing it
        back whole is safe. `origin` (e.g. an IMP id or "init") is
        recorded on each entry for traceability.
        """
        if self.project_path is None:
            raise ValueError("save_composed requires a project_path")
        path = self.project_path / "agents.composed.yaml"
        data = _load_yaml_dict(path) or {}
        agents_raw = data.get("agents")
        if not isinstance(agents_raw, dict):
            agents_raw = {}

        for spec in specs:
            # "source" is force-set on load (the `source="composed"` arg to
            # _build_agent_spec below), and "extra" is unwrapped back to
            # top-level keys — both excluded here so the round trip through
            # _build_agent_spec (which buckets any top-level key it doesn't
            # recognize into .extra) doesn't double-nest an "extra" key
            # inside .extra, or leave a stray "source" key inside it.
            entry = spec.model_dump(
                mode="json", exclude={"key", "source", "extra"}, exclude_none=True
            )
            entry.update(spec.extra)
            entry["origin"] = origin
            agents_raw[spec.key] = entry
        data["agents"] = agents_raw
        path.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )

        merged = dict(self.config.agents)
        for spec in specs:
            merged[spec.key] = spec
        self.config = self.config.model_copy(update={"agents": merged})

    def remove_composed(self, key: str) -> bool:
        """Remove `key` from ``agents.composed.yaml`` and from this
        registry's in-memory ``config.agents``. Returns True if anything
        was actually removed.
        """
        if self.project_path is None:
            raise ValueError("remove_composed requires a project_path")
        path = self.project_path / "agents.composed.yaml"
        data = _load_yaml_dict(path) or {}
        agents_raw = data.get("agents")
        removed = False

        if isinstance(agents_raw, dict) and key in agents_raw:
            del agents_raw[key]
            data["agents"] = agents_raw
            path.write_text(
                yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
            )
            removed = True

        existing = self.config.agents.get(key)
        if existing is not None and existing.source == "composed":
            merged = dict(self.config.agents)
            del merged[key]
            self.config = self.config.model_copy(update={"agents": merged})
            removed = True

        return removed
