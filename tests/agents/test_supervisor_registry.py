"""Tests for the N-agent generalization of SupervisorGraph.

Covers the registry-driven agent set added on top of the legacy
hardcoded Agent 1 / Agent 2 pair (src/agents/supervisor_graph.py):

- Default construction (no v2 agents.yaml) resolves to exactly the
  legacy analytic-1/analytic-2 pair (SupervisorGraph._resolve_agent_keys
  default rule) — existing behavior is unchanged when nothing is
  configured.
- A v2 agents.yaml team of three analysis agents runs three
  ``_agent_loop``s in a single supervisor round, with per-agent counters
  populated in ``state["agents"]``.
- An old-format checkpoint (flat agent1_calls/agent2_calls/...) migrates
  to the new ``agents`` dict shape (SupervisorGraph._migrate_checkpoint_agents).
- A new-format checkpoint (``agents`` dict) round-trips unchanged.
- ``per_agent_budget`` scales with the number of active agents (1 vs 3).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml

from src.agents.supervisor_graph import SupervisorGraph, TeamState
from src.config.settings import AgentsConfig
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    ToolDef,
)
from src.storage.adapter import StorageAdapter
from src.storage.models import Element

# ══════════════════════════════════════════════════════════════════
# Fixtures / fakes (mirrors tests/agents/test_supervisor_graph.py)
# ══════════════════════════════════════════════════════════════════


def _write_agents_yaml(project_path: Path, data: dict) -> None:
    (project_path / "agents.yaml").write_text(
        yaml.dump(data, sort_keys=False), encoding="utf-8"
    )


# A v2 team of three analysis agents (roles "agent-1"/"agent-2"/"agent-3",
# matching SupervisorGraph._ANALYSIS_ROLE_RE) beyond the legacy pair.
V2_TRIO: dict = {
    "version": 2,
    "teams": [
        {"key": "trio", "name": "Trio", "agents": ["trio-1", "trio-2", "trio-3"]},
    ],
    "agents": {
        "trio-1": {
            "name": "Trio 1", "role": "agent-1", "skills": [], "aspects": ["modules"],
        },
        "trio-2": {"name": "Trio 2", "role": "agent-2", "skills": [], "aspects": []},
        "trio-3": {"name": "Trio 3", "role": "agent-3", "skills": [], "aspects": []},
    },
}


class FakeLLMProvider(LLMProvider):
    """Mock LLM provider that returns predefined responses and records calls."""

    def __init__(self, responses: list[LLMResponse] | None = None):
        self._responses = responses or []
        self._idx = 0
        self._supports_tools = True
        self.calls: list[list[Message]] = []

    async def complete(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        self.calls.append(messages)
        if self._idx < len(self._responses):
            resp = self._responses[self._idx]
        else:
            resp = LLMResponse(
                content="ok", usage=LLMUsage(prompt_tokens=10, completion_tokens=10)
            )
        self._idx += 1
        return resp

    def supports_tools(self):
        return self._supports_tools


class FakeStorage(StorageAdapter):
    """Minimal in-memory storage for tests (mirrors test_supervisor_graph.py)."""

    def __init__(self):
        self._elements: dict[str, dict] = {}

    def read_element(self, element_id: str):
        if element_id not in self._elements:
            raise KeyError(element_id)
        return Element(id=element_id, **self._elements[element_id])

    def write_element(self, element):
        self._elements[element.id] = {
            "aspect": element.aspect or "modules",
            "element_type": element.element_type or "module",
            "title": element.title or "",
            "status": element.status,
            "content": element.content or "",
            "parent": element.parent,
            "children": element.children or [],
            "relationships": element.relationships or {},
        }

    def delete_element(self, element_id):
        self._elements.pop(element_id, None)

    def list_all(self, offset=0, limit=0):
        from src.storage.models import ElementSummary

        result = [
            ElementSummary(
                id=eid,
                aspect=data.get("aspect", ""),
                element_type=data.get("element_type", ""),
                title=data.get("title", ""),
                status=data.get("status"),
            )
            for eid, data in self._elements.items()
        ]
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        return result

    def list_aspect(self, aspect_name, offset=0, limit=0):
        return [s for s in self.list_all() if s.aspect == aspect_name]

    def find_related(self, element_id):
        return []

    def search(self, query, offset=0, limit=0):
        return []

    def get_element_path(self, element_id):
        return None

    def count_all(self):
        return len(self._elements)

    def count_aspect(self, aspect_name):
        return len([s for s in self.list_all() if s.aspect == aspect_name])

    def exists(self, element_id):
        return element_id in self._elements


def _storage_with_one_orphan() -> FakeStorage:
    """A storage with one orphan element (no parent/children/relationships).

    Guarantees both the "creation needed" (missing aspects) and "linking
    needed" (orphans present) conditions are true, so — regardless of an
    agent's role — SupervisorGraph._agent_activation_rule judges it
    active. Used to exercise "every configured agent runs this round"
    scenarios deterministically.
    """
    storage = FakeStorage()
    storage.write_element(
        Element(
            id="MOD-1",
            aspect="modules",
            element_type="module",
            title="t",
            status="draft",
        )
    )
    return storage


def _make_tool_def(name: str) -> ToolDef:
    return ToolDef(
        name=name, description=name, parameters={"type": "object", "properties": {}}
    )


def _handler_ok(**_kwargs) -> dict:
    return {"status": "ok"}


def _done_response() -> LLMResponse:
    """A canned "done, no tool calls" LLM response (ends an agent's turn
    after one call)."""
    usage = LLMUsage(prompt_tokens=5, completion_tokens=5)
    return LLMResponse(content="done", usage=usage)


def _base_kwargs(**overrides) -> dict:
    kwargs: dict = {
        "storage": FakeStorage(),
        "config": AgentsConfig(),
        "provider_factory": lambda name: FakeLLMProvider(),
        "agent1_prompt": "You are agent 1",
        "agent2_prompt": "You are agent 2",
        "agent1_tools": [_make_tool_def("read_element")],
        "agent2_tools": [_make_tool_def("read_element")],
        "agent1_handlers": {"read_element": _handler_ok},
        "agent2_handlers": {"read_element": _handler_ok},
    }
    kwargs.update(overrides)
    return kwargs


def _base_state(**overrides) -> TeamState:
    now = time.monotonic()
    state: TeamState = {
        "messages": [],
        "total_calls": 0,
        "total_writes": 0,
        "total_cost": 0.0,
        "agents": {},
        "last_metrics": None,
        "prev_metrics": None,
        "stale_count": 0,
        "round_num": 0,
        "max_rounds": 8,
        "start_time": now,
        "max_time_seconds": 3600,
        "status": "running",
        "last_activity": now,
    }
    state.update(overrides)
    return state


# ══════════════════════════════════════════════════════════════════
# (a) Default construction — no v2 agents.yaml -> legacy pair
# ══════════════════════════════════════════════════════════════════


class TestDefaultAgentSet:
    def test_default_construction_resolves_legacy_pair(self, tmp_path: Path):
        """No agents.yaml at all -> exactly analytic-1/analytic-2, in that
        order — the default team ("product") is the first registry team
        with "agent-<N>"-shaped roles, unchanged from today's behavior."""
        graph = SupervisorGraph(**_base_kwargs(project_path=tmp_path))
        assert graph._agent_keys == ["analytic-1", "analytic-2"]
        assert set(graph._agents.keys()) == {"analytic-1", "analytic-2"}
        assert graph._agents["analytic-1"].prompt == "You are agent 1"
        assert graph._agents["analytic-2"].prompt == "You are agent 2"
        assert graph._agents["analytic-1"].legacy_provider_slot == "agent_1"
        assert graph._agents["analytic-2"].legacy_provider_slot == "agent_2"

    def test_default_construction_without_project_path(self):
        """Without a project_path at all (no agents.yaml lookup possible),
        still falls back to the legacy pair rather than raising."""
        graph = SupervisorGraph(**_base_kwargs())
        assert graph._agent_keys == ["analytic-1", "analytic-2"]

    def test_explicit_agent_keys_overrides_registry(self, tmp_path: Path):
        """agent_keys=, when given, wins over any team/registry lookup."""
        graph = SupervisorGraph(
            **_base_kwargs(project_path=tmp_path, agent_keys=["analytic-1"])
        )
        assert graph._agent_keys == ["analytic-1"]

    def test_explicit_team_resolves_to_its_analysis_members(self, tmp_path: Path):
        """team= selects that registry team's "agent-<N>"-shaped members."""
        _write_agents_yaml(tmp_path, V2_TRIO)
        graph = SupervisorGraph(**_base_kwargs(project_path=tmp_path, team="trio"))
        assert graph._agent_keys == ["trio-1", "trio-2", "trio-3"]


