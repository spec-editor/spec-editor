"""Duty call: completion guard, prompt composition, call-finished cost, outcome and KPI journalling."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import operator_on_duty as duty
from src.agents.questions import Question
from src.journal.reader import JournalReader
from src.tracing import implements_module, verifies

implements_module("COM-1983", "COM-1984", "COM-1946", "COM-700")


DECISION = '{"class": "3c", "decision": "retry", "risk": "low", "reason": "r"}'
CALLS = 20


class _Provider:
    provider_key = "duty-test"
    model = "priced-model"
    effort = None

    def __init__(self):
        self.caps: list[int] = []

    async def complete(self, messages, temperature=0.0, max_tokens=0):
        self.caps.append(max_tokens)
        if len(self.caps) % 2:  # first call of each pair: reasoning eats the whole cap
            return SimpleNamespace(
                content="thinking...",
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=max_tokens),
                cost_usd=0.01,
            )
        return SimpleNamespace(
            content=DECISION,
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
            cost_usd=0.02,
        )


@pytest.fixture
@verifies("REQ-376")
def events(monkeypatch, tmp_path):
    """ENT-008 requires the priced model in this project's registry."""
    config = tmp_path / "config"
    config.mkdir()
    (config / "llm.models.yaml").write_text(
        "version: 1\nproviders: {duty-test: {}}\nmodels:\n"
        "  - id: priced-model\n    provider: duty-test\n    model: priced-model\n"
        "    price: {input_per_m: 1, output_per_m: 1}\n"
        "    efforts: {medium: 1}\n    vision: true\n    max_cost_usd: 1\n"
    )
    rows: list[tuple[str, dict]] = []

    def fake_emit(name, level, message, payload, **kw):
        rows.append((name, payload))

    monkeypatch.setattr("src.llm.gateway.emit_op_event", fake_emit)
    monkeypatch.setattr("src.journal.llm_calls.emit_op_event", fake_emit)
    return rows


def test_twenty_calls_hitting_the_cap_still_end_with_a_decision(
    monkeypatch, tmp_path, events
):
    provider = _Provider()
    monkeypatch.setattr("src.llm.gateway.role_provider", lambda *_a, **_k: provider)
    agent = duty.build_duty_agent(tmp_path)
    q = Question(id="Q-1", question="Retry?", options=["retry", "dismiss"])
    for _ in range(CALLS):
        reply, cost = agent(q)
        assert duty.parse_duty_decision(reply) is not None
        assert cost == pytest.approx(0.03)
    # every call hit the cap once, then was re-asked with the larger budget
    assert (
        provider.caps
        == [
            duty.DUTY_COMPLETION_TOKENS,
            duty.DUTY_RETRY_COMPLETION_TOKENS,
        ]
        * CALLS
    )


def test_call_finished_events_carry_nonzero_cost_for_priced_model(
    monkeypatch, tmp_path, events
):
    monkeypatch.setattr("src.llm.gateway.role_provider", lambda *_a, **_k: _Provider())
    duty.build_duty_agent(tmp_path)(
        Question(id="Q-1", question="Retry?", options=["retry", "dismiss"])
    )
    finished = [p for n, p in events if n == "llm/call-finished"]
    assert len(finished) == 2
    assert all(
        p["role"] == duty.DUTY_ROLE and p["model"] == "priced-model" for p in finished
    )
    assert all(p["cost_usd"] > 0 for p in finished)
    assert finished[0]["completion_tokens"] == duty.DUTY_COMPLETION_TOKENS


def test_prompt_for_analysis_refusal_carries_remarks_and_keeps_them_under_bound():
    q = Question(
        id="Q-2",
        question="Analysis refused",
        options=["retry", "dismiss"],
        context={
            "element_id": "SRC-1",
            "validator_remarks": ["point 3 not covered", "cause is vague"],
            "doc": {"cause": "c", "approach": "a"},
            "point_coverage": ["p1: covered"],
            "criteria": ["AC-1"],
            "journal_evidence": [f"event {i} " + "x" * 400 for i in range(200)],
        },
    )
    full = duty.duty_prompt(q, 8000)
    for part in (
        "Analysis refused",
        "retry",
        "point 3 not covered",
        "cause is vague",
        "cause: c",
        "p1: covered",
        "AC-1",
        "FIRST",
    ):
        assert part in full
    small = duty.duty_prompt(q, 300)
    assert len(small) < len(full)
    for part in ("Analysis refused", "point 3 not covered", "cause is vague", "AC-1"):
        assert part in small
    assert "event 199" in full  # most recent evidence survives first


