"""Unit tests for backward-compatible mounting of ``org_governance.routing`` (COM-3141)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from src.agents.org_governance_policy import mount_org_governance_routing
from src.agents.question_routing_dsl import (
    DEFAULT_FALLBACK_RULE_ID,
    evaluate_routing_rules,
)
from src.agents.question_routing_policy import (
    RoutingPolicy,
    resolve_routing_policy,
)
from src.agents.questions import Question, QuestionList
from src.config.layered_settings import PROJECT_KEYS, load_settings
from src.tracing import verifies


def _make_question(
    *,
    question_id: str = "Q-1",
    agent: str = "coding",
    audience: str = "team",
    category: str = "technical",
    source: str = "coding",
    question: str = "How should this build issue be handled?",
    context: dict | None = None,
) -> Question:
    return Question(
        id=question_id,
        agent=agent,
        question=question,
        category=category,
        audience=audience,
        source=source,
        context=context or {},
    )


@verifies("COM-3141")
def test_org_governance_backward_compat_mounting(tmp_path: Path):
    # 1. Mount org_governance.routing (with r-tier1-delivery + l2-duty-ladder)
    #    via resolve_routing_policy and evaluate through evaluate_routing_rules.
    gov_proj = tmp_path / "org_gov_only"
    gov_proj.mkdir()
    (gov_proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "org_governance": {
                    "version": "1.0",
                    "org": {},
                    "guardrails": {},
                    "routing": {
                        "hit_policy": "first",
                        "rules": [
                            {
                                "id": "r-tier1-delivery",
                                "match": {
                                    "audience": "team",
                                    "agent_in": ["coding", "tester", "devops"],
                                },
                                "owner": "delivery-coordinator",
                                "mode": "answer",
                                "escalate_to": "l2-duty-ladder",
                            }
                        ],
                    },
                    "escalation": {
                        "ladders": {
                            "l2-duty-ladder": {
                                "tiers": [
                                    {
                                        "level": 1,
                                        "owner": "delivery-coordinator",
                                        "max_attempts": 2,
                                        "timeout_minutes": 15,
                                        "interrupting": False,
                                    },
                                    {
                                        "level": 2,
                                        "owner": "operator-on-duty",
                                        "max_attempts": 2,
                                        "timeout_minutes": 15,
                                        "interrupting": False,
                                        "on_repeat": {
                                            "file_bug": True,
                                            "close_question": True,
                                        },
                                    },
                                    {
                                        "level": 3,
                                        "owner": "human",
                                        "max_attempts": 0,
                                        "interrupting": True,
                                    },
                                ]
                            }
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    ql_gov = QuestionList(gov_proj)
    policy = resolve_routing_policy(gov_proj, ql_gov)
    assert isinstance(policy, RoutingPolicy)
    assert policy.source == "org_governance"
    assert policy.routing_rules is not None

    coding_q = _make_question(agent="coding", audience="team", category="technical")
    decision = policy.evaluate(coding_q)
    assert decision is not None
    assert decision.rule_id == "r-tier1-delivery"
    assert decision.owner == "delivery-coordinator"
    assert decision.mode == "answer"
    assert decision.escalate_to == "operator-on-duty"
    assert decision.escalate_after_attempts == 2
    assert policy.answer_mode_for(decision) is True

    # Direct evaluate_routing_rules call produces the exact same decision.
    direct_decision = evaluate_routing_rules(coding_q, policy.routing_rules)
    assert direct_decision == decision

    # Unmatched team question hits deterministic fallback.
    other_q = _make_question(agent="reviewer", audience="team", category="technical")
    fallback_decision = policy.evaluate(other_q)
    assert fallback_decision is not None
    assert fallback_decision.rule_id == DEFAULT_FALLBACK_RULE_ID
    assert fallback_decision.owner == "operator-on-duty"

    # Tier 3 human-owner safety invariants cannot be bypassed by org_governance.routing.
    product_q = _make_question(agent="coding", audience="team", category="product")
    tier3_decision = policy.evaluate(product_q)
    assert tier3_decision is not None
    assert tier3_decision.owner == "human"
    assert tier3_decision.never_auto is True
    assert policy.answer_mode_for(tier3_decision) is False

    # 2. Coexistence: org_governance.routing mounts cleanly alongside legacy routing_rules
    #    and duty.apply_classes; org_governance wins first-match and surfaces conflicts.
    coexist_proj = tmp_path / "coexist"
    coexist_proj.mkdir()
    (coexist_proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "duty": {
                    "apply_classes": {
                        "acknowledge_notice": False,
                    }
                },
                "routing_rules": {
                    "rules": [
                        {
                            "id": "r-tier1-delivery",
                            "match": {"audience": "team", "agent_in": ["coding"]},
                            "action": {
                                "owner": "operator-on-duty",
                                "mode": "propose",
                            },
                        },
                        {
                            "id": "legacy-analysis-rule",
                            "match": {"audience": "team", "agent_in": ["analyst"]},
                            "action": {
                                "owner": "analysis-coordinator",
                                "mode": "answer",
                            },
                        },
                    ]
                },
                "org_governance": {
                    "version": "1.0",
                    "org": {},
                    "guardrails": {},
                    "routing": {
                        "hit_policy": "first",
                        "rules": [
                            {
                                "id": "r-tier1-delivery",
                                "match": {
                                    "audience": "team",
                                    "agent_in": ["coding", "tester", "devops"],
                                },
                                "owner": "delivery-coordinator",
                                "mode": "answer",
                                "escalate_to": "operator-on-duty",
                            },
                            {
                                "id": "r-ack-notice",
                                "match": {
                                    "audience": "team",
                                    "class_in": ["acknowledge_notice"],
                                },
                                "owner": "operator-on-duty",
                                "mode": "answer",
                            },
                        ],
                    },
                    "escalation": {},
                },
            }
        ),
        encoding="utf-8",
    )
    (coexist_proj / "duty_classes.json").write_text(
        json.dumps({"acknowledge_notice": False}),
        encoding="utf-8",
    )

    coexist_policy = mount_org_governance_routing(
        coexist_proj, QuestionList(coexist_proj)
    )
    assert coexist_policy.source == "org_governance"
    # org_governance r-tier1-delivery wins over colliding legacy r-tier1-delivery.
    dev_decision = coexist_policy.evaluate(_make_question(agent="coding"))
    assert dev_decision is not None
    assert dev_decision.rule_id == "r-tier1-delivery"
    assert dev_decision.owner == "delivery-coordinator"
    # Non-colliding legacy routing_rules rule remains mounted after org_governance rules.
    analyst_decision = coexist_policy.evaluate(_make_question(agent="analyst"))
    assert analyst_decision is not None
    assert analyst_decision.rule_id == "legacy-analysis-rule"
    assert analyst_decision.owner == "analysis-coordinator"
    # Collisions with legacy routing_rules, duty.apply_classes, and duty_classes.json are explicit.
    assert any(
        c.get("rule_id") == "r-tier1-delivery" and c.get("source") == "routing_rules"
        for c in coexist_policy.conflicts
    )
    assert any(
        c.get("class") == "acknowledge_notice"
        and c.get("source") == "duty.apply_classes"
        for c in coexist_policy.conflicts
    )
    assert any(
        c.get("class") == "acknowledge_notice"
        and c.get("source") == "duty_classes.json"
        for c in coexist_policy.conflicts
    )

    # 3. Backward compatibility: legacy routing_rules without org_governance loads untouched.
    legacy_rules_proj = tmp_path / "legacy_routing_rules"
    legacy_rules_proj.mkdir()
    (legacy_rules_proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "routing_rules": {
                    "rules": [
                        {
                            "id": "legacy-delivery",
                            "match": {"audience": "team", "agent_in": ["coding"]},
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
    legacy_rules_policy = resolve_routing_policy(
        legacy_rules_proj, QuestionList(legacy_rules_proj)
    )
    assert legacy_rules_policy.source == "routing_rules"
    assert legacy_rules_policy.routing_rules is not None
    lr_dec = legacy_rules_policy.evaluate(_make_question(agent="coding"))
    assert lr_dec is not None
    assert lr_dec.rule_id == "legacy-delivery"
    assert lr_dec.owner == "delivery-coordinator"

    # 4. Backward compatibility: legacy duty.apply_classes without org_governance or routing_rules.
    legacy_duty_proj = tmp_path / "legacy_duty"
    legacy_duty_proj.mkdir()
    (legacy_duty_proj / "local.yaml").write_text(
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
    legacy_duty_policy = mount_org_governance_routing(
        legacy_duty_proj, QuestionList(legacy_duty_proj)
    )
    assert legacy_duty_policy.source == "legacy"
    assert legacy_duty_policy.routing_rules is None
    assert legacy_duty_policy.apply_classes["acknowledge_notice"] is False
    assert legacy_duty_policy.apply_classes["acceptance_failure"] is True

    # 5. org_governance without a routing section falls back cleanly to legacy routing_rules.
    no_routing_proj = tmp_path / "org_gov_no_routing"
    no_routing_proj.mkdir()
    (no_routing_proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "org_governance": {
                    "version": "1.0",
                    "org": {"circles": []},
                    "guardrails": {},
                    "routing": {},
                    "escalation": {},
                },
                "routing_rules": {
                    "rules": [
                        {
                            "id": "fallback-legacy-rule",
                            "match": {"audience": "team", "agent_in": ["tester"]},
                            "action": {
                                "owner": "delivery-coordinator",
                                "mode": "answer",
                            },
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    no_routing_policy = resolve_routing_policy(
        no_routing_proj, QuestionList(no_routing_proj)
    )
    assert no_routing_policy.source == "routing_rules"
    nr_dec = no_routing_policy.evaluate(_make_question(agent="tester"))
    assert nr_dec is not None
    assert nr_dec.rule_id == "fallback-legacy-rule"


@verifies("COM-3141")
def test_org_governance_project_key_registered_in_load_settings(tmp_path: Path):
    assert "org_governance" in PROJECT_KEYS
    proj = tmp_path / "settings_proj"
    proj.mkdir()
    (proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "org_governance": {
                    "version": "1.0",
                    "org": {},
                    "guardrails": {},
                    "routing": {
                        "rules": [
                            {
                                "id": "r-tier1-delivery",
                                "match": {"audience": "team", "agent_in": ["coding"]},
                                "owner": "delivery-coordinator",
                                "mode": "answer",
                            }
                        ]
                    },
                    "escalation": {},
                }
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(proj)
    assert settings.get("org_governance") is not None
    assert settings.origin.get("org_governance") == "project"


@verifies("COM-3141")
def test_org_governance_unknown_ladder_and_invalid_section(tmp_path: Path):
    bad_ladder_proj = tmp_path / "bad_ladder"
    bad_ladder_proj.mkdir()
    (bad_ladder_proj / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "org_governance": {
                    "org": {},
                    "guardrails": {},
                    "routing": {
                        "rules": [
                            {
                                "id": "r-tier1-delivery",
                                "match": {"audience": "team", "agent_in": ["coding"]},
                                "owner": "delivery-coordinator",
                                "mode": "answer",
                                "escalate_to": "nonexistent-ladder",
                            }
                        ]
                    },
                    "escalation": {
                        "ladders": {
                            "l2-duty-ladder": {
                                "tiers": [{"level": 1, "owner": "delivery-coordinator"}]
                            }
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown escalation target or ladder"):
        mount_org_governance_routing(bad_ladder_proj)

    bad_type_proj = tmp_path / "bad_type"
    bad_type_proj.mkdir()
    (bad_type_proj / "local.yaml").write_text(
        yaml.safe_dump({"org_governance": "not-a-mapping"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="org_governance must be a mapping"):
        resolve_routing_policy(bad_type_proj)
