"""Unit tests for declarative YAML routing DSL typed match predicates."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.agents import operator_on_duty
from src.agents.question_routing import RoutingMatch, match_routing_predicates
from src.agents.questions import Question
from src.tracing import verifies


@verifies("COM-3132")
def test_routing_match_predicates_evaluate():
    q = Question(
        agent="coding",
        source="model-quality:orphan_elements",
        question="Orphan elements exceeded threshold",
        category="technical",
        audience="team",
        context={
            "kind": "model_quality_breach",
            "routing_tags": ["quality", "team:analysis"],
        },
    )

    # Omitted fields are unconstrained
    assert match_routing_predicates(RoutingMatch(), q) is True

    # E7: audience
    assert match_routing_predicates(RoutingMatch(audience="team"), q) is True
    assert match_routing_predicates(RoutingMatch(audience="owner"), q) is False

    # E8: agent_in (including agent: prefix normalization)
    assert (
        match_routing_predicates(
            RoutingMatch(agent_in=["coding", "tester", "devops"]), q
        )
        is True
    )
    assert (
        match_routing_predicates(RoutingMatch(agent_in=["analyst", "tester"]), q)
        is False
    )
    q_prefixed = Question(agent="agent:devops", question="Restart check")
    assert (
        match_routing_predicates(RoutingMatch(agent_in=["devops"]), q_prefixed) is True
    )

    # E9: source_prefix_in
    assert (
        match_routing_predicates(
            RoutingMatch(
                source_prefix_in=[
                    "duty",
                    "call-burst",
                    "server-processes",
                    "model-quality",
                ]
            ),
            q,
        )
        is True
    )
    assert (
        match_routing_predicates(
            RoutingMatch(source_prefix_in=["duty", "call-burst"]), q
        )
        is False
    )

    # E10: category
    assert match_routing_predicates(RoutingMatch(category="technical"), q) is True
    assert match_routing_predicates(RoutingMatch(category="product"), q) is False

    # E11: kind (against question.context["kind"])
    assert (
        match_routing_predicates(RoutingMatch(kind="model_quality_breach"), q) is True
    )
    assert match_routing_predicates(RoutingMatch(kind="validation_finding"), q) is False
    q_no_kind = Question(agent="coding", question="No kind in context")
    assert (
        match_routing_predicates(RoutingMatch(kind="model_quality_breach"), q_no_kind)
        is False
    )

    # E12: tags_any (against question routing_tags or optional element_tags)
    assert (
        match_routing_predicates(RoutingMatch(tags_any=["quality", "other"]), q) is True
    )
    assert match_routing_predicates(RoutingMatch(tags_any=["nonexistent"]), q) is False
    assert (
        match_routing_predicates(
            RoutingMatch(tags_any=["critical-path"]),
            q_no_kind,
            element_tags=["critical-path", "backend"],
        )
        is True
    )
    assert (
        match_routing_predicates(
            RoutingMatch(tags_any=["critical-path"]),
            q_no_kind,
            element_tags=["frontend"],
        )
        is False
    )

    # Logical AND of all populated predicates
    combined = RoutingMatch(
        audience="team",
        agent_in=["coding", "tester"],
        source_prefix_in=["model-quality"],
        category="technical",
        kind="model_quality_breach",
        tags_any=["elem-tag"],
    )
    assert match_routing_predicates(combined, q, element_tags=["elem-tag"]) is True
    assert match_routing_predicates(combined, q, element_tags=["other-tag"]) is False
    assert (
        match_routing_predicates(
            combined.model_copy(update={"category": "product"}),
            q,
            element_tags=["elem-tag"],
        )
        is False
    )

    # _is_team_escalation uses match_routing_predicates
    owner_q = Question(
        agent="coding",
        question="Product choice",
        category="technical",
        audience="owner",
    )
    validation_q = Question(
        agent="validator",
        question="Validation finding",
        category="technical",
        audience="team",
        context={"kind": "validation_finding"},
    )
    team_q = Question(
        agent="coding",
        question="Build failed",
        category="technical",
        audience="team",
    )
    assert operator_on_duty._is_team_escalation(owner_q) is False
    assert operator_on_duty._is_team_escalation(validation_q) is False
    assert operator_on_duty._is_team_escalation(team_q) is True


@verifies("COM-3132")
def test_routing_match_predicates_validation():
    valid = RoutingMatch.model_validate(
        {
            "audience": "team",
            "agent_in": ["coding", "tester", "devops"],
            "source_prefix_in": ["duty", "call-burst", "model-quality"],
            "category": "technical",
            "kind": "model_quality_breach",
            "tags_any": ["quality", "urgent"],
        }
    )
    assert valid.audience == "team"
    assert valid.agent_in == ["coding", "tester", "devops"]
    assert valid.source_prefix_in == ["duty", "call-burst", "model-quality"]
    assert valid.category == "technical"
    assert valid.kind == "model_quality_breach"
    assert valid.tags_any == ["quality", "urgent"]

    empty = RoutingMatch.model_validate({})
    assert empty.audience is None
    assert empty.agent_in is None
    assert empty.source_prefix_in is None
    assert empty.category is None
    assert empty.kind is None
    assert empty.tags_any is None

    # E7: invalid audience
    with pytest.raises(ValidationError) as exc_audience:
        RoutingMatch.model_validate({"audience": "everyone"})
    assert any(err["loc"] == ("audience",) for err in exc_audience.value.errors())

    # E10: invalid category
    with pytest.raises(ValidationError) as exc_category:
        RoutingMatch.model_validate({"category": "ops"})
    assert any(err["loc"] == ("category",) for err in exc_category.value.errors())

    # E8: invalid agent_in
    with pytest.raises(ValidationError) as exc_agent_str:
        RoutingMatch.model_validate({"agent_in": "coding"})
    assert any(err["loc"] == ("agent_in",) for err in exc_agent_str.value.errors())

    with pytest.raises(ValidationError) as exc_agent_item:
        RoutingMatch.model_validate({"agent_in": [123]})
    assert any(err["loc"][0] == "agent_in" for err in exc_agent_item.value.errors())

    # E9: invalid source_prefix_in
    with pytest.raises(ValidationError) as exc_source_str:
        RoutingMatch.model_validate({"source_prefix_in": "duty"})
    assert any(
        err["loc"] == ("source_prefix_in",) for err in exc_source_str.value.errors()
    )

    with pytest.raises(ValidationError) as exc_source_item:
        RoutingMatch.model_validate({"source_prefix_in": [42]})
    assert any(
        err["loc"][0] == "source_prefix_in" for err in exc_source_item.value.errors()
    )

    # E11: invalid kind
    with pytest.raises(ValidationError) as exc_kind:
        RoutingMatch.model_validate({"kind": 123})
    assert any(err["loc"] == ("kind",) for err in exc_kind.value.errors())

    # E12: invalid tags_any
    with pytest.raises(ValidationError) as exc_tags_str:
        RoutingMatch.model_validate({"tags_any": "quality"})
    assert any(err["loc"] == ("tags_any",) for err in exc_tags_str.value.errors())

    with pytest.raises(ValidationError) as exc_tags_item:
        RoutingMatch.model_validate({"tags_any": [True]})
    assert any(err["loc"][0] == "tags_any" for err in exc_tags_item.value.errors())

    # Extra unknown fields rejected
    with pytest.raises(ValidationError):
        RoutingMatch.model_validate({"unknown_predicate": "x"})
