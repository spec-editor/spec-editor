from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from src.agents.question_routing_dsl import (
    DEFAULT_FALLBACK_RULE_ID,
    MatchPredicate,
    RoutingAction,
    RoutingDecision,
    RoutingRule,
    RoutingRulesConfig,
    evaluate_routing_rules,
    load_routing_rules,
)
from src.agents.questions import Question
from src.config.layered_settings import PROJECT_KEYS, load_settings
from src.tracing import verifies


@verifies("COM-3131")
def test_routing_dsl_pydantic_validation():
    raw_yaml = """
rules:
  - id: human-guard
    match:
      any_of:
        - audience: owner
        - category: product
        - class_in: [confirmed_element_change]
    action:
      owner: human
      mode: escalate_owner
      never_auto: true
  - id: analysis-team
    match:
      audience: team
      agent_in: [analyst, analysis-validator]
      source_prefix_in: [model-quality, continuous-validation]
      category: technical
      kind: quality_breach
      tags_any: [routing-dsl]
    action:
      owner: analysis-coordinator
      mode: answer
      escalate_after_attempts: 2
      escalate_to: operator-on-duty
      on_repeat:
        file_bug: true
        close_question: false
      never_auto: false
"""
    config = load_routing_rules(raw_yaml)
    assert isinstance(config, RoutingRulesConfig)
    assert len(config.rules) == 2
    assert config.rules[0].id == "human-guard"
    assert config.rules[0].action.never_auto is True
    assert config.rules[1].action.owner == "analysis-coordinator"
    assert config.rules[1].action.escalate_after_attempts == 2
    assert config.rules[1].action.on_repeat is not None
    assert config.rules[1].action.on_repeat.file_bug is True
    assert config.fallback.id == DEFAULT_FALLBACK_RULE_ID
    assert config.fallback.action.owner == "operator-on-duty"

    # Already-validated config passes through cleanly.
    assert load_routing_rules(config) is config

    # Expression string instead of a typed MatchPredicate mapping is rejected.
    with pytest.raises(ValidationError) as exc_expr_str:
        load_routing_rules(
            {
                "rules": [
                    {
                        "id": "bad-expr-string",
                        "match": "agent == 'coding' and category == 'technical'",
                        "action": {"owner": "delivery-coordinator", "mode": "answer"},
                    }
                ]
            }
        )
    assert any(
        err["loc"][:3] == ("rules", 0, "match") for err in exc_expr_str.value.errors()
    )

    # Unknown expression field inside match is rejected by extra="forbid".
    with pytest.raises(ValidationError) as exc_extra_field:
        load_routing_rules(
            {
                "rules": [
                    {
                        "id": "bad-extra-key",
                        "match": {"expr": "question.agent == 'coding'"},
                        "action": {"owner": "delivery-coordinator", "mode": "answer"},
                    }
                ]
            }
        )
    assert any(
        err["loc"] == ("rules", 0, "match", "expr") and err["type"] == "extra_forbidden"
        for err in exc_extra_field.value.errors()
    )

    # Wrong field types and invalid literals produce clear field-level errors.
    with pytest.raises(ValidationError) as exc_types:
        load_routing_rules(
            {
                "rules": [
                    {
                        "id": "bad-types",
                        "match": {"audience": "everyone", "agent_in": "coding"},
                        "action": {
                            "owner": "unknown-owner",
                            "mode": "auto",
                            "escalate_after_attempts": -1,
                            "never_auto": "yes",
                        },
                    }
                ]
            }
        )
    error_locs = {err["loc"] for err in exc_types.value.errors()}
    assert ("rules", 0, "match", "audience") in error_locs
    assert ("rules", 0, "match", "agent_in") in error_locs
    assert ("rules", 0, "action", "owner") in error_locs
    assert ("rules", 0, "action", "mode") in error_locs
    assert ("rules", 0, "action", "escalate_after_attempts") in error_locs
    assert ("rules", 0, "action", "never_auto") in error_locs

    # Duplicate rule IDs are rejected.
    with pytest.raises(ValidationError):
        load_routing_rules(
            {
                "rules": [
                    {
                        "id": "dup-rule",
                        "match": {"audience": "team"},
                        "action": {"owner": "operator-on-duty", "mode": "answer"},
                    },
                    {
                        "id": "dup-rule",
                        "match": {"audience": "owner"},
                        "action": {"owner": "human", "mode": "escalate_owner"},
                    },
                ]
            }
        )