def test_outcome_and_kpi_journalling(monkeypatch):
    rows = []
    monkeypatch.setattr(
        duty,
        "_emit_duty",
        lambda ql, event, payload, level="info": rows.append((event, payload)),
    )
    duty.journal_duty_outcome(None, "Q-1", "confirmed", 0.03)
    assert rows == [
        (
            "duty/outcome",
            {"question_id": "Q-1", "outcome": "confirmed", "cost_usd": 0.03},
        )
    ]
    with pytest.raises(ValueError):
        duty.journal_duty_outcome(None, "Q-1", "bogus")
    kpis = duty.duty_kpis(
        [
            {"class": "3c", "question_id": "Q-1", "cost_usd": 0.03},
            {"class": "3c", "question_id": "Q-2", "cost_usd": 0.05},
            {"class": "3a", "question_id": "Q-3", "cost_usd": 0.01},
        ],
        {"Q-1": "confirmed", "Q-2": "failed"},
    )
    assert kpis["by_class"]["3c"]["agreement"] == 0.5
    assert kpis["by_class"]["3c"]["cost_usd"] == pytest.approx(0.08)
    assert kpis["by_class"]["3c"]["count"] == 2
    assert kpis["by_class"]["3c"]["cost_per_decision_usd"] == pytest.approx(0.04)
    assert kpis["by_class"]["3a"]["cost_per_decision_usd"] == pytest.approx(0.01)
    assert kpis["by_class"]["3a"]["agreement"] is None
    assert kpis["auto_answer_agreement"] == 0.5
    assert duty.duty_kpis([], {})["by_class"] == {}


@verifies("COM-700")
def test_duty_single_call_finished(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every LLM call in ``build_duty_agent`` journals once through ``LlmGateway`` and returns call cost."""
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "llm.models.yaml").write_text(
        "version: 1\nproviders: {duty-test: {}}\nmodels:\n"
        "  - id: priced-model\n    provider: duty-test\n    model: priced-model\n"
        "    price: {input_per_m: 1, output_per_m: 1}\n"
        "    efforts: {medium: 1}\n    vision: true\n    max_cost_usd: 1\n",
        encoding="utf-8",
    )

    class _SingleProvider:
        provider_key = "duty-test"
        model = "priced-model"
        effort = "medium"

        async def complete(self, messages, temperature=0.0, max_tokens=0):
            return SimpleNamespace(
                content=DECISION,
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
                cost_usd=0.02,
            )

    q_single = Question(id="Q-single", question="Retry?", options=["retry", "dismiss"])
    monkeypatch.setattr(
        "src.llm.gateway.role_provider", lambda *_a, **_k: _SingleProvider()
    )
    reply, cost = duty.build_duty_agent(tmp_path)(q_single)
    assert duty.parse_duty_decision(reply) is not None
    assert cost == pytest.approx(0.02)
    after_single = list(
        JournalReader(tmp_path).iter_events(kinds=["llm/call-finished"])
    )
    assert len(after_single) == 1
    payload = after_single[0].payload
    assert payload["provider"] == "duty-test"
    assert payload["role"] == duty.DUTY_ROLE
    assert payload["model"] == "priced-model"
    assert payload["effort"] == "medium"
    assert payload["task_id"] == "Q-single"
    assert payload["cost_usd"] == pytest.approx(0.02)

    q_retry = Question(id="Q-retry", question="Retry?", options=["retry", "dismiss"])
    monkeypatch.setattr("src.llm.gateway.role_provider", lambda *_a, **_k: _Provider())
    reply_retry, cost_retry = duty.build_duty_agent(tmp_path)(q_retry)
    assert duty.parse_duty_decision(reply_retry) is not None
    assert cost_retry == pytest.approx(0.03)
    after_retry = list(JournalReader(tmp_path).iter_events(kinds=["llm/call-finished"]))
    assert len(after_retry) == 3
    retry_events = after_retry[1:]
    assert [e.payload["task_id"] for e in retry_events] == ["Q-retry", "Q-retry"]
    assert [e.payload["attempt"] for e in retry_events] == [1, 2]
    assert [e.payload["cost_usd"] for e in retry_events] == [
        pytest.approx(0.01),
        pytest.approx(0.02),
    ]

    class _ErrorProvider:
        provider_key = "duty-test"
        model = "priced-model"
        effort = "medium"

        async def complete(self, messages, temperature=0.0, max_tokens=0):
            raise RuntimeError("provider failure")

    q_error = Question(id="Q-error", question="Retry?", options=["retry", "dismiss"])
    monkeypatch.setattr(
        "src.llm.gateway.role_provider", lambda *_a, **_k: _ErrorProvider()
    )
    with pytest.raises(RuntimeError, match="provider failure"):
        duty.build_duty_agent(tmp_path)(q_error)
    after_error = list(JournalReader(tmp_path).iter_events(kinds=["llm/call-finished"]))
    assert len(after_error) == 4
    assert after_error[-1].payload["task_id"] == "Q-error"
    assert after_error[-1].payload["usage_missing"] is True
    assert after_error[-1].payload["cost_usd"] is None
