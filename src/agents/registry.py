"""Data-driven agent/team registry.

Reads a v2 ``agents.yaml`` (teams, agents, LLM profiles, budgets, memory and
delegation policy, gates). An absent configuration uses built-in defaults;
an unsupported configuration shape raises a validation error.

See ``data/agents.example.yaml`` for a fully documented v2 example.

``src/agents/teams.py`` exposes the registry to the Agents tree.
"""

from __future__ import annotations

import fnmatch
import json
import logging
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from src.delegation import skill_md
from src.delegation.manager_skill import (
    DELEGATE_SKILL,
    is_manager_role,
    with_delegate_skill,
)
from src.delegation.role_spec import RoleSpec as ComposedRoleSpec
from src.delegation.role_spec import normalise_skill
from src.delegation.role_store import (
    load_composed_roles,
    write_composed_file,
)
from src.hooks import get_plugins
from src.providers.coder_tool_policy import (
    assert_coder_toolset_safe,
    require_approved_coder_toolset,
)
from src.providers.mcp_access import is_coder_role
from src.providers.role_llm import (
    ResolvedRoleLLM,
    RoleLLMConfig,
    check_no_role_universally_falls_back,
    load_role_llm_config,
)
from src.tracing import implements, implements_module

implements_module("COM-237")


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
        "agents": ["project-mgr", "coder", "qa", "devops", "reengineer"],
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
        "role": "analysis-coordinator",
        # The Product Manager delegates by default: at `init` it initiates the
        # team of roles for the project's domain (MOD-015 / COM-080).
        "skills": [DELEGATE_SKILL],
        "aspects": ALL_ASPECTS,
        "description": "Coordinates analysts and reviews confirmed bugs against the spec.",
        "system_prompt_source": "",
    },
    "analytic-1": {
        "name": "Analytic 1",
        "team": "product",
        "role": "agent-1",
        "skills": ["system_analyst"],
        "aspects": [
            "sources",
            "modules",
            "user_scenarios",
            "user_interface",
            "data_entities",
            "non_functional",
        ],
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
        "role": "delivery-coordinator",
        # The Project Manager delegates by default too — its half of MOD-015
        # composes a specialised role for the task at hand (COM-081).
        # `software_architect` is its automation-carrier skill, attached
        # directly rather than through the role composer.
        "skills": ["project_manager", DELEGATE_SKILL, "software_architect"],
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
    "reengineer": {
        "name": "Reengineer",
        "team": "project",
        "role": "reengineer",
        "skills": ["reengineer"],
        "aspects": ["modules", "implementation"],
        "description": "Rebuilds the spec from an existing code directory.",
        "system_prompt_source": "skill:reengineer",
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
    """A single provider/model route in an LLM profile's fallback chain.

    A route says *where* a call goes, never what it costs: prices belong to
    the ``llm.models`` registry (ENT-008) and are read from it by
    :class:`~src.providers.pricing.PriceTable`, so a route that carried its
    own ``price:`` would be a second place to state one.
    """

    provider: str
    model: str
    temperature: float | None = None
    max_tokens: int | None = None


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
    role_llm: RoleLLMConfig = Field(
        default_factory=load_role_llm_config,
        description=(
            "Per-role model/effort routing table (COM-059): the shipped "
            "defaults merged with `roles.<role>.llm` from agents.yaml and "
            "then from local.yaml. Read through "
            "`AgentRegistry.resolve_role_llm`."
        ),
    )
    max_rounds: int = 20
    max_time_minutes: int = 30
    source: Literal["v2", "default"] = "default"


# Fields of AgentSpec that are recognized per-agent keys; anything else in a
# raw agent dict (hardcoded default metadata or a v2 YAML mapping) is kept
# verbatim in ``AgentSpec.extra`` so nothing is lost.
_KNOWN_AGENT_FIELDS = {
    "name",
    "role",
    "role_ref",
    "team",
    "skills",
    "aspects",
    "llm_profile",
    "llm",
    "budget",
    "memory",
    "delegation",
    "gates",
    "paused",
}


def _build_agent_spec(
    key: str,
    raw: dict[str, Any],
    *,
    source: Literal["yaml", "default", "composed"] = "yaml",
) -> AgentSpec:
    """Build an :class:`AgentSpec` from a raw dict, preserving unknown keys."""
    if not isinstance(raw, dict):
        raw = {}
    known: dict[str, Any] = {k: v for k, v in raw.items() if k in _KNOWN_AGENT_FIELDS}
    extra: dict[str, Any] = {
        k: v for k, v in raw.items() if k not in _KNOWN_AGENT_FIELDS
    }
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
    value. An explicit version must be 2.
    """
    if not isinstance(data, dict):
        return False
    if "version" in data:
        return data["version"] == 2
    if isinstance(data.get("teams"), list):
        return True
    agents = data.get("agents")
    if isinstance(agents, dict):
        for v in agents.values():
            if isinstance(v, dict) and v.get("role"):
                return True
    return False


@implements("COM-2195")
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
        suspension = (
            SuspensionPolicy(**suspension_raw)
            if isinstance(suspension_raw, dict)
            else SuspensionPolicy()
        )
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
            teams.append(
                TeamSpec(
                    key=t["key"],
                    name=t["name"] if "name" in t else t["key"],
                    description=t.get("description", ""),
                    agents=list(t.get("agents", [])),
                )
            )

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
    :func:`_is_v2`), so that duplicate agent keys raise an error before
    schema validation.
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


@implements("REQ-010")
def _config_from_data(data: dict[str, Any] | None) -> RegistryConfig:
    """Parse the current schema, using defaults only without configuration."""
    if not data:
        return _build_default_config()
    if not _is_v2(data):
        raise ValueError(
            "Unsupported agents.yaml schema; use the v2 agent/team configuration."
        )
    return _parse_v2(data)


# ──────────────────────────────────────────────────────────────────
# Roles — union of three sources (contract 6.3c):
#   methodology (<project>/methodology.yaml: roles:) <
#   plugins (SpecEditorPlugin.register_agent_roles(), finally consumed) <
#   agents.yaml: roles: (explicit overrides)
# Each later source wins on a role-name collision. Kept entirely separate
# from _config_from_data/_parse_v2 (which have no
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
        logger.warning(
            "Failed to discover plugins for role registration", exc_info=True
        )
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


@implements("REQ-167")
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
        from src.agents.role_alias import canonical_role

        name = canonical_role(name, source="agents.yaml")
        if not isinstance(raw, dict):
            raw = {}
        if set(raw) <= {"llm"}:
            # Routing-only entry (`roles: <role>: llm: {model, effort}` —
            # COM-059, read by src.providers.role_llm). It says nothing
            # about what the role *is*, so it must not replace a role the
            # methodology or a plugin defined under the same name.
            continue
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
            logger.warning(
                "Ignoring malformed agents.yaml role '%s'", name, exc_info=True
            )
    return result


@implements("MOD-015", "COM-258", "COM-262")
def _build_roles(
    data: dict[str, Any] | None, project_path: str | Path | None
) -> dict[str, RoleSpec]:
    """Union of role sources, in increasing precedence: methodology ->
    plugins -> ``agents.yaml: roles:``. Later sources overwrite earlier
    ones on a role-name collision.

    Whichever source a manager's role came from, it leaves here carrying
    ``delegate``: MOD-015 attaches the skill to both managers by default, and
    doing it on the union rather than in each source is what makes "by
    default" true of a methodology's ``project_manager`` and of a role a
    project redeclared in ``agents.yaml`` alike. The skill is added, never
    substituted — a role keeps the skills its source gave it.

    Whichever source declared the coder's ``tools:``, it is checked here
    against COM-258's catalog before the role ever reaches a launch: a
    coder role naming
    :data:`~src.providers.coder_tool_policy.NON_INTERACTIVE_UNSAFE_TOOLS`
    fails registry loading with :class:`~src.providers.coder_tool_policy.UnsafeCoderToolError`,
    naming the tool, rather than being silently logged and skipped the way
    an otherwise-malformed role entry is.


    A coder ``tools:`` differing from the approved set with no owner gate
    decision is refused too, naming the difference (COM-262).



    """
    roles: dict[str, RoleSpec] = {}
    roles.update(_roles_from_methodology(project_path))
    roles.update(_roles_from_plugins())
    roles.update(_roles_from_yaml(data))
    for name, role in roles.items():
        if is_manager_role(name) and DELEGATE_SKILL not in role.skills:
            roles[name] = role.model_copy(
                update={"skills": with_delegate_skill(role.skills)}
            )
        if is_coder_role(name):
            assert_coder_toolset_safe(role.tools, context=f"role {name!r}")
            if role.tools:
                require_approved_coder_toolset(
                    role.tools,
                    context=f"role {name!r}",
                    project_path=project_path,
                )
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


def _archived_role_names(data: dict[str, Any]) -> set[str]:
    """Canonical names of composed roles marked ``archived: true`` in ``roles:``."""
    roles_raw = data.get("roles")
    if not isinstance(roles_raw, dict):
        return set()
    archived: set[str] = set()
    for role_key, raw in roles_raw.items():
        if isinstance(raw, dict) and bool(raw.get("archived")):
            name = normalise_skill(str(raw.get("name") or role_key))
            if name:
                archived.add(name)
            key_norm = normalise_skill(str(role_key))
            if key_norm:
                archived.add(key_norm)
    return archived


def _is_archived_composed_entry(
    key: str, raw: dict[str, Any], archived_roles: set[str]
) -> bool:
    """Whether a composed agent entry is archived itself or tied to an archived role."""
    if bool(raw.get("archived")):
        return True
    if not archived_roles:
        return False
    for ref in (key, raw.get("role"), raw.get("role_ref")):
        if isinstance(ref, str) and ref and normalise_skill(ref) in archived_roles:
            return True
    return False


def _split_composed_config(
    project_path: str | Path,
) -> tuple[dict[str, AgentSpec], list[TeamSpec], dict[str, AgentSpec]]:
    path = Path(project_path) / "agents.composed.yaml"
    if not path.exists():
        return {}, [], {}
    data = _load_yaml_dict(path)
    if not data:
        return {}, [], {}

    archived_roles = _archived_role_names(data)
    agents: dict[str, AgentSpec] = {}
    archived_agents: dict[str, AgentSpec] = {}
    agents_raw = data.get("agents") or {}
    if isinstance(agents_raw, dict):
        for key, raw in agents_raw.items():
            raw_dict = raw if isinstance(raw, dict) else {}
            spec = _build_agent_spec(key, raw_dict, source="composed")
            if _is_archived_composed_entry(key, raw_dict, archived_roles):
                archived_agents[key] = spec
            else:
                agents[key] = spec

    teams: list[TeamSpec] = []
    teams_raw = data.get("teams") or []
    if isinstance(teams_raw, list):
        for t in teams_raw:
            if not isinstance(t, dict) or "key" not in t:
                continue
            teams.append(
                TeamSpec(
                    key=t["key"],
                    name=t["name"] if "name" in t else t["key"],
                    description=t.get("description", ""),
                    agents=[a for a in t.get("agents", []) if a not in archived_agents],
                )
            )
    return agents, teams, archived_agents


@implements("COM-2195", "COM-082")
def _load_composed_config(
    project_path: str | Path,
) -> tuple[dict[str, AgentSpec], list[TeamSpec]]:
    """Load ``<project_path>/agents.composed.yaml`` — the machine-owned
    file :meth:`AgentRegistry.save_composed` writes to and
    :meth:`AgentRegistry.remove_composed` edits. Same top-level shape as
    a v2 ``agents:``/``teams:`` (optional). Every agent loaded from this
    file is force-tagged ``source="composed"`` regardless of its own
    content, since this file only ever holds agents the registry itself
    composed via :meth:`AgentRegistry.instantiate_role`. Archived entries
    (``archived: true`` or tied to an archived role in ``roles:``) are
    omitted from the active agents map while remaining in the file.
    Never raises — an absent or unreadable file simply contributes nothing.


    """
    agents, teams, _archived = _split_composed_config(project_path)
    return agents, teams


# ──────────────────────────────────────────────────────────────────
# Skill / usage helpers (moved here from teams.py; teams.py re-exports them)
# ──────────────────────────────────────────────────────────────────


@implements("COM-051")
def load_skill_prompts(
    project_path: str | Path, names: list[str] | None = None
) -> dict[str, str]:
    """Prompts of the explicitly requested skills (COM-051).

    Goes through the one catalog loader
    (``src.delegation.skill_md.load_skill_catalog`` of the core) via
    :func:`src.delegation.skill_catalog_service.load_skill_prompts`; no
    names loads nothing.


    """
    from src.delegation.skill_catalog_service import (
        load_skill_prompts as _load_catalog_prompts,
    )

    return _load_catalog_prompts(project_path, names=names or [])


@implements("COM-661")
def resolve_role_skills(project_path: str | Path, role: str) -> list[str]:
    """Skills a role's worker requests from the catalog: the union, in first-seen
    order, of the role record's ``skills`` and the ``skills`` of every agent
    entry whose ``role`` or ``role_ref`` is this role, from ``agents.yaml`` /
    ``agents.composed.yaml`` (with project overrides). The role name is never a skill; a role with no configured
    skills gets ``[]`` and starts without loading skills.


    """
    registry = AgentRegistry.load(project_path)
    return _role_skills(registry.get_role(role), registry.config.agents, role)


def _role_skills(
    spec: RoleSpec | None, agents: dict[str, AgentSpec], role: str
) -> list[str]:
    """The one skill-union rule behind :func:`resolve_role_skills`; also used by
    :func:`validate_role_skills`, which runs while the registry is still loading."""
    skills: list[str] = list(spec.skills) if spec is not None else []
    for agent in agents.values():
        if role in (agent.role, agent.role_ref):
            skills.extend(agent.skills)
    return list(dict.fromkeys(skills))


class RoleSkillsConfigError(ValueError):
    """Start-up refused: roles name skills missing from the catalog or with an empty prompt."""


@implements("COM-662")
def validate_role_skills(
    project_path: str | Path,
    roles: dict[str, RoleSpec],
    agents: dict[str, AgentSpec] | None = None,
) -> None:
    """Check every skill configured for every role is in the catalog with a
    non-empty prompt. Runs in config validation at start, before any worker.

    Raises :class:`RoleSkillsConfigError` listing the role–skill pairs and
    journals the refusal so the owner sees it beyond a worker log.


    """
    from src.config._data_path import data_path

    agent_map = agents or {}
    role_names = set(roles) | {
        r for a in agent_map.values() for r in (a.role, a.role_ref) if r
    }
    wanted = {
        name: _role_skills(roles.get(name), agent_map, name)
        for name in sorted(role_names)
    }
    names = sorted({s for skills in wanted.values() for s in skills})
    if not names:
        return
    load_skill_catalog = skill_md.load_skill_catalog
    catalog = load_skill_catalog(
        [data_path("skills"), Path(project_path) / "skills"], names
    )
    loaded = {name: skill.prompt for name, skill in catalog.items()}
    bad = [
        (role, skill)
        for role, skills in wanted.items()
        for skill in skills
        if not (loaded.get(skill) or "").strip()
    ]
    if not bad:
        return
    pairs = ", ".join(f"{role}:{skill}" for role, skill in bad)
    for role in dict.fromkeys(r for r, _ in bad):
        logger.error(
            "RoleSkillsConfigError: role %s skills missing or empty: %s",
            role,
            ", ".join(sk for r, sk in bad if r == role),
        )
    try:
        from src.tracing import emit_op_event

        emit_op_event(
            "agents/role-skills-invalid",
            "error",
            "agents/role-skills-invalid",
            {"error": "role_skills_invalid", "pairs": [list(p) for p in bad]},
            project_path=Path(project_path),
            elements=["COM-662"],
            element_id="COM-662",
            delivery=True,
            operation="agents/role-skills-invalid",
            outcome="error",
        )
    except Exception:
        pass
    raise RoleSkillsConfigError(
        f"roles reference skills missing from the catalog or with an empty prompt: {pairs}"
    )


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

    def __init__(
        self,
        config: RegistryConfig,
        project_path: str | Path | None = None,
        composed_roles: dict[str, ComposedRoleSpec] | None = None,
        archived_agents: dict[str, AgentSpec] | None = None,
    ) -> None:
        self.config = config
        self.project_path = Path(project_path) if project_path else None
        #: ENT-007's composed roles, read from ``agents.composed.yaml``'s
        #: ``roles:`` section at load time (COM-081). Keyed by role name;
        #: empty when there is no project path or no such section.
        #: Not to be confused with ``config.roles`` — the *declared* roles.
        self.composed_roles: dict[str, ComposedRoleSpec] = composed_roles or {}
        #: Composed agents omitted from ``config.agents`` because they (or
        #: their composed role) are archived (COM-082).
        self.archived_agents: dict[str, AgentSpec] = archived_agents or {}

    # -- construction --------------------------------------------------

    @classmethod
    @implements("COM-081", "WID-140")
    def load(cls, project_path: str | Path, *, routing: bool = True) -> AgentRegistry:
        """Load the registry from ``<project_path>/agents.yaml``.

        Missing or empty configuration uses defaults with ``source="default"``.
        A v2 file produces a parsed config with ``source="v2"``; unsupported
        schemas and validation errors raise ``ValueError``.

        Also resolves ``roles`` (union of methodology/plugins/agents.yaml
        overrides — see :func:`_build_roles`), auto-infers
        ``AgentSpec.role_ref`` where an agent's ``role`` matches a known
        role name, and merges in ``agents.composed.yaml`` (agents/teams
        this registry itself composed via :meth:`instantiate_role` and
        persisted via :meth:`save_composed` — never the hand-edited
        ``agents.yaml``).

        The per-role model/effort table (``roles.<role>.llm``, COM-059) is
        loaded here too, so a project whose validator analyst carries the
        author's profile — or whose ``llm:`` entry is malformed — fails at
        startup with a ``RoleLLMConfigError`` (a ``ValueError``) instead of
        at its first call.

        The same file's ``roles:`` section — the composed ``RoleSpec``
        records of ENT-007 — is read into :attr:`composed_roles` here, so a
        manager asking whether a role for its task already exists reads
        memory rather than the disk, and a record that does not match the
        schema (or that widened its own rights) fails at startup too.

        ``routing=False`` is for a reader that only displays the registry
        and never routes a call through it (the Agents timeline): the
        default-provider and universal-fallback routing checks are skipped,
        so a routing misconfiguration does not hide agents or model names.



        """
        path = Path(project_path) / "agents.yaml"
        try:
            return cls._load(project_path, path, routing=routing)
        except ValueError as exc:
            from src.agents.invalid_config import report_invalid_config

            report_invalid_config(project_path, path, exc)
            raise

    @classmethod
    def _load(
        cls, project_path: str | Path, path: Path, *, routing: bool
    ) -> AgentRegistry:
        data: dict[str, Any] | None = None
        if path.exists():
            data = _load_yaml_dict(path)
            if data is not None and _is_v2(data):
                # Re-parse strictly so a literal duplicate key in the YAML
                # text (which plain yaml.safe_load silently collapses) is
                # caught and raised, rather than silently disappearing.
                strict_data = _load_yaml_dict_strict(path)
                if strict_data is not None:
                    data = strict_data

        config = _config_from_data(data)
        roles = _build_roles(data, project_path)
        agents = _infer_role_refs(config.agents, roles)
        role_llm = load_role_llm_config(
            project_path, agents_data=data or {}, require_default_provider=routing
        )
        if routing:
            check_no_role_universally_falls_back(
                role_llm, (a.role for a in agents.values())
            )
        config = config.model_copy(
            update={"agents": agents, "roles": roles, "role_llm": role_llm}
        )

        composed_agents, composed_teams, archived_agents = _split_composed_config(
            project_path
        )
        if composed_agents:
            merged_agents = dict(config.agents)
            merged_agents.update(composed_agents)
            config = config.model_copy(update={"agents": merged_agents})
        if composed_teams:
            team_map = {t.key: t for t in config.teams}
            for t in composed_teams:
                team_map[t.key] = t
            config = config.model_copy(update={"teams": list(team_map.values())})

        validate_role_skills(project_path, roles, config.agents)
        return cls(
            config,
            project_path=project_path,
            composed_roles=load_composed_roles(project_path),
            archived_agents=archived_agents,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentRegistry:
        """Build a registry directly from a parsed agents.yaml-shaped dict.

        Intended for tests. Same detection/validation rules as :meth:`load`.
        No ``project_path`` — methodology-sourced roles and
        ``agents.composed.yaml`` are never consulted, but plugin roles and
        ``data["roles"]`` overrides still are (they don't need a project).
        """
        config = _config_from_data(data)
        roles = _build_roles(data, None)
        agents = _infer_role_refs(config.agents, roles)
        role_llm = load_role_llm_config(agents_data=data or {}, local_data={})
        config = config.model_copy(
            update={"agents": agents, "roles": roles, "role_llm": role_llm}
        )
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

    @implements("COM-059", "COM-195")
    def resolve_role_llm(self, role: str) -> ResolvedRoleLLM:
        """The model/effort a call of ``role`` runs on (COM-059, COM-195).

        Every LLM call takes its model and effort from here — never from a
        global ``llm.model`` or a per-backend ``coding.model``. Resolution
        order is ``roles.<role>.llm`` in ``local.yaml`` (highest), then in
        ``agents.yaml``, then the registry's own default; ``load`` rejects a
        role set in more than one place, and rejects a project where every
        role falls back while ``config/llm.models.yaml`` is configured. A
        role with no entry in any configuration layer resolves to the
        system default and says so (``fallback``), in the returned value
        and in the log.



        """
        return self.config.role_llm.resolve(role)

    def resolve_agent_llm(self, agent_key: str) -> ResolvedRoleLLM:
        """The model/effort of an agent's calls — its role's profile.

        An unknown agent key routes through the empty role, i.e. the system
        default, marked as a fallback like any other unrouted role.
        """
        agent = self.get_agent(agent_key)
        return self.resolve_role_llm(agent.role if agent is not None else "")

    def _is_archived_role(self, name: str | None) -> bool:
        if not name or not self.composed_roles:
            return False
        role = self.composed_roles.get(name) or self.composed_roles.get(
            normalise_skill(name)
        )
        return role is not None and role.archived

    def _is_archived_target(self, key: str) -> bool:
        if key in self.archived_agents:
            return True
        if self._is_archived_role(key):
            return True
        target = self.get_agent(key)
        if target is None:
            return False
        if bool(target.extra.get("archived")):
            return True
        return self._is_archived_role(target.role) or self._is_archived_role(
            target.role_ref
        )

    @implements("COM-082")
    def can_delegate(self, from_key: str, to_key: str) -> bool:
        """Whether ``from_key`` may delegate to ``to_key``.

        An agent can never delegate to itself, nor to an archived composed
        role or agent (COM-082). Two ways to qualify:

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
        if self._is_archived_target(to_key):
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
        """Union of skill prompts from the ``SKILL.md`` catalogs, the
        methodology's ``skills:`` list, and skills referenced by any known
        role (prompt "" for anything only declared in one of the latter
        two — actual prompts only ever come from a ``SKILL.md``).
        """
        from src.extensions.symbols import plugin_symbol

        SkillsMemoryService = plugin_symbol("skills_memory", "SkillsMemoryService")

        catalog_names = [s.name for s in SkillsMemoryService(project_path).all_skills()]
        result = dict(load_skill_prompts(project_path, catalog_names))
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

    @implements("COM-221", note="the LLM profile is resolved (own profile,")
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

        # then per-role routing, then the fallback) and its absence blocks
        # activation in `apply_team`, not here.
        return AgentSpec(**fields)

    @implements("COM-080", "COM-482")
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

        The load-merge-write runs under
        :func:`~src.delegation.role_store.composed_file_lock` and the write
        itself goes through :func:`~src.delegation.role_store.write_composed_file`
        — the one atomic writer this file shares with
        :func:`~src.delegation.role_store.save_composed_roles`, so a role
        composed by a manager and an agent composed by this registry at the
        same time never overwrite each other's section.




        """
        if self.project_path is None:
            raise ValueError("save_composed requires a project_path")
        entries: dict[str, Any] = {}
        for spec in specs:
            # "source" is force-set on load (the `source="composed"` arg to
            # _build_agent_spec below), and "extra" is unwrapped back to
            # top-level keys — both excluded here so the round trip through
            # _build_agent_spec doesn't double-nest an "extra" key inside
            # .extra, or leave a stray "source" key inside it.
            entry = spec.model_dump(
                mode="json", exclude={"key", "source", "extra"}, exclude_none=True
            )
            entry.update(spec.extra)
            entry["origin"] = origin
            entries[spec.key] = entry
        write_composed_file(self.project_path / "agents.composed.yaml", agents=entries)

        merged = dict(self.config.agents)
        for spec in specs:
            merged[spec.key] = spec
        self.config = self.config.model_copy(update={"agents": merged})

    @implements("COM-080", "COM-482")
    def remove_composed(self, key: str) -> bool:
        """Remove `key` from ``agents.composed.yaml`` and from this
        registry's in-memory ``config.agents``. Returns True if anything
        was actually removed.

        Goes through the same lock and writer as :meth:`save_composed`
        (:func:`~src.delegation.role_store.composed_file_lock`,
        :func:`~src.delegation.role_store.write_composed_file`).




        """
        if self.project_path is None:
            raise ValueError("remove_composed requires a project_path")
        path = self.project_path / "agents.composed.yaml"
        removed = False

        if key in (_load_yaml_dict(path) or {}).get("agents", {}):
            write_composed_file(path, remove_agents=[key])
            removed = True

        existing = self.config.agents.get(key)
        if existing is not None and existing.source == "composed":
            merged = dict(self.config.agents)
            del merged[key]
            self.config = self.config.model_copy(update={"agents": merged})
            removed = True

        return removed
