"""Multi-agent LangGraph graph — supervisor + PARALLEL agents with shared state.

Replaces DialogueManager + MessageBus for LangGraph mode.
Architecture:
  supervisor → runs N analysis agents in parallel via asyncio.gather
  (the legacy Agent 1 / Agent 2 pair when nothing is configured — see
  AgentRegistry / _resolve_agent_keys — or a v2 agents.yaml team)
  Each agent does a full LLM+tools loop within its task
  Supervisor waits for all of them, then reassesses metrics and continues/ends

Key: agents run in PARALLEL within each round via asyncio.gather,
sharing the same storage (thread-safe via filesystem writes).
"""

import asyncio
import json
import operator
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Callable, Literal

from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph
from typing_extensions import TypedDict

from src.agents.provider import AgentProvider, AgentRunResult
from src.config import get_logger
from src.config.settings import AgentsConfig
from src.mcp.metrics import MetricsReport, compute_metrics
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolCall,
    ToolDef,
)
from src.storage.adapter import StorageAdapter
from src.tracing import implements

if TYPE_CHECKING:
    from src.agents.registry import AgentRegistry, AgentSpec, TeamSpec

logger = get_logger(__name__)

# ──────────────────────────────────────────────────────────────────
# N-agent generalization: the legacy Agent 1 / Agent 2 pair is now just
# the default resolution of a registry-driven agent set. See
# SupervisorGraph._resolve_agent_keys for the selection rule.
# ──────────────────────────────────────────────────────────────────

_LEGACY_AGENT_KEYS: list[str] = ["analytic-1", "analytic-2"]

# Roles shaped like the default analysis pair ("agent-1", "agent-2", ...).
# A registry team qualifies as an "analysis team" (the default team, when
# none is specified) if at least one of its members has such a role.
_ANALYSIS_ROLE_RE = re.compile(r"^agent-\d+$")

# _build_context still accepts the pre-refactor semantic names "agent_1"/
# "agent_2" (some callers/tests use them) as aliases for the two default
# registry keys, so the legacy prompt text keeps being selected for them.
_LEGACY_CONTEXT_ALIASES: dict[str, str] = {
    "agent_1": "analytic-1",
    "agent_2": "analytic-2",
}


@dataclass
class AgentSlot:
    """Everything needed to run one analysis agent's turn.

    ``legacy_provider_slot`` is deliberately not a live provider instance:
    providers are built fresh every round inside ``_agent_loop`` (via
    ``SupervisorGraph._make_provider``), matching pre-refactor behavior
    exactly — including how a ``provider_factory`` that raises is
    tolerated per-round by ``asyncio.gather(..., return_exceptions=True)``
    rather than failing at graph construction time. The field is
    "agent_1"/"agent_2" for the legacy pair (call ``self._provider_factory``
    with that literal string, unchanged), or ``None`` for any other (v2
    registry) agent, which instead prefers ``create_provider_for_agent``.
    """

    key: str
    spec: "AgentSpec | None"
    display_name: str
    prompt: str
    tools: list[ToolDef]
    handlers: dict[str, Callable]
    legacy_provider_slot: str | None


class TeamState(TypedDict):
    """State shared across all agents in the supervisor graph."""

    messages: Annotated[list[dict], operator.add]
    # Team-level budget tracking (shared across all agents)
    total_calls: int  # cumulative LLM calls across whole team
    total_writes: int  # cumulative writes (elements + relationships)
    total_cost: float  # cumulative cost across whole team
    # Per-agent counters (for logging only, not budgeting), keyed by
    # registry agent key (e.g. "analytic-1"). Each value has shape
    # {"calls": int, "cost": float, "task": str, "active": bool}.
    # Replaces the old fixed agent1_calls/agent2_calls/agent1_cost/
    # agent2_cost/agent1_task/agent2_task fields — see
    # SupervisorGraph._migrate_checkpoint_agents for old-checkpoint
    # backward compatibility.
    agents: dict[str, dict]
    # Metrics tracked across the team
    last_metrics: dict | None
    prev_metrics: dict | None  # metrics from previous round for staleness detection
    stale_count: int  # consecutive rounds without metric improvement
    # Control
    round_num: int
    max_rounds: int
    start_time: float
    max_time_seconds: float
    status: str  # "running", "complete", "timeout", "stalled"
    last_activity: float