@verifies("COM-3131")
def test_routing_dsl_first_match_and_fallback():
    config = load_routing_rules(
        {
            "rules": [
                {
                    "id": "tier3-human-guard",
                    "match": {
                        "any_of": [
                            {"audience": "owner"},
                            {"category": "product"},
                            {"class_in": ["confirmed_element_change"]},
                        ]
                    },
                    "action": {
                        "owner": "human",
                        "mode": "escalate_owner",
                        "never_auto": True,
                    },
                },
                {
                    "id": "tier1-delivery-workers",
                    "match": {
                        "audience": "team",
                        "agent_in": ["coding", "tester", "devops"],
                    },
                    "action": {
                        "owner": "delivery-coordinator",
                        "mode": "answer",
                        "escalate_after_attempts": 2,
                        "escalate_to": "operator-on-duty",
                    },
                },
                {
                    "id": "tier1-analysis-quality",
                    "match": {
                        "audience": "team",
                        "any_of": [
                            {"agent_in": ["analyst", "analysis-validator"]},
                            {
                                "source_prefix_in": [
                                    "model-quality",
                                    "continuous-validation",
                                ]
                            },
                            {"tags_any": ["model-quality"]},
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
                    "id": "tier2-infra-alerts",
                    "match": {
                        "audience": "team",
                        "kind": "server_alert",
                    },
                    "action": {
                        "owner": "operator-on-duty",
                        "mode": "answer",
                    },
                },
            ],
            "fallback": {
                "id": "deterministic-team-fallback",
                "match": {},
                "action": {
                    "owner": "operator-on-duty",
                    "mode": "answer",
                    "escalate_to": "human",
                },
            },
        }
    )

    # First match wins: coding worker asking a product question matches tier3-human-guard first,
    # NOT tier1-delivery-workers.
    product_from_coder = Question(
        id="Q-1",
        agent="coding",
        question="Should the checkout button be blue?",
        category="product",
        audience="team",
        source="COM-100",
    )
    decision_1 = evaluate_routing_rules(product_from_coder, config)
    assert isinstance(decision_1, RoutingDecision)
    assert decision_1.rule_id == "tier3-human-guard"
    assert decision_1.owner == "human"
    assert decision_1.never_auto is True

    # Technical worker question from coding routes to delivery-coordinator.
    tech_from_coder = Question(
        id="Q-2",
        agent="agent:coding",
        question="Verify failed on unit test",
        category="technical",
        audience="team",
        source="PLAN-42",
    )
    decision_2 = evaluate_routing_rules(tech_from_coder, config)
    assert decision_2.rule_id == "tier1-delivery-workers"
    assert decision_2.owner == "delivery-coordinator"
    assert decision_2.escalate_after_attempts == 2
    assert decision_2.escalate_to == "operator-on-duty"

    # Model-quality source prefix routes to analysis-coordinator via nested any_of.
    quality_breach = Question(
        id="Q-3",
        agent="monitor",
        question="Connectivity index dropped below threshold",
        category="technical",
        audience="team",
        source="model-quality:orphan_elements",
    )
    decision_3 = evaluate_routing_rules(quality_breach, config)
    assert decision_3.rule_id == "tier1-analysis-quality"
    assert decision_3.owner == "analysis-coordinator"

    # Context kind predicate matches server_alert.
    server_alert = Question(
        id="Q-4",
        agent="watchdog",
        question="Worker process crashed",
        category="technical",
        audience="team",
        source="watchdog",
        context={"kind": "server_alert"},
    )
    decision_4 = evaluate_routing_rules(server_alert, config)
    assert decision_4.rule_id == "tier2-infra-alerts"
    assert decision_4.owner == "operator-on-duty"

    # Unmatched team question (e.g. unrecognized program_missing failure) hits deterministic fallback
    # so no audience="team" question is left unowned.
    unrecognized_team_q = Question(
        id="Q-5",
        agent="scheduler",
        question="Plan validation failed: program_missing",
        category="technical",
        audience="team",
        source="unknown-subsystem",
        context={"kind": "program_missing"},
    )
    decision_5 = evaluate_routing_rules(unrecognized_team_q, config)
    assert decision_5.rule_id == "deterministic-team-fallback"
    assert decision_5.owner == "operator-on-duty"
    assert decision_5.mode == "answer"
    assert decision_5.escalate_to == "human"


@verifies("COM-3131")
def test_routing_dsl_load_settings_startup_validation(tmp_path: Path):
    assert "routing_rules" in PROJECT_KEYS

    user_home = tmp_path / "home"
    user_home.mkdir()

    # Valid routing_rules in local.yaml parses into a validated RoutingRulesConfig at load time.
    valid_project = tmp_path / "valid_project"
    valid_project.mkdir()
    (valid_project / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "routing_rules": {
                    "rules": [
                        {
                            "id": "delivery-workers",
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
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    settings = load_settings(
        valid_project,
        home_project=valid_project,
        user_home=user_home,
        env={},
    )
    loaded = settings.get("routing_rules")
    assert isinstance(loaded, RoutingRulesConfig)
    assert settings.origin["routing_rules"] == "project"
    assert len(loaded.rules) == 1
    assert loaded.rules[0].id == "delivery-workers"
    assert loaded.fallback.id == DEFAULT_FALLBACK_RULE_ID

    # Malformed routing_rules in local.yaml raises field-level Pydantic ValidationError on load_settings.
    bad_project = tmp_path / "bad_project"
    bad_project.mkdir()
    (bad_project / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "routing_rules": {
                    "rules": [
                        {
                            "id": "broken-rule",
                            "match": {"python_eval": "True"},
                            "action": {
                                "owner": "delivery-coordinator",
                                "mode": "answer",
                            },
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError) as exc_info:
        load_settings(
            bad_project,
            home_project=bad_project,
            user_home=user_home,
            env={},
        )
    assert any(
        err["loc"] == ("rules", 0, "match", "python_eval")
        and err["type"] == "extra_forbidden"
        for err in exc_info.value.errors()
    )
