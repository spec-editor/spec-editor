"""Deterministic unit tests for unified question-routing policy, context history, and journal events."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from src.agents import duty_service, operator_on_duty
from src.agents.question_routing import handle_tier2_repeat_bug
from src.agents.question_routing_dsl import load_routing_rules
from src.agents.question_routing_policy import (
    QUESTION_ESCALATED_KIND,
    QUESTION_ROUTED_KIND,
    RoutingPolicy,
    emit_question_routing_event,
    record_question_routing_context,
    resolve_routing_policy,
)
from src.agents.questions import Question, QuestionList
from src.journal.reader import JournalReader
from src.tracing import verifies


class _FakeStorage:
    """In-memory storage spy implementing ``write_element`` for repeat-bug filing tests."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._seq = 0

    def list_by_type(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    def element_location(self, element_id: str) -> None:
        return None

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


@verifies("COM-3137")
def test_routing_rules_unify_policy_and_legacy_fallback(tmp_path: Path):
    # 1. When routing_rules is configured in local.yaml, it is the single source of truth;
    #    duty.apply_classes and duty_classes.json never silently override it.
    declarative_proj = tmp_path / "declarative"
    declarative_proj.mkdir()
    (declarative_proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "duty": {
                    "apply_classes": {
                        "acknowledge_notice": False,
                        "acceptance_failure": True,
                    }
                },
                "routing_rules": {
                    "rules": [
                        {
                            "id": "auto-ack-notice",
                            "match": {
                                "audience": "team",
                                "class_in": ["acknowledge_notice"],
                            },
                            "action": {
                                "owner": "operator-on-duty",
                                "mode": "answer",
                                "never_auto": False,
                            },
                        },
                        {
                            "id": "propose-acceptance-failure",
                            "match": {
                                "audience": "team",
                                "class_in": ["acceptance_failure"],
                            },
                            "action": {
                                "owner": "operator-on-duty",
                                "mode": "propose",
                                "never_auto": False,
                            },
                        },
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (declarative_proj / "duty_classes.json").write_text(
        json.dumps(
            {
                "acknowledge_notice": False,
                "acceptance_failure": True,
                "idle_plan_resumed": True,
            }
        ),
        encoding="utf-8",
    )
    ql_decl = QuestionList(declarative_proj)
    policy = resolve_routing_policy(declarative_proj, ql_decl)
    assert isinstance(policy, RoutingPolicy)
    assert policy.source == "routing_rules"
    assert policy.routing_rules is not None
    assert policy.apply_classes == {
        "acknowledge_notice": True,
        "acceptance_failure": False,
    }
    assert policy.class_enabled("acknowledge_notice") is True
    assert policy.class_enabled("acceptance_failure") is False
    assert policy.class_enabled("confirmed_element_change") is False
    # Conflicting legacy entries are surfaced explicitly, never applied silently.
    conflict_sources = {(c["class"], c["source"]) for c in policy.conflicts}
    assert ("acknowledge_notice", "duty.apply_classes") in conflict_sources
    assert ("acceptance_failure", "duty.apply_classes") in conflict_sources
    assert ("acknowledge_notice", "duty_classes.json") in conflict_sources
    assert ("acceptance_failure", "duty_classes.json") in conflict_sources
    # Both operator_on_duty.class_enabled_map and duty_service._enabled_classes unify on routing_rules.
    assert operator_on_duty.class_enabled_map(ql_decl) == {
        "acknowledge_notice": True,
        "acceptance_failure": False,
    }
    assert duty_service._enabled_classes(declarative_proj) == {
        "acknowledge_notice": True,
        "acceptance_failure": False,
    }

    # 2. When routing_rules is omitted, legacy duty.apply_classes loads for backward compatibility
    #    and takes precedence over conflicting duty_classes.json without silent conflicts.
    legacy_proj = tmp_path / "legacy"
    legacy_proj.mkdir()
    (legacy_proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "duty": {
                    "apply_classes": {
                        "acknowledge_notice": False,
                        "acceptance_failure": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (legacy_proj / "duty_classes.json").write_text(
        json.dumps(
            {
                "acknowledge_notice": True,
                "idle_plan_resumed": True,
                "confirmed_element_change": True,
            }
        ),
        encoding="utf-8",
    )
    ql_legacy = QuestionList(legacy_proj)
    legacy_policy = resolve_routing_policy(legacy_proj, ql_legacy)
    assert legacy_policy.source == "legacy"
    assert legacy_policy.routing_rules is None
    assert legacy_policy.apply_classes["acknowledge_notice"] is False
    assert legacy_policy.apply_classes["acceptance_failure"] is True
    assert legacy_policy.apply_classes["idle_plan_resumed"] is True
    assert "confirmed_element_change" not in legacy_policy.apply_classes
    assert any(
        c["class"] == "acknowledge_notice"
        and c["source"] == "duty_classes.json"
        and c["ignored_value"] is True
        and c["resolved_value"] is False
        for c in legacy_policy.conflicts
    )
    assert operator_on_duty.class_enabled_map(ql_legacy) == legacy_policy.apply_classes
    assert duty_service._enabled_classes(legacy_proj) == legacy_policy.apply_classes

    # 3. Invalid legacy duty.apply_classes raises ValueError.
    bad_proj = tmp_path / "bad_legacy"
    bad_proj.mkdir()
    (bad_proj / "local.yaml").write_text(
        yaml.safe_dump({"duty": {"apply_classes": {"unknown_action_class": True}}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duty.apply_classes"):
        resolve_routing_policy(bad_proj, QuestionList(bad_proj))


@verifies("COM-3137")
def test_routing_dsl_invariants_and_escalation_matrix(tmp_path: Path):
    # 1. Schema validation errors reject expression strings, extra keys, and wrong types.
    with pytest.raises(ValidationError):
        load_routing_rules(
            {
                "rules": [
                    {
                        "id": "bad-expr",
                        "match": {"expr": "category == 'technical'"},
                        "action": {"owner": "delivery-coordinator", "mode": "answer"},
                    }
                ]
            }
        )
    with pytest.raises(ValidationError):
        load_routing_rules(
            {
                "rules": [
                    {
                        "id": "bad-attempts",
                        "match": {"audience": "team"},
                        "action": {
                            "owner": "delivery-coordinator",
                            "mode": "answer",
                            "escalate_after_attempts": -2,
                        },
                    }
                ]
            }
        )

    # 2. Configure a project with declarative routing_rules including a deliberately permissive
    #    catch-all rule to prove safety invariants cannot be bypassed.
    proj = tmp_path / "matrix"
    proj.mkdir()
    (proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "routing_rules": {
                    "rules": [
                        {
                            "id": "tier1-analysis-rule",
                            "match": {
                                "audience": "team",
                                "any_of": [
                                    {"agent_in": ["analyst", "analysis-validator"]},
                                    {"source_prefix_in": ["model-quality"]},
                                ],
                            },
                            "action": {
                                "owner": "analysis-coordinator",
                                "mode": "answer",
                                "escalate_after_attempts": 2,
                                "escalate_to": "operator-on-duty",
                            },
                        },
                        {
                            "id": "tier1-delivery-rule",
                            "match": {
                                "audience": "team",
                                "agent_in": ["coding", "tester"],
                            },
                            "action": {
                                "owner": "delivery-coordinator",
                                "mode": "answer",
                                "escalate_after_attempts": 2,
                                "escalate_to": "operator-on-duty",
                            },
                        },
                        {
                            "id": "tier2-infra-repeat",
                            "match": {
                                "audience": "team",
                                "source_prefix_in": ["provider_outage", "duty"],
                            },
                            "action": {
                                "owner": "operator-on-duty",
                                "mode": "answer",
                                "escalate_after_attempts": 2,
                                "escalate_to": "human",
                                "on_repeat": {
                                    "file_bug": True,
                                    "close_question": True,
                                },
                            },
                        },
                    ],
                    "fallback": {
                        "id": "fallback-duty",
                        "match": {},
                        "action": {
                            "owner": "operator-on-duty",
                            "mode": "answer",
                            "escalate_to": "human",
                        },
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    ql = QuestionList(proj)
    policy = resolve_routing_policy(proj, ql)

    # 3. Safety invariants: product, owner, confirmed element change, and contradiction ALWAYS
    #    route to human with never_auto=True.
    safety_cases = [
        Question(
            id="Q-prod",
            agent="coding",
            question="Should the sidebar default to collapsed?",
            category="product",
            audience="team",
        ),
        Question(
            id="Q-owner",
            agent="analyst",
            question="Approve scope reduction for milestone?",
            category="technical",
            audience="owner",
        ),
        Question(
            id="Q-confirmed",
            agent="analyst",
            question="This edit would change the confirmed requirement REQ-010.",
            category="technical",
            audience="team",
            context={"kind": "confirmed_element_change"},
        ),
        Question(
            id="Q-contradiction",
            agent="analysis-validator",
            question="Requirement REQ-012 contradicts REQ-019 on retention window.",
            category="technical",
            audience="team",
            context={"kind": "requirement_contradiction"},
        ),
    ]
    for q in safety_cases:
        dec = policy.evaluate(q)
        assert dec is not None
        assert dec.owner == "human"
        assert dec.never_auto is True
        assert policy.answer_mode_for(dec) is False

    # 4. Tier-1 ownership and first-match-wins precedence.
    analysis_q = Question(
        id="Q-ana",
        agent="analyst",
        question="Orphan element detected in model-quality check",
        category="technical",
        audience="team",
        source="model-quality:orphan_elements",
    )
    ana_dec = policy.evaluate(analysis_q)
    assert ana_dec is not None
    assert ana_dec.rule_id == "tier1-analysis-rule"
    assert ana_dec.owner == "analysis-coordinator"
    assert ana_dec.escalate_after_attempts == 2
    assert ana_dec.escalate_to == "operator-on-duty"

    delivery_q = Question(
        id="Q-del",
        agent="coding",
        question="Unit test fixture failed verification",
        category="technical",
        audience="team",
        source="PLAN-9",
    )
    del_dec = policy.evaluate(delivery_q)
    assert del_dec is not None
    assert del_dec.rule_id == "tier1-delivery-rule"
    assert del_dec.owner == "delivery-coordinator"
    assert del_dec.escalate_after_attempts == 2
    assert del_dec.escalate_to == "operator-on-duty"

    # Unmatched team question hits deterministic fallback so none is left unowned.
    unmatched_q = Question(
        id="Q-fallback",
        agent="scheduler",
        question="Unrecognized queue stall",
        category="technical",
        audience="team",
        source="custom-monitor",
    )
    fb_dec = policy.evaluate(unmatched_q)
    assert fb_dec is not None
    assert fb_dec.rule_id == "fallback-duty"
    assert fb_dec.owner == "operator-on-duty"

    # 5. Attempt-bounded escalation from Tier-1 to Tier-2 operator-on-duty (default policy).
    default_proj = tmp_path / "default_escalation"
    default_proj.mkdir()
    default_policy = resolve_routing_policy(default_proj, QuestionList(default_proj))
    escalated_q = Question(
        id="Q-esc",
        agent="coordinator",
        question="Tier-1 attempts exhausted on delivery blocker",
        category="technical",
        audience="team",
        context={
            "attempts": 2,
            "routing": {
                "owner": "delivery-coordinator",
                "escalate_after_attempts": 2,
                "escalate_to": "operator-on-duty",
            },
        },
    )
    esc_dec = default_policy.evaluate(escalated_q)
    assert esc_dec is not None
    assert esc_dec.owner == "operator-on-duty"
    assert esc_dec.escalate_to == "human"

    # 6. Repeated-incident bug filing creates auto-approved technical SRC-BUG-* and closes alert.
    storage = _FakeStorage()
    repeat_q = ql.ask(
        "ops",
        "Provider outage: primary endpoint returning 503",
        ["acknowledge"],
        source="provider_outage:primary",
        category="technical",
        audience="team",
        context={"repeat_count": 2},
    )
    repeat_dec = policy.evaluate(repeat_q)
    assert repeat_dec is not None
    assert repeat_dec.owner == "operator-on-duty"
    assert repeat_dec.on_repeat is not None and repeat_dec.on_repeat.file_bug is True
    ql.update_context(repeat_q.id, routing=repeat_dec.to_context_dict())
    reloaded_repeat = next(x for x in ql.list_open() if x.id == repeat_q.id)
    bug_id = handle_tier2_repeat_bug(ql, reloaded_repeat, storage)
    assert bug_id == "SRC-BUG-001"
    assert len(storage.calls) == 1
    assert storage.calls[0]["element"].attributes["owner_approved"] is True
    assert storage.calls[0]["element"].attributes["category"] == "technical"
    assert all(x.id != repeat_q.id for x in ql.list_open())


@verifies("COM-3138")
def test_question_context_records_routing_and_escalation_history(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)

    ql = QuestionList(tmp_path)
    q = ql.ask(
        "analyst",
        "Continuous validation found orphan element COM-999",
        ["fix", "ignore"],
        source="continuous-validation:orphan",
        category="technical",
        audience="team",
        context={"element_id": "COM-999", "custom_note": "keep-me"},
    )

    # Initial routing records rule_id, owner, and empty escalation_history without overwriting unrelated keys.
    updated_1 = record_question_routing_context(
        ql,
        q.id,
        rule_id="tier1-analysis-workers",
        owner="analysis-coordinator",
    )
    assert updated_1 is not None
    assert updated_1.context["element_id"] == "COM-999"
    assert updated_1.context["custom_note"] == "keep-me"
    assert updated_1.context["rule_id"] == "tier1-analysis-workers"
    assert updated_1.context["owner"] == "analysis-coordinator"
    assert updated_1.context["escalation_history"] == []
    assert updated_1.context["routing"]["rule_id"] == "tier1-analysis-workers"
    assert updated_1.context["routing"]["owner"] == "analysis-coordinator"
    assert updated_1.context["routing"]["escalation_history"] == []

    # Tier-1 -> Tier-2 handoff updates owner and appends first escalation history entry.
    updated_2 = record_question_routing_context(
        ql,
        q.id,
        rule_id="tier2-duty-unresolved-tier1-escalation",
        owner="operator-on-duty",
        escalation_entry={
            "from_owner": "analysis-coordinator",
            "to_owner": "operator-on-duty",
            "reason": "attempts_exhausted",
        },
    )
    assert updated_2 is not None
    assert updated_2.context["element_id"] == "COM-999"
    assert updated_2.context["owner"] == "operator-on-duty"
    assert updated_2.context["rule_id"] == "tier2-duty-unresolved-tier1-escalation"
    history_2 = updated_2.context["escalation_history"]
    assert len(history_2) == 1
    assert history_2[0]["from_owner"] == "analysis-coordinator"
    assert history_2[0]["to_owner"] == "operator-on-duty"
    assert history_2[0]["reason"] == "attempts_exhausted"
    assert history_2[0]["rule_id"] == "tier2-duty-unresolved-tier1-escalation"
    assert "at" in history_2[0]

    # Tier-2 -> Tier-3 handoff appends a second ordered entry and preserves the first.
    updated_3 = record_question_routing_context(
        ql,
        q.id,
        rule_id="tier3-human-owner-invariant",
        owner="human",
        escalation_entry={
            "from_owner": "operator-on-duty",
            "to_owner": "human",
            "reason": "tier3_human_invariant",
        },
    )
    assert updated_3 is not None
    assert updated_3.context["owner"] == "human"
    assert updated_3.context["routing"]["owner"] == "human"
    history_3 = updated_3.context["escalation_history"]
    assert len(history_3) == 2
    assert [e["to_owner"] for e in history_3] == ["operator-on-duty", "human"]
    assert updated_3.context["routing"]["escalation_history"] == history_3
    assert updated_3.context["custom_note"] == "keep-me"

    # Unknown question returns None cleanly.
    assert (
        record_question_routing_context(
            ql,
            "Q-nonexistent",
            rule_id="r1",
            owner="operator-on-duty",
        )
        is None
    )


@verifies("COM-3139")
def test_question_routed_and_escalated_journal_events(tmp_path: Path, monkeypatch):
    # 1. Direct emission of question/routed and question/escalated events writes structured journal records.
    emit_question_routing_event(
        tmp_path,
        kind=QUESTION_ROUTED_KIND,
        question_id="Q-100",
        rule_id="tier1-delivery-workers",
        owner="delivery-coordinator",
    )
    emit_question_routing_event(
        tmp_path,
        kind=QUESTION_ESCALATED_KIND,
        question_id="Q-100",
        rule_id="tier2-duty-unresolved-tier1-escalation",
        owner="operator-on-duty",
        from_owner="delivery-coordinator",
        reason="attempts_exhausted",
    )
    emit_question_routing_event(
        tmp_path,
        kind=QUESTION_ESCALATED_KIND,
        question_id="Q-101",
        rule_id="tier2-duty-runtime-infra",
        owner="operator-on-duty",
        from_owner="operator-on-duty",
        reason="on_repeat_file_bug",
        bug_id="SRC-BUG-042",
    )

    with pytest.raises(ValueError, match="unsupported question routing event kind"):
        emit_question_routing_event(
            tmp_path,
            kind="question/unknown",
            question_id="Q-100",
            rule_id="r1",
            owner="human",
        )

    direct_events = list(
        JournalReader(tmp_path).iter_events(
            kinds=[QUESTION_ROUTED_KIND, QUESTION_ESCALATED_KIND]
        )
    )
    assert len(direct_events) == 3
    assert direct_events[0].kind == QUESTION_ROUTED_KIND
    assert {
        "question_id": "Q-100",
        "rule_id": "tier1-delivery-workers",
        "owner": "delivery-coordinator",
    }.items() <= direct_events[0].payload.items()
    assert direct_events[1].kind == QUESTION_ESCALATED_KIND
    assert {
        "question_id": "Q-100",
        "rule_id": "tier2-duty-unresolved-tier1-escalation",
        "owner": "operator-on-duty",
        "from_owner": "delivery-coordinator",
        "reason": "attempts_exhausted",
    }.items() <= direct_events[1].payload.items()
    assert direct_events[2].kind == QUESTION_ESCALATED_KIND
    assert {
        "question_id": "Q-101",
        "rule_id": "tier2-duty-runtime-infra",
        "owner": "operator-on-duty",
        "from_owner": "operator-on-duty",
        "reason": "on_repeat_file_bug",
        "bug_id": "SRC-BUG-042",
    }.items() <= direct_events[2].payload.items()

    # 2. Integrated run_duty_proposals flow:
    #    - initial routing emits question/routed
    #    - repeated pass with same owner emits no duplicate event
    #    - Tier-1 -> Tier-2 -> Tier-3 handoff emits question/escalated
    #    - on_repeat.file_bug emits question/escalated with filed bug_id
    ql = QuestionList(tmp_path)
    fake_storage = _FakeStorage()
    monkeypatch.setattr(
        "src.storage.filesystem.shared_storage", lambda *_a, **_k: fake_storage
    )

    q_tier1 = ql.ask(
        "analyst",
        "Continuous validation found orphan element",
        ["fix", "ignore"],
        source="continuous-validation:orphan",
        category="technical",
        audience="team",
    )
    operator_on_duty.run_duty_proposals(ql)
    # Second pass with unchanged owner must not duplicate question/routed.
    operator_on_duty.run_duty_proposals(ql)

    # Escalate q_tier1 to Tier 2 (unresolved Tier-1 escalation).
    ql.update_context(
        q_tier1.id,
        escalated_from="analysis-coordinator",
        escalation_reason="attempts_exhausted",
    )
    operator_on_duty.run_duty_proposals(ql)

    # Escalate q_tier1 further to Tier 3 human owner invariant.
    ql.update_context(
        q_tier1.id,
        kind="confirmed_element_change",
        escalation_reason="confirmed_element_conflict",
    )
    operator_on_duty.run_duty_proposals(ql)

    # Trigger Tier 2 on_repeat bug filing.
    q_repeat = ql.ask(
        "ops",
        "Provider outage: primary endpoint returning 503",
        ["acknowledge"],
        source="provider_outage:primary",
        category="technical",
        audience="team",
        context={"repeat_count": 2},
    )
    operator_on_duty.run_duty_proposals(ql)

    flow_events = list(
        JournalReader(tmp_path).iter_events(
            kinds=[QUESTION_ROUTED_KIND, QUESTION_ESCALATED_KIND]
        )
    )
    routed_q1 = [
        e
        for e in flow_events
        if e.kind == QUESTION_ROUTED_KIND and e.payload["question_id"] == q_tier1.id
    ]
    assert len(routed_q1) == 1
    assert routed_q1[0].payload["owner"] == "analysis-coordinator"
    assert routed_q1[0].payload["rule_id"] == "tier1-analysis-workers"

    escalated_q1 = [
        e
        for e in flow_events
        if e.kind == QUESTION_ESCALATED_KIND and e.payload["question_id"] == q_tier1.id
    ]
    assert len(escalated_q1) == 2
    assert escalated_q1[0].payload["from_owner"] == "analysis-coordinator"
    assert escalated_q1[0].payload["owner"] == "operator-on-duty"
    assert escalated_q1[0].payload["reason"] == "attempts_exhausted"
    assert escalated_q1[1].payload["from_owner"] == "operator-on-duty"
    assert escalated_q1[1].payload["owner"] == "human"
    assert escalated_q1[1].payload["reason"] == "confirmed_element_conflict"

    repeat_bug_events = [
        e
        for e in flow_events
        if e.kind == QUESTION_ESCALATED_KIND
        and e.payload["question_id"] == q_repeat.id
        and e.payload.get("bug_id") == "SRC-BUG-001"
    ]
    assert len(repeat_bug_events) == 1
    assert repeat_bug_events[0].payload["reason"] == "on_repeat_file_bug"
    assert repeat_bug_events[0].payload["owner"] == "operator-on-duty"
