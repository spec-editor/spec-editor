"""Deterministic unit tests for the unified four-section org_governance DSL and static safety checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from pydantic import ValidationError

from src.agents.org_governance_dsl import (
    Circle,
    CircleInteraction,
    DaciMap,
    EffectiveAuthority,
    EscalationOnRepeat,
    EscalationTier,
    EscalationTransition,
    GuardrailEvaluation,
    GuardrailPrecedenceError,
    GuardrailPredicate,
    OperationReceiptError,
    OrgGovernanceConfig,
    OrgGovernanceDecision,
    OrgRole,
    OrgRoutingMatch,
    OrgSection,
    TeamType,
    advance_escalation_ladder,
    check_cost_retry_circuit_breaker,
    check_post_access,
    compute_group_dedup_key,
    evaluate_org_governance,
    load_enterprise_preset,
    load_org_governance,
    load_solo_preset,
    load_team_preset,
    resolve_delegation_authority,
    sign_operation_receipt,
    verify_guardrail_precedence,
    verify_operation_receipt,
)
from src.agents.questions import Question
from src.config.layered_settings import PROJECT_KEYS, load_settings
from src.tracing import verifies

_BLUEPRINT_YAML = """
org_governance:
  version: "1.0"
  org:
    circles:
      - id: analysis-circle
        team_type: complicated-subsystem
        driver: "Keep specification graph consistent, unambiguous, and test-verifiable"
        interactions:
          - { target: delivery-circle, mode: x-as-a-service }
      - id: delivery-circle
        team_type: stream-aligned
        driver: "Convert approved specs into tested, deployed code cleanly"
      - id: oss-dao-circle
        team_type: enabling
        driver: "Pool volunteer subscriber compute to accelerate open-source core tasks safely"
        interactions:
          - { target: delivery-circle, mode: x-as-a-service }

    roles:
      - id: analysis-coordinator
        circle: analysis-circle
        purpose: "Own spec quality, source analysis, and Tier-1 analysis questions"
        domains: ["aspects/**"]
      - id: delivery-coordinator
        circle: delivery-circle
        purpose: "Own implementation and verification delivery"
        domains: ["src/**", "tests/**"]
      - id: oss-contributor-role
        circle: oss-dao-circle
        purpose: "Execute OSS coding/testing tasks within sandboxed OSS boundaries"
        domains: ["src/**", "tests/**", "crates/**"]
        constraints: ["never read local.yaml, private keys, or non-OSS branches"]

    posts:
      - id: post-oss-subscriber-default
        post_kind: dao_contributor
        role: oss-contributor-role
        scope: oss_only
        quota_pledge: { max_concurrent_slots: 2 }
        authority_cap: implement_and_test
      - id: post-delivery-worker
        post_kind: ai_worker
        role: delivery-coordinator
        scope: full
        authority_cap: coordinate_team
      - id: post-human-owner
        post_kind: human_owner
        role: analysis-coordinator
        scope: full
        authority_cap: approve_product

  guardrails:
    max_delegation_depth: 2
    enforce_chain_custody: true
    no_borrowed_authority: true
    rules:
      - id: g-human-product-lock
        effect: require_human
        when:
          any_of:
            - { category: product }
            - { audience: owner }
            - { kind: requirement_contradiction }
      - id: g-dao-oss-isolation
        effect: forbid
        when:
          all_of:
            - { post_kind_in: [dao_contributor] }
            - { resource_outside: ["src/**", "tests/**", "crates/**", "docs/**"] }

  routing:
    hit_policy: first
    inhibit_rules:
      - source_match: { source_prefix_in: [provider_outage] }
        target_match: { class_in: [duty_limit_pause] }
        equal: [account_id]
    rules:
      - id: r-tier1-delivery
        match: { audience: team, agent_in: [coding, tester, devops] }
        owner: delivery-coordinator
        mode: answer
        escalate_to: l2-duty-ladder
      - id: r-tier2-fallback-delivery
        match: { audience: team, agent_in: [coding] }
        owner: operator-on-duty
        mode: propose
        escalate_to: human

  escalation:
    ladders:
      l2-duty-ladder:
        tiers:
          - { level: 1, owner: delivery-coordinator, max_attempts: 2, timeout_minutes: 15, interrupting: false }
          - { level: 2, owner: operator-on-duty, max_attempts: 2, timeout_minutes: 15, interrupting: false, on_repeat: { file_bug: true, close_question: true } }
          - { level: 3, owner: human, max_attempts: 0, interrupting: true }
        daci:
          driver: delivery-coordinator
          approver: human
          contributor: [coding, tester, devops]
          informed: [operator-on-duty]
