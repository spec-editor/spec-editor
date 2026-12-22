"""``emit_llm_call``: provider-reported cost wins over the price table."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.journal.llm_calls import emit_llm_call, response_cost_usd
from src.journal.reader import JournalReader
from src.providers.base import LLMResponse, LLMUsage


class _P:
    model = "claude-code/sonnet"


def test_reported_cost_wins(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(
        "version: 1\nproviders: [claude-code]\nmodels:\n"
        "  - id: subscription-fast\n    provider: claude-code\n    model: sonnet\n"
        "    price: {input_per_m: 2.0, output_per_m: 10.0}\n"
        "    efforts: {high: 1.0}\n    vision: true\n    max_cost_usd: 1.0\n",
        encoding="utf-8",
    )
    resp = LLMResponse(
        content="x", usage=LLMUsage(prompt_tokens=10, completion_tokens=5)
    )
    resp.cost_usd = 0.0123  # provider-reported (Claude Code total_cost_usd)
    assert response_cost_usd(resp, "claude-code/sonnet") == 0.0123
    cost = emit_llm_call(
        tmp_path, agent="formulator", provider=_P(), response=resp, duration_ms=42
    )
    assert cost == 0.0123
    ev = list(JournalReader(tmp_path).iter_events(kinds=["llm/call-finished"]))[-1]
    assert (
        ev.agent == "formulator"
        and ev.payload["cost_usd"] == 0.0123
        and ev.payload["model"] == "subscription-fast"
    )


def test_estimate_when_not_reported(tmp_path: Path) -> None:
    resp = LLMResponse(
        content="x", usage=LLMUsage(prompt_tokens=1000, completion_tokens=100)
    )
    assert getattr(resp, "cost_usd", None) is None
    cost = response_cost_usd(resp, "deepseek/deepseek-chat")
    assert cost >= 0.0


# --- attach_run_log (COM-699) -------------------------------------------------

from src.journal.llm_calls import attach_run_log  # noqa: E402
from src.tracing import emit_op_event  # noqa: E402


def _call(
    tmp_path: Path, role: str, run_id: str, cost: float, prompt: int, completion: int
) -> None:
    emit_op_event(
        "llm/call-finished",
        "info",
        "llm/call-finished",
        {
            "model": "m",
            "effort": "high",
            "role": role,
            "account_id": "acc",
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cache_tokens": 1,
            "cost_usd": cost,
        },
        project_path=str(tmp_path),
        agent=role,
        run_id=run_id,
        element_id="COM-699",
        delivery=True,
        operation="llm/call-finished",
    )


@pytest.mark.parametrize("role", ["tester", "analyst"])
def test_run_totals_match_call_events(tmp_path: Path, role: str) -> None:
    _call(tmp_path, role, "run-1", 0.10, 100, 10)
    _call(tmp_path, role, "run-1", 0.25, 200, 20)
    out = attach_run_log(tmp_path, {}, task_id="T1", run_id="run-1")
    log = out["run_log"]
    assert log["num_turns"] == 2
    assert log["prompt_tokens"] == 300 and log["completion_tokens"] == 30
    assert log["total_cost_usd"] == pytest.approx(0.35)
    assert log["model"] is None and log["account_id"] == "acc"


def test_zero_call_run_ignores_earlier_run(tmp_path: Path) -> None:
    _call(tmp_path, "tester", "run-old", 0.48, 500, 50)
    log = attach_run_log(tmp_path, {}, task_id="T1", run_id="run-new")["run_log"]
    assert log["num_turns"] == 0
    assert not log["total_cost_usd"]


@pytest.mark.parametrize(
    "role",
    ["coder", "tester", "analyst", "analyst-manager", "project-manager", "devops"],
)
def test_every_role_completion_has_run_log(tmp_path: Path, role: str) -> None:
    for payload in ({}, {"status": "failed"}):
        assert "run_log" in attach_run_log(tmp_path, payload, task_id=role, run_id="r")


from src.tracing import verifies  # noqa: E402


@verifies("COM-699")
def test_attach_run_log_subscription_equivalent_cost_and_tokens(tmp_path: Path) -> None:
    from src.journal.models import JournalEvent
    from src.task_data.task_collector import TaskRecordCollector, run_log_metrics

    # Subscription call 1 (gateway shape: cost_usd=None, equivalent_cost_usd set,
    # cache_read_tokens + cache_write_tokens + cache_tokens)
    emit_op_event(
        "llm/call-finished",
        "info",
        "llm/call-finished",
        {
            "model": "gemini-subscription",
            "effort": "high",
            "role": "coding",
            "account_id": "sub-acc",
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "cache_tokens": 500,
            "cache_read_tokens": 400,
            "cache_write_tokens": 100,
            "cost_usd": None,
            "equivalent_cost_usd": 0.04,
        },
        project_path=str(tmp_path),
        agent="coding",
        run_id="run-sub-1",
        element_id="COM-699",
        delivery=True,
        operation="llm/call-finished",
    )
    # Subscription call 2 (emit_llm_call shape: cost_usd=None, equivalent_cost_usd set,
    # cache_read_tokens + cache_write_tokens WITHOUT cache_tokens)
    emit_op_event(
        "llm/call-finished",
        "info",
        "llm/call-finished",
        {
            "model": "gemini-subscription",
            "effort": "high",
            "role": "coding",
            "account_id": "sub-acc",
            "prompt_tokens": 600,
            "completion_tokens": 100,
            "cache_read_tokens": 200,
            "cache_write_tokens": 50,
            "cost_usd": None,
            "equivalent_cost_usd": 0.06,
        },
        project_path=str(tmp_path),
        agent="coding",
        run_id="run-sub-1",
        element_id="COM-699",
        delivery=True,
        operation="llm/call-finished",
    )

    out = attach_run_log(
        tmp_path,
        {"task_id": "T-SUB-1", "attempt": 1, "role": "coding"},
        task_id="T-SUB-1",
        run_id="run-sub-1",
    )
    log = out["run_log"]
    assert log["num_turns"] == 2
    assert log["total_cost_usd"] == pytest.approx(0.10)
    assert log["equivalent_cost_usd"] == pytest.approx(0.10)
    assert log["prompt_tokens"] == 1600
    assert log["completion_tokens"] == 300
    assert log["cache_read_tokens"] == 600
    assert log["cache_write_tokens"] == 150
    assert log["cache_tokens"] == 750
    assert log["usage"] == {
        "prompt_tokens": 1600,
        "completion_tokens": 300,
        "cache_tokens": 750,
        "cache_read_tokens": 600,
        "cache_write_tokens": 150,
    }

    collector = TaskRecordCollector()
    collector.observe(
        JournalEvent(
            seq=1,
            ts="2026-12-05T12:00:00.000Z",
            kind="task/done",
            payload=out,
        )
    )
    record = collector.store.get("T-SUB-1", 1)
    assert record is not None
    assert record.cost_usd == pytest.approx(0.10)
    assert record.tokens == 1900
    assert record.cache_read_tokens == 600
    assert record.fresh_prompt_tokens == 850

    # Paid call keeps direct cost over equivalent cost while preserving equivalent_cost_usd
    emit_op_event(
        "llm/call-finished",
        "info",
        "llm/call-finished",
        {
            "model": "paid-model",
            "effort": "medium",
            "role": "coding",
            "account_id": "paid-acc",
            "prompt_tokens": 500,
            "completion_tokens": 50,
            "cost_usd": 0.12,
            "equivalent_cost_usd": 0.20,
        },
        project_path=str(tmp_path),
        agent="coding",
        run_id="run-paid-1",
        element_id="COM-699",
        delivery=True,
        operation="llm/call-finished",
    )
    paid_log = attach_run_log(tmp_path, {}, task_id="T-PAID-1", run_id="run-paid-1")[
        "run_log"
    ]
    assert paid_log["total_cost_usd"] == pytest.approx(0.12)
    assert paid_log["equivalent_cost_usd"] == pytest.approx(0.20)

    # Task collector handles flat-only subscription run_log (no nested usage, no total_cost_usd)
    flat_metrics = run_log_metrics(
        {
            "total_cost_usd": None,
            "equivalent_cost_usd": 0.07,
            "prompt_tokens": 1000,
            "completion_tokens": 250,
            "cache_read_tokens": 300,
            "cache_write_tokens": 100,
        }
    )
    assert flat_metrics["cost_usd"] == pytest.approx(0.07)
    assert flat_metrics["tokens"] == 1250
    assert flat_metrics["cache_read_tokens"] == 300
    assert flat_metrics["fresh_prompt_tokens"] == 600

    # Task collector handles nested usage with equivalent_cost_usd and cache write tokens
    nested_metrics = run_log_metrics(
        {
            "usage": {
                "equivalent_cost_usd": 0.09,
                "prompt_tokens": 800,
                "completion_tokens": 200,
                "cache_read_tokens": 250,
                "cache_write_tokens": 50,
            }
        }
    )
    assert nested_metrics["cost_usd"] == pytest.approx(0.09)
    assert nested_metrics["tokens"] == 1000
    assert nested_metrics["cache_read_tokens"] == 250
    assert nested_metrics["fresh_prompt_tokens"] == 500

    # Unreported cost and tokens remain None, distinct from 0
    empty_metrics = run_log_metrics(
        {"total_cost_usd": None, "equivalent_cost_usd": None}
    )
    assert empty_metrics["cost_usd"] is None
    assert empty_metrics["tokens"] is None
    assert empty_metrics["cache_read_tokens"] is None
    assert empty_metrics["fresh_prompt_tokens"] is None