# ══════════════════════════════════════════════════════════════════
# (b) A v2 three-agent team runs three _agent_loops in one round
# ══════════════════════════════════════════════════════════════════


class TestThreeAgentTeam:
    async def test_three_agents_run_in_one_round(self, tmp_path: Path, monkeypatch):
        """Three registry agents (roles agent-1/agent-2/agent-3), with
        providers built via create_provider_for_agent (monkeypatched
        here), all run exactly once in a single supervisor round, and
        their per-agent counters land in state["agents"]."""
        _write_agents_yaml(tmp_path, V2_TRIO)

        providers = {
            key: FakeLLMProvider(responses=[_done_response()])
            for key in ("trio-1", "trio-2", "trio-3")
        }

        def _fake_create_provider_for_agent(project_path, agent_key, **kwargs):
            return providers[agent_key]

        monkeypatch.setattr(
            "src.providers.create_provider_for_agent", _fake_create_provider_for_agent
        )

        graph = SupervisorGraph(
            **_base_kwargs(
                storage=_storage_with_one_orphan(), project_path=tmp_path, team="trio"
            )
        )
        assert graph._agent_keys == ["trio-1", "trio-2", "trio-3"]

        state = _base_state()
        result = await graph._supervisor_node(state)

        # Spy: each fake provider's .complete() was called exactly once —
        # i.e. all three _agent_loops actually ran this round.
        for key, provider in providers.items():
            assert len(provider.calls) == 1, f"{key} should have run exactly once"

        agents_result = result["agents"]
        assert set(agents_result.keys()) == {"trio-1", "trio-2", "trio-3"}
        for key in ("trio-1", "trio-2", "trio-3"):
            assert agents_result[key]["calls"] == 1
            assert agents_result[key]["active"] is True
        assert result["total_calls"] == 3


