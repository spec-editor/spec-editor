"""Unified question-routing policy resolution, context recording, and journal events.

Provides:
- :func:`resolve_routing_policy` (COM-3137): single policy source of truth unifying
  declarative ``routing_rules`` in ``local.yaml`` with legacy ``duty.apply_classes``
  fallback when ``routing_rules`` is omitted, preventing silent conflicts with
  ``duty_classes.json``.
- :func:`record_question_routing_context` (COM-3138): persists matched ``rule_id``,
  assigned ``owner``, and ordered ``escalation_history`` onto ``question.context``
  via :meth:`QuestionList.update_context` without clobbering unrelated keys.
- :func:`emit_question_routing_event` (COM-3139): emits structured ``question/routed``
  and ``question/escalated`` journal events for initial routing, tier handoffs,
  and ``on_repeat`` bug filing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from src.agents.duty_runtime import ACTION_CLASSES
from src.agents.question_routing import (
    RoutingDecision,
    _is_unresolved_tier1_escalation,
    enforce_tier3_human_invariant,
    route_tier1_analysis_questions,
    route_tier1_delivery_questions,
    route_tier2_duty_questions,
)
from src.agents.question_routing_dsl import (
    MatchPredicate,
    RoutingRulesConfig,
    evaluate_routing_rules,
)
from src.agents.questions import Question, QuestionList
from src.config.layered_settings import load_settings
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-3137", "COM-3138", "COM-3139", "COM-3141", "COM-3266")

__all__ = [
    "QUESTION_ESCALATED_KIND",
    "QUESTION_ROUTED_KIND",
    "ROUTING_EVENT_KINDS",
    "RoutingPolicy",
    "emit_question_routing_event",
    "record_question_routing_context",
    "resolve_routing_policy",
]

QUESTION_ROUTED_KIND = "question/routed"
QUESTION_ESCALATED_KIND = "question/escalated"
ROUTING_EVENT_KINDS: frozenset[str] = frozenset(
    {QUESTION_ROUTED_KIND, QUESTION_ESCALATED_KIND}
)

_OWNER_ONLY_CLASSES: frozenset[str] = frozenset({"confirmed_element_change"})


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _extract_predicate_classes(predicate: MatchPredicate) -> list[str]:
    """Collect explicit class names referenced by ``predicate``."""
    classes: list[str] = []
    if predicate.class_in:
        classes.extend(predicate.class_in)
    if predicate.any_of:
        for sub in predicate.any_of:
            classes.extend(_extract_predicate_classes(sub))
    return classes


def _apply_classes_from_routing_rules(config: RoutingRulesConfig) -> dict[str, bool]:
    """Derive per-class auto-answer switches from declarative ``routing_rules`` (first-match-wins)."""
    derived: dict[str, bool] = {}
    for rule in config.rules:
        allow_auto = rule.action.mode == "answer" and not rule.action.never_auto
        for cls in _extract_predicate_classes(rule.match):
            key = cls.strip()
            if not key or key in _OWNER_ONLY_CLASSES or key in derived:
                continue
            derived[key] = allow_auto
    return derived


def _read_duty_classes_json(project_path: Path) -> dict[str, bool]:
    """Read ``duty_classes.json`` if present, filtering owner-only classes and non-bools."""
    path = project_path / "duty_classes.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): v
        for k, v in raw.items()
        if isinstance(v, bool) and str(k) not in _OWNER_ONLY_CLASSES
    }


@implements("COM-3266")
def _validate_legacy_apply_classes(raw_duty: Any) -> dict[str, bool]:
    """Validate legacy ``duty.apply_classes`` mapping from ``local.yaml``."""
    if raw_duty is None:
        return {}
    if not isinstance(raw_duty, dict):
        raise ValueError("duty policy must be a mapping")
    enabled = raw_duty.get("apply_classes", {})
    if enabled is None:
        return {}
    if not isinstance(enabled, dict) or any(
        k not in ACTION_CLASSES or type(v) is not bool for k, v in enabled.items()
    ):
        raise ValueError("duty.apply_classes must map named action classes to booleans")
    return {k: v for k, v in enabled.items() if k not in _OWNER_ONLY_CLASSES}


@implements("COM-3137", "COM-3141")
@dataclass(frozen=True)
class RoutingPolicy:
    """Resolved question-routing and auto-answer policy for a project."""

    source: Literal["org_governance", "routing_rules", "legacy"]
    routing_rules: RoutingRulesConfig | None
    apply_classes: dict[str, bool] = field(default_factory=dict)
    conflicts: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def evaluate(
        self,
        question: Question,
        *,
        skip_tier3: bool = False,
    ) -> RoutingDecision | None:
        """Resolve the routing decision for ``question`` under this policy.

        Tier 3 human-owner safety invariants (``never_auto=True``) are always
        enforced first unless ``skip_tier3`` is explicitly set (e.g. owner-approved intake).
        """
        if not skip_tier3:
            tier3 = enforce_tier3_human_invariant(question)
            if tier3 is not None:
                return tier3
        if self.routing_rules is not None:
            return evaluate_routing_rules(question, self.routing_rules)
        if _is_unresolved_tier1_escalation(question):
            tier2 = route_tier2_duty_questions(question)
            if tier2 is not None:
                return tier2
        return (
            route_tier1_analysis_questions(question)
            or route_tier1_delivery_questions(question)
            or route_tier2_duty_questions(question)
        )

    def class_enabled(self, cls: str) -> bool | None:
        """Return the resolved auto-answer switch for ``cls`` (or ``None`` if unset)."""
        if cls in _OWNER_ONLY_CLASSES:
            return False
        return self.apply_classes.get(cls)

    def answer_mode_for(
        self,
        decision: RoutingDecision | None,
        *,
        default_answer_mode: bool = True,
    ) -> bool:
        """Resolve whether auto-answering is enabled for ``decision``."""
        if decision is not None and decision.never_auto:
            return False
        if self.source in ("org_governance", "routing_rules") and decision is not None:
            return decision.mode == "answer"
        return default_answer_mode


def _resolve_base_routing_policy(project: Path, settings: Any) -> RoutingPolicy:
    """Resolve ``COM-3137`` policy from ``routing_rules`` or legacy ``duty.apply_classes``."""
    raw_rules = settings.get("routing_rules")
    json_classes = _read_duty_classes_json(project)
    raw_duty = settings.get("duty")

    if isinstance(raw_rules, RoutingRulesConfig):
        derived = _apply_classes_from_routing_rules(raw_rules)
        conflicts: list[dict[str, Any]] = []
        legacy_raw = (
            raw_duty.get("apply_classes", {})
            if isinstance(raw_duty, dict)
            and isinstance(raw_duty.get("apply_classes"), dict)
            else {}
        )
        for cls, val in legacy_raw.items():
            if isinstance(val, bool) and cls in derived and derived[cls] != val:
                conflicts.append(
                    {
                        "class": cls,
                        "source": "duty.apply_classes",
                        "ignored_value": val,
                        "resolved_value": derived[cls],
                    }
                )
        for cls, val in json_classes.items():
            if cls in derived and derived[cls] != val:
                conflicts.append(
                    {
                        "class": cls,
                        "source": "duty_classes.json",
                        "ignored_value": val,
                        "resolved_value": derived[cls],
                    }
                )
        return RoutingPolicy(
            source="routing_rules",
            routing_rules=raw_rules,
            apply_classes=derived,
            conflicts=tuple(conflicts),
        )

    legacy_apply = _validate_legacy_apply_classes(raw_duty)
    merged: dict[str, bool] = dict(json_classes)
    conflicts = []
    for cls, val in legacy_apply.items():
        if cls in merged and merged[cls] != val:
            conflicts.append(
                {
                    "class": cls,
                    "source": "duty_classes.json",
                    "ignored_value": merged[cls],
                    "resolved_value": val,
                }
            )
        merged[cls] = val
    return RoutingPolicy(
        source="legacy",
        routing_rules=None,
        apply_classes=merged,
        conflicts=tuple(conflicts),
    )


@implements("COM-3137", "COM-3141")
def resolve_routing_policy(
    project_path: Path,
    ql: QuestionList | None = None,
) -> RoutingPolicy:
    """Resolve the unified question-routing and auto-answer policy for ``project_path``.

    - When ``org_governance`` is configured in ``local.yaml``, mounts
      ``org_governance.routing`` cleanly via
      :func:`src.agents.org_governance_policy.mount_org_governance_routing`
      alongside legacy ``routing_rules`` and ``duty.apply_classes``.
    - When ``routing_rules`` is configured in ``local.yaml`` (loaded via
      :func:`src.config.layered_settings.load_settings`), it is the single source of
      truth for routing ownership and auto-answer switches; legacy ``duty.apply_classes``
      and ``duty_classes.json`` never silently override it.
    - When ``routing_rules`` is omitted, legacy ``duty.apply_classes`` loads for
      backward compatibility and takes precedence over ``duty_classes.json`` with any
      disagreements recorded explicitly in :attr:`RoutingPolicy.conflicts`.
    """
    project = Path(project_path)
    settings = load_settings(project)
    if settings.get("org_governance") is not None:
        from src.extensions.symbols import plugin_symbol

        try:
            mount = plugin_symbol(
                "governance.org_governance_policy",
                "mount_org_governance_routing",
            )
        except Exception:
            mount = None
        if mount is not None:
            return mount(project, ql)
    return _resolve_base_routing_policy(project, settings)


@implements("COM-3138")
def record_question_routing_context(
    ql: QuestionList,
    question_id: str,
    *,
    rule_id: str,
    owner: str,
    escalation_entry: dict[str, Any] | None = None,
) -> Question | None:
    """Persist ``rule_id``, assigned ``owner``, and ``escalation_history`` on ``question.context``.

    Uses :meth:`QuestionList.update_context` so unrelated context keys are preserved.
    Subsequent tier handoffs update the assigned owner and append a structured entry
    to ``escalation_history``.
    """
    existing = ql._store.get(question_id)
    if existing is None:
        return None
    existing_ctx = existing.get("context") or {}
    raw_routing = existing_ctx.get("routing")
    existing_routing = dict(raw_routing) if isinstance(raw_routing, dict) else {}
    raw_history = existing_routing.get("escalation_history")
    if not isinstance(raw_history, list):
        raw_history = existing_ctx.get("escalation_history")
    history: list[dict[str, Any]] = (
        [dict(item) for item in raw_history if isinstance(item, dict)]
        if isinstance(raw_history, list)
        else []
    )
    if escalation_entry is not None:
        entry = dict(escalation_entry)
        entry.setdefault("rule_id", rule_id)
        if "to_owner" not in entry and "owner" not in entry:
            entry["to_owner"] = owner
        entry.setdefault("at", _now_iso())
        history.append(entry)

    routing_payload: dict[str, Any] = {
        **existing_routing,
        "rule_id": rule_id,
        "owner": owner,
        "escalation_history": history,
    }
    return ql.update_context(
        question_id,
        routing=routing_payload,
        rule_id=rule_id,
        owner=owner,
        escalation_history=history,
    )


@implements("COM-3139")
def emit_question_routing_event(
    project_path: Path,
    *,
    kind: str,
    question_id: str,
    rule_id: str,
    owner: str,
    from_owner: str | None = None,
    reason: str | None = None,
    bug_id: str | None = None,
) -> None:
    """Emit a structured ``question/routed`` or ``question/escalated`` journal event."""
    if kind not in ROUTING_EVENT_KINDS:
        raise ValueError(
            f"unsupported question routing event kind {kind!r}; expected one of {sorted(ROUTING_EVENT_KINDS)}"
        )
    payload: dict[str, Any] = {
        "question_id": question_id,
        "rule_id": rule_id,
        "owner": owner,
    }
    if from_owner is not None:
        payload["from_owner"] = from_owner
    if reason is not None:
        payload["reason"] = reason
    if bug_id is not None:
        payload["bug_id"] = bug_id
    emit_op_event(
        kind,
        "info",
        kind,
        payload,
        project_path=project_path,
        elements=[bug_id] if bug_id else [],
        element_id="COM-3139",
        operation=kind,
        delivery=True,
        outcome="ok",
    )
