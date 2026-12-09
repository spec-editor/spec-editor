"""Deterministic tests for the agent_total_writes counter.


the stop at the threshold boundaries (cost_per_write > $0.02 and
total_writes >= 5).
"""

from __future__ import annotations

import pytest

from src.agents.base import (
    COST_PER_WRITE_LIMIT,
    COST_STOP_MIN_WRITES,
    BaseAgent,
    agent_total_writes,
    cost_per_write,
    count_write_calls,
    record_agent_writes,
    reset_agent_total_writes,
    should_stop_for_cost,
)
from src.journal import reset_journal_cache
from src.providers.base import LLMResponse, LLMUsage, ToolCall
from src.providers.pricing import ModelPrice, PriceTable
from src.tracing import implements_module

implements_module(
    "GAU-006", note="(AC-1): increments per agent_role, cost_per_write, and"
)


# $0.001 per prompt token: a call with N prompt tokens costs exactly N/1000 USD.
_PRICES = PriceTable(
    {
        "fake-model": ModelPrice(
            input_per_m=1_000, output_per_m=0, cache_read_per_m=0, cache_write_per_m=0
        )
    }
)


@pytest.fixture(autouse=True)
def _clean_state():
    reset_journal_cache()
    reset_agent_total_writes()
    yield
    reset_agent_total_writes()
    reset_journal_cache()