# ══════════════════════════════════════════════════════════════════
# (c) Old checkpoint migration
# ══════════════════════════════════════════════════════════════════


class TestCheckpointMigration:
    def test_migrate_legacy_checkpoint(self):
        """A pre-refactor checkpoint (flat agent1_*/agent2_* fields)
        migrates onto analytic-1/analytic-2 via LEGACY_KEY_MAP."""
        checkpoint = {
            "agent1_calls": 5,
            "agent2_calls": 3,
            "agent1_cost": 0.12,
            "agent2_cost": 0.05,
            "agent1_task": "task1",
            "agent2_task": "",
        }
        migrated = SupervisorGraph._migrate_checkpoint_agents(checkpoint)
        assert migrated == {
            "analytic-1": {"calls": 5, "cost": 0.12, "task": "task1", "active": False},
            "analytic-2": {"calls": 3, "cost": 0.05, "task": "", "active": False},
        }

    def test_migrate_empty_checkpoint(self):
        """No legacy fields and no "agents" key -> empty dict, no crash."""
        assert SupervisorGraph._migrate_checkpoint_agents({}) == {}

    def test_new_format_checkpoint_is_passthrough(self):
        """A checkpoint that already has an "agents" dict is returned
        as-is (a copy), not re-derived from the (absent) legacy fields."""
        checkpoint = {
            "agents": {"trio-1": {"calls": 2, "cost": 0.01, "task": "", "active": True}}
        }
        migrated = SupervisorGraph._migrate_checkpoint_agents(checkpoint)
        assert migrated == checkpoint["agents"]
        assert migrated is not checkpoint["agents"]  # shallow copy, not the same dict

    async def test_resume_from_legacy_checkpoint_populates_agents_state(
        self, tmp_path: Path
    ):
        """End-to-end: run(resume=True) from a legacy-shaped checkpoint
        file migrates it into state["agents"] without crashing."""
        checkpoint_path = tmp_path / ".spec-editor-checkpoint.json"
        checkpoint_path.write_text(
            '{"agent1_calls": 2, "agent2_calls": 1, "agent1_cost": 0.003, '
            '"agent2_cost": 0.002, "round_num": 1, "status": "running"}',
            encoding="utf-8",
        )
        provider = FakeLLMProvider(responses=[_done_response()])
        graph = SupervisorGraph(
            **_base_kwargs(
                provider_factory=lambda name: provider, project_path=tmp_path
            )
        )
        result = await graph.run("resume from legacy checkpoint", resume=True)
        assert result is not None
        assert not checkpoint_path.exists()


# ══════════════════════════════════════════════════════════════════
# (d) New checkpoint round-trip
# ══════════════════════════════════════════════════════════════════


