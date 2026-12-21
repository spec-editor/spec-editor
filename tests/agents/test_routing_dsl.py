"""Unit tests for declarative YAML routing DSL predicates and typed rule actions."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.agents.questions import Question
from src.agents.routing_dsl import (
    RoutingPredicate,
    RoutingRuleAction,
    match_routing_predicates,
    validate_routing_action,
)
from src.tracing import verifies


def _question(
    text: str,
    *,
    options: list[str] | None = None,
    context: dict | None = None,
) -> Question:
    return Question(
        id="Q-1",
        agent="coding",
        question=text,
        options=options or ["retry", "park"],
        context=context or {},
        audience="team",
        category="technical",
    )


@verifies("COM-3126")
def test_routing_predicates_class_in_and_any_of() -> None:
    q_env = _question("Verify probe failed with ECONNREFUSED on candidate server")
    q_subtype = _question(
        "Applying this source would change the confirmed statement of REQ-001",
        options=["Apply (the new statement holds)", "Reject"],
    )
    q_duty_pause = _question(
        "Hourly ceiling of duty actions reached",
        options=["replan", "park", "reset limit & retry"],
        context={"kind": "duty_limit_pause"},
    )
    q_other = _question("Unclassified question with no escalation markers")

    # class_in matches escalation class resolved via classify_escalation
    pred_3a = RoutingPredicate(class_in=["3a", "3b"])
    assert match_routing_predicates(pred_3a, q_env) is True
    assert match_routing_predicates(pred_3a, q_subtype) is False
    assert match_routing_predicates(pred_3a, q_other) is False

    # class_in matches subtype resolved via reclassify_other_subtype
    pred_subtype = RoutingPredicate(class_in=["confirmed_element_change"])
    assert match_routing_predicates(pred_subtype, q_subtype) is True
    assert match_routing_predicates(pred_subtype, q_env) is False

    # Unclassified question resolves to "other"
    pred_other = RoutingPredicate(class_in=["other"])
    assert match_routing_predicates(pred_other, q_other) is True
    assert match_routing_predicates(pred_other, q_env) is False

    # any_of matches when at least one nested predicate matches (including deep nesting)
    pred_any = RoutingPredicate.model_validate(
        {
            "any_of": [
                {"class_in": ["3a"]},
                {
                    "any_of": [
                        {"class_in": ["confirmed_element_change"]},
                        {"class_in": ["duty_limit_pause"]},
                    ]
                },
            ]
        }
    )
    assert match_routing_predicates(pred_any, q_env) is True
    assert match_routing_predicates(pred_any, q_subtype) is True
    assert match_routing_predicates(pred_any, q_duty_pause) is True
    assert match_routing_predicates(pred_any, q_other) is False

    # Invalid predicate definitions fail validation with field-level errors
    with pytest.raises(ValidationError) as exc_empty:
        RoutingPredicate.model_validate({})
    assert "class_in" in str(exc_empty.value)

    with pytest.raises(ValidationError) as exc_empty_class_in:
        RoutingPredicate.model_validate({"class_in": []})
    assert any(err["loc"] == ("class_in",) for err in exc_empty_class_in.value.errors())

    with pytest.raises(ValidationError) as exc_unknown_class:
        RoutingPredicate.model_validate({"class_in": ["not_a_real_class"]})
    assert any(err["loc"] == ("class_in",) for err in exc_unknown_class.value.errors())

    with pytest.raises(ValidationError) as exc_non_list_class_in:
        RoutingPredicate.model_validate({"class_in": "3a"})
    assert any(
        err["loc"] == ("class_in",) for err in exc_non_list_class_in.value.errors()
    )

    with pytest.raises(ValidationError) as exc_empty_any_of:
        RoutingPredicate.model_validate({"any_of": []})
    assert any(err["loc"] == ("any_of",) for err in exc_empty_any_of.value.errors())

    with pytest.raises(ValidationError) as exc_bad_nested:
        RoutingPredicate.model_validate({"any_of": [{"class_in": ["bogus_class"]}]})
    assert any(
        err["loc"] == ("any_of", 0, "class_in") for err in exc_bad_nested.value.errors()
    )

    with pytest.raises(ValidationError) as exc_extra:
        RoutingPredicate.model_validate({"class_in": ["3a"], "unknown_field": True})
    assert any(err["loc"] == ("unknown_field",) for err in exc_extra.value.errors())


@verifies("COM-3127")
def test_routing_typed_rule_actions() -> None:
    valid_owners = [
        "analysis-coordinator",
        "delivery-coordinator",
        "operator-on-duty",
        "human",
    ]
    valid_modes = ["answer", "propose", "escalate_owner"]

    for owner in valid_owners:
        for mode in valid_modes:
            action = validate_routing_action(
                {
                    "owner": owner,
                    "mode": mode,
                    "escalate_after_attempts": 2,
                }
            )
            assert isinstance(action, RoutingRuleAction)
            assert action.owner == owner
            assert action.mode == mode
            assert action.escalate_after_attempts == 2

    # Boundary value 0 and default value 0 are accepted
    action_zero = validate_routing_action(
        {"owner": "operator-on-duty", "mode": "propose", "escalate_after_attempts": 0}
    )
    assert action_zero.escalate_after_attempts == 0

    action_default = validate_routing_action(
        {"owner": "human", "mode": "escalate_owner"}
    )
    assert action_default.escalate_after_attempts == 0

    # Invalid owner fails with field-level error
    with pytest.raises(ValidationError) as exc_owner:
        validate_routing_action(
            {"owner": "unknown-role", "mode": "answer", "escalate_after_attempts": 1}
        )
    assert any(err["loc"] == ("owner",) for err in exc_owner.value.errors())

    # Invalid mode fails with field-level error
    with pytest.raises(ValidationError) as exc_mode:
        validate_routing_action(
            {
                "owner": "delivery-coordinator",
                "mode": "auto_close",
                "escalate_after_attempts": 1,
            }
        )
    assert any(err["loc"] == ("mode",) for err in exc_mode.value.errors())

    # Invalid escalate_after_attempts values: negative, bool, float, string, None
    for bad_attempts in (-1, -10, True, False, 1.5, 2.0, "2", None):
        with pytest.raises(ValidationError) as exc_attempts:
            validate_routing_action(
                {
                    "owner": "analysis-coordinator",
                    "mode": "answer",
                    "escalate_after_attempts": bad_attempts,
                }
            )
        assert any(
            err["loc"] == ("escalate_after_attempts",)
            for err in exc_attempts.value.errors()
        ), f"Expected escalate_after_attempts error for {bad_attempts!r}"

    # Missing required fields fail with field-level errors
    with pytest.raises(ValidationError) as exc_missing:
        validate_routing_action({"escalate_after_attempts": 1})
    locs = {err["loc"] for err in exc_missing.value.errors()}
    assert ("owner",) in locs
    assert ("mode",) in locs

    # Unknown extra field is rejected
    with pytest.raises(ValidationError) as exc_extra:
        validate_routing_action(
            {
                "owner": "human",
                "mode": "escalate_owner",
                "escalate_after_attempts": 0,
                "unexpected": "value",
            }
        )
    assert any(err["loc"] == ("unexpected",) for err in exc_extra.value.errors())