class _ScriptedProvider:
    """Fake LLM provider that plays back a fixed list of responses."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._model = "fake-model"
        self._responses = list(responses)
        self.calls = 0

    async def complete(self, messages, tools=None, **kwargs):
        self.calls += 1
        return self._responses.pop(0)

    def supports_tools(self) -> bool:
        return True


def _write_call(i: int, name: str = "write_element") -> ToolCall:
    return ToolCall(id=f"c{i}", name=name, arguments={"id": f"REQ-{i:03d}"})


def _tool_response(tool_calls: list[ToolCall], prompt_tokens: int) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=tool_calls,
        usage=LLMUsage(prompt_tokens=prompt_tokens, completion_tokens=0),
    )


def _agent(
    name: str, responses: list[LLMResponse]
) -> tuple[BaseAgent, _ScriptedProvider]:
    provider = _ScriptedProvider(responses)
    ok = lambda **_: {"ok": True}  # noqa: E731
    agent = BaseAgent(
        name=name,
        provider=provider,
        system_prompt="sys",
        tools=[],
        tool_handlers={
            "write_element": ok,
            "add_relationship": ok,
            "remove_relationship": ok,
            "read_element": ok,
        },
        price_table=_PRICES,
    )
    return agent, provider


class TestCounterIncrementsPerAgentRole:
    def test_starts_at_zero(self):
        assert agent_total_writes("analyst") == 0

    def test_increments_are_labelled_by_role(self):
        assert record_agent_writes("analyst", 2) == 2
        assert record_agent_writes("analyst", 3) == 5
        assert record_agent_writes("architect", 1) == 1
        assert agent_total_writes("analyst") == 5
        assert agent_total_writes("architect") == 1
        assert agent_total_writes("coder") == 0

    def test_zero_increment_keeps_value(self):
        record_agent_writes("analyst", 4)
        assert record_agent_writes("analyst", 0) == 4

    def test_counter_never_decreases(self):
        with pytest.raises(ValueError):
            record_agent_writes("analyst", -1)

    def test_only_write_tools_are_counted(self):
        calls = [
            _write_call(1, "write_element"),
            _write_call(2, "add_relationship"),
            _write_call(3, "remove_relationship"),
            _write_call(4, "read_element"),
            _write_call(5, "search_elements"),
        ]
        assert count_write_calls(calls) == 3
        assert count_write_calls([]) == 0

    async def test_run_increments_counter_for_its_role(self):
        agent, _ = _agent(
            "analyst",
            [
                _tool_response([_write_call(1), _write_call(2, "add_relationship")], 1),
                _tool_response([_write_call(3, "read_element")], 1),
                LLMResponse(content="done", usage=LLMUsage(prompt_tokens=1)),
            ],
        )
        other, _ = _agent(
            "architect",
            [
                _tool_response([_write_call(9)], 1),
                LLMResponse(content="done", usage=LLMUsage(prompt_tokens=1)),
            ],
        )
        assert (await agent.run("go")).content == "done"
        assert (await other.run("go")).content == "done"
        assert agent_total_writes("analyst") == 2
        assert agent_total_writes("architect") == 1

    async def test_counter_accumulates_across_runs(self):
        for _ in range(2):
            agent, _ = _agent(
                "analyst",
                [
                    _tool_response([_write_call(1)], 1),
                    LLMResponse(content="done", usage=LLMUsage(prompt_tokens=1)),
                ],
            )
            await agent.run("go")
        assert agent_total_writes("analyst") == 2


class TestCostPerWrite:
    def test_undefined_before_first_write(self):
        assert cost_per_write(0.5, 0) is None

    def test_is_cumulative_cost_over_writes(self):
        assert cost_per_write(0.10, 5) == pytest.approx(0.02)
        assert cost_per_write(0.30, 10) == pytest.approx(0.03)
        assert cost_per_write(0.0, 3) == 0.0


class TestStopThresholdBoundaries:
    def test_constants_match_spec(self):
        assert COST_PER_WRITE_LIMIT == 0.02
        assert COST_STOP_MIN_WRITES == 5

    def test_no_writes_never_stops(self):
        assert should_stop_for_cost(100.0, 0) is False

    def test_below_min_writes_does_not_stop(self):
        # 4 writes at $1/write: expensive, but total_writes < 5.
        assert should_stop_for_cost(4.0, 4) is False

    def test_at_min_writes_and_above_limit_stops(self):
        assert should_stop_for_cost(0.105, 5) is True  # $0.021/write

    def test_exactly_at_limit_does_not_stop(self):
        # cost_per_write == $0.02 is not "> $0.02".
        assert should_stop_for_cost(0.10, 5) is False

    def test_below_limit_does_not_stop(self):
        assert should_stop_for_cost(0.095, 5) is False  # $0.019/write

    def test_custom_limit(self):
        assert should_stop_for_cost(0.10, 5, limit=0.01) is True

    async def test_run_stops_on_fifth_write_above_limit(self):
        # 21 prompt tokens = $0.021 per call, one write per call.
        responses = [_tool_response([_write_call(i)], 21) for i in range(10)]
        agent, provider = _agent("analyst", responses)
        result = await agent.run("go")
        assert provider.calls == 5
        assert "/write >" in result.content
        assert agent_total_writes("analyst") == 5

    async def test_run_continues_at_exact_limit(self):
        # 20 prompt tokens = $0.020 per call: cost_per_write == limit, no stop.
        responses = [_tool_response([_write_call(i)], 20) for i in range(6)]
        responses.append(LLMResponse(content="done", usage=LLMUsage(prompt_tokens=1)))
        agent, provider = _agent("analyst", responses)
        result = await agent.run("go")
        assert result.content == "done"
        assert provider.calls == 7
        assert agent_total_writes("analyst") == 6

    async def test_run_does_not_stop_below_min_writes(self):
        # 4 writes at $1 each (> limit), then many calls without writes:
        # total_writes stays 4 < 5, so the cost stop never fires.
        responses = [_tool_response([_write_call(i)], 1_000) for i in range(4)]
        responses += [
            _tool_response([_write_call(i, "read_element")], 1) for i in range(3)
        ]
        responses.append(LLMResponse(content="done", usage=LLMUsage(prompt_tokens=1)))
        agent, provider = _agent("analyst", responses)
        result = await agent.run("go")
        assert result.content == "done"
        assert provider.calls == 8
        assert agent_total_writes("analyst") == 4
