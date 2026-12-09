"""Equivalent list-price cost on ``llm/call-finished`` and the per-scope sums."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.journal.llm_calls import usage_sums
from src.llm import gateway as gateway_mod
from src.llm.call_cost import equivalent_cost
from src.llm.gateway import LlmGateway
from src.mcp.journal_tools import usage_sums_get
from src.tracing import emit_op_event, implements_module, verifies

implements_module("COM-2337", "COM-2338")


_REGISTRY = (
    "version: 1\nproviders: [claude-code]\nmodels:\n"
    "  - id: subscription-fast\n    provider: claude-code\n    model: sonnet\n"
    "    price: {input_per_m: 2.0, output_per_m: 10.0}\n"
    "    efforts: {high: 1.0}\n    vision: true\n    max_cost_usd: 1.0\n"
)


class _P:
    provider_key = "claude-code"
    effort = "high"

    def __init__(self, model: str = "claude-code/sonnet") -> None:
        self.model = model


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        gateway_mod,
        "emit_op_event",
        lambda kind, _level, _message, payload=None, **_kw: seen.append(
            (kind, payload)
        ),
    )
    return seen


def _finished(
    tmp_path: Path,
    events: list[tuple[str, dict[str, Any]]],
    provider: _P,
    **record: Any,
) -> dict[str, Any]:
    gw = LlmGateway(project_path=tmp_path)
    with gw.run("coder", task_id="T-1", provider=provider) as run:
        run.record(count_attempt=True, emit_event=False, **record)
    return [p for k, p in events if k == "llm/call-finished"][-1]


def test_claude_code_zero_cost_has_equivalent_cost(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(_REGISTRY, encoding="utf-8")
    payload = _finished(
        tmp_path,
        events,
        _P(),
        usage={"prompt_tokens": 1000, "completion_tokens": 100},
        cost=0.0,
    )
    assert payload["cost_usd"] == 0.0
    assert payload["model"] == "subscription-fast"
    assert payload["effort"] == "high"
    # 1000 * 2.0/M + 100 * 10.0/M
    assert payload["equivalent_cost_usd"] == pytest.approx(0.003)


def test_unpriced_model_or_missing_usage_is_null_not_zero(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    unpriced = _finished(
        tmp_path,
        events,
        _P("claude-code/unknown"),
        usage={"prompt_tokens": 10, "completion_tokens": 2},
        cost=0.0,
    )
    assert unpriced["equivalent_cost_usd"] is None
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(_REGISTRY, encoding="utf-8")
    no_usage = _finished(tmp_path, events, _P(), cost=0.0)
    assert no_usage["equivalent_cost_usd"] is None


def _call(tmp_path: Path, *, elements: list[str], **payload: Any) -> None:
    emit_op_event(
        "llm/call-finished",
        "info",
        "llm/call-finished",
        {"cost_usd": 0.0, "completion_tokens": 1, **payload},
        project_path=str(tmp_path),
        elements=elements,
        element_id="COM-700",
        delivery=True,
        operation="llm/call-finished",
    )


def test_sums_per_task_plan_element_and_source(tmp_path: Path) -> None:
    common = {"source_id": "SRC-1", "plan_id": "PLAN-1"}
    _call(
        tmp_path,
        elements=["COM-1"],
        task_id="T-1",
        prompt_tokens=100,
        equivalent_cost_usd=0.5,
        **common,
    )
    _call(  # a failed attempt and a verify call still count
        tmp_path,
        elements=["COM-1", "COM-2"],
        task_id="T-2",
        prompt_tokens=50,
        equivalent_cost_usd=0.25,
        **common,
    )
    _call(tmp_path, elements=["COM-9"], task_id="T-9", equivalent_cost_usd=7.0)

    by_source = usage_sums(tmp_path, source="SRC-1")
    assert by_source["total"]["calls"] == 2
    assert by_source["total"]["prompt_tokens"] == 150
    assert by_source["total"]["equivalent_cost_usd"] == pytest.approx(0.75)
    assert by_source["total"]["cost_usd"] == 0.0
    assert set(by_source["per_task"]) == {"T-1", "T-2"}
    assert by_source["per_plan"]["PLAN-1"]["calls"] == 2
    assert by_source["per_element"]["COM-1"]["calls"] == 2
    assert by_source["per_source"]["SRC-1"]["equivalent_cost_usd"] == 0.75

    by_element = usage_sums_get(tmp_path, element="COM-2")
    assert by_element["total"]["calls"] == 1
    assert by_element["total"]["equivalent_cost_usd"] == pytest.approx(0.25)


def test_sums_unreported_metric_stays_null(tmp_path: Path) -> None:
    _call(tmp_path, elements=["COM-1"], task_id="T-1")
    total = usage_sums(tmp_path, element="COM-1")["total"]
    assert total["equivalent_cost_usd"] is None
    assert total["prompt_tokens"] is None


def test_sums_need_exactly_one_scope(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        usage_sums(tmp_path)


@verifies("COM-2337")
def test_equivalent_cost_effort_multiplier(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    registry = (
        "version: 1\nproviders: [claude-code]\nmodels:\n"
        "  - id: subscription-strong\n    provider: claude-code\n    model: opus\n"
        "    price: {input_per_m: 2.0, output_per_m: 10.0}\n"
        "    efforts: {low: 1.0, medium: 1.5, high: 2.5}\n"
        "    vision: true\n    max_cost_usd: 5.0\n"
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(registry, encoding="utf-8")

    usage = {"prompt_tokens": 1000, "completion_tokens": 100}
    # Base: 1000 * 2.0/M + 100 * 10.0/M = 0.003
    assert equivalent_cost("subscription-strong", usage, tmp_path) == pytest.approx(
        0.003
    )
    assert equivalent_cost(
        "subscription-strong", usage, tmp_path, effort="low"
    ) == pytest.approx(0.003)
    assert equivalent_cost(
        "subscription-strong", usage, tmp_path, effort="medium"
    ) == pytest.approx(0.0045)
    assert equivalent_cost(
        "subscription-strong", usage, tmp_path, effort="high"
    ) == pytest.approx(0.0075)
    assert equivalent_cost(
        "subscription-strong", usage, tmp_path, effort="undeclared"
    ) == pytest.approx(0.003)

    class _EffortProvider(_P):
        def __init__(self, effort: str) -> None:
            super().__init__(model="claude-code/opus")
            self.effort = effort

    high_payload = _finished(
        tmp_path,
        events,
        _EffortProvider("high"),
        usage=usage,
        cost=0.0,
    )
    assert high_payload["model"] == "subscription-strong"
    assert high_payload["effort"] == "high"
    assert high_payload["equivalent_cost_usd"] == pytest.approx(0.0075)

    medium_payload = _finished(
        tmp_path,
        events,
        _EffortProvider("medium"),
        usage=usage,
        cost=0.0,
    )
    assert medium_payload["effort"] == "medium"
    assert medium_payload["equivalent_cost_usd"] == pytest.approx(0.0045)