"""


def _blueprint_dict() -> dict[str, Any]:
    return yaml.safe_load(_BLUEPRINT_YAML)["org_governance"]


@verifies("COM-3140")
def test_org_governance_schema_and_static_safety(tmp_path: Path):
    # 1. Valid four-section blueprint parses cleanly and passes static safety verification.
    config = load_org_governance(_BLUEPRINT_YAML)
    assert isinstance(config, OrgGovernanceConfig)
    assert config.version == "1.0"
    assert len(config.org.circles) == 3
    assert len(config.org.roles) == 3
    assert len(config.org.posts) == 3
    assert config.guardrails.max_delegation_depth == 2
    assert config.guardrails.no_borrowed_authority is True
    assert config.routing.hit_policy == "first"
    assert config.routing.rules[0].id == "r-tier1-delivery"
    assert config.routing.rules[0].owner == "delivery-coordinator"
    assert config.routing.rules[0].escalate_to == "l2-duty-ladder"
    assert "l2-duty-ladder" in config.escalation.ladders
    assert load_org_governance(config) is config
    verify_guardrail_precedence(config)

    # 2. Descriptive field-level Pydantic v2 errors on malformed sections.
    bad_data = _blueprint_dict()
    bad_data["org"]["circles"][0]["team_type"] = "invalid-team-type"
    bad_data["routing"]["hit_policy"] = "collect_all"
    bad_data["unknown_top_key"] = True
    with pytest.raises(ValidationError) as exc_fields:
        load_org_governance(bad_data)
    locs = {err["loc"] for err in exc_fields.value.errors()}
    assert ("org", "circles", 0, "team_type") in locs
    assert ("routing", "hit_policy") in locs
    assert ("unknown_top_key",) in locs

    # Missing required section yields clear field-level error.
    incomplete = _blueprint_dict()
    del incomplete["escalation"]
    with pytest.raises(ValidationError) as exc_missing:
        load_org_governance(incomplete)
    assert any(err["loc"] == ("escalation",) for err in exc_missing.value.errors())

    # Broken cross-section ladder reference is rejected.
    bad_ladder_ref = _blueprint_dict()
    bad_ladder_ref["routing"]["rules"][0]["escalate_to"] = "nonexistent-ladder"
    with pytest.raises(ValidationError, match="unknown escalate_to target"):
        load_org_governance(bad_ladder_ref)

    # dao_contributor post with full scope or approve_product authority_cap is rejected.
    bad_dao_scope = _blueprint_dict()
    bad_dao_scope["org"]["posts"][0]["scope"] = "full"
    with pytest.raises(ValidationError, match="must have scope='oss_only'"):
        load_org_governance(bad_dao_scope)

    bad_dao_cap = _blueprint_dict()
    bad_dao_cap["org"]["posts"][0]["authority_cap"] = "approve_product"
    with pytest.raises(ValidationError, match="cannot hold authority_cap"):
        load_org_governance(bad_dao_cap)

    # 3. Static safety verification rejects routing rules overriding require_human or forbid guardrails.
    override_product = _blueprint_dict()
    override_product["routing"]["rules"].append(
        {
            "id": "r-bad-product-auto",
            "match": {"category": "product"},
            "owner": "delivery-coordinator",
            "mode": "answer",
            "never_auto": False,
        }
    )
    cfg_override_product = load_org_governance(override_product)
    with pytest.raises(
        GuardrailPrecedenceError, match="r-bad-product-auto.*g-human-product-lock"
    ):
        verify_guardrail_precedence(cfg_override_product)

    override_forbid = _blueprint_dict()
    override_forbid["routing"]["rules"].append(
        {
            "id": "r-bad-dao-auto",
            "match": {"post_kind_in": ["dao_contributor"]},
            "owner": "operator-on-duty",
            "mode": "answer",
            "never_auto": False,
        }
    )
    cfg_override_forbid = load_org_governance(override_forbid)
    with pytest.raises(
        GuardrailPrecedenceError, match="r-bad-dao-auto.*g-dao-oss-isolation"
    ):
        verify_guardrail_precedence(cfg_override_forbid)

    # Escalation ladder delegating back from human to an AI owner is rejected.
    bad_escalation_back = _blueprint_dict()
    bad_escalation_back["escalation"]["ladders"]["bad-ladder"] = {
        "tiers": [
            {"level": 1, "owner": "human", "max_attempts": 1, "interrupting": False},
            {
                "level": 2,
                "owner": "operator-on-duty",
                "max_attempts": 1,
                "interrupting": False,
            },
        ]
    }
    cfg_bad_esc = load_org_governance(bad_escalation_back)
    with pytest.raises(GuardrailPrecedenceError, match="delegates back from human"):
        verify_guardrail_precedence(cfg_bad_esc)

    # Escalation human tier with auto_approve_if_technical=True is rejected.
    bad_human_auto = _blueprint_dict()
    bad_human_auto["escalation"]["ladders"]["l2-duty-ladder"]["tiers"][2][
        "on_repeat"
    ] = {"auto_approve_if_technical": True}
    cfg_bad_human_auto = load_org_governance(bad_human_auto)
    with pytest.raises(
        GuardrailPrecedenceError, match="auto_approve_if_technical=True"
    ):
        verify_guardrail_precedence(cfg_bad_human_auto)

    # 4. Startup integration with load_settings and PROJECT_KEYS.
    assert "org_governance" in PROJECT_KEYS

    valid_proj = tmp_path / "valid_proj"
    valid_proj.mkdir()
    (valid_proj / "local.yaml").write_text(_BLUEPRINT_YAML, encoding="utf-8")
    settings = load_settings(valid_proj, home_project=valid_proj, user_home=tmp_path)
    loaded = settings.get("org_governance")
    assert isinstance(loaded, OrgGovernanceConfig)
    assert settings.origin["org_governance"] == "project"
    assert loaded.routing.rules[0].id == "r-tier1-delivery"

    invalid_proj = tmp_path / "invalid_proj"
    invalid_proj.mkdir()
    (invalid_proj / "local.yaml").write_text(
        yaml.safe_dump({"org_governance": override_product}),
        encoding="utf-8",
    )
    with pytest.raises(GuardrailPrecedenceError, match="r-bad-product-auto"):
        load_settings(invalid_proj, home_project=invalid_proj, user_home=tmp_path)


@verifies("COM-3140")
def test_org_governance_unit_matrix():
    config = load_org_governance(_BLUEPRINT_YAML)
    verify_guardrail_precedence(config)

    # 1. DAO Post isolation & A2A no-borrowed-authority enforcement.
    oss_allowed = check_post_access(
        config, "post-oss-subscriber-default", resource="src/agents/example.py"
    )
    assert oss_allowed.allowed is True

    oss_denied_local = check_post_access(
        config, "post-oss-subscriber-default", resource="local.yaml"
    )
    assert oss_denied_local.allowed is False
    assert oss_denied_local.effect == "forbid"
    assert oss_denied_local.rule_id == "g-dao-oss-isolation"

    oss_denied_outside_domain = check_post_access(
        config, "post-oss-subscriber-default", resource="docs/private_notes.md"
    )
    assert oss_denied_outside_domain.allowed is False
    assert oss_denied_outside_domain.effect == "forbid"
    assert oss_denied_outside_domain.rule_id == "builtin-dao-domain-boundary"

    # No borrowed authority: DAO post delegating to human_owner cannot inherit full/approve_product.
    delegated = resolve_delegation_authority(
        config, ["post-oss-subscriber-default", "post-human-owner"]
    )
    assert delegated.allowed is True
    assert delegated.authority_cap == "implement_and_test"
    assert delegated.scope == "oss_only"
    assert delegated.delegation_depth == 1

    # Explicit gate elevation permits callee authority.
    elevated = resolve_delegation_authority(
        config,
        ["post-oss-subscriber-default", "post-human-owner"],
        elevated_by_gate=True,
    )
    assert elevated.allowed is True
    assert elevated.authority_cap == "approve_product"
    assert elevated.scope == "full"

    # Exceeding max_delegation_depth=2 is blocked.
    too_deep = resolve_delegation_authority(
        config,
        [
            "post-oss-subscriber-default",
            "post-delivery-worker",
            "post-human-owner",
            "post-delivery-worker",
        ],
    )
    assert too_deep.allowed is False
    assert "max_delegation_depth" in too_deep.reason

    # 2. Cedar forbid-precedence and require_human-precedence over routing rules.
    product_from_coder = Question(
        id="Q-prod-1",
        agent="coding",
        question="Should we drop backwards compatibility for external clients?",
        category="product",
        audience="team",
        source="delivery",
    )
    dec_product = evaluate_org_governance(config, product_from_coder)
    assert dec_product.guardrail_effect == "require_human"
    assert dec_product.guardrail_rule_id == "g-human-product-lock"
    assert dec_product.owner == "human"
    assert dec_product.mode == "escalate_owner"
    assert dec_product.never_auto is True

    dao_forbidden_q = Question(
        id="Q-dao-1",
        agent="coding",
        question="Can I read local.yaml to inspect keys?",
        category="technical",
        audience="team",
        source="delivery",
    )
    dec_forbid = evaluate_org_governance(
        config,
        dao_forbidden_q,
        post_id="post-oss-subscriber-default",
        resource="local.yaml",
    )
    assert dec_forbid.allowed is False
    assert dec_forbid.guardrail_effect == "forbid"
    assert dec_forbid.guardrail_rule_id == "g-dao-oss-isolation"
    assert dec_forbid.never_auto is True

    # 3. DMN FIRST-hit ordering + Alertmanager inhibit_rules.
    tech_from_coder = Question(
        id="Q-tech-1",
        agent="coding",
        question="Which unit test fixture should I reuse?",
        category="technical",
        audience="team",
        source="delivery",
    )
    dec_first_hit = evaluate_org_governance(config, tech_from_coder)
    assert dec_first_hit.allowed is True
    assert dec_first_hit.rule_id == "r-tier1-delivery"
    assert dec_first_hit.owner == "delivery-coordinator"
    assert dec_first_hit.mode == "answer"
    assert dec_first_hit.escalate_to == "l2-duty-ladder"

    root_outage = Question(
        id="Q-outage-1",
        agent="operator-on-duty",
        question="Provider outage active",
        category="technical",
        audience="team",
        source="provider_outage:main",
        context={"account_id": "acct-1"},
    )
    symptom_same_acct = Question(
        id="Q-symptom-1",
        agent="coding",
        question="Worker hit duty limit pause",
        category="technical",
        audience="team",
        source="delivery",
        context={"class": "duty_limit_pause", "account_id": "acct-1"},
    )
    dec_inhibited = evaluate_org_governance(
        config, symptom_same_acct, active_signals=[root_outage]
    )
    assert dec_inhibited.inhibited is True
    assert dec_inhibited.inhibited_by == "Q-outage-1"
    assert dec_inhibited.allowed is False

    symptom_other_acct = Question(
        id="Q-symptom-2",
        agent="coding",
        question="Worker hit duty limit pause on another account",
        category="technical",
        audience="team",
        source="delivery",
        context={"class": "duty_limit_pause", "account_id": "acct-2"},
    )
    dec_not_inhibited = evaluate_org_governance(
        config, symptom_other_acct, active_signals=[root_outage]
    )
    assert dec_not_inhibited.inhibited is False
    assert dec_not_inhibited.rule_id == "r-tier1-delivery"

    # 4. BPMN 2.0 interrupting & non-interrupting ladder transitions.
    t_enter = advance_escalation_ladder(config, "l2-duty-ladder", current_level=0)
    assert t_enter.to_level == 1
    assert t_enter.owner == "delivery-coordinator"
    assert t_enter.interrupting is False
    assert t_enter.workflow_action == "continue_or_pause"
    assert t_enter.escalated is True

    t_retry = advance_escalation_ladder(
        config, "l2-duty-ladder", current_level=1, attempts_at_level=1
    )
    assert t_retry.to_level == 1
    assert t_retry.escalated is False
    assert t_retry.workflow_action == "retry_current_tier"

    t_non_interrupting = advance_escalation_ladder(
        config, "l2-duty-ladder", current_level=1, attempts_at_level=2
    )
    assert t_non_interrupting.from_level == 1
    assert t_non_interrupting.to_level == 2
    assert t_non_interrupting.owner == "operator-on-duty"
    assert t_non_interrupting.interrupting is False
    assert t_non_interrupting.workflow_action == "continue_or_pause"
    assert t_non_interrupting.on_repeat is not None
    assert t_non_interrupting.on_repeat.file_bug is True

    t_interrupting = advance_escalation_ladder(
        config, "l2-duty-ladder", current_level=2, timed_out=True
    )
    assert t_interrupting.from_level == 2
    assert t_interrupting.to_level == 3
    assert t_interrupting.owner == "human"
    assert t_interrupting.interrupting is True
    assert t_interrupting.workflow_action == "abort_plan"
    assert t_interrupting.escalated is True

    t_exhausted = advance_escalation_ladder(
        config, "l2-duty-ladder", current_level=3, timed_out=True
    )
    assert t_exhausted.to_level == 3
    assert t_exhausted.exhausted is True
    assert t_exhausted.interrupting is True
    assert t_exhausted.workflow_action == "abort_plan"


@verifies("COM-3140")
def test_org_circle_and_role_schema_fields():
    # 1. Valid OrgSection circles (id, optional name, optional parent, all four TeamType values,
    #    driver, and all three CircleInteraction modes) and OrgRole fields.
    data = _blueprint_dict()
    data["org"]["circles"] = [
        {
            "id": "analysis-circle",
            "name": "Analysis Circle",
            "team_type": "complicated-subsystem",
            "driver": "Keep specification graph consistent, unambiguous, and test-verifiable",
            "interactions": [
                {"target": "delivery-circle", "mode": "collaboration"},
                {"target": "oss-dao-circle", "mode": "facilitating"},
            ],
        },
        {
            "id": "delivery-circle",
            "team_type": "stream-aligned",
            "driver": "Convert approved specs into tested, deployed code cleanly",
            "interactions": [
                {"target": "analysis-circle", "mode": "x-as-a-service"},
            ],
        },
        {
            "id": "oss-dao-circle",
            "name": None,
            "parent": "delivery-circle",
            "team_type": "enabling",
            "driver": "Pool volunteer subscriber compute to accelerate open-source core tasks safely",
            "interactions": [
                {"target": "delivery-circle", "mode": "x-as-a-service"},
            ],
        },
        {
            "id": "platform-circle",
            "name": "Core Platform Circle",
            "parent": "delivery-circle",
            "team_type": "platform",
            "driver": "Provide self-service CI, runner, and storage primitives to stream-aligned circles",
            "interactions": [
                {"target": "delivery-circle", "mode": "x-as-a-service"},
            ],
        },
    ]
    data["org"]["roles"] = [
        {
            "id": "analysis-coordinator",
            "circle": "analysis-circle",
            "purpose": "Own spec quality, source analysis, and Tier-1 analysis questions",
            "domains": ["aspects/**"],
            "accountabilities": [
                "Review incoming source requirements for ambiguity",
                "Maintain traceable acceptance criteria",
            ],
        },
        {
            "id": "delivery-coordinator",
            "circle": "delivery-circle",
            "purpose": "Own implementation and verification delivery",
            "domains": ["src/agents/**", "tests/**"],
            "accountabilities": [
                "Coordinate coding and verification runs",
                "Enforce deterministic test gates before merge",
            ],
        },
        {
            "id": "oss-contributor-role",
            "circle": "oss-dao-circle",
            "purpose": "Execute OSS coding/testing tasks within sandboxed OSS boundaries",
            "domains": ["src/**", "tests/**", "crates/**"],
            "accountabilities": ["Submit tested patches within OSS domain boundaries"],
            "constraints": ["never read local.yaml, private keys, or non-OSS branches"],
        },
        {
            "id": "platform-maintainer",
            "circle": "platform-circle",
            "purpose": "Maintain shared runner and storage infrastructure",
            "domains": ["crates/**", "scripts/**"],
            "accountabilities": ["Keep shared CI and storage services reliable"],
        },
    ]

    config = load_org_governance(data)
    assert isinstance(config.org, OrgSection)
    assert len(config.org.circles) == 4
    assert all(isinstance(c, Circle) for c in config.org.circles)

    assert [c.id for c in config.org.circles] == [
        "analysis-circle",
        "delivery-circle",
        "oss-dao-circle",
        "platform-circle",
    ]
    assert [c.name for c in config.org.circles] == [
        "Analysis Circle",
        None,
        None,
        "Core Platform Circle",
    ]
    assert [c.parent for c in config.org.circles] == [
        None,
        None,
        "delivery-circle",
        "delivery-circle",
    ]
    assert [c.team_type for c in config.org.circles] == [
        "complicated-subsystem",
        "stream-aligned",
        "enabling",
        "platform",
    ]
    assert set(get_args(TeamType)) == {
        "stream-aligned",
        "platform",
        "enabling",
        "complicated-subsystem",
    }
    assert {c.team_type for c in config.org.circles} == set(get_args(TeamType))

    assert config.org.circles[0].driver.startswith("Keep specification graph")
    assert [(i.target, i.mode) for i in config.org.circles[0].interactions] == [
        ("delivery-circle", "collaboration"),
        ("oss-dao-circle", "facilitating"),
    ]
    assert isinstance(config.org.circles[1].interactions[0], CircleInteraction)
    assert config.org.circles[1].interactions[0].mode == "x-as-a-service"
    assert config.org.circles[3].driver.startswith("Provide self-service CI")
    assert [(i.target, i.mode) for i in config.org.circles[3].interactions] == [
        ("delivery-circle", "x-as-a-service"),
    ]

    role = config.org.get_role("delivery-coordinator")
    assert isinstance(role, OrgRole)
    assert role.id == "delivery-coordinator"
    assert role.circle == "delivery-circle"
    assert role.purpose == "Own implementation and verification delivery"
    assert role.domains == ["src/agents/**", "tests/**"]
    assert role.accountabilities == [
        "Coordinate coding and verification runs",
        "Enforce deterministic test gates before merge",
    ]
    platform_role = config.org.get_role("platform-maintainer")
    assert isinstance(platform_role, OrgRole)
    assert platform_role.circle == "platform-circle"

    # 2. Circle id, name, parent, team_type, extra field, and driver validation (E4, E5, E6, E7).
    for bad_id in (None, "", "   \t\n  ", 123):
        case = _blueprint_dict()
        if bad_id is None:
            del case["org"]["circles"][0]["id"]
        else:
            case["org"]["circles"][0]["id"] = bad_id
        with pytest.raises(ValidationError) as exc_id:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "circles", 0, "id") for err in exc_id.value.errors()
        )

    for bad_name in (123, True, ["Analysis"]):
        case = _blueprint_dict()
        case["org"]["circles"][0]["name"] = bad_name
        with pytest.raises(ValidationError) as exc_name:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "circles", 0, "name")
            for err in exc_name.value.errors()
        )

    for bad_parent in ("", "   \t  ", 123):
        case = _blueprint_dict()
        case["org"]["circles"][0]["parent"] = bad_parent
        with pytest.raises(ValidationError) as exc_parent:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "circles", 0, "parent")
            for err in exc_parent.value.errors()
        )

    for bad_team_type in (None, "", "feature-squad", "invalid-team-type", 42):
        case = _blueprint_dict()
        if bad_team_type is None:
            del case["org"]["circles"][0]["team_type"]
        else:
            case["org"]["circles"][0]["team_type"] = bad_team_type
        with pytest.raises(ValidationError) as exc_team_type:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "circles", 0, "team_type")
            for err in exc_team_type.value.errors()
        )

    extra_circle_field = _blueprint_dict()
    extra_circle_field["org"]["circles"][0]["lead"] = "alice"
    with pytest.raises(ValidationError) as exc_circle_extra:
        load_org_governance(extra_circle_field)
    assert any(
        err["loc"] == ("org", "circles", 0, "lead")
        for err in exc_circle_extra.value.errors()
    )

    for bad_driver in (None, "", "   \t\n  "):
        case = _blueprint_dict()
        if bad_driver is None:
            del case["org"]["circles"][0]["driver"]
        else:
            case["org"]["circles"][0]["driver"] = bad_driver
        with pytest.raises(ValidationError) as exc_info:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "circles", 0, "driver")
            for err in exc_info.value.errors()
        )

    # 3. CircleInteraction validation (E8): invalid mode, blank target, extra field, unknown/self target.
    bad_mode = _blueprint_dict()
    bad_mode["org"]["circles"][0]["interactions"] = [
        {"target": "delivery-circle", "mode": "ad-hoc"}
    ]
    with pytest.raises(ValidationError) as exc_mode:
        load_org_governance(bad_mode)
    assert any(
        err["loc"] == ("org", "circles", 0, "interactions", 0, "mode")
        for err in exc_mode.value.errors()
    )

    for bad_target in ("", "   "):
        case = _blueprint_dict()
        case["org"]["circles"][0]["interactions"] = [
            {"target": bad_target, "mode": "collaboration"}
        ]
        with pytest.raises(ValidationError) as exc_target:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "circles", 0, "interactions", 0, "target")
            for err in exc_target.value.errors()
        )

    unknown_target = _blueprint_dict()
    unknown_target["org"]["circles"][0]["interactions"] = [
        {"target": "ghost-circle", "mode": "facilitating"}
    ]
    with pytest.raises(ValidationError, match="unknown target circle 'ghost-circle'"):
        load_org_governance(unknown_target)

    self_target = _blueprint_dict()
    self_target["org"]["circles"][0]["interactions"] = [
        {"target": "analysis-circle", "mode": "collaboration"}
    ]
    with pytest.raises(ValidationError, match="cannot target itself"):
        load_org_governance(self_target)

    unknown_parent = _blueprint_dict()
    unknown_parent["org"]["circles"][0]["parent"] = "ghost-parent"
    with pytest.raises(ValidationError, match="unknown parent circle 'ghost-parent'"):
        load_org_governance(unknown_parent)

    self_parent = _blueprint_dict()
    self_parent["org"]["circles"][0]["parent"] = "analysis-circle"
    with pytest.raises(ValidationError, match="cannot reference itself as parent"):
        load_org_governance(self_parent)

    dup_circle = _blueprint_dict()
    dup_circle["org"]["circles"].append(dict(dup_circle["org"]["circles"][0]))
    with pytest.raises(ValidationError, match="duplicate circle id"):
        load_org_governance(dup_circle)

    # 4. OrgRole required fields (E9, E10): missing, empty, whitespace-only, extra fields, unknown/dup refs.
    for req_field in ("id", "circle", "purpose"):
        for bad_val in (None, "", "   "):
            case = _blueprint_dict()
            if bad_val is None:
                del case["org"]["roles"][0][req_field]
            else:
                case["org"]["roles"][0][req_field] = bad_val
            with pytest.raises(ValidationError) as exc_role:
                load_org_governance(case)
            assert any(
                err["loc"] == ("org", "roles", 0, req_field)
                for err in exc_role.value.errors()
            )

    extra_role_field = _blueprint_dict()
    extra_role_field["org"]["roles"][0]["person"] = "alice"
    with pytest.raises(ValidationError) as exc_extra:
        load_org_governance(extra_role_field)
    assert any(
        err["loc"] == ("org", "roles", 0, "person") for err in exc_extra.value.errors()
    )

    unknown_role_circle = _blueprint_dict()
    unknown_role_circle["org"]["roles"][0]["circle"] = "missing-circle"
    with pytest.raises(
        ValidationError, match="references unknown circle 'missing-circle'"
    ):
        load_org_governance(unknown_role_circle)

    dup_role = _blueprint_dict()
    dup_role["org"]["roles"].append(dict(dup_role["org"]["roles"][0]))
    with pytest.raises(ValidationError, match="duplicate role id"):
        load_org_governance(dup_role)

    # 5. OrgRole domains ownership globs (E11) and accountabilities (E12) validation.
    for bad_glob in (
        "",
        "   ",
        "/abs/path/**",
        "../secrets/**",
        "src/../private/**",
        "src/\x00bad",
    ):
        case = _blueprint_dict()
        case["org"]["roles"][0]["domains"] = [bad_glob]
        with pytest.raises(ValidationError) as exc_glob:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "roles", 0, "domains")
            for err in exc_glob.value.errors()
        )

    for bad_acct in ("", "   "):
        case = _blueprint_dict()
        case["org"]["roles"][0]["accountabilities"] = [bad_acct]
        with pytest.raises(ValidationError) as exc_acct:
            load_org_governance(case)
        assert any(
            err["loc"] == ("org", "roles", 0, "accountabilities")
            for err in exc_acct.value.errors()
        )


@verifies("COM-3140")
def test_canonical_org_blueprint_circles():
    config = load_org_governance(_BLUEPRINT_YAML)
    verify_guardrail_precedence(config)

    assert isinstance(config.org, OrgSection)
    circles_by_id = {circle.id: circle for circle in config.org.circles}
    assert set(circles_by_id) == {
        "analysis-circle",
        "delivery-circle",
        "oss-dao-circle",
    }
    assert all(isinstance(circle, Circle) for circle in circles_by_id.values())

    analysis = circles_by_id["analysis-circle"]
    assert analysis.team_type == "complicated-subsystem"
    assert (
        analysis.driver
        == "Keep specification graph consistent, unambiguous, and test-verifiable"
    )
    assert [(i.target, i.mode) for i in analysis.interactions] == [
        ("delivery-circle", "x-as-a-service")
    ]

    delivery = circles_by_id["delivery-circle"]
    assert delivery.team_type == "stream-aligned"
    assert (
        delivery.driver == "Convert approved specs into tested, deployed code cleanly"
    )
    assert delivery.interactions == []

    oss_dao = circles_by_id["oss-dao-circle"]
    assert oss_dao.team_type == "enabling"
    assert (
        oss_dao.driver
        == "Pool volunteer subscriber compute to accelerate open-source core tasks safely"
    )
    assert [(i.target, i.mode) for i in oss_dao.interactions] == [
        ("delivery-circle", "x-as-a-service")
    ]

    # Direct OrgSection validation agrees with load_org_governance.
    standalone_org = OrgSection.model_validate(_blueprint_dict()["org"])
    assert standalone_org == config.org

    # Removing a target canonical circle breaks interaction references in OrgSection.
    missing_target = _blueprint_dict()
    missing_target["org"]["circles"] = [
        c for c in missing_target["org"]["circles"] if c["id"] != "delivery-circle"
    ]
    missing_target["org"]["roles"] = [
        r for r in missing_target["org"]["roles"] if r["circle"] != "delivery-circle"
    ]
    missing_target["org"]["posts"] = [
        p for p in missing_target["org"]["posts"] if p["role"] != "delivery-coordinator"
    ]
    with pytest.raises(
        ValidationError, match="unknown target circle 'delivery-circle'"
    ):
        load_org_governance(missing_target)

    # Duplicate canonical circle ID is rejected by OrgSection.
    duplicate_circle = _blueprint_dict()
    duplicate_circle["org"]["circles"].append(
        dict(duplicate_circle["org"]["circles"][2])
    )
    with pytest.raises(ValidationError, match="duplicate circle id: 'oss-dao-circle'"):
        load_org_governance(duplicate_circle)

    # Blank driver on a canonical circle is rejected by Circle.
    blank_driver = _blueprint_dict()
    blank_driver["org"]["circles"][1]["driver"] = "   "
    with pytest.raises(ValidationError) as exc_info:
        load_org_governance(blank_driver)
    assert any(
        err["loc"] == ("org", "circles", 1, "driver") for err in exc_info.value.errors()
    )


@verifies("COM-3145")
def test_guardrail_when_predicate_and_builtin_locks():
    # 1. Typed GuardrailPredicate.matches over (post, action, resource, context) merged with question.context (E25).
    base_cfg = load_org_governance(_BLUEPRINT_YAML)
    dao_post = base_cfg.org.get_post("post-oss-subscriber-default")
    worker_post = base_cfg.org.get_post("post-delivery-worker")
    assert dao_post is not None and worker_post is not None

    pred = GuardrailPredicate(
        all_of=[
            GuardrailPredicate(
                post_kind_in=["ai_worker"], action_in=["deploy_staging"]
            ),
            GuardrailPredicate(
                resource_matches=["infra/**"],
                tags_any=["critical"],
                kind="rollout",
            ),
        ]
    )
    assert pred.matches(
        post=worker_post,
        action="deploy_staging",
        resource="infra/prod.yaml",
        context={"tags": ["critical"], "kind": "rollout"},
    )
    assert not pred.matches(
        post=worker_post,
        action="deploy_staging",
        resource="infra/prod.yaml",
        context={"tags": ["routine"], "kind": "rollout"},
    )

    # Explicit context merges with and overrides question.context.
    q_base = Question(
        id="Q-ctx-1",
        agent="coding",
        question="Can we run this rollout?",
        category="technical",
        audience="team",
        source="delivery",
        context={"kind": "other", "tags": ["critical"]},
    )
    assert pred.matches(
        question=q_base,
        post=worker_post,
        action="deploy_staging",
        resource="infra/cluster.yaml",
        context={"kind": "rollout"},
    )

    # Custom rule using explicit context in both check_post_access and evaluate_org_governance.
    custom_data = _blueprint_dict()
    custom_data["guardrails"]["rules"].append(
        {
            "id": "g-staging-freeze",
            "effect": "forbid",
            "when": {
                "all_of": [
                    {"action_in": ["deploy_staging"]},
                    {"tags_any": ["freeze"]},
                ]
            },
            "reason": "staging freeze active",
        }
    )
    custom_cfg = load_org_governance(custom_data)
    freeze_access = check_post_access(
        custom_cfg,
        "post-delivery-worker",
        resource="src/app.py",
        action="deploy_staging",
        context={"tags": ["freeze"]},
    )
    assert freeze_access.allowed is False
    assert freeze_access.effect == "forbid"
    assert freeze_access.rule_id == "g-staging-freeze"
    assert freeze_access.never_auto is True

    freeze_decision = evaluate_org_governance(
        custom_cfg,
        q_base,
        post_id="post-delivery-worker",
        action="deploy_staging",
        context={"tags": ["freeze"]},
    )
    assert freeze_decision.allowed is False
    assert freeze_decision.guardrail_effect == "forbid"
    assert freeze_decision.guardrail_rule_id == "g-staging-freeze"
    assert freeze_decision.never_auto is True

    # 2. Built-in mandatory invariants (E26) fire even when guardrails.rules is empty.
    empty_rules_data = _blueprint_dict()
    empty_rules_data["guardrails"]["rules"] = []
    empty_cfg = load_org_governance(empty_rules_data)
    assert empty_cfg.guardrails.rules == []

    # 2a. Built-in human-owner lock (E27) in evaluate_org_governance:
    #     audience == "owner", category == "product", contradictions, confirmed-element edits, destructive/push actions.
    locked_questions = [
        Question(
            id="Q-lock-owner",
            agent="coding",
            question="Confirm release scope?",
            category="technical",
            audience="owner",
            source="delivery",
        ),
        Question(
            id="Q-lock-product",
            agent="coding",
            question="Should we change billing behavior?",
            category="product",
            audience="team",
            source="delivery",
        ),
        Question(
            id="Q-lock-contradiction",
            agent="coding",
            question="REQ-10 contradicts REQ-11 on retention",
            category="technical",
            audience="team",
            source="delivery",
            context={"kind": "requirement_contradiction"},
        ),
        Question(
            id="Q-lock-confirmed",
            agent="coding",
            question="This update would change the confirmed specification element COM-100.",
            category="technical",
            audience="team",
            source="delivery",
            context={"kind": "confirmed_element_change"},
        ),
    ]
    for locked_q in locked_questions:
        dec = evaluate_org_governance(empty_cfg, locked_q)
        assert dec.owner == "human"
        assert dec.mode == "escalate_owner"
        assert dec.never_auto is True
        assert dec.guardrail_effect == "require_human"
        assert dec.guardrail_rule_id == "builtin-human-owner-lock"

    # Destructive / push action locks in evaluate_org_governance even for routine technical questions.
    routine_tech_q = Question(
        id="Q-tech-safe",
        agent="coding",
        question="Run tests for this module",
        category="technical",
        audience="team",
        source="delivery",
    )
    for locked_action in ("git_push", "force_push", "delete_branch"):
        dec_act = evaluate_org_governance(
            empty_cfg,
            routine_tech_q,
            post_id="post-delivery-worker",
            action=locked_action,
        )
        assert dec_act.owner == "human"
        assert dec_act.mode == "escalate_owner"
        assert dec_act.never_auto is True
        assert dec_act.guardrail_effect == "require_human"
        assert dec_act.guardrail_rule_id == "builtin-human-owner-lock"

    # Routine technical question without destructive/push action still routes normally.
    dec_safe = evaluate_org_governance(
        empty_cfg,
        routine_tech_q,
        post_id="post-delivery-worker",
        action="run_tests",
    )
    assert dec_safe.allowed is True
    assert dec_safe.rule_id == "r-tier1-delivery"
    assert dec_safe.owner == "delivery-coordinator"
    assert dec_safe.guardrail_effect is None

    # 2b. Built-in human-owner lock (E27) in check_post_access even when rules is empty.
    for action_kw, ctx_kw in (
        ("git_push", None),
        ("delete_element", None),
        ("edit", {"audience": "owner"}),
        ("edit", {"category": "product"}),
        ("edit", {"kind": "requirement_contradiction"}),
        ("edit", {"confirmed_element_edit": True}),
        ("edit", {"destructive": True}),
    ):
        ev = check_post_access(
            empty_cfg,
            "post-delivery-worker",
            resource="src/agents/example.py",
            action=action_kw,
            context=ctx_kw,
        )
        assert ev.allowed is False
        assert ev.effect == "require_human"
        assert ev.rule_id == "builtin-human-owner-lock"
        assert ev.never_auto is True

    ev_safe = check_post_access(
        empty_cfg,
        "post-delivery-worker",
        resource="src/agents/example.py",
        action="read",
    )
    assert ev_safe.allowed is True
    assert ev_safe.never_auto is False

    # 2c. Built-in DAO resource boundary (E30) in both check_post_access and evaluate_org_governance
    #     even when guardrails.rules is empty: secrets, proprietary local YAML, and release keys.
    for forbidden_res in (
        "local.yaml",
        "configs/local.yaml",
        ".env",
        ".env.production",
        "secrets/prod.token",
        "release-keys/signing.gpg",
        "release_keys/release.pem",
        "deploy/release-signing-key.json",
        "certs/prod.key",
    ):
        ev_dao = check_post_access(
            empty_cfg,
            "post-oss-subscriber-default",
            resource=forbidden_res,
            action="read",
        )
        assert ev_dao.allowed is False
        assert ev_dao.effect == "forbid"
        assert ev_dao.rule_id == "builtin-dao-oss-isolation"
        assert ev_dao.never_auto is True

        dec_dao = evaluate_org_governance(
            empty_cfg,
            routine_tech_q,
            post_id="post-oss-subscriber-default",
            resource=forbidden_res,
            action="read",
        )
        assert dec_dao.allowed is False
        assert dec_dao.guardrail_effect == "forbid"
        assert dec_dao.guardrail_rule_id == "builtin-dao-oss-isolation"
        assert dec_dao.never_auto is True

    # Allowed OSS path for DAO contributor.
    ev_dao_ok = check_post_access(
        empty_cfg,
        "post-oss-subscriber-default",
        resource="src/agents/org_governance_dsl.py",
        action="read",
    )
    assert ev_dao_ok.allowed is True


@verifies("COM-3146")
def test_a2a_delegation_no_borrowed_authority_and_depth():
    config = load_org_governance(_BLUEPRINT_YAML)

    # 1. Chain custody (chain_id, initiator) + cap & scope intersection (E28).
    eff = resolve_delegation_authority(
        config,
        ["post-oss-subscriber-default", "post-delivery-worker", "post-human-owner"],
        chain_id="chain-a2a-001",
    )
    assert isinstance(eff, EffectiveAuthority)
    assert eff.allowed is True
    assert eff.chain_id == "chain-a2a-001"
    assert eff.initiator == "post-oss-subscriber-default"
    assert eff.authority_cap == "implement_and_test"
    assert eff.scope == "oss_only"
    assert eff.delegation_depth == 2

    # Intersection works regardless of where the lower-privilege post appears in the chain.
    eff_rev = resolve_delegation_authority(
        config,
        ["post-human-owner", "post-delivery-worker", "post-oss-subscriber-default"],
        chain_id="chain-a2a-002",
    )
    assert eff_rev.allowed is True
    assert eff_rev.chain_id == "chain-a2a-002"
    assert eff_rev.initiator == "post-human-owner"
    assert eff_rev.authority_cap == "implement_and_test"
    assert eff_rev.scope == "oss_only"
    assert eff_rev.delegation_depth == 2

    # Explicit gate elevation grants callee authority while keeping chain custody metadata.
    elevated = resolve_delegation_authority(
        config,
        ["post-oss-subscriber-default", "post-human-owner"],
        chain_id="chain-gate-001",
        elevated_by_gate=True,
    )
    assert elevated.allowed is True
    assert elevated.chain_id == "chain-gate-001"
    assert elevated.initiator == "post-oss-subscriber-default"
    assert elevated.authority_cap == "approve_product"
    assert elevated.scope == "full"
    assert elevated.delegation_depth == 1

    # Chain custody enforcement rejects blank chain_id when enforce_chain_custody=True.
    bad_chain_id = resolve_delegation_authority(
        config,
        ["post-oss-subscriber-default", "post-delivery-worker"],
        chain_id="   ",
    )
    assert bad_chain_id.allowed is False
    assert "chain_id" in bad_chain_id.reason
    assert bad_chain_id.initiator == "post-oss-subscriber-default"

    # Empty chain and unknown post_id are rejected cleanly.
    empty_chain = resolve_delegation_authority(config, [], chain_id="chain-empty")
    assert empty_chain.allowed is False
    assert empty_chain.chain_id == "chain-empty"
    assert empty_chain.initiator is None

    unknown_post = resolve_delegation_authority(
        config,
        ["post-delivery-worker", "post-unknown"],
        chain_id="chain-unknown",
    )
    assert unknown_post.allowed is False
    assert unknown_post.chain_id == "chain-unknown"
    assert unknown_post.initiator == "post-delivery-worker"
    assert "unknown post_id" in unknown_post.reason

    # 2. Configurable max_delegation_depth (E29): rejects chains past configured bound.
    depth_3_chain = [
        "post-oss-subscriber-default",
        "post-delivery-worker",
        "post-human-owner",
        "post-delivery-worker",
    ]
    blocked_at_2 = resolve_delegation_authority(
        config, depth_3_chain, chain_id="chain-loop-1"
    )
    assert blocked_at_2.allowed is False
    assert blocked_at_2.delegation_depth == 3
    assert blocked_at_2.chain_id == "chain-loop-1"
    assert blocked_at_2.initiator == "post-oss-subscriber-default"
    assert "max_delegation_depth=2" in blocked_at_2.reason

    # Tightening max_delegation_depth=1 rejects depth 2 while permitting depth 1.
    tight_data = _blueprint_dict()
    tight_data["guardrails"]["max_delegation_depth"] = 1
    tight_cfg = load_org_governance(tight_data)
    assert (
        resolve_delegation_authority(
            tight_cfg,
            ["post-delivery-worker", "post-human-owner"],
            chain_id="chain-tight-ok",
        ).allowed
        is True
    )
    tight_blocked = resolve_delegation_authority(
        tight_cfg,
        ["post-oss-subscriber-default", "post-delivery-worker", "post-human-owner"],
        chain_id="chain-tight-block",
    )
    assert tight_blocked.allowed is False
    assert tight_blocked.delegation_depth == 2
    assert "max_delegation_depth=1" in tight_blocked.reason

    # Raising max_delegation_depth=3 permits depth 3.
    wide_data = _blueprint_dict()
    wide_data["guardrails"]["max_delegation_depth"] = 3
    wide_cfg = load_org_governance(wide_data)
    wide_ok = resolve_delegation_authority(
        wide_cfg, depth_3_chain, chain_id="chain-wide-ok"
    )
    assert wide_ok.allowed is True
    assert wide_ok.delegation_depth == 3
    assert wide_ok.chain_id == "chain-wide-ok"
    assert wide_ok.initiator == "post-oss-subscriber-default"

    # Invalid max_delegation_depth < 1 is rejected by schema validation.
    zero_depth = _blueprint_dict()
    zero_depth["guardrails"]["max_delegation_depth"] = 0
    with pytest.raises(ValidationError) as exc_depth:
        load_org_governance(zero_depth)
    assert any(
        err["loc"] == ("guardrails", "max_delegation_depth")
        for err in exc_depth.value.errors()
    )


@verifies("COM-3147")
def test_escalation_interrupting_on_repeat_and_daci():
    # 1. EscalationTier.interrupting defaults to False and controls workflow_action (E37).
    default_tier = EscalationTier(level=1, owner="delivery-coordinator")
    assert default_tier.interrupting is False
    assert default_tier.on_repeat is None

    default_repeat = EscalationOnRepeat()
    assert default_repeat.file_bug is False
    assert default_repeat.auto_approve_if_technical is False
    assert default_repeat.close_question is False

    data = _blueprint_dict()
    data["escalation"]["ladders"]["custom-ladder"] = {
        "tiers": [
            {
                "level": 1,
                "owner": "delivery-coordinator",
                "max_attempts": 2,
                "on_repeat": {
                    "file_bug": True,
                    "auto_approve_if_technical": True,
                    "close_question": False,
                },
            },
            {
                "level": 2,
                "owner": "operator-on-duty",
                "max_attempts": 1,
                "interrupting": False,
                "on_repeat": {
                    "file_bug": True,
                    "auto_approve_if_technical": False,
                    "close_question": True,
                },
            },
            {
                "level": 3,
                "owner": "human",
                "max_attempts": 0,
                "interrupting": True,
            },
        ],
        "daci": {
            "driver": "delivery-coordinator",
            "approver": "human",
            "contributor": ["coding", "tester"],
            "informed": ["operator-on-duty"],
        },
    }
    data["escalation"]["ladders"]["no-daci-interrupting-entry"] = {
        "tiers": [
            {
                "level": 1,
                "owner": "human",
                "max_attempts": 0,
                "interrupting": True,
            }
        ]
    }
    config = load_org_governance(data)

    ladder = config.escalation.ladders["custom-ladder"]
    assert ladder.tiers[0].interrupting is False
    assert ladder.daci == DaciMap(
        driver="delivery-coordinator",
        approver="human",
        contributor=["coding", "tester"],
        informed=["operator-on-duty"],
    )

    # Enter level 1 (interrupting defaults to False -> continue_or_pause, on_repeat + daci propagated).
    t_enter = advance_escalation_ladder(config, "custom-ladder", current_level=0)
    assert isinstance(t_enter, EscalationTransition)
    assert t_enter.from_level == 0
    assert t_enter.to_level == 1
    assert t_enter.interrupting is False
    assert t_enter.workflow_action == "continue_or_pause"
    assert t_enter.escalated is True
    assert t_enter.exhausted is False
    assert t_enter.on_repeat == EscalationOnRepeat(
        file_bug=True, auto_approve_if_technical=True, close_question=False
    )
    assert t_enter.daci == ladder.daci

    # Retry at level 1 propagates on_repeat and daci.
    t_retry = advance_escalation_ladder(
        config, "custom-ladder", current_level=1, attempts_at_level=1
    )
    assert t_retry.to_level == 1
    assert t_retry.escalated is False
    assert t_retry.workflow_action == "retry_current_tier"
    assert t_retry.on_repeat == EscalationOnRepeat(
        file_bug=True, auto_approve_if_technical=True, close_question=False
    )
    assert t_retry.daci == ladder.daci

    # Escalate to level 2 (non-interrupting, on_repeat flags file_bug & close_question) (E38).
    t_lvl2 = advance_escalation_ladder(
        config, "custom-ladder", current_level=1, attempts_at_level=2
    )
    assert t_lvl2.from_level == 1
    assert t_lvl2.to_level == 2
    assert t_lvl2.owner == "operator-on-duty"
    assert t_lvl2.interrupting is False
    assert t_lvl2.workflow_action == "continue_or_pause"
    assert t_lvl2.escalated is True
    assert t_lvl2.on_repeat == EscalationOnRepeat(
        file_bug=True, auto_approve_if_technical=False, close_question=True
    )
    assert t_lvl2.daci == ladder.daci

    # Escalate to level 3 (interrupting=True -> abort_plan) with daci propagated.
    t_lvl3 = advance_escalation_ladder(
        config, "custom-ladder", current_level=2, timed_out=True
    )
    assert t_lvl3.from_level == 2
    assert t_lvl3.to_level == 3
    assert t_lvl3.owner == "human"
    assert t_lvl3.interrupting is True
    assert t_lvl3.workflow_action == "abort_plan"
    assert t_lvl3.escalated is True
    assert t_lvl3.exhausted is False
    assert t_lvl3.daci == ladder.daci

    # Exhausted final tier preserves interrupting abort_plan and daci.
    t_exhausted = advance_escalation_ladder(
        config, "custom-ladder", current_level=3, timed_out=True
    )
    assert t_exhausted.to_level == 3
    assert t_exhausted.escalated is False
    assert t_exhausted.exhausted is True
    assert t_exhausted.interrupting is True
    assert t_exhausted.workflow_action == "abort_plan"
    assert t_exhausted.daci == ladder.daci

    # Ladder without daci yields daci=None and respects interrupting=True on entry.
    t_no_daci = advance_escalation_ladder(
        config, "no-daci-interrupting-entry", current_level=0
    )
    assert t_no_daci.interrupting is True
    assert t_no_daci.workflow_action == "abort_plan"
    assert t_no_daci.daci is None

    # 2. DaciMap rejects blank entries and driver == approver (E39).
    for bad_field in ("driver", "approver"):
        for bad_val in ("", "   \t  "):
            bad_case = _blueprint_dict()
            bad_case["escalation"]["ladders"]["l2-duty-ladder"]["daci"][bad_field] = (
                bad_val
            )
            with pytest.raises(ValidationError) as exc_blank:
                load_org_governance(bad_case)
            assert any(
                err["loc"]
                == ("escalation", "ladders", "l2-duty-ladder", "daci", bad_field)
                for err in exc_blank.value.errors()
            )

    for list_field in ("contributor", "informed"):
        for bad_item in ("", "   "):
            bad_case = _blueprint_dict()
            bad_case["escalation"]["ladders"]["l2-duty-ladder"]["daci"][list_field] = [
                "coding",
                bad_item,
            ]
            with pytest.raises(ValidationError) as exc_list:
                load_org_governance(bad_case)
            assert any(
                err["loc"]
                == ("escalation", "ladders", "l2-duty-ladder", "daci", list_field)
                for err in exc_list.value.errors()
            )

    for driver_val, approver_val in (
        ("human", "human"),
        ("delivery-coordinator", "  delivery-coordinator  "),
        ("Human", "human"),
    ):
        same_role = _blueprint_dict()
        same_role["escalation"]["ladders"]["l2-duty-ladder"]["daci"]["driver"] = (
            driver_val
        )
        same_role["escalation"]["ladders"]["l2-duty-ladder"]["daci"]["approver"] = (
            approver_val
        )
        with pytest.raises(
            ValidationError, match="driver and approver must be distinct"
        ):
            load_org_governance(same_role)


@verifies("COM-3148")
def test_cost_retry_circuit_breaker():
    # 1. Unset bounds allow any spend and route normally.
    base_cfg = load_org_governance(_BLUEPRINT_YAML)
    assert base_cfg.guardrails.max_tokens_per_element is None
    assert base_cfg.guardrails.max_retries_per_element is None

    ev_unset = check_cost_retry_circuit_breaker(
        base_cfg, tokens_spent=500_000, retries_spent=20
    )
    assert isinstance(ev_unset, GuardrailEvaluation)
    assert ev_unset.allowed is True
    assert ev_unset.effect is None
    assert ev_unset.never_auto is False

    tech_q = Question(
        id="Q-cb-1",
        agent="coding",
        question="Should we retry build?",
        category="technical",
        audience="team",
        source="delivery",
    )
    dec_unset = evaluate_org_governance(
        base_cfg, tech_q, tokens_spent=500_000, retries_spent=20
    )
    assert dec_unset.allowed is True
    assert dec_unset.rule_id == "r-tier1-delivery"
    assert dec_unset.guardrail_effect is None

    # 2. Configured bounds allow spend strictly below both limits and trip at or above either.
    bounded_data = _blueprint_dict()
    bounded_data["guardrails"]["max_tokens_per_element"] = 100_000
    bounded_data["guardrails"]["max_retries_per_element"] = 3
    bounded_cfg = load_org_governance(bounded_data)

    ev_below = check_cost_retry_circuit_breaker(
        bounded_cfg, tokens_spent=99_999, retries_spent=2
    )
    assert ev_below.allowed is True
    assert ev_below.effect is None

    dec_below = evaluate_org_governance(
        bounded_cfg, tech_q, tokens_spent=99_999, retries_spent=2
    )
    assert dec_below.allowed is True
    assert dec_below.rule_id == "r-tier1-delivery"
    assert dec_below.guardrail_effect is None

    # Token spend reaching or exceeding max_tokens_per_element trips circuit_break.
    for spent in (100_000, 150_000):
        ev_tok = check_cost_retry_circuit_breaker(
            bounded_cfg, tokens_spent=spent, retries_spent=0
        )
        assert ev_tok.allowed is False
        assert ev_tok.effect == "circuit_break"
        assert ev_tok.never_auto is True

        dec_tok = evaluate_org_governance(
            bounded_cfg, tech_q, tokens_spent=spent, retries_spent=0
        )
        assert dec_tok.allowed is False
        assert dec_tok.guardrail_effect == "circuit_break"
        assert dec_tok.never_auto is True
        assert dec_tok.owner == "operator-on-duty"
        assert dec_tok.mode == "propose"

    # Retry count reaching or exceeding max_retries_per_element trips circuit_break before routing.
    for retries in (3, 5):
        ev_ret = check_cost_retry_circuit_breaker(
            bounded_cfg, tokens_spent=1_000, retries_spent=retries
        )
        assert ev_ret.allowed is False
        assert ev_ret.effect == "circuit_break"
        assert ev_ret.never_auto is True

        dec_ret = evaluate_org_governance(
            bounded_cfg, tech_q, tokens_spent=1_000, retries_spent=retries
        )
        assert dec_ret.allowed is False
        assert dec_ret.guardrail_effect == "circuit_break"
        assert dec_ret.never_auto is True
        assert dec_ret.owner == "operator-on-duty"
        assert dec_ret.mode == "propose"

    # 3. max_retries_per_element == 0 trips when retries_spent=0 is supplied,
    #    but does not spuriously trip when only tokens_spent below bound is supplied.
    zero_retry_data = _blueprint_dict()
    zero_retry_data["guardrails"]["max_tokens_per_element"] = 10_000
    zero_retry_data["guardrails"]["max_retries_per_element"] = 0
    zero_retry_cfg = load_org_governance(zero_retry_data)

    dec_tok_only = evaluate_org_governance(zero_retry_cfg, tech_q, tokens_spent=500)
    assert dec_tok_only.allowed is True
    assert dec_tok_only.guardrail_effect is None

    dec_zero_ret = evaluate_org_governance(zero_retry_cfg, tech_q, retries_spent=0)
    assert dec_zero_ret.allowed is False
    assert dec_zero_ret.guardrail_effect == "circuit_break"
    assert dec_zero_ret.never_auto is True


@verifies("COM-3149")
def test_routing_hit_policy_continue_and_predicates():
    # 1. Explicit hit_policy="first" with continue: true fan-out observers + terminal match (E32).
    data = _blueprint_dict()
    data["routing"]["rules"] = [
        {
            "id": "r-observe-audit",
            "match": {"audience": "team", "agent_in": ["coding", "tester"]},
            "owner": "operator-on-duty",
            "mode": "propose",
            "continue": True,
        },
        {
            "id": "r-observe-dao-or-urgent",
            "match": {
                "audience": "team",
                "any_of": [
                    {"post_kind_in": ["dao_contributor"]},
                    {"tags_any": ["urgent"]},
                ],
            },
            "owner": "operator-on-duty",
            "mode": "propose",
            "continue": True,
        },
        {
            "id": "r-typed-delivery",
            "match": {
                "audience": "team",
                "agent_in": ["coding"],
                "source_prefix_in": ["delivery"],
                "category": "technical",
                "kind": "test_failure",
                "tags_any": ["ci", "flake"],
                "class_in": ["transient"],
                "post_kind_in": ["dao_contributor", "ai_worker"],
            },
            "owner": "delivery-coordinator",
            "mode": "propose",
            "never_auto": True,
        },
        {
            "id": "r-later-catchall",
            "match": {"audience": "team", "agent_in": ["coding"]},
            "owner": "operator-on-duty",
            "mode": "answer",
        },
    ]
    data["routing"]["fallback"] = {
        "id": "r-custom-fallback",
        "owner": "operator-on-duty",
        "mode": "propose",
        "never_auto": False,
    }
    config = load_org_governance(data)
    assert config.routing.hit_policy == "first"
    assert config.routing.rules[0].continue_eval is True
    assert config.routing.rules[2].continue_eval is False

    # Question matching both continue observers AND r-typed-delivery stops at r-typed-delivery (not r-later-catchall).
    q_full = Question(
        id="Q-route-1",
        agent="coding",
        question="Flaky CI test in module",
        category="technical",
        audience="team",
        source="delivery/ci",
        context={
            "kind": "test_failure",
            "tags": ["ci"],
            "class": "transient",
        },
    )
    dec_dao = evaluate_org_governance(
        config, q_full, post_id="post-oss-subscriber-default"
    )
    assert isinstance(dec_dao, OrgGovernanceDecision)
    assert dec_dao.allowed is True
    assert dec_dao.rule_id == "r-typed-delivery"
    assert dec_dao.owner == "delivery-coordinator"
    assert dec_dao.mode == "propose"
    assert dec_dao.never_auto is True
    # Both fan-out observers recorded in order; r-observe-dao-or-urgent matched via post-aware any_of!
    assert dec_dao.observer_rule_ids == ("r-observe-audit", "r-observe-dao-or-urgent")

    # Same question with ai_worker post (no "urgent" tag) skips r-observe-dao-or-urgent, hits r-observe-audit + r-typed-delivery.
    dec_ai = evaluate_org_governance(config, q_full, post_id="post-delivery-worker")
    assert dec_ai.rule_id == "r-typed-delivery"
    assert dec_ai.observer_rule_ids == ("r-observe-audit",)

    # Question matching only continue observer falls through to configured fallback with observer recorded.
    q_tester = Question(
        id="Q-route-2",
        agent="tester",
        question="General test report",
        category="technical",
        audience="team",
        source="qa/nightly",
    )
    dec_fb = evaluate_org_governance(config, q_tester, post_id="post-delivery-worker")
    assert dec_fb.rule_id == "r-custom-fallback"
    assert dec_fb.owner == "operator-on-duty"
    assert dec_fb.mode == "propose"
    assert dec_fb.observer_rule_ids == ("r-observe-audit",)

    # 2. Direct OrgRoutingMatch.matches post-aware any_of (E33).
    dao_post = config.org.get_post("post-oss-subscriber-default")
    worker_post = config.org.get_post("post-delivery-worker")
    assert dao_post is not None and worker_post is not None

    pred = OrgRoutingMatch(
        audience="team",
        any_of=[
            OrgRoutingMatch(post_kind_in=["dao_contributor"], category="technical"),
            OrgRoutingMatch(tags_any=["hotfix"]),
        ],
    )
    q_plain = Question(
        id="Q-pred-1",
        agent="coding",
        question="Check post kind inside any_of",
        category="technical",
        audience="team",
        source="delivery",
    )
    assert pred.matches(q_plain, post=dao_post) is True
    assert pred.matches(q_plain, post=worker_post) is False
    assert pred.matches(q_plain, post=None) is False


@verifies("COM-3150")
def test_routing_inhibit_rules_and_group_by_dedup():
    data = _blueprint_dict()
    data["routing"]["group_by"] = ["element_id", "kind", "post_kind"]
    config = load_org_governance(data)

    # 1. InhibitRule suppresses secondary symptom when matching root-cause signal is active (E34).
    root_outage = Question(
        id="SIG-outage-acct-1",
        agent="devops",
        question="Provider outage on acct-1",
        category="technical",
        audience="team",
        source="provider_outage/anthropic",
        context={"account_id": "acct-1"},
    )
    symptom_same_acct = Question(
        id="Q-sym-1",
        agent="coding",
        question="Rate limit pause on acct-1",
        category="technical",
        audience="team",
        source="delivery",
        context={"class": "duty_limit_pause", "account_id": "acct-1"},
    )
    symptom_other_acct = Question(
        id="Q-sym-2",
        agent="coding",
        question="Rate limit pause on acct-2",
        category="technical",
        audience="team",
        source="delivery",
        context={"class": "duty_limit_pause", "account_id": "acct-2"},
    )

    dec_inhibited = evaluate_org_governance(
        config, symptom_same_acct, active_signals=[root_outage]
    )
    assert dec_inhibited.allowed is False
    assert dec_inhibited.inhibited is True
    assert dec_inhibited.inhibited_by == "SIG-outage-acct-1"
    assert dec_inhibited.rule_id == "inhibited"

    dec_not_inhibited = evaluate_org_governance(
        config, symptom_other_acct, active_signals=[root_outage]
    )
    assert dec_not_inhibited.allowed is True
    assert dec_not_inhibited.inhibited is False
    assert dec_not_inhibited.rule_id == "r-tier1-delivery"

    # 2. compute_group_dedup_key returns None when group_by is empty.
    no_group_cfg = load_org_governance(_BLUEPRINT_YAML)
    assert no_group_cfg.routing.group_by == []
    assert compute_group_dedup_key(no_group_cfg, symptom_other_acct) is None
    dec_no_group = evaluate_org_governance(no_group_cfg, symptom_other_acct)
    assert dec_no_group.group_key is None

    # 3. Deterministic group_by dedup keys collapse identical bursts into one owned thread (E35).
    worker_post = config.org.get_post("post-delivery-worker")
    assert worker_post is not None

    burst_1 = Question(
        id="Q-burst-001",
        agent="coding",
        question="Unit test failed in COM-3150 (attempt 1)",
        category="technical",
        audience="team",
        source="delivery",
        context={"element_id": "COM-3150", "kind": "test_failure"},
    )
    burst_2 = Question(
        id="Q-burst-002",
        agent="coding",
        question="Unit test failed in COM-3150 (attempt 2)",
        category="technical",
        audience="team",
        source="delivery",
        context={"element_id": "COM-3150", "kind": "test_failure"},
    )
    different_element = Question(
        id="Q-burst-003",
        agent="coding",
        question="Unit test failed in COM-3151",
        category="technical",
        audience="team",
        source="delivery",
        context={"element_id": "COM-3151", "kind": "test_failure"},
    )

    key_1 = compute_group_dedup_key(config, burst_1, post=worker_post)
    key_2 = compute_group_dedup_key(config, burst_2, post=worker_post)
    key_other = compute_group_dedup_key(config, different_element, post=worker_post)

    assert key_1 is not None
    assert key_1 == key_2 == "element_id=com-3150|kind=test_failure|post_kind=ai_worker"
    assert key_other != key_1
    assert key_other == "element_id=com-3151|kind=test_failure|post_kind=ai_worker"

    dec_b1 = evaluate_org_governance(config, burst_1, post_id="post-delivery-worker")
    dec_b2 = evaluate_org_governance(config, burst_2, post_id="post-delivery-worker")
    dec_other = evaluate_org_governance(
        config, different_element, post_id="post-delivery-worker"
    )
    assert dec_b1.group_key == dec_b2.group_key == key_1
    assert dec_other.group_key == key_other


@verifies("COM-3151")
def test_escalation_ladder_tiers_attempts_and_timeout():
    data = _blueprint_dict()
    data["escalation"]["ladders"]["three-tier-ladder"] = {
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
                "max_attempts": 3,
                "timeout_minutes": 30,
                "interrupting": False,
            },
            {
                "level": 3,
                "owner": "human",
                "max_attempts": 0,
                "timeout_minutes": 60,
                "interrupting": True,
            },
        ]
    }
    data["escalation"]["ladders"]["no-timeout-ladder"] = {
        "tiers": [
            {
                "level": 1,
                "owner": "delivery-coordinator",
                "max_attempts": 2,
                "interrupting": False,
            },
            {
                "level": 2,
                "owner": "human",
                "max_attempts": 0,
                "interrupting": True,
            },
        ]
    }
    config = load_org_governance(data)

    # Enter ladder -> Tier 1 (delivery-coordinator).
    t0 = advance_escalation_ladder(config, "three-tier-ladder", current_level=0)
    assert t0.from_level == 0
    assert t0.to_level == 1
    assert t0.owner == "delivery-coordinator"
    assert t0.escalated is True
    assert t0.exhausted is False

    # Below both max_attempts (2) and timeout_minutes (15) -> stays on Tier 1.
    t1_stay = advance_escalation_ladder(
        config,
        "three-tier-ladder",
        current_level=1,
        attempts_at_level=1,
        elapsed_minutes=14.5,
    )
    assert t1_stay.to_level == 1
    assert t1_stay.owner == "delivery-coordinator"
    assert t1_stay.escalated is False
    assert t1_stay.workflow_action == "retry_current_tier"

    # Reaching max_attempts escalates Tier 1 -> Tier 2 (operator-on-duty).
    t1_attempts = advance_escalation_ladder(
        config,
        "three-tier-ladder",
        current_level=1,
        attempts_at_level=2,
        elapsed_minutes=2.0,
    )
    assert t1_attempts.from_level == 1
    assert t1_attempts.to_level == 2
    assert t1_attempts.owner == "operator-on-duty"
    assert t1_attempts.escalated is True
    assert t1_attempts.exhausted is False

    # Reaching timeout_minutes via elapsed_minutes escalates Tier 1 -> Tier 2 even with 0 attempts.
    t1_timeout = advance_escalation_ladder(
        config,
        "three-tier-ladder",
        current_level=1,
        attempts_at_level=0,
        elapsed_minutes=15.0,
    )
    assert t1_timeout.from_level == 1
    assert t1_timeout.to_level == 2
    assert t1_timeout.owner == "operator-on-duty"
    assert t1_timeout.escalated is True

    # Below both limits on Tier 2 -> stays on Tier 2.
    t2_stay = advance_escalation_ladder(
        config,
        "three-tier-ladder",
        current_level=2,
        attempts_at_level=2,
        elapsed_minutes=29.9,
    )
    assert t2_stay.to_level == 2
    assert t2_stay.owner == "operator-on-duty"
    assert t2_stay.escalated is False
    assert t2_stay.workflow_action == "retry_current_tier"

    # Exceeding Tier 2 timeout_minutes escalates Tier 2 -> Tier 3 (human, interrupting=True).
    t2_timeout = advance_escalation_ladder(
        config,
        "three-tier-ladder",
        current_level=2,
        attempts_at_level=1,
        elapsed_minutes=35.0,
    )
    assert t2_timeout.from_level == 2
    assert t2_timeout.to_level == 3
    assert t2_timeout.owner == "human"
    assert t2_timeout.interrupting is True
    assert t2_timeout.workflow_action == "abort_plan"
    assert t2_timeout.escalated is True
    assert t2_timeout.exhausted is False

    # Final tier with elapsed_minutes >= timeout_minutes marks ladder exhausted.
    t3_exhausted = advance_escalation_ladder(
        config,
        "three-tier-ladder",
        current_level=3,
        elapsed_minutes=60.0,
    )
    assert t3_exhausted.to_level == 3
    assert t3_exhausted.owner == "human"
    assert t3_exhausted.escalated is False
    assert t3_exhausted.exhausted is True
    assert t3_exhausted.workflow_action == "abort_plan"

    # Tier without timeout_minutes ignores elapsed_minutes and stays until max_attempts or timed_out=True.
    t_no_to_stay = advance_escalation_ladder(
        config,
        "no-timeout-ladder",
        current_level=1,
        attempts_at_level=1,
        elapsed_minutes=999.0,
    )
    assert t_no_to_stay.to_level == 1
    assert t_no_to_stay.escalated is False

    t_no_to_flag = advance_escalation_ladder(
        config,
        "no-timeout-ladder",
        current_level=1,
        attempts_at_level=0,
        timed_out=True,
    )
    assert t_no_to_flag.to_level == 2
    assert t_no_to_flag.owner == "human"
    assert t_no_to_flag.escalated is True


@verifies("COM-3145")
def test_guardrail_forbid_precedence_effects_and_dao_unprivileged_env():
    # 1. GuardrailRule.id rejects blank/whitespace IDs and effect accepts only GuardrailEffect values (E24).
    blank_id_data = _blueprint_dict()
    blank_id_data["guardrails"]["rules"].append(
        {
            "id": "   ",
            "effect": "forbid",
            "when": {"action_in": ["touch_secret"]},
        }
    )
    with pytest.raises(ValidationError) as exc_info:
        load_org_governance(blank_id_data)
    assert any(
        "non-empty, non-whitespace" in str(err["msg"])
        for err in exc_info.value.errors()
    )

    invalid_effect_data = _blueprint_dict()
    invalid_effect_data["guardrails"]["rules"].append(
        {
            "id": "g-bad-effect",
            "effect": "allow",
            "when": {"action_in": ["touch_secret"]},
        }
    )
    with pytest.raises(ValidationError):
        load_org_governance(invalid_effect_data)

    # All three valid GuardrailEffect values parse cleanly, and forbid overrides require_human,
    # circuit_break, and matching routing rules at runtime (E23, E24).
    effects_data = _blueprint_dict()
    effects_data["guardrails"]["rules"] = [
        {
            "id": "g-require-human-first",
            "effect": "require_human",
            "when": {"action_in": ["sensitive_op"]},
            "reason": "needs human",
        },
        {
            "id": "g-circuit-break-second",
            "effect": "circuit_break",
            "when": {"action_in": ["sensitive_op", "loop_op"]},
            "reason": "circuit broken",
        },
        {
            "id": "g-forbid-last",
            "effect": "forbid",
            "when": {"action_in": ["sensitive_op"]},
            "reason": "strictly forbidden",
        },
    ]
    effects_data["routing"]["rules"] = [
        {
            "id": "r-allow-sensitive",
            "match": {"category": "technical"},
            "owner": "delivery-coordinator",
            "mode": "answer",
            "never_auto": False,
        }
    ]
    cfg = load_org_governance(effects_data)

    access_forbid = check_post_access(
        cfg,
        "post-delivery-worker",
        resource="src/core.py",
        action="sensitive_op",
    )
    assert access_forbid.allowed is False
    assert access_forbid.effect == "forbid"
    assert access_forbid.rule_id == "g-forbid-last"
    assert access_forbid.never_auto is True

    access_cb = check_post_access(
        cfg,
        "post-delivery-worker",
        resource="src/core.py",
        action="loop_op",
    )
    assert access_cb.allowed is False
    assert access_cb.effect == "circuit_break"
    assert access_cb.rule_id == "g-circuit-break-second"
    assert access_cb.never_auto is True

    q_tech = Question(
        id="Q-forbid-prec-1",
        agent="coding",
        question="Run sensitive op?",
        category="technical",
        audience="team",
        source="delivery",
    )
    dec_forbid = evaluate_org_governance(
        cfg,
        q_tech,
        post_id="post-delivery-worker",
        resource="src/core.py",
        action="sensitive_op",
    )
    assert dec_forbid.allowed is False
    assert dec_forbid.owner is None
    assert dec_forbid.mode is None
    assert dec_forbid.guardrail_effect == "forbid"
    assert dec_forbid.guardrail_rule_id == "g-forbid-last"
    assert dec_forbid.never_auto is True

    # 2. verify_guardrail_precedence rejects routing rules that override forbid rules (E23).
    conflict_data = _blueprint_dict()
    conflict_data["guardrails"]["rules"] = [
        {
            "id": "g-forbid-technical",
            "effect": "forbid",
            "when": {"category": "technical"},
        }
    ]
    conflict_data["routing"]["rules"] = [
        {
            "id": "r-override-forbid",
            "match": {"category": "technical"},
            "owner": "delivery-coordinator",
            "mode": "answer",
            "never_auto": False,
        }
    ]
    conflict_cfg = OrgGovernanceConfig.model_validate(conflict_data)
    with pytest.raises(GuardrailPrecedenceError, match="g-forbid-technical"):
        verify_guardrail_precedence(conflict_cfg)

    # 3. dao_contributor posts are restricted to unprivileged verification environments (E19).
    clean_cfg = load_org_governance(_blueprint_dict())
    for priv_ctx in (
        {"privileged": True},
        {"privileged_env": True},
        {"unprivileged": False},
        {"verification_env": "privileged"},
        {"verification_env": "production"},
        {"env": "root"},
    ):
        dao_access = check_post_access(
            clean_cfg,
            "post-oss-subscriber-default",
            resource=None,
            context=priv_ctx,
        )
        assert dao_access.allowed is False, priv_ctx
        assert dao_access.effect == "forbid", priv_ctx
        assert dao_access.rule_id == "builtin-dao-unprivileged-env", priv_ctx
        assert dao_access.never_auto is True, priv_ctx

        dao_decision = evaluate_org_governance(
            clean_cfg,
            q_tech,
            post_id="post-oss-subscriber-default",
            resource=None,
            context=priv_ctx,
        )
        assert dao_decision.allowed is False, priv_ctx
        assert dao_decision.guardrail_effect == "forbid", priv_ctx
        assert dao_decision.guardrail_rule_id == "builtin-dao-unprivileged-env", (
            priv_ctx
        )
        assert dao_decision.never_auto is True, priv_ctx

    # Also enforced when privileged env arrives via question.context.
    q_priv_ctx = Question(
        id="Q-dao-priv-env",
        agent="coding",
        question="Verify change?",
        category="technical",
        audience="team",
        source="delivery",
        context={"verification_env": "privileged"},
    )
    dao_q_decision = evaluate_org_governance(
        clean_cfg,
        q_priv_ctx,
        post_id="post-oss-subscriber-default",
        resource="src/app.py",
    )
    assert dao_q_decision.allowed is False
    assert dao_q_decision.guardrail_effect == "forbid"
    assert dao_q_decision.guardrail_rule_id == "builtin-dao-unprivileged-env"

    # Unprivileged verification env is allowed for dao_contributor posts.
    dao_ok = check_post_access(
        clean_cfg,
        "post-oss-subscriber-default",
        resource="src/app.py",
        context={"verification_env": "unprivileged", "privileged": False},
    )
    assert dao_ok.allowed is True

    # Non-DAO ai_worker post is not blocked by the DAO unprivileged-env boundary.
    worker_ok = check_post_access(
        clean_cfg,
        "post-delivery-worker",
        resource="src/app.py",
        context={"verification_env": "privileged", "privileged": True},
    )
    assert worker_ok.allowed is True


@verifies("COM-3209")
def test_solo_preset_loads_and_validates(tmp_path: Path):
    preset_path = Path(__file__).resolve().parents[2] / "presets" / "solo.yaml"
    assert preset_path.is_file()

    # Load and validate through load_solo_preset (org_governance + guardrail precedence).
    config = load_solo_preset()
    assert isinstance(config, OrgGovernanceConfig)
    assert config.version == "1.0"
    assert load_solo_preset(preset_path) == config

    raw_preset = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    assert isinstance(raw_preset, dict)
    assert load_org_governance(raw_preset["org_governance"]) == config
    verify_guardrail_precedence(config)

    # Single circle with one human owner and one local CLI coder.
    assert [c.id for c in config.org.circles] == ["solo-circle"]
    assert len(config.org.posts) == 2
    posts_by_kind = {p.post_kind: p for p in config.org.posts}
    assert set(posts_by_kind) == {"human_owner", "ai_worker"}
    assert posts_by_kind["human_owner"].id == "post-solo-human-owner"
    assert posts_by_kind["human_owner"].authority_cap == "approve_product"
    assert posts_by_kind["ai_worker"].id == "post-solo-cli-worker"
    assert posts_by_kind["ai_worker"].authority_cap == "implement_and_test"

    # Guardrail safety settings and escalation ladder with manual human approval.
    assert config.guardrails.enforce_chain_custody is True
    assert config.guardrails.no_borrowed_authority is True
    assert config.guardrails.max_delegation_depth == 1
    assert "g-solo-human-product-lock" in {g.id for g in config.guardrails.rules}
    assert config.routing.fallback.owner == "human"
    assert config.routing.fallback.never_auto is True
    ladder = config.escalation.ladders["solo-escalation-ladder"]
    assert ladder.daci is not None
    assert ladder.daci.driver != ladder.daci.approver
    assert ladder.daci.approver == "human"

    # FileTaskQueue execution configuration, in-tree edit mode, and manual confirm gate.
    delivery_cfg = raw_preset["delivery"]
    assert delivery_cfg["mode"] == "solo_one_shot"
    assert delivery_cfg["queue_backend"] == "file"
    assert delivery_cfg["redis"] is False
    assert delivery_cfg["daemons"] is False
    assert delivery_cfg["max_coder_passes"] == 1
    assert delivery_cfg["edit_mode"] == "in_tree"
    assert delivery_cfg["manual_confirm"] is True

    # Clean validation through load_settings using presets/solo.yaml as local.yaml.
    (tmp_path / "local.yaml").write_text(
        preset_path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    settings = load_settings(tmp_path, home_project=tmp_path, user_home=tmp_path)
    assert settings.get("org_governance") == config
    assert settings.get("delivery") == delivery_cfg