class TestNewCheckpointRoundTrip:
    def test_new_checkpoint_round_trips(self, tmp_path: Path):
        """A state with the new "agents" dict shape saves and loads back
        unchanged (no migration needed since "agents" is already there)."""
        graph = SupervisorGraph(**_base_kwargs(project_path=tmp_path))
        agents = {
            "analytic-1": {"calls": 4, "cost": 0.02, "task": "t1", "active": True},
            "analytic-2": {"calls": 1, "cost": 0.005, "task": "", "active": False},
        }
        state = _base_state(agents=agents, round_num=3)
        graph._save_checkpoint(state)
        loaded = graph._load_checkpoint()
        assert loaded is not None
        assert loaded["agents"] == agents
        assert loaded["round_num"] == 3
        # Feeding it through the migration helper is a no-op passthrough.
        assert SupervisorGraph._migrate_checkpoint_agents(loaded) == agents


# ══════════════════════════════════════════════════════════════════
# (e) per_agent_budget scales with active agent count
# ══════════════════════════════════════════════════════════════════


class TestPerAgentBudget:
    """per_agent_budget = max(10, max_llm_calls // active_count)."""

    async def _run_with_spy(
        self, graph: SupervisorGraph, state: TeamState
    ) -> list[dict]:
        captured: list[dict] = []

        async def _fake_agent_loop(**kwargs):
            captured.append(kwargs)
            return {
                "agent_key": kwargs["agent_key"],
                "total_calls": kwargs["state"].get("total_calls", 0),
                "total_writes": kwargs["state"].get("total_writes", 0),
                "total_cost": kwargs["state"].get("total_cost", 0.0),
                "calls_delta": 0,
                "cost_delta": 0.0,
            }

        graph._agent_loop = _fake_agent_loop  # instance-level monkeypatch
        await graph._supervisor_node(state)
        return captured

    async def test_budget_with_one_active_agent(self, tmp_path: Path):
        """max_llm_calls=30, 1 active agent -> max(10, 30 // 1) == 30."""
        graph = SupervisorGraph(
            **_base_kwargs(
                project_path=tmp_path, agent_keys=["analytic-1"], max_llm_calls=30
            )
        )
        captured = await self._run_with_spy(graph, _base_state())
        assert len(captured) == 1
        assert captured[0]["max_calls"] == 30

    async def test_budget_with_three_active_agents(self, tmp_path: Path):
        """max_llm_calls=30, 3 active agents -> max(10, 30 // 3) == 10."""
        _write_agents_yaml(tmp_path, V2_TRIO)
        graph = SupervisorGraph(
            **_base_kwargs(
                storage=_storage_with_one_orphan(),
                project_path=tmp_path,
                team="trio",
                max_llm_calls=30,
            )
        )
        captured = await self._run_with_spy(graph, _base_state())
        assert len(captured) == 3
        assert all(c["max_calls"] == 10 for c in captured)


# ══════════════════════════════════════════════════════════════════
# (f) Cost/calls accounting exactness — regression coverage for the
# _agent_loop double-counting bug: _agent_loop used to return
# ``local_cost`` (this agent's PRIOR cumulative cost + this round's own
# cost) as if it were this round's delta, so every round after the
# first re-added the agent's entire past spend into both
# state["agents"][key]["cost"] and state["total_cost"]. Fixed by having
# _agent_loop return true per-round deltas (calls_delta/cost_delta/
# writes_delta) computed from this round's LLM responses only, with
# _supervisor_node summing only those deltas onto team/per-agent state.
# ══════════════════════════════════════════════════════════════════

# Usage that makes _agent_loop's pricing formula —
# ``(prompt_tokens * 0.14 + completion_tokens * 0.28) / 1_000_000`` —
# produce a clean, easy-to-verify cost of exactly $0.14 per LLM call.
_UNIT_PROMPT_TOKENS = 1_000_000
_UNIT_COMPLETION_TOKENS = 0
UNIT_COST = (_UNIT_PROMPT_TOKENS * 0.14 + _UNIT_COMPLETION_TOKENS * 0.28) / 1_000_000


def _unit_cost_response() -> LLMResponse:
    """A canned response costing exactly UNIT_COST, with no tool_calls so
    the agent's turn ends after exactly one LLM call this round."""
    return LLMResponse(
        content="done",
        usage=LLMUsage(
            prompt_tokens=_UNIT_PROMPT_TOKENS,
            completion_tokens=_UNIT_COMPLETION_TOKENS,
        ),
    )


