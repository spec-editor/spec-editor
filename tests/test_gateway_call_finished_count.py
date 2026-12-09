"""One ``llm/call-finished`` event per model call, none for a tool result."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.llm import gateway as gateway_mod
from src.llm.gateway import LlmGateway
from src.tracing import implements_module

implements_module("COM-700")


class _P:
    model = "claude-code/sonnet"
    effort = "high"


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


def test_event_count_equals_model_calls(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    gw = LlmGateway(project_path=tmp_path)
    with gw.run("coder", task_id="T-1", provider=_P()) as run:
        for _ in range(3):
            run.record(
                usage={"prompt_tokens": 10, "completion_tokens": 2},
                cost=0.01,
                count_attempt=True,
                emit_event=False,
            )
        # A tool result is not a model call: no event.
        run.record(response="ok", call_finished=False, emit_event=False)
    finished = [p for k, p in events if k == "llm/call-finished"]
    assert len(finished) == 3
    assert all(p["task_id"] == "T-1" and p["effort"] == "high" for p in finished)


def _claude_code_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: list[tuple[str, dict[str, Any]]],
    *,
    supported: bool,
) -> dict[str, Any]:
    from src.providers import claude_code_provider as cc

    monkeypatch.setattr(cc, "claude_code_supports_effort", lambda *_a, **_k: supported)
    provider = cc.ClaudeCodeProvider("opus", effort="high", project_path=tmp_path)
    provider._effort_args()  # what the CLI command build does before the call
    gw = LlmGateway(project_path=tmp_path)
    with gw.run("coder", task_id="T-1", provider=provider) as run:
        run.record(count_attempt=True, emit_event=False)
    (payload,) = [p for k, p in events if k == "llm/call-finished"]
    return payload


def test_claude_code_effort_is_journalled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    payload = _claude_code_call(tmp_path, monkeypatch, events, supported=True)
    assert payload["effort"] == "high"
    assert payload["effort_applied"] is True
    assert payload["usage_missing"] is True
    assert payload["usage_missing_reason"] == "provider"


def test_claude_code_without_effort_flag_journals_not_applied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    payload = _claude_code_call(tmp_path, monkeypatch, events, supported=False)
    assert not payload["effort"]
    assert payload["effort_applied"] is False


def test_unreported_metric_is_null_not_zero(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    gw = LlmGateway(project_path=tmp_path)
    with gw.run("tester", provider=_P()) as run:
        run.record(count_attempt=True, emit_event=False)
    (payload,) = [p for k, p in events if k == "llm/call-finished"]
    assert payload["cost_usd"] is None
    assert payload["prompt_tokens"] is None
    assert payload["cache_tokens"] is None