@implements("CA-003")
class SupervisorGraph:
    """Builds and runs the multi-agent LangGraph supervisor with PARALLEL agents.

    Usage:
        graph = SupervisorGraph(storage, config, provider_factory, ...)
        result = await graph.run(initial_task)
    """

    def __init__(
        self,
        storage: StorageAdapter,
        config: AgentsConfig,
        provider_factory: Callable[[str], LLMProvider],
        agent1_prompt: str,
        agent2_prompt: str,
        agent1_tools: list[ToolDef],
        agent2_tools: list[ToolDef],
        agent1_handlers: dict[str, Callable],
        agent2_handlers: dict[str, Callable],
        max_llm_calls: int = 30,
        log_dir: Path | None = None,
        project_path: Path | None = None,
        source_dir: str = "",
        ci_threshold: float | None = None,
        team: str | None = None,
        agent_keys: list[str] | None = None,
    ) -> None:
        self._storage = storage
        self._config = config
        self._provider_factory = provider_factory
        self._agent1_prompt = agent1_prompt
        self._agent2_prompt = agent2_prompt
        self._agent1_tools = agent1_tools
        self._agent2_tools = agent2_tools
        self._agent1_handlers = agent1_handlers
        self._agent2_handlers = agent2_handlers
        self._user_ci_threshold = ci_threshold
        self._max_llm_calls = max_llm_calls
        self._log_dir = log_dir
        self._project_path = project_path
        self._source_dir = source_dir
        self._graph: CompiledStateGraph | None = None
        self._helper_counter = 0
        self._helper_tasks: list[asyncio.Task] = []

        # ── N-agent generalization ──
        # self._agent_keys: ordered registry keys of the analysis agents to
        # run (default: the legacy Agent 1/Agent 2 pair — see
        # _resolve_agent_keys for the exact rule).
        # self._agents: built slot (provider/prompt/tools/handlers) per key.
        registry = self._load_registry()
        self._agent_keys: list[str] = self._resolve_agent_keys(
            registry, team, agent_keys
        )
        self._agents: dict[str, AgentSlot] = {
            key: self._build_agent_slot(key, registry.get_agent(key))
            for key in self._agent_keys
        }

        self._build_graph()

    # ═══════════════════════════════════════════════════════════════
    # Registry-driven agent set (N-agent generalization)
    # ═══════════════════════════════════════════════════════════════

    def _load_registry(self) -> "AgentRegistry":
        """Load the agent registry for ``self._project_path``.

        Falls back to the hardcoded defaults (identical content to the
        registry's ``AgentRegistry.from_dict({})``) when no project path
        is set, or the project's ``agents.yaml`` fails to load/validate —
        this method never raises.
        """
        from src.agents.registry import AgentRegistry

        if not self._project_path:
            return AgentRegistry.from_dict({})
        try:
            return AgentRegistry.load(self._project_path)
        except Exception:
            return AgentRegistry.from_dict({})

    def _resolve_agent_keys(
        self,
        registry: "AgentRegistry",
        team: str | None,
        agent_keys: list[str] | None,
    ) -> list[str]:
        """Resolve the ordered set of analysis-agent keys to run.

        Precedence:
          1. ``agent_keys``, verbatim, if given.
          2. ``team``'s members whose role looks like "agent-<N>" (the
             shape of the legacy Agent 1 / Agent 2 pair — see
             ``_ANALYSIS_ROLE_RE``), if ``team`` is given and resolves to
             at least one such member.
          3. No ``team`` given: the first registry team (declaration
             order) that has such members. For the hardcoded defaults
             (``AgentRegistry`` with no v2 ``agents.yaml``) this is the
             "product" team's analytic-1 (role "agent-1") / analytic-2
             (role "agent-2") — i.e. identical to today when nothing is
             configured.
          4. Contract 6.4e — no team qualified under 2/3 (a methodology-
             driven v2 registry, e.g. from ``spec-editor init``, declares
             roles by their own domain names — "analyst", "developer",
             ... — not the legacy "agent-<N>" shape, so 2/3 never match
             it): every registry agent whose ``role_ref`` (or ``role``,
             when no ``role_ref`` is set) names a methodology role with
             ``analysis: true``, in registry declaration order. This is
             ``compose_team``'s third call site (see
             ``Product/v1-design-and-plan.md``'s owner decision 8) — it
             only *selects* among already-registered agents, never
             composes a new one.
          5. Otherwise (no team qualifies, and no analysis-role agents
             exist either): the legacy hardcoded pair
             ``["analytic-1", "analytic-2"]``, so behavior/tests are
             unchanged even for a registry that doesn't define either.
        """
        if agent_keys:
            return list(agent_keys)

        def _analysis_members(team_spec: "TeamSpec") -> list[str]:
            members = []
            for key in team_spec.agents:
                agent = registry.get_agent(key)
                if agent is not None and _ANALYSIS_ROLE_RE.match(agent.role or ""):
                    members.append(key)
            return members

        if team:
            team_spec = registry.get_team(team)
            if team_spec is not None:
                members = _analysis_members(team_spec)
                if members:
                    return members
        else:
            for team_spec in registry.list_teams():
                members = _analysis_members(team_spec)
                if members:
                    return members

        analysis_role_agents = self._analysis_role_agents(registry)
        if analysis_role_agents:
            return analysis_role_agents

        return list(_LEGACY_AGENT_KEYS)

    @staticmethod
    def _analysis_role_agents(registry: "AgentRegistry") -> list[str]:
        """Registry agents whose ``role_ref`` (or ``role``, when no
        ``role_ref`` is set) names a role with ``analysis: true``, in
        ``registry.list_agents()`` declaration order (contract 6.4e).
        """
        result: list[str] = []
        for agent in registry.list_agents():
            role_name = agent.role_ref or agent.role
            if not role_name:
                continue
            role = registry.get_role(role_name)
            if role is not None and role.analysis:
                result.append(agent.key)
        return result

    def _build_agent_slot(self, key: str, spec: "AgentSpec | None") -> AgentSlot:
        """Build the provider/prompt/tools/handlers for one analysis agent.

        The two legacy keys reuse the exact objects passed into the
        constructor (``agent1_prompt``/``agent2_tools``/``agent1_handlers``/
        etc.) so behavior for the default pair is unchanged. Any other
        (v2 registry) agent key gets its prompt/tools resolved from its
        skill via ``_resolve_extra_agent`` (the same skill-lookup
        mechanism ``_spawn_helper`` already uses for helper agents).
        """
        if key == "analytic-1":
            return AgentSlot(
                key=key,
                spec=spec,
                display_name="Agent 1",
                prompt=self._agent1_prompt,
                tools=self._agent1_tools,
                handlers=self._agent1_handlers,
                legacy_provider_slot="agent_1",
            )
        if key == "analytic-2":
            return AgentSlot(
                key=key,
                spec=spec,
                display_name="Agent 2",
                prompt=self._agent2_prompt,
                tools=self._agent2_tools,
                handlers=self._agent2_handlers,
                legacy_provider_slot="agent_2",
            )

        prompt, tools, handlers = self._resolve_extra_agent(spec)
        return AgentSlot(
            key=key,
            spec=spec,
            display_name=(spec.name if spec is not None else key),
            prompt=prompt,
            tools=tools,
            handlers=handlers,
            legacy_provider_slot=None,
        )

    def _resolve_extra_agent(
        self, spec: "AgentSpec | None"
    ) -> tuple[str, list[ToolDef], dict[str, Callable]]:
        """Resolve prompt/tools/handlers for an agent beyond the legacy pair.

        Mirrors ``_spawn_helper``'s existing skill lookup: tries the
        agent's first declared skill for a prompt + tool-name restriction,
        and otherwise falls back to Agent 1's full prompt/tools/handlers
        (same fallback ``_spawn_helper`` uses when no skill is found).
        """
        skill_prompt = ""
        skill_tool_names: set[str] | None = None
        skill_name = spec.skills[0] if spec is not None and spec.skills else None

        if skill_name and self._project_path:
            try:
                from src.config.skills import SkillsRegistry

                skills_dir = Path(self._project_path) / "skills"
                file_path = Path(self._project_path) / "skills.yaml"
                skills_paths: list[Path] = []
                if skills_dir.is_dir():
                    skills_paths.append(skills_dir)
                if file_path.exists():
                    skills_paths.append(file_path)
                if skills_paths:
                    skills_registry = SkillsRegistry(skills_paths)
                    skill = skills_registry.get(skill_name)
                    if skill:
                        skill_prompt = skill.prompt
                        skill_tool_names = set(skill.tools) if skill.tools else None
            except Exception:
                pass

        prompt = skill_prompt or self._agent1_prompt
        tools = list(self._agent1_tools)
        handlers = dict(self._agent1_handlers)
        if skill_tool_names:
            tools = [t for t in tools if t.name in skill_tool_names]
            handlers = {k: v for k, v in handlers.items() if k in skill_tool_names}
        return prompt, tools, handlers

    def _make_provider(self, agent_key: str) -> LLMProvider:
        """Build a fresh LLM provider for ``agent_key`` for this round.

        Matches pre-refactor behavior of building a new provider on every
        ``_agent_loop`` call rather than caching one — this is what lets
        ``asyncio.gather(..., return_exceptions=True)`` tolerate a failing
        ``provider_factory``/registry lookup per-round instead of at
        graph construction time.

        Precedence: the legacy pair always uses
        ``self._provider_factory("agent_1"/"agent_2")`` unchanged. Any
        other agent prefers the registry-aware
        ``create_provider_for_agent`` and falls back to
        ``self._provider_factory(agent_key)`` (today's config path) if
        that raises or no project path is set.
        """
        slot = self._agents.get(agent_key)
        legacy_slot = slot.legacy_provider_slot if slot is not None else None
        if legacy_slot is not None:
            return self._provider_factory(legacy_slot)

        if self._project_path is not None:
            try:
                from src.providers import create_provider_for_agent

                return create_provider_for_agent(self._project_path, agent_key)
            except Exception:
                pass
        return self._provider_factory(agent_key)

    @staticmethod
    def _agent_activation_rule(
        role: str, creation_needed: bool, linking_needed: bool
    ) -> bool:
        """Per-agent activation, generalizing the legacy agent1_active/
        agent2_active rule to every configured analysis agent.

        - role "agent-1" (the default creator/analyst role): active when
          there is uncovered work — missing aspects or low connectivity.
          Exactly today's ``agent1_active`` condition.
        - role "agent-2" (the default cross-aspect linker role): active
          when there are orphan elements to connect. Exactly today's
          ``agent2_active`` condition.
        - any other role (a team with more than the two default analysis
          agents, or a role that isn't shaped like "agent-<N>"): active
          on EITHER condition — an unspecialized agent picks up whichever
          kind of work is available.
        """
        if role == "agent-1":
            return creation_needed
        if role == "agent-2":
            return linking_needed
        return creation_needed or linking_needed

    def _build_graph(self) -> None:
        """Build the graph.

        Flow:
          supervisor → runs agents in parallel (inside the node) → self-loop
          supervisor → finalize → END

        The supervisor node handles everything: metric computation,
        parallel agent dispatch, and completion decisions.
        """
        builder = StateGraph(TeamState)

        builder.add_node("supervisor", self._supervisor_node)
        builder.add_node("finalize", self._finalize_node)

        builder.set_entry_point("supervisor")

        # Supervisor either loops back to itself or goes to finalize
        builder.add_conditional_edges(
            "supervisor",
            self._route_supervisor,
            {"supervisor": "supervisor", "finalize": "finalize"},
        )

        builder.add_edge("finalize", END)

        self._graph = builder.compile()

    async def run(self, initial_task: str, resume: bool = False) -> dict:
        """Run the multi-agent team.

        Args:
            initial_task: Task for agents.
            resume: If True, restore from checkpoint and continue.
                    If False (default), start fresh.
        """
        start_time = time.monotonic()

        # Try to restore from checkpoint
        checkpoint = self._load_checkpoint() if resume else None
        agents_state: dict[str, dict] = {}
        if checkpoint:
            initial_messages = checkpoint.get("messages", [])
            agents_state = self._migrate_checkpoint_agents(checkpoint)
            logger.info(
                "checkpoint_restored",
                round=checkpoint.get("round_num", 0),
                calls={key: a.get("calls", 0) for key, a in agents_state.items()},
                elements=checkpoint.get("last_metrics", {}).get("total_elements", "?"),
            )
            print(
                f"[RESUME] Restored checkpoint: "
                f"round {checkpoint.get('round_num', 0)}, "
                f"{checkpoint.get('last_metrics', {}).get('total_elements', '?')} elements, "
                f"${checkpoint.get('total_cost', 0):.4f} spent",
                flush=True,
            )
        else:
            initial_messages = [
                {"role": "user", "content": initial_task},
            ]

        # Ensure every currently configured agent has an entry — covers a
        # fresh run (agents_state starts empty) and a checkpoint that
        # predates one of today's configured agent keys.
        for key in self._agent_keys:
            agents_state.setdefault(
                key, {"calls": 0, "cost": 0.0, "task": "", "active": False}
            )

        # Invariant: total_calls/total_cost must equal the sum of the
        # per-agent counters. A restored checkpoint's own total_calls/
        # total_cost fields are only used when they agree with that sum —
        # an old or corrupted checkpoint that disagrees (e.g. one written
        # by the pre-fix double-counting code) is overridden by the sum,
        # with a warning, rather than propagating a stale figure.
        sum_calls = sum(a.get("calls", 0) for a in agents_state.values())
        sum_cost = sum(a.get("cost", 0.0) for a in agents_state.values())
        if checkpoint:
            checkpoint_calls = checkpoint.get("total_calls", 0)
            checkpoint_cost = checkpoint.get("total_cost", 0.0)
            if checkpoint_calls != sum_calls or abs(checkpoint_cost - sum_cost) > 1e-9:
                logger.warning(
                    "checkpoint_total_mismatch",
                    checkpoint_total_calls=checkpoint_calls,
                    sum_agents_calls=sum_calls,
                    checkpoint_total_cost=checkpoint_cost,
                    sum_agents_cost=sum_cost,
                )
            total_calls, total_cost = sum_calls, sum_cost
        else:
            total_calls, total_cost = 0, 0.0

        initial_state: TeamState = {
            "messages": initial_messages,
            "total_calls": total_calls,
            "total_writes": checkpoint.get("total_writes", 0) if checkpoint else 0,
            "total_cost": total_cost,
            "agents": agents_state,
            "last_metrics": checkpoint.get("last_metrics") if checkpoint else None,
            "prev_metrics": checkpoint.get("prev_metrics") if checkpoint else None,
            "stale_count": checkpoint.get("stale_count", 0) if checkpoint else 0,
            "round_num": checkpoint.get("round_num", 0) if checkpoint else 0,
            "max_rounds": 8,
            "start_time": start_time,
            "max_time_seconds": self._config.max_time_minutes * 60,
            "status": "running",
            "last_activity": start_time,
        }

        # Only delete checkpoint on fresh start — resume keeps it for crash recovery
        if not resume:
            self._delete_checkpoint()

        try:
            result = await self._graph.ainvoke(initial_state)
        except Exception as exc:
            logger.error("supervisor_graph_error", error=str(exc))
            # Keep the per-round checkpoint written by _supervisor_node so that
            # --resume can recover; overwriting it with initial_state and then
            # deleting it (the previous behaviour) made recovery impossible.
            return {"status": "error", "error": str(exc)}

        # Clean up checkpoint on successful completion (both fresh and resume)
        self._delete_checkpoint()

        return result

    @staticmethod
    def _migrate_checkpoint_agents(checkpoint: dict) -> dict[str, dict]:
        """Migrate a checkpoint's per-agent counters to the ``agents`` shape.

        New-format checkpoints already have an ``agents`` dict and are
        returned as a shallow copy, unchanged. Old-format checkpoints
        (pre-N-agent-refactor) carry flat ``agent1_calls``/``agent2_calls``/
        ``agent1_cost``/``agent2_cost``/``agent1_task``/``agent2_task``
        fields; these are migrated onto ``analytic-1``/``analytic-2`` (the
        ``agent_1``/``agent_2`` targets in
        ``src.agents.registry.LEGACY_KEY_MAP``).
        """
        from src.agents.registry import LEGACY_KEY_MAP

        existing = checkpoint.get("agents")
        if isinstance(existing, dict):
            return dict(existing)

        agents: dict[str, dict] = {}
        for legacy_prefix, default_key in (
            ("agent1", LEGACY_KEY_MAP["agent_1"]),
            ("agent2", LEGACY_KEY_MAP["agent_2"]),
        ):
            calls = checkpoint.get(f"{legacy_prefix}_calls")
            cost = checkpoint.get(f"{legacy_prefix}_cost")
            task = checkpoint.get(f"{legacy_prefix}_task")
            if calls is None and cost is None and task is None:
                continue
            agents[default_key] = {
                "calls": calls or 0,
                "cost": cost or 0.0,
                "task": task or "",
                "active": False,
            }
        return agents

    # ═══════════════════════════════════════════════════════════════
    # Supervisor Node
    # ═══════════════════════════════════════════════════════════════

    async def _supervisor_node(self, state: TeamState) -> dict:
        """Supervisor: compute metrics, decide which agents to run,
        run them IN PARALLEL via asyncio.gather, then return updated state.

        Budget model:
        - Hard limit: total_calls >= max_llm_calls * 3  → stop
        - Cost efficiency: cost_per_write > $0.02 and total_writes >= 5 → stop
        - Round limit: round_num >= max_rounds → stop if orphans==0 or CI>=0.7
        - Idle: agents self-stop after 15 no-op calls (inside _agent_loop)
        - report_complete + orphans==0 → stop
        """
        now = time.monotonic()

        # ── Inject answered questions into agent context ──
        self._inject_answered_questions(state)

        # Timeout check
        if now - state["start_time"] > state["max_time_seconds"]:
            return {"status": "timeout"}

        # Compute metrics
        try:
            m = compute_metrics(self._storage)
            state["last_metrics"] = m.model_dump()
        except Exception:
            pass

        metrics = state.get("last_metrics", {})
        orphans = metrics.get("orphan_elements", 999)
        connectivity = metrics.get("connectivity_index", 0)
        unparented = metrics.get("unparented_elements", 0)
        total = metrics.get("total_elements", 0)
        non_src = total - metrics.get("aspects", {}).get("sources", 0)

        # ── Budget checks (team-level, not per-agent) ──

        total_calls = state.get("total_calls", 0)
        total_writes = state.get("total_writes", 0)
        total_cost = state.get("total_cost", 0.0)

        # Soft limit: stop if no metric improvement after N consecutive checks
        STALE_LIMIT = 3  # consecutive rounds without improvement → stalled
        prev_metrics = state.get("prev_metrics")
        stale_count = state.get("stale_count", 0)

        # Compare current metrics with previous to detect improvement
        improved = False
        if prev_metrics:
            prev_elements = prev_metrics.get("total_elements", 0)
            prev_relationships = prev_metrics.get("total_relationships", 0)
            prev_ci = prev_metrics.get("connectivity_index", 0)
            prev_orphans = prev_metrics.get("orphan_elements", 999)

            curr_elements = metrics.get("total_elements", 0)
            curr_relationships = metrics.get("total_relationships", 0)
            curr_ci = metrics.get("connectivity_index", 0)
            curr_orphans = metrics.get("orphan_elements", 999)

            improved = (
                curr_elements > prev_elements
                or curr_relationships > prev_relationships
                or curr_ci > prev_ci
                or (curr_orphans < prev_orphans and curr_orphans < 999)
            )

        if improved:
            stale_count = 0
            logger.info("supervisor_metrics_improved", reset_stale=True)
        elif total_calls > 0:  # Don't count the initial state
            stale_count += 1

        if stale_count >= STALE_LIMIT:
            logger.info(
                "supervisor_stale_limit",
                stale_count=stale_count,
                limit=STALE_LIMIT,
                ci=connectivity,
                orphans=orphans,
            )
            return {
                "status": "stalled",
                "stale_count": stale_count,
            }

        # Save current metrics as prev for next round
        state["prev_metrics"] = dict(metrics)
        state["stale_count"] = stale_count

        # Cost efficiency: stop if each write is too expensive
        cost_per_write = total_cost / max(total_writes, 1)
        COST_THRESHOLD = 0.02  # $0.02 per write
        if total_writes >= 5 and cost_per_write > COST_THRESHOLD:
            logger.info(
                "supervisor_cost_threshold",
                cost_per_write=f"${cost_per_write:.4f}",
                total_writes=total_writes,
                total_cost=f"${total_cost:.4f}",
            )
            return {"status": "complete"}

        # ── Quality checks ──

        # Stalled: no activity for 60s and no progress
        if now - state["last_activity"] > 60 and non_src > 0:
            logger.info("supervisor_stalled")
            return {"status": "stalled"}

        # Round limit: stop if quality is sufficient
        if state["round_num"] >= state["max_rounds"]:
            round_ci_min = self._user_ci_threshold if self._user_ci_threshold else 0.7
            if (orphans == 0 and unparented == 0) or connectivity >= round_ci_min:
                return {"status": "complete"}
            # Continue but log warning
            logger.info(
                "supervisor_round_limit_reached",
                round=state["round_num"],
                orphans=orphans,
                ci=connectivity,
            )

        # Agent declared completion — verify with metrics
        if self._has_report_complete(state):
            import math

            # Use user-provided threshold, or compute dynamically
            if self._user_ci_threshold is not None:
                ci_threshold = self._user_ci_threshold
            else:
                # Dynamic threshold based on spec size and complexity
                num_elements = max(metrics.get("total_elements", 0), 10)
                num_aspects = max(
                    len([a for a, c in metrics.get("aspects", {}).items() if c > 0]), 2
                )
                # Base: 2.5 for small specs, scaled by log of element count
                # Larger specs need more connections to be considered "complete"
                ci_threshold = round(2.5 + math.log(max(num_elements, 10)) * 0.5, 2)
                # Floor at 2.5, cap at 5.0 — beyond this, diminishing returns
                ci_threshold = max(2.5, min(ci_threshold, 5.0))
            if orphans == 0 and unparented == 0 and connectivity >= ci_threshold:
                logger.info(
                    "supervisor_report_complete_verified",
                    ci=connectivity,
                    threshold=ci_threshold,
                    unparented=unparented,
                )
                return {"status": "complete"}
            else:
                logger.info(
                    "supervisor_report_complete_rejected",
                    orphans=orphans,
                    unparented=unparented,
                    ci=connectivity,
                    threshold=ci_threshold,
                )

        # ── Decide which agents to activate ──

        metrics_aspects = metrics.get("aspects", {})
        missing_aspects = self._get_missing_aspects(metrics_aspects)
        creation_needed = bool(missing_aspects) or connectivity < 0.5
        linking_needed = orphans > 0 and non_src > 0

        # Per-agent activation — generalizes the legacy agent1_active/
        # agent2_active rule (see _agent_activation_rule) to every
        # configured analysis agent, in self._agent_keys order.
        active: dict[str, bool] = {}
        for key in self._agent_keys:
            slot = self._agents[key]
            role = slot.spec.role if slot.spec is not None else ""
            active[key] = self._agent_activation_rule(
                role, creation_needed, linking_needed
            )

        # If nothing specific, let every agent work (same fallback as before).
        if not any(active.values()):
            active = dict.fromkeys(self._agent_keys, True)

        # Don't activate agents with no prompt/tools (disabled) —
        # generalizes the legacy "no Agent 2 prompt/tools -> agent2
        # disabled" check to every agent.
        for key in self._agent_keys:
            slot = self._agents[key]
            if active.get(key) and (not slot.prompt or not slot.tools):
                active[key] = False

        # ── Prepare and run ──

        new_round = state["round_num"] + 1

        agents_state = state.setdefault("agents", {})
        for key in self._agent_keys:
            agent_state = agents_state.setdefault(
                key, {"calls": 0, "cost": 0.0, "task": "", "active": False}
            )
            agent_state["active"] = active.get(key, False)
            agent_state["task"] = (
                self._build_context(metrics, key) if active.get(key) else ""
            )

        active_keys = [key for key in self._agent_keys if active.get(key)]
        active_label = (
            " + ".join(self._agents[key].display_name for key in active_keys)
            if active_keys
            else "(none)"
        )

        print(
            f"\n[SUPERVISOR] Round {new_round}: {active_label}"
            f" | {total} el, {metrics.get('total_relationships', 0)} rel, "
            f"CI={connectivity:.2f}, orphans={orphans}"
            f" | ${cost_per_write:.4f}/write"
            f" | ${total_cost:.4f} total, {total_calls} calls",
            flush=True,
        )

        # ── Run agents IN PARALLEL with shared message bus ──
        shared_messages: list[dict] = []

        # Inject request_helper spawner
        async def _spawner(role: str, task: str) -> dict:
            return await self._spawn_helper(role, task, shared_messages)

        # Per-round budget: soft cap prevents single round from going wild
        per_agent_budget = max(10, self._max_llm_calls // max(len(active_keys), 1))

        tasks = []
        for key in active_keys:
            slot = self._agents[key]
            handlers = dict(slot.handlers)
            handlers["request_helper"] = _spawner
            tasks.append(
                self._agent_loop(
                    state=state,
                    agent_key=key,
                    agent_name=slot.display_name,
                    system_prompt=slot.prompt,
                    tools=slot.tools,
                    handlers=handlers,
                    task=agents_state[key]["task"],
                    shared_messages=shared_messages,
                    max_calls=per_agent_budget,
                )
            )

        # Wait for all agents in parallel
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Aggregate results — accumulate team-level counters from each
        # agent's exact per-round deltas only. Invariant maintained here:
        # total_cost == sum(agents[*].cost) (and likewise for total_calls)
        # at every round boundary — never re-add an agent's past cumulative
        # cost/calls, which is what the pre-fix code did.
        team_deltas = {"total_calls": 0, "total_writes": 0, "total_cost": 0.0}
        for key, result in zip(active_keys, results, strict=True):
            if isinstance(result, Exception):
                logger.error("agent_loop_error", agent=key, error=str(result))
                continue
            if isinstance(result, dict):
                agent_state = agents_state.setdefault(
                    key, {"calls": 0, "cost": 0.0, "task": "", "active": False}
                )
                calls_delta = result.get("calls_delta", 0)
                cost_delta = result.get("cost_delta", 0.0)
                writes_delta = result.get("writes_delta", 0)
                agent_state["calls"] = agent_state.get("calls", 0) + calls_delta
                agent_state["cost"] = agent_state.get("cost", 0.0) + cost_delta

                # Team totals: sum of this round's deltas over active agents.
                team_deltas["total_calls"] += calls_delta
                team_deltas["total_cost"] += cost_delta
                team_deltas["total_writes"] += writes_delta

        # Apply accumulated team deltas — the only mutation of team totals.
        for tkey in ("total_calls", "total_writes", "total_cost"):
            state[tkey] = state.get(tkey, 0) + team_deltas[tkey]

        # Save checkpoint after round for crash recovery
        self._save_checkpoint(state)

        return {
            "round_num": new_round,
            "last_activity": time.monotonic(),
            "messages": shared_messages,
            "total_calls": state.get("total_calls", 0),
            "total_writes": state.get("total_writes", 0),
            "total_cost": state.get("total_cost", 0.0),
            "agents": agents_state,
            "stale_count": state.get("stale_count", 0),
            "prev_metrics": state.get("prev_metrics"),
            "status": "running",
        }

    # ═══════════════════════════════════════════════════════════════
    # Agent Loop (runs inside supervisor node, called via asyncio.gather)
    # ═══════════════════════════════════════════════════════════════

    async def _agent_loop(
        self,
        state: TeamState,
        agent_key: str,
        agent_name: str,
        system_prompt: str,
        tools: list[ToolDef],
        handlers: dict[str, Callable],
        task: str,
        shared_messages: list[dict],
        max_calls: int = 10,
    ) -> dict:
        """Run a full LLM+tools loop for one agent.

        Returns this round's exact deltas (``calls_delta``/``cost_delta``/
        ``writes_delta``, computed from this round's LLM responses only)
        plus the agent's new cumulative ``calls``/``cost`` counters. The
        caller (``_supervisor_node``) must add only the deltas onto team
        and per-agent totals, preserving the invariant
        ``total_cost == sum(agents[*].cost)`` at every round boundary.
        Messages are written directly to shared_messages so the sibling
        agent sees them in real-time.
        """
        from src.agents.base import _call_handler, _format_tool_result

        provider = self._make_provider(agent_key)

        max_calls_this_round = max_calls
        calls_this_round = 0
        consecutive_noop = 0
        round_writes = 0
        round_cost = 0.0
        agent_snapshot = state.get("agents", {}).get(agent_key, {})
        local_calls = agent_snapshot.get("calls", 0)
        local_cost = agent_snapshot.get("cost", 0.0)

        # Add task message to shared bus immediately so sibling sees it
        if task:
            shared_messages.append({"role": "user", "content": task, "_agent": agent_name})

        while calls_this_round < max_calls_this_round:
            # Check team-level hard limit (shared budget)
            hard_limit = self._max_llm_calls * 3
            if state.get("total_calls", 0) + calls_this_round >= hard_limit:
                break

            # Build messages for LLM:
            # - system prompt
            # - state["messages"] (from previous rounds, frozen snapshot)
            # - shared_messages (real-time updates from BOTH agents this round)
            provider_messages = [
                Message(role=MessageRole.SYSTEM, content=system_prompt)
            ]

            # Previous rounds' messages — filtered for THIS agent only
            for m in state["messages"]:
                # Skip messages from the OTHER agent (to keep thinking-mode context pure)
                msg_agent = m.get("_agent", "")
                if msg_agent and msg_agent != agent_name:
                    continue
                role = MessageRole(m["role"])
                tc_list = None
                if "tool_calls" in m:
                    tc_list = [ToolCall(**tc) for tc in m["tool_calls"]]
                provider_messages.append(
                    Message(
                        role=role,
                        content=m.get("content") or "",
                        tool_calls=tc_list,
                        tool_call_id=m.get("tool_call_id"),
                        reasoning_content=m.get("reasoning_content"),
                    )
                )

            # Real-time shared messages from BOTH agents this round
            # Take a snapshot to avoid race conditions during iteration.
            # Filter to only include messages from THIS agent — DeepSeek thinking
            # mode requires reasoning_content on the LAST assistant message, and
            # mixing Agent 2's non-thinking messages breaks this.
            snapshot = [m for m in shared_messages
                        if m.get("_agent", agent_name) == agent_name]
            for m in snapshot:
                role = MessageRole(m["role"])
                tc_list = None
                if "tool_calls" in m:
                    tc_list = [ToolCall(**tc) for tc in m["tool_calls"]]
                provider_messages.append(
                    Message(
                        role=role,
                        content=m.get("content") or "",
                        tool_calls=tc_list,
                        tool_call_id=m.get("tool_call_id"),
                        reasoning_content=m.get("reasoning_content"),
                    )
                )

            tools_for_llm = tools if provider.supports_tools() else None

            try:
                response = await provider.complete(
                    messages=provider_messages, tools=tools_for_llm
                )
            except Exception as exc:
                logger.error(f"{agent_name}_llm_error", error=str(exc))
                shared_messages.append(
                    {"role": "assistant", "content": f"Error: {exc}", "_agent": agent_name}
                )
                break

            # Update counters
            local_calls += 1
            calls_this_round += 1
            prompt_tokens = response.usage.prompt_tokens
            completion_tokens = response.usage.completion_tokens
            cost = (prompt_tokens * 0.14 + completion_tokens * 0.28) / 1_000_000
            local_cost += cost
            round_cost += cost

            # Reasoning
            if response.content and response.content.strip():
                text = response.content.strip()[:200]
                print(f"[{agent_name.upper()}] 💬 {text}", flush=True)

            # Build assistant message
            assistant_msg: dict = {
                "role": "assistant",
                "content": response.content or "",
                "_agent": agent_name,  # tag for per-agent message filtering
            }
            if response.tool_calls:
                assistant_msg["tool_calls"] = [
                    tc.model_dump() for tc in response.tool_calls
                ]
            # Preserve reasoning_content — DeepSeek thinking mode requires it back
            if response.reasoning_content:
                assistant_msg["reasoning_content"] = response.reasoning_content

            # Write to shared bus — sibling agent will see this on its next LLM call
            shared_messages.append(assistant_msg)

            # If no tool calls — agent is done for this round
            if not response.tool_calls:
                break

            # Execute tools
            batch_writes = 0
            for tc_data in assistant_msg["tool_calls"]:
                tc = ToolCall(**tc_data)
                handler = handlers.get(tc.name)
                if handler is None:
                    result = {"error": f"Unknown tool: {tc.name}"}
                else:
                    try:
                        result = await _call_handler(handler, tc.arguments)
                    except Exception as exc:
                        result = {"error": str(exc)}
                        logger.error(
                            "tool_error",
                            agent=agent_name,
                            tool=tc.name,
                            error=str(exc),
                        )

                if tc.name in (
                    "write_element",
                    "add_relationship",
                    "remove_relationship",
                ):
                    batch_writes += 1

                if tc.name in ("run_validate", "run_metrics"):
                    try:
                        res_msg = _format_tool_result(tc.name, result)
                        if res_msg:
                            print(
                                f"[{agent_name.upper()}]   ↳ {res_msg}",
                                flush=True,
                            )
                    except Exception:
                        pass

                shared_messages.append(
                    {
                        "role": "tool",
                        "content": json.dumps(result, ensure_ascii=False, default=str),
                        "tool_call_id": tc.id,
                        "_agent": agent_name,
                    }
                )

            round_writes += batch_writes

            if batch_writes > 0:
                consecutive_noop = 0
            else:
                consecutive_noop += 1

            # Auto-inject metrics snapshot every 5 calls so agents see progress
            # without having to explicitly call run_metrics
            if calls_this_round > 0 and calls_this_round % 5 == 0:
                try:
                    from src.mcp.metrics import compute_metrics

                    ms = compute_metrics(self._storage)
                    summary = (
                        f"[AUTO-METRICS] {ms.total_elements} elements, "
                        f"{ms.total_relationships} relationships, "
                        f"CI={ms.connectivity_index:.2f}, "
                        f"orphans={ms.orphan_elements}"
                    )
                    shared_messages.append({"role": "user", "content": summary, "_agent": agent_name})
                except Exception:
                    pass

            if consecutive_noop >= 15 and local_cost > 0.02:
                print(
                    f"[{agent_name.upper()}] ⚠ Idle — {consecutive_noop} calls "
                    f"without writes, yielding round",
                    flush=True,
                )
                break

            # Log
            tool_names = [tc.name for tc in (response.tool_calls or [])]
            n_writes = sum(1 for n in tool_names if n == "write_element")
            n_rels = sum(
                1
                for n in tool_names
                if n in ("add_relationship", "remove_relationship")
            )
            n_reads = sum(1 for n in tool_names if n == "read_element")
            parts = []
            if n_writes:
                parts.append(f"+{n_writes} elements")
            if n_rels:
                parts.append(f"{n_rels} relationships")
            if n_reads and not n_writes:
                parts.append(f"reads {n_reads} elements")
            display = (
                "; ".join(parts)
                if parts
                else (", ".join(tool_names[:4]) if tool_names else "response")
            )

            total_tok = prompt_tokens + completion_tokens
            print(
                f"[{agent_name.upper()}] call #{local_calls} "
                f"({total_tok} tok, ~${cost:.4f}, total ${local_cost:.4f})"
                f": {display}",
                flush=True,
            )

        # Return this round's exact deltas plus this agent's new cumulative
        # counters — see the docstring invariant. ``calls``/``cost`` are
        # this agent's new all-time totals (for logging/inspection only);
        # the deltas are what the caller must add to team/per-agent state.
        return {
            "agent_key": agent_key,
            "calls_delta": calls_this_round,
            "cost_delta": round_cost,
            "writes_delta": round_writes,
            "calls": local_calls,
            "cost": local_cost,
        }

    # ═══════════════════════════════════════════════════════════════
    # Helper Agents (sub-agents spawned via request_helper)
    # ═══════════════════════════════════════════════════════════════

    async def _spawn_helper(
        self, role: str, task: str, shared_messages: list[dict]
    ) -> dict:
        """Spawn a helper agent that runs in parallel with main agents.

        The helper gets a specialized prompt from skills.yaml (if available)
        and its own tool set. Results are written to shared_messages so
        main agents see them in real-time.

        Called as the spawner function for request_helper tool.
        """
        # Clean up completed helper tasks
        self._helper_tasks = [t for t in self._helper_tasks if not t.done()]
        if len(self._helper_tasks) >= 8:
            return {
                "status": "error",
                "message": "Helper limit reached (8). Wait for existing helpers.",
            }

        self._helper_counter += 1
        helper_name = f"Helper-{role}-{self._helper_counter}"

        # Get skill prompt if available
        skill_name = None  # track which skill was loaded (for logging)
        skill_prompt = ""
        skill_tool_names = None
        if self._project_path:
            # Prefer skills/ directory; also load skills.yaml from root
            # if it still exists (legacy compat).
            skills_dir = self._project_path / "skills"
            file_path = self._project_path / "skills.yaml"
            if skills_dir.is_dir():
                skills_paths: list[Path] = [skills_dir]
                if file_path.exists():
                    skills_paths.append(file_path)
            elif file_path.exists():
                skills_paths = [file_path]
            else:
                skills_paths = []

            if skills_paths:
                from src.config.skills import SkillsRegistry

                registry = SkillsRegistry(skills_paths)
                skill = registry.get(role)

                # Fuzzy match if exact match fails (agents use shorthand roles)
                if skill is None:
                    role_lower = role.lower()
                    for skill_obj in registry._skills.values():
                        sk_lower = skill_obj.name.lower()
                        # Match: "scenarios" ↔ "scenario_decomposer"
                        # Match: "UI" ↔ "ui_navigator"
                        # Match: "metrics" ↔ "metrics_linker"
                        if role_lower in sk_lower or sk_lower in role_lower:
                            skill = skill_obj
                            break

                if skill:
                    skill_name = skill.name
                    skill_prompt = skill.prompt
                    skill_tool_names = set(skill.tools) if skill.tools else None
                    logger.info(
                        "helper_skill_loaded",
                        helper=helper_name,
                        skill=skill_name,
                        tools_count=len(skill_tool_names) if skill_tool_names else 0,
                    )
                    print(
                        f"[HELPER:{helper_name}] Skill: '{skill_name}' prompt={len(skill_prompt)} chars, "
                        f"tools={sorted(skill_tool_names) if skill_tool_names else 'all'}",
                        flush=True,
                    )
                else:
                    logger.info(
                        "helper_skill_not_found",
                        helper=helper_name,
                        role=role,
                    )
                    print(
                        f"[HELPER:{helper_name}] Skill NOT FOUND for role '{role}' — using generic prompt",
                        flush=True,
                    )

        # Use Agent 1's tools as base, but filter if skill specifies tools
        helper_tools = list(self._agent1_tools)
        helper_handlers = dict(self._agent1_handlers)
        if skill_tool_names:
            helper_tools = [t for t in helper_tools if t.name in skill_tool_names]
            helper_handlers = {
                k: v for k, v in helper_handlers.items() if k in skill_tool_names
            }

        # Build helper prompt: skill prompt or truncated agent1 prompt
        if skill_prompt:
            helper_prompt = skill_prompt
        else:
            # Use agent1 prompt but add role-specific header
            helper_prompt = (
                f"Your role: {role}. Task: {task}.\n"
                f"Read the dialogue history and join the work.\n"
                f"After completing your task, report_complete.\n\n"
                + self._agent1_prompt
            )

        # Create the helper loop task
        helper_task = asyncio.create_task(
            self._helper_loop(
                helper_name=helper_name,
                system_prompt=helper_prompt,
                tools=helper_tools,
                handlers=helper_handlers,
                task=task,
                shared_messages=shared_messages,
            )
        )
        self._helper_tasks.append(helper_task)

        logger.info(
            "helper_spawned",
            name=helper_name,
            role=role,
            skill=skill_name,
        )
        return {
            "status": "ok",
            "helper": helper_name,
            "role": role,
            "task": task,
        }

    async def _helper_loop(
        self,
        helper_name: str,
        system_prompt: str,
        tools: list[ToolDef],
        handlers: dict[str, Callable],
        task: str,
        shared_messages: list[dict],
    ) -> dict:
        """Run a helper agent's LLM+tools loop.

        Helper gets the same budget as main agents so it can do meaningful work.
        It sees shared_messages and writes results back after completion.
        """
        from src.agents.base import _call_handler, _format_tool_result

        provider = self._provider_factory("agent_1")
        # Helpers have tighter budget: max 15 calls (half of main agent)
        # They should do focused work, not full exploration
        max_calls = min(max(5, self._max_llm_calls // 2), 15)
        calls = 0
        cost = 0.0
        writes = 0
        local_messages: list[dict] = []

        # Add task
        local_messages.append(
            {"role": "user", "content": f"[{helper_name}] Task: {task}"}
        )

        print(f"[HELPER:{helper_name}] Started — {task[:100]}", flush=True)

        while calls < max_calls:
            # Build messages: system + shared state + local
            provider_messages = [
                Message(role=MessageRole.SYSTEM, content=system_prompt)
            ]

            # Include shared_messages (what main agents have done)
            snapshot = list(shared_messages)
            for m in snapshot:
                role = MessageRole(m["role"])
                tc_list = None
                if "tool_calls" in m:
                    tc_list = [ToolCall(**tc) for tc in m["tool_calls"]]
                provider_messages.append(
                    Message(
                        role=role,
                        content=m.get("content") or "",
                        tool_calls=tc_list,
                        tool_call_id=m.get("tool_call_id"),
                        reasoning_content=m.get("reasoning_content"),
                    )
                )

            # Include local messages
            for m in local_messages:
                role = MessageRole(m["role"])
                tc_list = None
                if "tool_calls" in m:
                    tc_list = [ToolCall(**tc) for tc in m["tool_calls"]]
                provider_messages.append(
                    Message(
                        role=role,
                        content=m.get("content") or "",
                        tool_calls=tc_list,
                        tool_call_id=m.get("tool_call_id"),
                        reasoning_content=m.get("reasoning_content"),
                    )
                )

            tools_for_llm = tools if provider.supports_tools() else None

            try:
                response = await provider.complete(
                    messages=provider_messages, tools=tools_for_llm
                )
            except Exception as exc:
                logger.error(f"{helper_name}_error", error=str(exc))
                local_messages.append({"role": "assistant", "content": f"Error: {exc}"})
                break

            calls += 1
            prompt_tokens = response.usage.prompt_tokens
            completion_tokens = response.usage.completion_tokens
            call_cost = (prompt_tokens * 0.14 + completion_tokens * 0.28) / 1_000_000
            cost += call_cost

            # Reasoning
            if response.content and response.content.strip():
                text = response.content.strip()[:150]
                print(f"[HELPER:{helper_name}] 💬 {text}", flush=True)

            # Build assistant message
            assistant_msg: dict = {
                "role": "assistant",
                "content": response.content or "",
            }
            if response.tool_calls:
                assistant_msg["tool_calls"] = [
                    tc.model_dump() for tc in response.tool_calls
                ]
            # Preserve reasoning_content — DeepSeek thinking mode requires it back
            if response.reasoning_content:
                assistant_msg["reasoning_content"] = response.reasoning_content

            local_messages.append(assistant_msg)

            if not response.tool_calls:
                break

            # Execute tools
            batch_writes = 0
            for tc_data in assistant_msg["tool_calls"]:
                tc = ToolCall(**tc_data)
                handler = handlers.get(tc.name)
                if handler is None:
                    result = {"error": f"Unknown tool: {tc.name}"}
                else:
                    try:
                        result = await _call_handler(handler, tc.arguments)
                    except Exception as exc:
                        result = {"error": str(exc)}

                if tc.name in (
                    "write_element",
                    "add_relationship",
                    "remove_relationship",
                ):
                    batch_writes += 1

                if tc.name in ("run_validate", "run_metrics"):
                    try:
                        res_msg = _format_tool_result(tc.name, result)
                        if res_msg:
                            print(
                                f"[HELPER:{helper_name}]   ↳ {res_msg}",
                                flush=True,
                            )
                    except Exception:
                        pass

                local_messages.append(
                    {
                        "role": "tool",
                        "content": json.dumps(result, ensure_ascii=False, default=str),
                        "tool_call_id": tc.id,
                    }
                )

            writes += batch_writes

            # Log
            tool_names = [tc.name for tc in (response.tool_calls or [])]
            n_writes = sum(1 for n in tool_names if n == "write_element")
            n_rels = sum(
                1
                for n in tool_names
                if n in ("add_relationship", "remove_relationship")
            )
            total_tok = prompt_tokens + completion_tokens
            print(
                f"[HELPER:{helper_name}] call #{calls} "
                f"({total_tok} tok, ~${call_cost:.4f}, total ${cost:.4f})"
                f": +{n_writes} el, {n_rels} rel"
                if n_writes or n_rels
                else f"",
                flush=True,
            )

        # Post helper's messages to shared bus so main agents see results
        shared_messages.extend(local_messages)

        print(
            f"[HELPER:{helper_name}] Done — {calls} calls, "
            f"{writes} writes, ${cost:.4f}",
            flush=True,
        )

        logger.info(
            "helper_done",
            name=helper_name,
            calls=calls,
            writes=writes,
            cost=f"${cost:.4f}",
        )

        return {
            "helper": helper_name,
            "calls": calls,
            "writes": writes,
            "cost": cost,
        }

    # ═══════════════════════════════════════════════════════════════
    # Helpers
    # ═══════════════════════════════════════════════════════════════

    @staticmethod
    def _route_supervisor(
        state: TeamState,
    ) -> Literal["supervisor", "finalize"]:
        """Route: loop back to supervisor or go to finalize."""
        status = state.get("status", "running")
        if status in ("complete", "timeout", "stalled"):
            return "finalize"
        return "supervisor"

    def _build_context(self, metrics: dict, agent_key: str) -> str:
        """Build a contextual message for the agent before its turn.

        ``agent_key`` is a registry agent key (e.g. "analytic-1"), or one
        of the legacy semantic aliases "agent_1"/"agent_2" — accepted via
        ``_LEGACY_CONTEXT_ALIASES`` so existing callers/tests that still
        use the old semantic names keep working. The two default agents
        (analytic-1/analytic-2) get the exact legacy prompt text,
        unchanged; any other (v2 registry) agent gets a generic context
        built from its own ``AgentSpec.aspects`` focus (see
        ``_build_generic_context``).
        """
        agent_key = _LEGACY_CONTEXT_ALIASES.get(agent_key, agent_key)
        total = metrics.get("total_elements", 0)
        rels = metrics.get("total_relationships", 0)
        ci = metrics.get("connectivity_index", 0)
        orphans = metrics.get("orphan_elements", 0)
        aspects = metrics.get("aspects", {})
        by_status = metrics.get("by_status", {})

        # Count elements by status for incremental mode guidance
        draft_count = by_status.get("draft", 0)
        reviewed_count = by_status.get("reviewed", 0)
        confirmed_count = by_status.get("confirmed", 0)

        status_line_parts = []
        if draft_count:
            status_line_parts.append(f"DRAFT={draft_count}")
        if reviewed_count:
            status_line_parts.append(f"reviewed={reviewed_count}")
        if confirmed_count:
            status_line_parts.append(f"confirmed={confirmed_count}")
        status_line = ", ".join(status_line_parts) if status_line_parts else ""

        missing = self._get_missing_aspects(aspects)

        # Determine mode: full run (many draft, few reviewed) or incremental
        is_incremental = reviewed_count > draft_count and reviewed_count > 5

        if agent_key == "analytic-1":
            if missing:
                missing_str = ", ".join(f"{a} ({c})" for a, c in missing.items())
                return (
                    f"[Supervisor → Agent 1] YOUR TURN.\n"
                    f"State: {total} elements, {rels} relationships, "
                    f"CI={ci:.2f}, orphans={orphans}.\n"
                    f"Statuses: {status_line}.\n"
                    f"MISSING ASPECTS: {missing_str}. Create elements for these.\n"
                    f"After creating, call run_metrics to check progress.\n"
                    f"If orphans > 0 — stop creating, let Agent 2 link them."
                )
            elif is_incremental and draft_count > 0:
                return (
                    f"[Supervisor → Agent 1] YOUR TURN.\n"
                    f"State: {total} elements, {rels} relationships, "
                    f"CI={ci:.2f}, orphans={orphans}.\n"
                    f"Statuses: {status_line}.\n"
                    f"INCREMENTAL MODE: {reviewed_count} elements are reviewed. "
                    f"Focus on {draft_count} DRAFT elements — review their content, "
                    f"add missing relationships, and promote to reviewed.\n"
                    f"Do NOT modify reviewed elements unless adding relationships.\n"
                    f"When all drafts are resolved — call report_complete."
                )
            else:
                target_ci = self._user_ci_threshold if self._user_ci_threshold else 0.7
                return (
                    f"[Supervisor → Agent 1] YOUR TURN.\n"
                    f"State: {total} elements, {rels} relationships, "
                    f"CI={ci:.2f}, orphans={orphans}.\n"
                    f"Statuses: {status_line}.\n"
                    f"All aspects covered. If CI < {target_ci} — "
                    f"create more relationships.\n"
                    f"If orphans > 0 — let Agent 2 link them.\n"
                    f"If ready — call report_complete."
                )
        elif agent_key == "analytic-2":
            orphan_ids = self._get_orphan_ids()
            orphan_ids_str = (
                ", ".join(orphan_ids[:50])
                if orphan_ids
                else "(none — all elements linked)"
            )
            orphan_excess = ""
            if len(orphan_ids) > 50:
                orphan_excess = (
                    f" (+{len(orphan_ids) - 50} more — call run_metrics after linking)"
                )

            # Unparented elements: elements without parent in hierarchical aspects
            unparented = metrics.get("unparented_elements", 0)
            unparented_by_aspect = metrics.get("unparented_by_aspect", {})
            unparented_lines = ""
            if unparented > 0:
                # Get actual unparented IDs to give agent concrete targets
                unparented_ids = self._get_unparented_ids()
                sample = unparented_ids[:10]
                unparented_lines = (
                    f"\nUNPARENTED ELEMENTS: {unparented} total. "
                    f"First {len(sample)} IDs: {', '.join(sample)}"
                )
                if len(unparented_ids) > 10:
                    unparented_lines += f" (+{len(unparented_ids)-10} more)"
                unparented_lines += (
                    f"\nBy aspect: {', '.join(f'{a}={c}' for a,c in sorted(unparented_by_aspect.items()) if c>0)}."
                    f"\nHOW TO FIX: For each unparented ID, call "
                    f"write_element(id='XXX', parent='PARENT_ID'). "
                    f"Only id and parent are needed — other fields auto-inherit."
                    f"\nCRITICAL: Fix ALL unparented elements FIRST."
                )

            first_id = orphan_ids[0] if orphan_ids else "NONE"
            return (
                f"[Supervisor → Agent 2] YOUR TURN.\n"
                f"State: {total} elements, {rels} relationships, "
                f"CI={ci:.2f}, orphans={orphans}.{unparented_lines}\n"
                f"ORPHAN IDs (elements with NO relationships): "
                f"{orphan_ids_str}{orphan_excess}\n"
                f"Your PRIMARY task: fix unparented elements FIRST, "
                f"then link orphan IDs via add_relationship.\n"
                f'For each orphan: call read_element(id="{first_id}", '
                f"deep=true),\n"
                f"understand its content, then find matching elements "
                f"via read_element\n"
                f"and call add_relationship. Do NOT create new elements "
                f"unless essential.\n"
                f"Call run_metrics to track progress. "
                f"When orphans == 0 AND unparented == 0 — call report_complete."
            )
        else:
            return self._build_generic_context(agent_key, metrics, missing, status_line)

    def _build_generic_context(
        self, agent_key: str, metrics: dict, missing: dict, status_line: str
    ) -> str:
        """Generic per-agent turn context for a v2 registry agent beyond
        the legacy Agent 1/Agent 2 pair — focuses it on its own
        ``AgentSpec.aspects`` instead of the hardcoded agent_1/agent_2
        branches above.
        """
        total = metrics.get("total_elements", 0)
        rels = metrics.get("total_relationships", 0)
        ci = metrics.get("connectivity_index", 0)
        orphans = metrics.get("orphan_elements", 0)

        slot = self._agents.get(agent_key)
        focus = list(slot.spec.aspects) if slot is not None and slot.spec is not None else []
        own_missing = {a: c for a, c in missing.items() if not focus or a in focus}
        focus_str = ", ".join(focus) if focus else "all aspects"

        if own_missing:
            missing_str = ", ".join(f"{a} ({c})" for a, c in own_missing.items())
            work = (
                f"MISSING (your focus: {focus_str}): {missing_str}. "
                f"Create elements for these."
            )
        elif orphans > 0:
            work = (
                "No missing aspects in your focus. Help link orphan elements "
                "via add_relationship."
            )
        else:
            work = "No missing aspects in your focus. If ready, call report_complete."

        return (
            f"[Supervisor → {agent_key}] YOUR TURN.\n"
            f"State: {total} elements, {rels} relationships, "
            f"CI={ci:.2f}, orphans={orphans}.\n"
            f"Statuses: {status_line}.\n"
            f"{work}"
        )

    def _get_missing_aspects(self, aspects: dict) -> dict:
        """Return aspects with 0 elements."""
        all_aspects = {
            "modules",
            "user_scenarios",
            "user_interface",
            "data_entities",
            "non_functional",
            "implementation",
            "metrics",
        }
        return {a: 0 for a in all_aspects if aspects.get(a, 0) == 0}

    def _get_orphan_ids(self) -> list[str]:
        """Return IDs of elements with no connections."""
        from src.storage.queries import get_orphan_ids

        return get_orphan_ids(self._storage)

    def _get_unparented_ids(self) -> list[str]:
        """Return IDs of elements without parent (excluding SRC and root types).

        Root types are derived from methodology: first element_type in each aspect.
        """
        from src.config.methodology import get_root_types, load_methodology

        _ROOT_TYPES: set[str] = set()
        try:
            method_path = getattr(self._storage, '_aspects_path', Path.cwd() / "aspects")
            method_path = Path(method_path).parent / "methodology.yaml"
            if method_path.exists():
                method = load_methodology(method_path)
                _ROOT_TYPES = get_root_types(method)
        except Exception:
            pass
        if not _ROOT_TYPES:
            _ROOT_TYPES = {"source"}

        ids = []
        for summary in self._storage.list_all():
            if summary.id.startswith("SRC-"):
                continue
            if summary.element_type in _ROOT_TYPES:
                continue
            if summary.parent:
                continue
            ids.append(summary.id)
        return ids

    @staticmethod
    def _has_report_complete(state: TeamState) -> bool:
        """Check if any agent called report_complete in recent tool calls."""
        # Scan all messages (not just last assistant) because agents
        # often follow report_complete with summary text (no tool_calls)
        for msg in reversed(state.get("messages", [])):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                for tc in msg["tool_calls"]:
                    if tc.get("name") == "report_complete":
                        return True
        return False

    # ═══════════════════════════════════════════════════════════════
    # Finalize
    # ═══════════════════════════════════════════════════════════════

    async def _finalize_node(self, state: TeamState) -> dict:
        """Finalize: rebuild hierarchy, promote statuses, compute final metrics."""
        from src.storage.queries import promote_drafts_to_reviewed

        logger.info("team_finalize_start", status=state.get("status", "unknown"))

        # ── Step 1: Promote draft → reviewed ──
        finalized = promote_drafts_to_reviewed(self._storage)

        # ── Step 2: Final metrics ──
        try:
            metrics = compute_metrics(self._storage)
            state["last_metrics"] = metrics.model_dump()
        except Exception:
            pass

        m = state.get("last_metrics", {})
        agents_state = state.get("agents", {})
        cost = sum(a.get("cost", 0.0) for a in agents_state.values())
        agent_calls = {key: a.get("calls", 0) for key, a in agents_state.items()}
        total_agent_calls = sum(agent_calls.values())
        round_num = state.get("round_num", 0)

        # Structured log for machine consumption
        logger.info(
            "run_summary",
            status=state.get("status", "unknown"),
            elements=m.get("total_elements", 0),
            relationships=m.get("total_relationships", 0),
            connectivity=round(m.get("connectivity_index", 0), 4),
            orphans=m.get("orphan_elements", 0),
            promoted_draft_to_reviewed=finalized,
            rounds=round_num,
            agent_calls=agent_calls,
            total_calls=total_agent_calls,
            cost_usd=round(cost, 4),
            aspects=m.get("aspects", {}),
            statuses=m.get("by_status", {}),
        )

        # Human-readable console output
        print(f"\n{'=' * 60}")
        print(f"Team finished: {state.get('status', 'unknown')}")
        print(f"  Elements: {m.get('total_elements', '?')}")
        print(f"  Relationships: {m.get('total_relationships', '?')}")
        print(f"  Connectivity: {m.get('connectivity_index', '?')}")
        print(f"  Orphans: {m.get('orphan_elements', '?')}")
        print(f"  Promoted draft→reviewed: {finalized}")
        print(f"  Rounds: {round_num}")
        print(f"  Total cost: ${cost:.4f}")
        for key, calls in agent_calls.items():
            print(f"  {key} calls: {calls}")

        # Per-aspect summary
        aspects = m.get("aspects", {})
        if aspects:
            print(f"\n  Aspects:")
            for aspect, count in sorted(aspects.items()):
                print(f"    {aspect}: {count} elements")

        # Status breakdown
        by_status = m.get("by_status", {})
        if by_status:
            status_line = ", ".join(f"{s}: {c}" for s, c in sorted(by_status.items()))
            print(f"\n  Statuses: {status_line}")

        print(f"{'=' * 60}\n", flush=True)

        return {
            "status": "complete",
            "last_metrics": state.get("last_metrics"),
        }

    # ═══════════════════════════════════════════════════════════════
    # Checkpoint persistence (crash recovery)
    # ═══════════════════════════════════════════════════════════════

    def _checkpoint_path(self) -> Path | None:
        """Path to the checkpoint file in the project directory."""
        if self._project_path:
            pp = Path(self._project_path) if not isinstance(self._project_path, Path) else self._project_path
            return pp / ".spec-editor-checkpoint.json"
        return None

    def _inject_answered_questions(self, state: TeamState) -> None:
        """Read questions.jsonl and inject answered questions into agent context.

        Delivers human answers to questions asked by agents via ask_question.
        Each answer is added as a USER message so both agents see it.
        Only injects questions that haven't been delivered yet.
        """
        if not hasattr(self, '_delivered_questions'):
            self._delivered_questions: set[str] = set()

        try:
            from src.agents.questions import QuestionList
            ql = QuestionList(self._project_path) if self._project_path else None
            if ql is None:
                return
            all_questions = ql._all()
        except Exception:
            return

        for q in all_questions:
            if q.status == "answered" and q.id not in self._delivered_questions:
                self._delivered_questions.add(q.id)
                answer_text = f"📩 Answer to your question {q.id} «{q.question}»: {q.answer}"
                state["messages"].append({
                    "role": "user",
                    "content": answer_text,
                })
                logger.info("injected_answer", question_id=q.id, agent=q.agent)

    def _save_checkpoint(self, state: TeamState) -> None:
        """Save current state to checkpoint file for crash recovery.

        Only saves lightweight fields (no full message history to avoid
        large files). Messages are truncated to last 50 entries.
        """
        path = self._checkpoint_path()
        if not path:
            return

        try:
            # Truncate messages to avoid huge checkpoint files
            messages = list(state.get("messages", []))
            if len(messages) > 50:
                messages = messages[-50:]

            data = {
                "messages": messages,
                "total_calls": state.get("total_calls", 0),
                "total_writes": state.get("total_writes", 0),
                "total_cost": state.get("total_cost", 0.0),
                "agents": state.get("agents", {}),
                "last_metrics": state.get("last_metrics"),
                "round_num": state.get("round_num", 0),
                "status": state.get("status", "running"),
            }
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, default=str)
        except Exception as exc:
            logger.warning("checkpoint_save_error", error=str(exc))

    def _load_checkpoint(self) -> dict | None:
        """Load state from checkpoint file. Returns None if no checkpoint."""
        path = self._checkpoint_path()
        if not path or not path.exists():
            return None

        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.loads(f.read())
        except Exception as exc:
            logger.warning("checkpoint_load_error", error=str(exc))
            return None

    def _delete_checkpoint(self) -> None:
        """Delete checkpoint file after successful run."""
        path = self._checkpoint_path()
        if path and path.exists():
            try:
                path.unlink()
            except Exception:
                pass
