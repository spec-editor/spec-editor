"""Structured journal audit events for org-governance routing and guardrails.

Provides :func:`emit_org_governance_event` built on :func:`src.tracing.emit_op_event`
and aligned with :func:`src.agents.question_routing_policy.emit_question_routing_event`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.agents.question_routing_policy import (
    QUESTION_ESCALATED_KIND,
    QUESTION_ROUTED_KIND,
)
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-3142")

__all__ = [
    "GUARDRAIL_DENIED_KIND",
    "ORG_GOVERNANCE_EVENT_KINDS",
    "ORG_POST_ASSIGNED_KIND",
    "QUESTION_ESCALATED_KIND",
    "QUESTION_ROUTED_KIND",
    "emit_org_governance_event",
]

ORG_POST_ASSIGNED_KIND = "org/post-assigned"
GUARDRAIL_DENIED_KIND = "guardrail/denied"

ORG_GOVERNANCE_EVENT_KINDS: frozenset[str] = frozenset(
    {
        ORG_POST_ASSIGNED_KIND,
        GUARDRAIL_DENIED_KIND,
        QUESTION_ROUTED_KIND,
        QUESTION_ESCALATED_KIND,
    }
)


@implements("COM-3142")
def emit_org_governance_event(
    project_path: Path,
    *,
    kind: str,
    chain_id: str,
    post_id: str | None = None,
    rule_id: str | None = None,
    escalation_level: int | None = None,
    interrupting: bool = False,
    extra: dict[str, Any] | None = None,
) -> None:
    """Emit a structured org-governance audit event to the project journal."""
    if kind not in ORG_GOVERNANCE_EVENT_KINDS:
        raise ValueError(
            f"unsupported org governance event kind {kind!r}; "
            f"expected one of {sorted(ORG_GOVERNANCE_EVENT_KINDS)}"
        )
    if not isinstance(chain_id, str) or not chain_id.strip():
        raise ValueError("chain_id must be a non-empty string")

    payload: dict[str, Any] = dict(extra) if extra else {}
    payload.update(
        {
            "chain_id": chain_id,
            "post_id": post_id,
            "rule_id": rule_id,
            "escalation_level": escalation_level,
            "interrupting": bool(interrupting),
        }
    )

    elements: list[str] = []
    if extra and isinstance(extra.get("bug_id"), str) and extra["bug_id"]:
        elements.append(extra["bug_id"])

    level = "warn" if kind == GUARDRAIL_DENIED_KIND else "info"
    outcome = "denied" if kind == GUARDRAIL_DENIED_KIND else "ok"

    emit_op_event(
        kind,
        level,
        kind,
        payload,
        project_path=Path(project_path),
        elements=elements,
        element_id="COM-3142",
        operation=kind,
        delivery=True,
        outcome=outcome,
    )
