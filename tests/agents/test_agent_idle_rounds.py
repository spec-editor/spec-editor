"""Deterministic tests for the agent_idle_rounds gauge.


reported to the gauge, a write resets it, and the agent stops after 15
idle rounds in a row.
"""

from __future__ import annotations

import pytest

from src.agents.base import (
    IDLE_ROUNDS_LIMIT,
    BaseAgent,
    agent_idle_rounds,
    record_agent_idle_round,
    reset_agent_idle_rounds,
    reset_agent_total_writes,
    should_stop_for_idle,
)
from src.journal import reset_journal_cache
from src.providers.base import LLMResponse, LLMUsage, ToolCall
from src.providers.pricing import ModelPrice, PriceTable
from src.tracing import implements_module

implements_module(
    "GAU-008", note="(AC-1): consecutive no-write rounds per agent_role are"
)


_PRICES = PriceTable(
    {
        "fake-model": ModelPrice(
            input_per_m=0, output_per_m=0, cache_read_per_m=0, cache_write_per_m=0
        )
    }
)


@pytest.fixture(autouse=True)
def _clean_state():
    reset_journal_cache()
    reset_agent_idle_rounds()
    reset_agent_total_writes()
    yield
    reset_agent_idle_rounds()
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


def _round(i: int, name: str) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[ToolCall(id=f"c{i}", name=name, arguments={"id": f"REQ-{i:03d}"})],
        usage=LLMUsage(prompt_tokens=1, completion_tokens=0),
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
        tool_handlers={"write_element": ok, "read_element": ok},
        price_table=_PRICES,
    )
    return agent, provider


class TestGauge:
    def test_limit_matches_spec(self):
        assert IDLE_ROUNDS_LIMIT == 15

    def test_idle_rounds_increment_and_write_resets(self):
        assert agent_idle_rounds("analyst") == 0
        assert record_agent_idle_round("analyst", 0) == 1
        assert record_agent_idle_round("analyst", 0) == 2
        assert record_agent_idle_round("architect", 0) == 1
        assert record_agent_idle_round("analyst", 3) == 0
        assert agent_idle_rounds("analyst") == 0
        assert agent_idle_rounds("architect") == 1

    def test_stop_threshold_boundary(self):
        assert should_stop_for_idle(14) is False
        assert should_stop_for_idle(15) is True


class TestRunStopsWhenIdle:
    async def test_stops_after_15_consecutive_idle_rounds(self):
        responses = [_round(i, "read_element") for i in range(30)]
        agent, provider = _agent("analyst", responses)
        result = await agent.run("go")
        assert provider.calls == 15
        assert "IDLE_TIMEOUT" in result.content
        assert agent_idle_rounds("analyst") == 15

    async def test_write_resets_the_streak(self):
        responses = [_round(i, "read_element") for i in range(14)]
        responses.append(_round(99, "write_element"))
        responses += [_round(i, "read_element") for i in range(14)]
        responses.append(LLMResponse(content="done", usage=LLMUsage(prompt_tokens=1)))
        agent, provider = _agent("analyst", responses)
        result = await agent.run("go")
        assert result.content == "done"
        assert provider.calls == 30
        assert agent_idle_rounds("analyst") == 14
