"""Declarative YAML routing DSL predicates and typed rule actions."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from src.agents.operator_on_duty import (
    FIXED_CLASSES,
    classify_escalation,
    reclassify_other_subtype,
)
from src.agents.questions import Question
from src.tracing import implements, implements_module

implements_module("COM-3126", "COM-3127")

VALID_ESCALATION_CLASSES: frozenset[str] = frozenset(FIXED_CLASSES)

RoutingOwner = Literal[
    "analysis-coordinator",
    "delivery-coordinator",
    "operator-on-duty",
    "human",
]

RoutingMode = Literal[
    "answer",
    "propose",
    "escalate_owner",
]


@implements("COM-3126")
class RoutingPredicate(BaseModel):
    """Declarative match predicate for a routing rule."""

    model_config = ConfigDict(extra="forbid")

    class_in: list[StrictStr] | None = None
    any_of: list[RoutingPredicate] | None = None

    @field_validator("class_in")
    @classmethod
    def _validate_class_in(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value:
            raise ValueError(
                "class_in must be a non-empty list of escalation class or subtype names"
            )
        unknown = sorted(
            {item for item in value if item not in VALID_ESCALATION_CLASSES}
        )
        if unknown:
            raise ValueError(
                f"Unknown escalation class or subtype in class_in: {', '.join(unknown)}"
            )
        return value

    @field_validator("any_of")
    @classmethod
    def _validate_any_of(
        cls, value: list[RoutingPredicate] | None
    ) -> list[RoutingPredicate] | None:
        if value is None:
            return None
        if not value:
            raise ValueError(
                "any_of must be a non-empty list of nested predicate objects"
            )
        return value

    @model_validator(mode="after")
    def _validate_non_empty(self) -> RoutingPredicate:
        if self.class_in is None and self.any_of is None:
            raise ValueError("Predicate must specify at least one of: class_in, any_of")
        return self


RoutingPredicate.model_rebuild()


def _resolve_question_classes(question: Question) -> set[str]:
    """Resolve escalation class and subtype names for ``question``."""
    resolved: set[str] = set()
    escalation_class = classify_escalation(question)
    if escalation_class is not None:
        resolved.add(escalation_class)
    subtype = reclassify_other_subtype(question)
    if subtype is not None:
        resolved.add(subtype)
    if not resolved:
        resolved.add("other")
    return resolved


@implements("COM-3126")
def match_routing_predicates(predicate: RoutingPredicate, question: Question) -> bool:
    """Evaluate a declarative routing predicate against ``question``."""
    if not isinstance(predicate, RoutingPredicate):
        predicate = RoutingPredicate.model_validate(predicate)

    if predicate.class_in is not None:
        resolved = _resolve_question_classes(question)
        if not resolved.intersection(predicate.class_in):
            return False

    if predicate.any_of is not None:
        if not any(
            match_routing_predicates(nested, question) for nested in predicate.any_of
        ):
            return False

    return True


@implements("COM-3127")
class RoutingRuleAction(BaseModel):
    """Typed action block for a declarative routing rule."""

    model_config = ConfigDict(extra="forbid")

    owner: RoutingOwner
    mode: RoutingMode
    escalate_after_attempts: Annotated[StrictInt, Field(ge=0)] = 0


@implements("COM-3127")
def validate_routing_action(data: dict[str, Any]) -> RoutingRuleAction:
    """Validate and construct a typed :class:`RoutingRuleAction` from raw rule data."""
    return RoutingRuleAction.model_validate(data)
