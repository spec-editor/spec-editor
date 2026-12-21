"""Deterministic unit tests for W3C ORG Role, Post, and Incumbent separation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.agents.org_governance_dsl import (
    OrgGovernanceConfig,
    OrgPost,
    OrgRole,
    PostIncumbent,
    bind_post_incumbent,
    load_org_governance,
    resolve_post_binding,
)
from src.tracing import verifies


def _sample_governance_payload() -> dict:
    return {
        "version": "1.0",
        "org": {
            "circles": [
                {
                    "id": "sample-delivery",
                    "team_type": "stream-aligned",
                    "driver": "Deliver verified increments",
                }
            ],
            "roles": [
                {
                    "id": "sample-builder",
                    "circle": "sample-delivery",
                    "purpose": "Implement and verify scoped changes.",
                    "domains": ["src/sample/**"],
                    "accountabilities": ["Keep unit tests passing"],
                    "constraints": ["Never touch private secrets"],
                },
                {
                    "id": "sample-owner",
                    "circle": "sample-delivery",
                    "purpose": "Approve product decisions.",
                    "domains": ["src/sample/**"],
                },
                {
                    "id": "sample-oss-helper",
                    "circle": "sample-delivery",
                    "purpose": "Contribute scoped OSS patches.",
                    "domains": ["src/sample/**"],
                },
            ],
            "posts": [
                {
                    "id": "post-sample-worker",
                    "post_kind": "ai_worker",
                    "role": "sample-builder",
                    "scope": "full",
                    "authority_cap": "implement_and_test",
                },
                {
                    "id": "post-sample-owner",
                    "post_kind": "human_owner",
                    "role": "sample-owner",
                    "scope": "full",
                    "authority_cap": "approve_product",
                    "incumbent": {
                        "id": "inc-owner-primary",
                        "kind": "human_owner",
                        "display_name": "Sample Owner",
                    },
                },
                {
                    "id": "post-sample-dao",
                    "post_kind": "dao_contributor",
                    "role": "sample-oss-helper",
                    "scope": "oss_only",
                    "authority_cap": "implement_and_test",
                },
            ],
        },
        "guardrails": {"rules": []},
        "routing": {"rules": []},
        "escalation": {"ladders": {}},
    }


@verifies("COM-3144")
def test_org_post_role_incumbent_separation() -> None:
    """Verify OrgRole, OrgPost, and PostIncumbent separation across all PostKind values."""
    config = load_org_governance(_sample_governance_payload())
    assert isinstance(config, OrgGovernanceConfig)

    # 1. Resolve posts across ai_worker, human_owner, and dao_contributor post_kind values.
    worker_role, worker_post, worker_inc = resolve_post_binding(
        config, "post-sample-worker"
    )
    assert isinstance(worker_role, OrgRole)
    assert isinstance(worker_post, OrgPost)
    assert worker_role.id == "sample-builder"
    assert worker_post.id == "post-sample-worker"
    assert worker_post.post_kind == "ai_worker"
    assert worker_inc is None

    owner_role, owner_post, owner_inc = resolve_post_binding(
        config, "post-sample-owner"
    )
    assert owner_role.id == "sample-owner"
    assert owner_post.post_kind == "human_owner"
    assert owner_inc == PostIncumbent(
        id="inc-owner-primary",
        kind="human_owner",
        display_name="Sample Owner",
    )

    dao_role, dao_post, dao_inc = resolve_post_binding(config, "post-sample-dao")
    assert dao_role.id == "sample-oss-helper"
    assert dao_post.post_kind == "dao_contributor"
    assert dao_post.scope == "oss_only"
    assert dao_inc is None

    # 2. Binding an incumbent updates the post without mutating the OrgRole.
    role_snapshot = worker_role.model_dump()
    pool_incumbent = PostIncumbent(
        id="pool-alpha",
        kind="worker_pool",
        display_name="Alpha Worker Pool",
        account_ref="pool://alpha",
    )
    bound_post = bind_post_incumbent(config, "post-sample-worker", pool_incumbent)
    assert bound_post.id == "post-sample-worker"
    assert bound_post.role == "sample-builder"
    assert bound_post.post_kind == "ai_worker"
    assert bound_post.incumbent == pool_incumbent

    # Caller mutation after binding does not affect the stored incumbent.
    pool_incumbent.display_name = "Mutated Caller Copy"
    resolved_role, resolved_post, resolved_inc = resolve_post_binding(
        config, "post-sample-worker"
    )
    assert resolved_role is worker_role
    assert resolved_role.model_dump() == role_snapshot
    assert resolved_post == config.org.get_post("post-sample-worker")
    assert resolved_inc is not None
    assert resolved_inc.id == "pool-alpha"
    assert resolved_inc.display_name == "Alpha Worker Pool"

    # 3. Rebinding to a subscription account or OSS contributor replaces only the incumbent.
    sub_incumbent = PostIncumbent(
        id="sub-beta",
        kind="subscription_account",
        account_ref="acct-beta-01",
    )
    rebound_post = bind_post_incumbent(config, "post-sample-worker", sub_incumbent)
    assert rebound_post.role == "sample-builder"
    assert rebound_post.authority_cap == "implement_and_test"
    _, _, rebound_inc = resolve_post_binding(config, "post-sample-worker")
    assert rebound_inc == sub_incumbent

    oss_incumbent = PostIncumbent(
        id="oss-contrib-42",
        kind="oss_contributor",
        display_name="External Contributor 42",
        account_ref="github:contrib42",
    )
    bind_post_incumbent(config, "post-sample-dao", oss_incumbent)
    resolved_dao_role, resolved_dao_post, resolved_dao_inc = resolve_post_binding(
        config, "post-sample-dao"
    )
    assert resolved_dao_role is dao_role
    assert resolved_dao_post.post_kind == "dao_contributor"
    assert resolved_dao_inc == oss_incumbent

    # 4. Unbinding with None clears the incumbent while keeping OrgPost and OrgRole intact.
    unbound_post = bind_post_incumbent(config, "post-sample-worker", None)
    assert unbound_post.incumbent is None
    after_role, after_post, after_inc = resolve_post_binding(
        config, "post-sample-worker"
    )
    assert after_role is worker_role
    assert after_post.id == "post-sample-worker"
    assert after_inc is None

    # 5. Enforce PostKind and target role ID validation.
    bad_kind_payload = _sample_governance_payload()
    bad_kind_payload["org"]["posts"][0]["post_kind"] = "unknown_kind"
    with pytest.raises(ValidationError, match="post_kind"):
        load_org_governance(bad_kind_payload)

    bad_role_payload = _sample_governance_payload()
    bad_role_payload["org"]["posts"][0]["role"] = "missing-role-id"
    with pytest.raises(ValidationError, match="unknown role"):
        load_org_governance(bad_role_payload)

    # 6. PostIncumbent schema strictness and operation error handling.
    with pytest.raises(ValidationError):
        PostIncumbent(id="   ", kind="worker_pool")
    with pytest.raises(ValidationError):
        PostIncumbent(id="inc-extra", kind="worker_pool", extra_field="nope")  # type: ignore[call-arg]

    with pytest.raises(KeyError, match="unknown post_id"):
        bind_post_incumbent(config, "post-does-not-exist", sub_incumbent)
    with pytest.raises(KeyError, match="unknown post_id"):
        resolve_post_binding(config, "post-does-not-exist")

    with pytest.raises(TypeError, match="OrgGovernanceConfig"):
        bind_post_incumbent("not-a-config", "post-sample-worker", None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="PostIncumbent"):
        bind_post_incumbent(config, "post-sample-worker", "not-an-incumbent")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="OrgGovernanceConfig"):
        resolve_post_binding("not-a-config", "post-sample-worker")  # type: ignore[arg-type]


@verifies("COM-3144")
def test_org_post_dao_scope_quota_credits_authority_cap() -> None:
    """Verify scope, quota_pledge, contribution_credits, and authority_cap validation across post kinds."""
    payload = _sample_governance_payload()
    payload["org"]["posts"][2]["quota_pledge"] = {
        "max_concurrent_slots": 2,
        "max_tokens_per_day": 50000,
        "model_tier": "standard",
    }
    payload["org"]["posts"][2]["contribution_credits"] = "oss-credit-pool-1"

    config = load_org_governance(payload)
    _, dao_post, _ = resolve_post_binding(config, "post-sample-dao")
    assert dao_post.scope == "oss_only"
    assert dao_post.quota_pledge is not None
    assert dao_post.quota_pledge.max_concurrent_slots == 2
    assert dao_post.quota_pledge.max_tokens_per_day == 50000
    assert dao_post.quota_pledge.model_tier == "standard"
    assert dao_post.contribution_credits == "oss-credit-pool-1"
    assert dao_post.authority_cap == "implement_and_test"

    # dao_contributor posts cannot use scope='full'.
    bad_scope = _sample_governance_payload()
    bad_scope["org"]["posts"][2]["scope"] = "full"
    with pytest.raises(ValidationError, match="oss_only"):
        load_org_governance(bad_scope)

    # dao_contributor posts cannot hold authority_cap above implement_and_test.
    for cap in ("coordinate_team", "approve_product"):
        bad_cap = _sample_governance_payload()
        bad_cap["org"]["posts"][2]["authority_cap"] = cap
        with pytest.raises(ValidationError, match="authority_cap"):
            load_org_governance(bad_cap)

    # ai_worker and human_owner posts accept full scope and their expected authority caps.
    _, worker_post, _ = resolve_post_binding(config, "post-sample-worker")
    _, owner_post, _ = resolve_post_binding(config, "post-sample-owner")
    assert worker_post.scope == "full"
    assert worker_post.authority_cap == "implement_and_test"
    assert owner_post.scope == "full"
    assert owner_post.authority_cap == "approve_product"

    # QuotaPledge.model_tier rejects blank/whitespace values.
    bad_tier = _sample_governance_payload()
    bad_tier["org"]["posts"][2]["quota_pledge"] = {"model_tier": "   "}
    with pytest.raises(ValidationError, match="model_tier"):
        load_org_governance(bad_tier)

    # OrgPost.contribution_credits rejects blank/whitespace values.
    bad_credits = _sample_governance_payload()
    bad_credits["org"]["posts"][2]["contribution_credits"] = "   "
    with pytest.raises(ValidationError, match="contribution_credits"):
        load_org_governance(bad_credits)

    # Invalid scope and authority_cap values are rejected.
    bad_scope_enum = _sample_governance_payload()
    bad_scope_enum["org"]["posts"][0]["scope"] = "internal"
    with pytest.raises(ValidationError, match="scope"):
        load_org_governance(bad_scope_enum)

    bad_cap_enum = _sample_governance_payload()
    bad_cap_enum["org"]["posts"][0]["authority_cap"] = "super_admin"
    with pytest.raises(ValidationError, match="authority_cap"):
        load_org_governance(bad_cap_enum)