class TestCostAccountingExactness:
    """The legacy two-agent pair (agent_1/agent_2), each making exactly
    one LLM call per round, every call costing exactly UNIT_COST.

    ``_storage_with_one_orphan`` keeps both "creation needed" and
    "linking needed" true every round (storage never changes — no write
    tools are wired up), so both agents stay active for as many rounds
    as we drive manually via ``_supervisor_node``.
    """

    def _make_graph(
        self, tmp_path: Path, rounds: int = 5
    ) -> tuple[SupervisorGraph, dict[str, FakeLLMProvider]]:
        providers = {
            "agent_1": FakeLLMProvider(
                responses=[_unit_cost_response() for _ in range(rounds)]
            ),
            "agent_2": FakeLLMProvider(
                responses=[_unit_cost_response() for _ in range(rounds)]
            ),
        }
        graph = SupervisorGraph(
            **_base_kwargs(
                storage=_storage_with_one_orphan(),
                provider_factory=lambda name: providers[name],
                project_path=tmp_path,
            )
        )
        return graph, providers

    async def _advance_round(self, graph: SupervisorGraph, state: TeamState) -> dict:
        """Run one supervisor round, folding back into ``state`` the
        fields ``_supervisor_node`` returns but doesn't mutate in place
        (only ``round_num``/``messages``/``last_activity`` — the
        counters and ``agents`` dict ARE mutated in place already).
        Mirrors what the compiled LangGraph's reducers would do between
        node invocations."""
        result = await graph._supervisor_node(state)
        state["round_num"] = result["round_num"]
        state["messages"] = state["messages"] + result["messages"]
        state["last_activity"] = result["last_activity"]
        return result

    async def test_three_rounds_exact_calls_and_cost(self, tmp_path: Path):
        """After each of 3 rounds: total_calls equals the exact number of
        ``complete()`` invocations so far, total_cost == calls * UNIT_COST,
        and total_cost == sum(agents[*].cost) — the invariant this fix
        guarantees at every round boundary."""
        graph, providers = self._make_graph(tmp_path)
        state = _base_state()

        for round_idx in range(1, 4):
            result = await self._advance_round(graph, state)

            expected_calls = round_idx * 2  # 2 agents, 1 call each, per round
            expected_cost = expected_calls * UNIT_COST

            # Spy: complete() was really invoked `round_idx` times so far,
            # per agent — confirms the deltas below track real LLM calls.
            for provider in providers.values():
                assert len(provider.calls) == round_idx

            assert result["total_calls"] == expected_calls
            assert result["total_cost"] == pytest.approx(expected_cost)

            agents = result["agents"]
            assert sum(a["calls"] for a in agents.values()) == expected_calls
            assert sum(a["cost"] for a in agents.values()) == pytest.approx(
                expected_cost
            )
            # Core invariant: total_cost == sum(agents[*].cost) (and the
            # calls equivalent), holding at every round boundary.
            assert result["total_calls"] == sum(a["calls"] for a in agents.values())
            assert result["total_cost"] == pytest.approx(
                sum(a["cost"] for a in agents.values())
            )

    async def test_round_two_is_not_double_counted(self, tmp_path: Path):
        """Regression for the pre-fix bug: round 2's total must be
        strictly the sum of calls made so far (4 calls x UNIT_COST),
        never that sum plus an extra copy of round 1's already-banked
        cost — which is exactly what returning ``local_cost`` (prior
        cumulative + this round) as the delta used to produce."""
        graph, providers = self._make_graph(tmp_path)
        state = _base_state()

        result1 = await self._advance_round(graph, state)
        cost_after_round1 = result1["total_cost"]
        assert result1["total_calls"] == 2
        assert cost_after_round1 == pytest.approx(2 * UNIT_COST)

        result2 = await self._advance_round(graph, state)
        cost_after_round2 = result2["total_cost"]

        # Correct: 4 calls total (2 rounds x 2 agents) x UNIT_COST.
        assert result2["total_calls"] == 4
        assert cost_after_round2 == pytest.approx(4 * UNIT_COST)
        assert cost_after_round2 == pytest.approx(
            sum(a["cost"] for a in result2["agents"].values())
        )

        # What the pre-fix bug produced instead: each agent's round-2
        # cost_delta was (its already-banked round-1 cost) + (round 2's
        # own cost), so re-adding that as a "delta" made the team total
        # after round 2 equal to old_total + 2x that (3x round 1's
        # total) rather than the correct 2x.
        buggy_cost_after_round2 = 3 * cost_after_round1
        assert cost_after_round2 != pytest.approx(buggy_cost_after_round2)
        assert cost_after_round2 < buggy_cost_after_round2

        # Same double-counting shape holds for calls, if calls_delta were
        # ever computed the same wrong way (defense in depth: calls_delta
        # was already correct pre-fix, but the invariant should hold for
        # both counters going forward).
        assert result2["total_calls"] == sum(
            a["calls"] for a in result2["agents"].values()
        )


