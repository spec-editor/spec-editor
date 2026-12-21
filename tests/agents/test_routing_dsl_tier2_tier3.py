"""Deterministic unit tests for Tier 2 operator-on-duty routing and Tier 3 human invariant."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from src.agents import operator_on_duty
from src.agents.question_routing import (
    enforce_tier3_human_invariant,
    handle_tier2_repeat_bug,
    route_tier2_duty_questions,
)
from src.agents.questions import Question, QuestionList
from src.config.layered_settings import DEFAULTS
from src.tracing import verifies


class _FakeStorage:
    """Minimal in-memory storage spy implementing ``write_element`` for SRC-BUG tests."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._seq = 0

    def list_by_type(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    def write_element(
        self,
        element: Any,
        *,
        actor: str = "",
        intent: str = "create",
        id_prefix: str | None = None,
        dedupe_by_title: bool = False,
    ) -> Any:
        self._seq += 1
        prefix = id_prefix or "SRC"
        element_id = f"{prefix}-{self._seq:03d}"
        self.calls.append(
            {
                "element": element,
                "actor": actor,
                "intent": intent,
                "id_prefix": id_prefix,
                "dedupe_by_title": dedupe_by_title,
                "element_id": element_id,
            }
        )
        return SimpleNamespace(element_id=element_id)


@verifies("COM-3133")
def test_tier2_operator_on_duty_routing(tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)

    tier2_questions = [
        Question(
            agent="ops",
            source="duty:healthcheck",
            question="Duty tick detected stalled engine heartbeat",
            category="technical",
            audience="team",
        ),
        Question(
            agent="ops",
            source="call-burst:gateway",
            question="Call burst threshold exceeded on gateway",
            category="technical",
            audience="team",
        ),
        Question(
            agent="ops",
            source="server-processes:watchdog",
            question="Orphan server process detected on worker host",
            category="technical",
            audience="team",
        ),
        Question(
            agent="ops",
            source="provider_outage:primary",
            question="Provider outage: primary LLM endpoint returning 503",
            category="technical",
            audience="team",
        ),
        Question(
            agent="coordinator",
            question="Cross-team deadlock between analysis and delivery queues",
            context={"kind": "cross_team_deadlock"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="operator-on-duty",
            question="Hourly ceiling of 10 duty actions reached; pausing auto-answers",
            options=["replan", "park", "reset limit & retry"],
            context={"kind": "duty_limit_pause"},
            category="technical",
            audience="team",
        ),
        Question(
            agent="analysis-coordinator",
            question="Unresolved Tier-1 escalation: repeated coverage mismatch",
            context={"escalated_from": "analysis-coordinator"},
            category="technical",
            audience="team",
        ),
    ]

    for q in tier2_questions:
        decision = route_tier2_duty_questions(q)
        assert decision is not None, f"expected Tier 2 duty route for {q.question!r}"
        assert decision.owner == "operator-on-duty"
        assert decision.mode == "answer"
        assert decision.on_repeat is not None
        assert decision.on_repeat.file_bug is True
        assert decision.never_auto is False

    owner_q = Question(
        agent="ops",
        source="duty:healthcheck",
        question="Should we disable this feature?",
        category="product",
        audience="owner",
    )
    assert route_tier2_duty_questions(owner_q) is None

    tier1_q = Question(
        agent="coding",
        question="Import error in unit test helper",
        category="technical",
        audience="team",
    )
    assert route_tier2_duty_questions(tier1_q) is None

    ql = QuestionList(tmp_path)
    stored = ql.ask(
        "ops",
        "Provider outage: primary endpoint returning 503",
        ["acknowledge"],
        source="provider_outage:primary",
        category="technical",
        audience="team",
    )
    operator_on_duty.run_duty_proposals(ql)
    reloaded = next(
        (x for x in ql.list_open() + ql.list_answered() if x.id == stored.id),
        None,
    )
    assert reloaded is not None
    assert reloaded.context["routing"]["owner"] == "operator-on-duty"
    assert reloaded.context["routing"]["mode"] == "answer"


@verifies("COM-3134")
def test_tier2_duty_answer_mode_default(tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)

    assert DEFAULTS["duty"]["answer_mode"] is True
    assert operator_on_duty.enable_tier2_answer_mode(tmp_path) is True
    assert operator_on_duty.duty_answer_mode(tmp_path) is True

    # Default (no local.yaml override): run_duty_proposals runs in answer mode
    # rather than leaving propose-only notes open indefinitely.
    ql = QuestionList(tmp_path)
    q = ql.ask(
        "analysis-coordinator",
        "[team:analysis][SRC-1] Analysis refused by cross-validation: no findings.",
        ["accept", "retry", "not_a_bug"],
        context={"routing_tags": ["team:analysis"]},
        category="technical",
        audience="team",
    )
    operator_on_duty.run_duty_proposals(ql)
    assert all(x.id != q.id for x in ql.list_open())
    answered = next((x for x in ql.list_answered() if x.id == q.id), None)
    assert answered is not None
    assert answered.answer == "accept"

    # Explicit local.yaml override to false still disables answer mode.
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: false\n", encoding="utf-8"
    )
    assert operator_on_duty.enable_tier2_answer_mode(tmp_path) is False
    assert operator_on_duty.duty_answer_mode(tmp_path) is False


@verifies("COM-3135")
def test_tier2_on_repeat_file_bug_and_close_alert(tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)

    ql = QuestionList(tmp_path)
    storage = _FakeStorage()

    # First occurrence: not a repeat -> no bug filed, alert stays open.
    first_alert = ql.ask(
        "ops",
        "Call burst threshold exceeded on gateway",
        ["acknowledge"],
        source="call-burst:gateway",
        context={"repeat_count": 1},
        category="technical",
        audience="team",
    )
    assert handle_tier2_repeat_bug(ql, first_alert, storage) is None
    assert storage.calls == []
    assert any(x.id == first_alert.id for x in ql.list_open())

    # Repeated systemic failure -> files auto-approved technical SRC-BUG-* and closes alert.
    repeat_alert = ql.ask(
        "ops",
        "Call burst threshold exceeded on gateway (occurrence 2)",
        ["acknowledge"],
        source="call-burst:gateway",
        context={"repeat_count": 2},
        category="technical",
        audience="team",
    )
    bug_id = handle_tier2_repeat_bug(ql, repeat_alert, storage)
    assert bug_id == "SRC-BUG-001"
    assert len(storage.calls) == 1
    call = storage.calls[0]
    assert call["id_prefix"] == "SRC-BUG"
    assert call["element"].aspect == "sources"
    assert call["element"].element_type == "source"
    assert call["element"].attributes["owner_approved"] is True
    assert call["element"].attributes["category"] == "technical"
    assert all(x.id != repeat_alert.id for x in ql.list_open())
    assert all(x.id != repeat_alert.id for x in ql.list_answered())
    stored_raw = ql._store.get(repeat_alert.id)
    assert stored_raw is not None
    assert stored_raw["status"] == "consumed"
    assert "SRC-BUG-001" in (stored_raw.get("answer") or "")

    # Wired into run_duty_proposals: repeat Tier 2 alert files SRC-BUG-* and closes cleanly.
    monkeypatch.setattr("src.storage.filesystem.shared_storage", lambda _p: storage)
    third_alert = ql.ask(
        "ops",
        "Provider outage recurring on primary endpoint",
        ["acknowledge"],
        source="provider_outage:primary",
        context={"repeat_count": 3},
        category="technical",
        audience="team",
    )
    out = operator_on_duty.run_duty_proposals(ql)
    assert any(entry.get("bug_id") == "SRC-BUG-002" for entry in out)
    assert all(x.id != third_alert.id for x in ql.list_open())
    assert ql._store.get(third_alert.id)["status"] == "consumed"


@verifies("COM-3136")
def test_tier3_human_never_auto_hard_invariant(tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)

    tier3_cases = [
        Question(
            agent="ops",
            source="duty:healthcheck",
            question="Approve release cut for milestone?",
            category="product",
            audience="owner",
            options=["approve", "reject"],
            context={
                "routing": {
                    "owner": "operator-on-duty",
                    "mode": "answer",
                    "never_auto": False,
                }
            },
        ),
        Question(
            agent="analyst",
            source="duty:triage",
            question="Should we prioritize dark mode over export?",
            category="product",
            audience="team",
            options=["dark mode", "export"],
            context={
                "routing": {
                    "owner": "operator-on-duty",
                    "mode": "answer",
                    "never_auto": False,
                }
            },
        ),
        Question(
            agent="analyst",
            source="duty:analysis",
            question="This update would change the confirmed REQ-010 statement.",
            category="technical",
            audience="team",
            options=["Apply (the new statement holds)", "Keep confirmed"],
            context={
                "routing": {
                    "owner": "operator-on-duty",
                    "mode": "answer",
                    "never_auto": False,
                }
            },
        ),
        Question(
            agent="analyst",
            source="duty:analysis",
            question="Requirement contradiction detected between REQ-010 and REQ-020.",
            category="technical",
            audience="team",
            options=["keep REQ-010", "keep REQ-020"],
            context={
                "kind": "requirement_contradiction",
                "routing": {
                    "owner": "operator-on-duty",
                    "mode": "answer",
                    "never_auto": False,
                },
            },
        ),
    ]

    for q in tier3_cases:
        decision = enforce_tier3_human_invariant(q)
        assert decision is not None, f"expected Tier 3 invariant for {q.question!r}"
        assert decision.owner == "human"
        assert decision.mode == "escalate_owner"
        assert decision.never_auto is True
        # Hard guard in guard_auto_answer must refuse auto-answering.
        reason = operator_on_duty.guard_auto_answer(
            q,
            confidence=0.99,
            decision="retry",
        )
        assert reason is not None

    owner_technical_q = Question(
        agent="ops",
        source="duty:healthcheck",
        question="Approve infrastructure change?",
        category="technical",
        audience="owner",
        options=["approve", "reject"],
        context={
            "routing": {
                "owner": "operator-on-duty",
                "mode": "answer",
                "never_auto": False,
            }
        },
    )
    owner_decision = enforce_tier3_human_invariant(owner_technical_q)
    assert owner_decision is not None
    assert owner_decision.owner == "human"
    assert owner_decision.never_auto is True
    assert (
        operator_on_duty.guard_auto_answer(
            owner_technical_q, confidence=0.99, decision="retry"
        )
        is not None
    )

    normal_q = Question(
        agent="ops",
        source="duty:healthcheck",
        question="Transient ECONNREFUSED on worker port",
        category="technical",
        audience="team",
        options=["retry", "escalate"],
    )
    assert enforce_tier3_human_invariant(normal_q) is None

    # End-to-end through run_duty_proposals: Tier 3 questions stay open, never auto-answered,
    # and carry owner="human", never_auto=True even when answer_mode is True and an agent runs.
    ql = QuestionList(tmp_path)
    stored_ids = []
    for q in tier3_cases:
        stored = ql.ask(
            q.agent,
            q.question,
            q.options,
            source=q.source,
            context=dict(q.context),
            category=q.category,
            audience=q.audience,
        )
        stored_ids.append(stored.id)

    agent_called: list[str] = []

    def _never_called_agent(question: Question) -> tuple[str | None, float]:
        agent_called.append(question.id)
        return (question.options[0] if question.options else "retry", 0.0)

    out = operator_on_duty.run_duty_proposals(ql, agent=_never_called_agent)
    assert out == []
    assert agent_called == []
    open_by_id = {x.id: x for x in ql.list_open()}
    for qid in stored_ids:
        assert qid in open_by_id
        assert open_by_id[qid].context["routing"]["owner"] == "human"
        assert open_by_id[qid].context["routing"]["never_auto"] is True
