"""Declarative YAML routing DSL schema, Pydantic validator, and first-match-wins evaluator.

Provides strict Pydantic models (:class:`MatchPredicate`, :class:`RoutingRule`,
:class:`RoutingRulesConfig`), startup/load validation (:func:`load_routing_rules`),
and top-to-bottom first-match-wins evaluation (:func:`evaluate_routing_rules`)
with a deterministic fallback rule so no ``audience="team"`` question is left unowned.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator

from src.agents.question_routing import (
    OnRepeatAction,
    RoutingAction,
    RoutingDecision,
    RoutingMode,
    RoutingOwner,
)
from src.agents.questions import Question
from src.tracing import implements, implements_module

implements_module("COM-3131")

__all__ = [
    "DEFAULT_FALLBACK_RULE_ID",
    "MatchPredicate",
    "OnRepeatAction",
    "RoutingAction",
    "RoutingDecision",
    "RoutingMode",
    "RoutingOwner",
    "RoutingRule",
    "RoutingRulesConfig",
    "default_fallback_rule",
    "evaluate_routing_rules",
    "load_routing_rules",
]

DEFAULT_FALLBACK_RULE_ID = "fallback-operator-on-duty"


def _normalize_agent_name(value: str) -> str:
    low = (value or "").strip().lower()
    if low.startswith("agent:"):
        low = low[len("agent:") :]
    return low


@implements("COM-3131")
class MatchPredicate(BaseModel):
    """Strict typed match predicate with no arbitrary expressions."""

    model_config = ConfigDict(extra="forbid")

    audience: Literal["team", "owner"] | None = None
    agent_in: list[StrictStr] | None = None
    source_prefix_in: list[StrictStr] | None = None
    category: Literal["technical", "product"] | None = None
    kind: StrictStr | None = None
    kind_in: list[StrictStr] | None = None
    tags_any: list[StrictStr] | None = None
    class_in: list[StrictStr] | None = None
    any_of: Sequence[MatchPredicate] | None = None

    def matches(self, question: Question) -> bool:
        """Return ``True`` when every populated predicate matches ``question``."""
        ctx = question.context or {}
        if self.audience is not None:
            if getattr(question, "audience", "team") != self.audience:
                return False
        if self.category is not None:
            if (question.category or "").strip().lower() != self.category:
                return False
        if self.agent_in is not None:
            allowed_agents = {_normalize_agent_name(a) for a in self.agent_in}
            candidates = {
                _normalize_agent_name(question.agent),
                _normalize_agent_name(str(ctx.get("agent") or "")),
                _normalize_agent_name(str(ctx.get("role") or "")),
            }
            candidates.discard("")
            if not (candidates & allowed_agents):
                return False
        if self.source_prefix_in is not None:
            source_low = (question.source or "").strip().lower()
            if not any(
                source_low.startswith(prefix.lower())
                for prefix in self.source_prefix_in
            ):
                return False
        if self.kind is not None:
            q_kind = str(ctx.get("kind") or "").strip().lower()
            if q_kind != self.kind.strip().lower():
                return False
        if self.kind_in is not None:
            q_kind = str(ctx.get("kind") or "").strip().lower()
            allowed_kinds = {k.strip().lower() for k in self.kind_in}
            if q_kind not in allowed_kinds:
                return False
        if self.tags_any is not None:
            q_tags = {
                str(t).strip().lower()
                for t in (
                    list(ctx.get("routing_tags") or []) + list(ctx.get("tags") or [])
                )
                if str(t).strip()
            }
            wanted_tags = {t.strip().lower() for t in self.tags_any if t.strip()}
            if not (q_tags & wanted_tags):
                return False
        if self.class_in is not None:
            q_cls = (
                str(ctx.get("class") or ctx.get("escalation_class") or "")
                .strip()
                .lower()
            )
            allowed_classes = {c.strip().lower() for c in self.class_in}
            if q_cls not in allowed_classes:
                return False
        if self.any_of is not None:
            if not any(sub.matches(question) for sub in self.any_of):
                return False
        return True


MatchPredicate.model_rebuild()


@implements("COM-3131")
class RoutingRule(BaseModel):
    """A single named declarative question-routing rule."""

    model_config = ConfigDict(extra="forbid")

    id: StrictStr = Field(min_length=1)
    match: MatchPredicate = Field(default_factory=MatchPredicate)
    action: RoutingAction


@implements("COM-3131")
def default_fallback_rule() -> RoutingRule:
    """Deterministic fallback rule ensuring no team question is left unowned."""
    return RoutingRule(
        id=DEFAULT_FALLBACK_RULE_ID,
        match=MatchPredicate(),
        action=RoutingAction(
            owner="operator-on-duty",
            mode="answer",
            escalate_after_attempts=None,
            escalate_to="human",
            never_auto=False,
        ),
    )


@implements("COM-3131")
class RoutingRulesConfig(BaseModel):
    """Top-level declarative YAML routing configuration with a deterministic fallback."""

    model_config = ConfigDict(extra="forbid")

    rules: list[RoutingRule] = Field(default_factory=list)
    fallback: RoutingRule = Field(default_factory=default_fallback_rule)

    @model_validator(mode="after")
    def _validate_unique_rule_ids(self) -> RoutingRulesConfig:
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"duplicate routing rule id: {rule.id!r}")
            seen.add(rule.id)
        if self.fallback.id in seen:
            raise ValueError(
                f"fallback rule id {self.fallback.id!r} collides with a routing rule id"
            )
        return self


@implements("COM-3131")
def load_routing_rules(raw: Any) -> RoutingRulesConfig:
    """Validate declarative routing rules (YAML string, mapping, or rule list) via Pydantic."""
    if isinstance(raw, RoutingRulesConfig):
        return raw
    data = yaml.safe_load(raw) if isinstance(raw, str) else raw
    if isinstance(data, list):
        data = {"rules": data}
    return RoutingRulesConfig.model_validate(data)


def _decision_from_rule(rule: RoutingRule) -> RoutingDecision:
    action = rule.action
    return RoutingDecision(
        rule_id=rule.id,
        owner=action.owner,
        mode=action.mode,
        escalate_after_attempts=action.escalate_after_attempts,
        escalate_to=action.escalate_to,
        on_repeat=action.on_repeat,
        never_auto=action.never_auto,
    )


@implements("COM-3131")
def evaluate_routing_rules(
    question: Question,
    config: RoutingRulesConfig,
) -> RoutingDecision:
    """Evaluate ``config.rules`` top-to-bottom (first match wins) with deterministic fallback."""
    for rule in config.rules:
        if rule.match.matches(question):
            return _decision_from_rule(rule)
    return _decision_from_rule(config.fallback)