# ══════════════════════════════════════════════════════════════════
# (g) Checkpoint restore trusts sum(agents[*]) over a disagreeing
# checkpoint total_calls/total_cost (e.g. one written by the pre-fix
# double-counting bug), logging a warning rather than propagating it.
# ══════════════════════════════════════════════════════════════════


class _SpyLogger:
    """Drop-in replacement for the module logger that only records
    ``.warning(...)`` calls (the other levels are no-ops)."""

    def __init__(self) -> None:
        self.warnings: list[tuple[str, dict]] = []

    def warning(self, event: str, **kw) -> None:
        self.warnings.append((event, kw))

    def info(self, *_a, **_kw) -> None:
        pass

    def error(self, *_a, **_kw) -> None:
        pass


class _FakeCompiledGraph:
    """Stands in for ``SupervisorGraph._graph`` so ``run()`` can be
    exercised without actually driving a supervisor round — captures the
    ``initial_state`` that ``run()`` builds from the checkpoint."""

    def __init__(self) -> None:
        self.captured_state: dict | None = None

    async def ainvoke(self, state, *_a, **_kw) -> dict:
        self.captured_state = dict(state)
        return dict(state)


class TestCheckpointCostInvariant:
    async def test_resume_trusts_sum_over_disagreeing_checkpoint_total(
        self, tmp_path: Path, monkeypatch
    ):
        """A checkpoint whose flat total_calls/total_cost don't match
        sum(agent1_calls, agent2_calls)/sum(agent1_cost, agent2_cost) —
        e.g. one written while the double-counting bug was still
        present — must have those fields overridden by the sum, with a
        warning logged, rather than the disagreeing figure being carried
        into the new run."""
        checkpoint_path = tmp_path / ".spec-editor-checkpoint.json"
        checkpoint_data = {
            "agent1_calls": 3,
            "agent2_calls": 2,
            "agent1_cost": 0.03,
            "agent2_cost": 0.02,
            "total_calls": 11,  # bug-inflated; correct sum is 3 + 2 = 5
            "total_cost": 0.09,  # bug-inflated; correct sum is 0.03 + 0.02 = 0.05
            "round_num": 2,
            "status": "running",
        }
        checkpoint_path.write_text(json.dumps(checkpoint_data), encoding="utf-8")

        graph = SupervisorGraph(**_base_kwargs(project_path=tmp_path))

        fake_graph = _FakeCompiledGraph()
        graph._graph = fake_graph
        spy_logger = _SpyLogger()
        monkeypatch.setattr("src.agents.supervisor_graph.logger", spy_logger)

        await graph.run("resume from mismatched checkpoint", resume=True)

        assert fake_graph.captured_state is not None
        assert fake_graph.captured_state["total_calls"] == 5
        assert fake_graph.captured_state["total_cost"] == pytest.approx(0.05)
        assert any(
            event == "checkpoint_total_mismatch" for event, _ in spy_logger.warnings
        )

    async def test_resume_agrees_with_checkpoint_total_no_warning(
        self, tmp_path: Path, monkeypatch
    ):
        """A checkpoint whose stated totals already agree with
        sum(agents[*]) round-trips silently — no spurious warning."""
        checkpoint_path = tmp_path / ".spec-editor-checkpoint.json"
        checkpoint_data = {
            "agent1_calls": 3,
            "agent2_calls": 2,
            "agent1_cost": 0.03,
            "agent2_cost": 0.02,
            "total_calls": 5,
            "total_cost": 0.05,
            "round_num": 2,
            "status": "running",
        }
        checkpoint_path.write_text(json.dumps(checkpoint_data), encoding="utf-8")

        graph = SupervisorGraph(**_base_kwargs(project_path=tmp_path))

        fake_graph = _FakeCompiledGraph()
        graph._graph = fake_graph
        spy_logger = _SpyLogger()
        monkeypatch.setattr("src.agents.supervisor_graph.logger", spy_logger)

        await graph.run("resume from consistent checkpoint", resume=True)

        assert fake_graph.captured_state["total_calls"] == 5
        assert fake_graph.captured_state["total_cost"] == pytest.approx(0.05)
        assert not any(
            event == "checkpoint_total_mismatch" for event, _ in spy_logger.warnings
        )
