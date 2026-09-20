"""``emit_llm_call``: provider-reported cost wins over the price table."""

from __future__ import annotations

from pathlib import Path

from src.journal.llm_calls import emit_llm_call, response_cost_usd
from src.journal.reader import JournalReader
from src.providers.base import LLMResponse, LLMUsage


class _P:
    model = "claude-code/sonnet"


def test_reported_cost_wins(tmp_path: Path) -> None:
    resp = LLMResponse(content="x", usage=LLMUsage(prompt_tokens=10, completion_tokens=5))
    resp.cost_usd = 0.0123  # provider-reported (Claude Code total_cost_usd)
    assert response_cost_usd(resp, "claude-code/sonnet") == 0.0123
    cost = emit_llm_call(tmp_path, agent="formulator", provider=_P(), response=resp, duration_ms=42)
    assert cost == 0.0123
    ev = list(JournalReader(tmp_path).iter_events(kinds=["llm/call-finished"]))[-1]
    assert ev.agent == "formulator" and ev.payload["cost_usd"] == 0.0123 and ev.payload["model"] == "claude-code/sonnet"


def test_estimate_when_not_reported(tmp_path: Path) -> None:
    resp = LLMResponse(content="x", usage=LLMUsage(prompt_tokens=1000, completion_tokens=100))
    assert getattr(resp, "cost_usd", None) is None
    cost = response_cost_usd(resp, "deepseek/deepseek-chat")
    assert cost >= 0.0
