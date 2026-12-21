"""Deterministic unit tests for org-governance journal audit events."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.agents.org_governance_audit import (
    GUARDRAIL_DENIED_KIND,
    ORG_GOVERNANCE_EVENT_KINDS,
    ORG_POST_ASSIGNED_KIND,
    emit_org_governance_event,
)
from src.agents.question_routing_policy import (
    QUESTION_ESCALATED_KIND,
    QUESTION_ROUTED_KIND,
)
from src.journal.reader import JournalReader
from src.tracing import verifies


@verifies("COM-3142")
def test_org_governance_audit_events(tmp_path: Path) -> None:
    """Verify all four org-governance audit event kinds and structured payload fields."""
    assert (
        frozenset(
            {
                ORG_POST_ASSIGNED_KIND,
                GUARDRAIL_DENIED_KIND,
                QUESTION_ROUTED_KIND,
                QUESTION_ESCALATED_KIND,
            }
        )
        == ORG_GOVERNANCE_EVENT_KINDS
    )
    assert ORG_POST_ASSIGNED_KIND == "org/post-assigned"
    assert GUARDRAIL_DENIED_KIND == "guardrail/denied"

    emit_org_governance_event(
        tmp_path,
        kind=ORG_POST_ASSIGNED_KIND,
        chain_id="chain-001",
        post_id="post-delivery-lead",
        rule_id="assign-delivery-lead",
        escalation_level=0,
        interrupting=False,
        extra={"assignee": "delivery-coordinator"},
    )
    emit_org_governance_event(
        tmp_path,
        kind=GUARDRAIL_DENIED_KIND,
        chain_id="chain-001",
        post_id="post-delivery-lead",
        rule_id="forbid-direct-prod-write",
        escalation_level=1,
        interrupting=True,
        extra={"reason": "cedar_forbid_precedence"},
    )
    emit_org_governance_event(
        tmp_path,
        kind=QUESTION_ROUTED_KIND,
        chain_id="chain-002",
        post_id="post-on-duty",
        rule_id="route-runtime-infra",
        escalation_level=1,
        interrupting=False,
        extra={"question_id": "Q-201"},
    )
    emit_org_governance_event(
        tmp_path,
        kind=QUESTION_ESCALATED_KIND,
        chain_id="chain-002",
        post_id="post-human-owner",
        rule_id="escalate-tier3-human",
        escalation_level=3,
        interrupting=True,
        extra={"question_id": "Q-201", "bug_id": "SRC-BUG-099"},
    )

    # Defaults for optional fields still emit all five structured keys.
    emit_org_governance_event(
        tmp_path,
        kind=ORG_POST_ASSIGNED_KIND,
        chain_id="chain-defaults",
    )

    # Extra cannot clobber canonical structured fields.
    extra_input = {"chain_id": "spoofed", "interrupting": True, "note": "preserved"}
    emit_org_governance_event(
        tmp_path,
        kind=QUESTION_ROUTED_KIND,
        chain_id="chain-canonical",
        post_id="post-1",
        rule_id="rule-1",
        escalation_level=2,
        interrupting=False,
        extra=extra_input,
    )
    assert extra_input == {
        "chain_id": "spoofed",
        "interrupting": True,
        "note": "preserved",
    }

    with pytest.raises(ValueError, match="unsupported org governance event kind"):
        emit_org_governance_event(
            tmp_path,
            kind="org/unknown",
            chain_id="chain-bad",
        )

    with pytest.raises(ValueError, match="chain_id"):
        emit_org_governance_event(
            tmp_path,
            kind=ORG_POST_ASSIGNED_KIND,
            chain_id="   ",
        )

    events = list(
        JournalReader(tmp_path).iter_events(
            kinds=[
                ORG_POST_ASSIGNED_KIND,
                GUARDRAIL_DENIED_KIND,
                QUESTION_ROUTED_KIND,
                QUESTION_ESCALATED_KIND,
            ]
        )
    )
    assert len(events) == 6

    assert events[0].kind == ORG_POST_ASSIGNED_KIND
    assert {
        "chain_id": "chain-001",
        "post_id": "post-delivery-lead",
        "rule_id": "assign-delivery-lead",
        "escalation_level": 0,
        "interrupting": False,
        "assignee": "delivery-coordinator",
    }.items() <= events[0].payload.items()

    assert events[1].kind == GUARDRAIL_DENIED_KIND
    assert {
        "chain_id": "chain-001",
        "post_id": "post-delivery-lead",
        "rule_id": "forbid-direct-prod-write",
        "escalation_level": 1,
        "interrupting": True,
        "reason": "cedar_forbid_precedence",
    }.items() <= events[1].payload.items()

    assert events[2].kind == QUESTION_ROUTED_KIND
    assert {
        "chain_id": "chain-002",
        "post_id": "post-on-duty",
        "rule_id": "route-runtime-infra",
        "escalation_level": 1,
        "interrupting": False,
        "question_id": "Q-201",
    }.items() <= events[2].payload.items()

    assert events[3].kind == QUESTION_ESCALATED_KIND
    assert {
        "chain_id": "chain-002",
        "post_id": "post-human-owner",
        "rule_id": "escalate-tier3-human",
        "escalation_level": 3,
        "interrupting": True,
        "question_id": "Q-201",
        "bug_id": "SRC-BUG-099",
    }.items() <= events[3].payload.items()
    assert "SRC-BUG-099" in events[3].elements

    assert events[4].kind == ORG_POST_ASSIGNED_KIND
    assert {
        "chain_id": "chain-defaults",
        "post_id": None,
        "rule_id": None,
        "escalation_level": None,
        "interrupting": False,
    }.items() <= events[4].payload.items()

    assert events[5].kind == QUESTION_ROUTED_KIND
    assert {
        "chain_id": "chain-canonical",
        "post_id": "post-1",
        "rule_id": "rule-1",
        "escalation_level": 2,
        "interrupting": False,
        "note": "preserved",
    }.items() <= events[5].payload.items()
