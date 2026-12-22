"""Unified four-section Pydantic v2 org-governance DSL schema, static safety checks, and evaluators.

Provides strict Pydantic v2 models for the four declarative governance layers:
- Layer 1 (``org``): Circles, domain-scoped Roles, and capability-capped Posts (including DAO contributor posts).
- Layer 2 (``guardrails``): Cedar-style ``forbid`` / ``require_human`` / ``circuit_break`` invariants and A2A handoff safety.
- Layer 3 (``routing``): DMN ``FIRST``-hit declarative routing rules (e.g. ``r-tier1-delivery``) and Alertmanager ``inhibit_rules``.
- Layer 4 (``escalation``): PagerDuty-style multi-tier escalation ladders with BPMN 2.0 ``interrupting`` flags and DACI maps.

Entrypoints:
- :func:`load_org_governance`: parses and validates all 4 sections with descriptive field-level errors.
- :func:`verify_guardrail_precedence`: statically verifies that no routing or escalation rule overrides a
  ``forbid`` or ``require_human`` guardrail.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from src.agents.question_routing import (
    VALID_ROUTING_OWNERS,
    OnRepeatAction,
    RoutingMode,
    RoutingOwner,
    enforce_tier3_human_invariant,
)
from src.agents.question_routing_dsl import MatchPredicate
from src.agents.questions import Question
from src.tracing import implements, implements_module

implements_module("COM-3140")

__all__ = [
    "AUTHORITY_CAP_LEVELS",
    "AuthorityCap",
    "Circle",
    "CircleInteraction",
    "DEFAULT_ENTERPRISE_PRESET_PATH",
    "DEFAULT_SOLO_PRESET_PATH",
    "DEFAULT_TEAM_PRESET_PATH",
    "DaciMap",
    "DaciRole",
    "EffectiveAuthority",
    "EscalationLadder",
    "EscalationOnRepeat",
    "EscalationSection",
    "EscalationTier",
    "EscalationTransition",
    "GuardrailEffect",
    "GuardrailEvaluation",
    "GuardrailPrecedenceError",
    "GuardrailPredicate",
    "GuardrailRule",
    "GuardrailsSection",
    "IncumbentKind",
    "InhibitRule",
    "InteractionMode",
    "OrgGovernanceConfig",
    "OrgGovernanceDecision",
    "OrgPost",
    "OrgRole",
    "OrgRoutingMatch",
    "OrgRoutingRule",
    "OrgRoutingSection",
    "OrgSection",
    "OperationReceiptError",
    "PostIncumbent",
    "PostKind",
    "PostScope",
    "QuotaPledge",
    "TeamType",
    "advance_escalation_ladder",
    "bind_post_incumbent",
    "check_cost_retry_circuit_breaker",
    "check_post_access",
    "compute_group_dedup_key",
    "evaluate_org_dsl_governance",
    "evaluate_org_governance",
    "load_enterprise_preset",
    "load_org_governance",
    "load_solo_preset",
    "load_team_preset",
    "resolve_delegation_authority",
    "resolve_post_binding",
    "sign_operation_receipt",
    "verify_guardrail_precedence",
    "verify_operation_receipt",
]

TeamType = Literal[
    "stream-aligned",
    "platform",
    "enabling",
    "complicated-subsystem",
]
InteractionMode = Literal["collaboration", "x-as-a-service", "facilitating"]
PostKind = Literal["ai_worker", "human_owner", "dao_contributor"]
IncumbentKind = Literal[
    "subscription_account",
    "worker_pool",
    "oss_contributor",
    "human_owner",
]
PostScope = Literal["oss_only", "full"]
DaciRole = Literal["driver", "approver", "contributor", "informed"]
_VALID_DACI_ROLES: frozenset[str] = frozenset(
    {"driver", "approver", "contributor", "informed"}
)
_REQUIRED_RECEIPT_FIELDS: tuple[str, ...] = (
    "actor",
    "post",
    "circle",
    "daci_role",
    "action",
    "timestamp",
)
AuthorityCap = Literal[
    "triage_only",
    "implement_and_test",
    "coordinate_team",
    "approve_product",
]
GuardrailEffect = Literal["forbid", "require_human", "circuit_break"]

AUTHORITY_CAP_LEVELS: dict[AuthorityCap, int] = {
    "triage_only": 1,
    "implement_and_test": 2,
    "coordinate_team": 3,
    "approve_product": 4,
}

_LEVEL_TO_AUTHORITY_CAP: dict[int, AuthorityCap] = {
    level: cap for cap, level in AUTHORITY_CAP_LEVELS.items()
}

_DAO_ALLOWED_AUTHORITY_CAPS: frozenset[AuthorityCap] = frozenset(
    {"triage_only", "implement_and_test"}
)

_DAO_FORBIDDEN_RESOURCE_PATTERNS: tuple[str, ...] = (
    "local.yaml",
    "*/local.yaml",
    "user.yaml",
    "*/user.yaml",
    "accounts.yaml",
    "*/accounts.yaml",
    ".env",
    "*/.env",
    ".env.*",
    "*/.env.*",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.gpg",
    "secrets/**",
    "*/secrets/**",
    "release-keys/**",
    "*/release-keys/**",
    "release_keys/**",
    "*/release_keys/**",
    "release/keys/**",
    "*/release/keys/**",
    "*release*key*",
    "*signing*key*",
    "*private*key*",
)

_CONTRADICTION_KINDS: frozenset[str] = frozenset(
    {
        "requirement_contradiction",
        "element_contradiction",
        "contradiction",
        "spec_contradiction",
    }
)

_CONFIRMED_ELEMENT_EDIT_KINDS: frozenset[str] = frozenset(
    {
        "confirmed_element_change",
        "confirmed_element_edit",
        "edit_confirmed_element",
    }
)

_HUMAN_LOCK_DESTRUCTIVE_OR_PUSH_ACTIONS: frozenset[str] = frozenset(
    {
        "push",
        "git_push",
        "force_push",
        "git_force_push",
        "git_push_force",
        "delete",
        "delete_branch",
        "delete_element",
        "drop",
        "destroy",
        "destructive",
        "purge",
        "reset_hard",
        "git_reset_hard",
        "deploy_prod",
        "release",
        "publish",
        "edit_confirmed_element",
        "confirmed_element_edit",
    }
)

_HUMAN_LOCK_ACTION_PREFIXES: tuple[str, ...] = (
    "git_push",
    "git push",
    "push_",
    "push:",
    "force_push",
    "delete_",
    "destroy_",
    "drop_",
    "purge_",
    "reset_hard",
)


def _merge_guardrail_context(
    question: Question | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if question is not None and question.context:
        merged.update(question.context)
    if context:
        merged.update(context)
    return merged


def _is_destructive_or_push_action(
    action: str | None,
    ctx: dict[str, Any],
) -> bool:
    if ctx.get("destructive") is True or ctx.get("is_destructive") is True:
        return True
    resolved_action = (
        (action if action is not None else str(ctx.get("action") or "")).strip().lower()
    )
    if not resolved_action:
        return False
    if resolved_action in _HUMAN_LOCK_DESTRUCTIVE_OR_PUSH_ACTIONS:
        return True
    return any(
        resolved_action.startswith(prefix) for prefix in _HUMAN_LOCK_ACTION_PREFIXES
    )


def _matches_builtin_human_owner_lock(
    *,
    question: Question | None = None,
    action: str | None = None,
    context: dict[str, Any] | None = None,
) -> str | None:
    if question is not None and enforce_tier3_human_invariant(question) is not None:
        return "built-in human-owner lock (Tier 3 invariant)"
    ctx = _merge_guardrail_context(question=question, context=context)
    if str(ctx.get("audience") or "").strip().lower() == "owner":
        return "built-in human-owner lock (audience='owner')"
    if str(ctx.get("category") or "").strip().lower() == "product":
        return "built-in human-owner lock (category='product')"
    kind_val = str(ctx.get("kind") or "").strip().lower()
    cls_val = str(ctx.get("class") or ctx.get("escalation_class") or "").strip().lower()
    if kind_val in _CONTRADICTION_KINDS or cls_val in _CONTRADICTION_KINDS:
        return "built-in human-owner lock (requirement/element contradiction)"
    if (
        kind_val in _CONFIRMED_ELEMENT_EDIT_KINDS
        or cls_val in _CONFIRMED_ELEMENT_EDIT_KINDS
        or ctx.get("confirmed_element_edit") is True
        or ctx.get("confirmed_element") is True
    ):
        return "built-in human-owner lock (confirmed-element edit)"
    if _is_destructive_or_push_action(action, ctx):
        resolved_action = (
            action if action is not None else str(ctx.get("action") or "destructive")
        ).strip()
        return (
            f"built-in human-owner lock (destructive/push action {resolved_action!r})"
        )
    return None


def _normalize_agent_name(value: str) -> str:
    low = (value or "").strip().lower()
    if low.startswith("agent:"):
        low = low[len("agent:") :]
    return low


def _normalize_resource_path(resource: str) -> str:
    cleaned = (resource or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _resource_matches_glob(resource: str, pattern: str) -> bool:
    norm_res = _normalize_resource_path(resource)
    norm_pat = _normalize_resource_path(pattern)
    if not norm_res or not norm_pat:
        return False
    if fnmatchcase(norm_res, norm_pat):
        return True
    if norm_pat.endswith("/**"):
        prefix = norm_pat[:-3]
        if norm_res == prefix or norm_res.startswith(prefix + "/"):
            return True
    return False


@implements("COM-3140")
class GuardrailPrecedenceError(ValueError):
    """Raised when static safety verification detects a routing or escalation override of a guardrail."""


# ---------------------------------------------------------------------------
# Layer 1 — org: Circles, Roles, Interaction Modes & DAO Posts
# ---------------------------------------------------------------------------


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must be a non-empty, non-whitespace string")
    return value


def _validate_domain_glob(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("domain ownership glob must be a non-empty path pattern")
    if "\x00" in cleaned:
        raise ValueError(f"domain ownership glob {value!r} must not contain null bytes")
    normalized = cleaned.replace("\\", "/")
    if normalized.startswith("/"):
        raise ValueError(
            f"domain ownership glob {value!r} must be a relative path pattern"
        )
    segments = [seg for seg in normalized.split("/") if seg]
    if not segments or any(seg == ".." for seg in segments):
        raise ValueError(
            f"domain ownership glob {value!r} must be a valid relative ownership path pattern"
        )
    return value


@implements("COM-3140")
class CircleInteraction(BaseModel):
    """Typed Team Topologies interaction between circles."""

    model_config = ConfigDict(extra="forbid")

    target: StrictStr = Field(min_length=1)
    mode: InteractionMode

    @field_validator("target")
    @classmethod
    def _validate_target(cls, value: str) -> str:
        return _require_non_blank(value, "target")


@implements("COM-3140")
class Circle(BaseModel):
    """Organizational circle (team/unit) with Team Topologies type and S3 primary driver."""

    model_config = ConfigDict(extra="forbid")

    id: StrictStr = Field(min_length=1)
    name: StrictStr | None = None
    parent: StrictStr | None = None
    team_type: TeamType
    driver: StrictStr = Field(min_length=1)
    interactions: list[CircleInteraction] = Field(default_factory=list)

    @field_validator("id", "driver")
    @classmethod
    def _validate_non_blank_fields(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator("parent")
    @classmethod
    def _validate_parent(cls, value: str | None) -> str | None:
        if value is not None:
            _require_non_blank(value, "parent")
        return value


@implements("COM-3140")
class OrgRole(BaseModel):
    """Domain-scoped role authority separated from individual agents or posts."""

    model_config = ConfigDict(extra="forbid")

    id: StrictStr = Field(min_length=1)
    circle: StrictStr = Field(min_length=1)
    purpose: StrictStr = Field(min_length=1)
    domains: list[StrictStr] = Field(default_factory=list)
    accountabilities: list[StrictStr] = Field(default_factory=list)
    constraints: list[StrictStr] = Field(default_factory=list)

    @field_validator("id", "circle", "purpose")
    @classmethod
    def _validate_required_fields(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator("domains")
    @classmethod
    def _validate_domains(cls, values: list[str]) -> list[str]:
        return [_validate_domain_glob(v) for v in values]

    @field_validator("accountabilities", "constraints")
    @classmethod
    def _validate_non_blank_items(
        cls, values: list[str], info: ValidationInfo
    ) -> list[str]:
        field_name = info.field_name or "item"
        return [_require_non_blank(v, field_name) for v in values]


@implements("COM-3140", "COM-3144")
class QuotaPledge(BaseModel):
    """Optional pledged subscription/compute quota for OSS DAO posts."""

    model_config = ConfigDict(extra="forbid")

    max_concurrent_slots: StrictInt | None = Field(default=None, ge=1)
    max_tokens_per_day: StrictInt | None = Field(default=None, ge=1)
    model_tier: StrictStr | None = None

    @field_validator("model_tier")
    @classmethod
    def _validate_model_tier(cls, value: str | None) -> str | None:
        if value is not None:
            _require_non_blank(value, "model_tier")
        return value


@implements("COM-3144")
class PostIncumbent(BaseModel):
    """Concrete occupant bound to an :class:`OrgPost` (subscription account, worker pool, or external OSS contributor)."""

    model_config = ConfigDict(extra="forbid")

    id: StrictStr = Field(min_length=1)
    kind: IncumbentKind
    display_name: StrictStr | None = None
    account_ref: StrictStr | None = None

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _require_non_blank(value, "id")

    @field_validator("display_name", "account_ref")
    @classmethod
    def _validate_optional_non_blank(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is not None:
            _require_non_blank(value, info.field_name or "field")
        return value


@implements("COM-3140", "COM-3144")
class OrgPost(BaseModel):
    """W3C ORG Post binding an AI worker, human owner, or DAO contributor to a Role."""

    model_config = ConfigDict(extra="forbid")

    id: StrictStr = Field(min_length=1)
    post_kind: PostKind
    role: StrictStr = Field(min_length=1)
    scope: PostScope = "full"
    quota_pledge: QuotaPledge | None = None
    contribution_credits: StrictStr | None = None
    authority_cap: AuthorityCap
    incumbent: PostIncumbent | None = None

    @field_validator("id", "role")
    @classmethod
    def _validate_required_fields(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator("contribution_credits")
    @classmethod
    def _validate_contribution_credits(cls, value: str | None) -> str | None:
        if value is not None:
            _require_non_blank(value, "contribution_credits")
        return value

    @model_validator(mode="after")
    def _enforce_dao_post_isolation(self) -> OrgPost:
        if self.post_kind == "dao_contributor":
            if self.scope != "oss_only":
                raise ValueError(
                    f"dao_contributor post {self.id!r} must have scope='oss_only', got {self.scope!r}"
                )
            if self.authority_cap not in _DAO_ALLOWED_AUTHORITY_CAPS:
                raise ValueError(
                    f"dao_contributor post {self.id!r} cannot hold authority_cap={self.authority_cap!r}; "
                    f"allowed: {sorted(_DAO_ALLOWED_AUTHORITY_CAPS)}"
                )
        return self


@implements("COM-3140", "COM-3144")
class OrgSection(BaseModel):
    """Layer 1 declarative org topology: circles, roles, and posts."""

    model_config = ConfigDict(extra="forbid")

    circles: list[Circle] = Field(default_factory=list)
    roles: list[OrgRole] = Field(default_factory=list)
    posts: list[OrgPost] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_org_references(self) -> OrgSection:
        circle_ids: set[str] = set()
        for circle in self.circles:
            if circle.id in circle_ids:
                raise ValueError(f"duplicate circle id: {circle.id!r}")
            circle_ids.add(circle.id)

        for circle in self.circles:
            if circle.parent is not None:
                if circle.parent == circle.id:
                    raise ValueError(
                        f"circle {circle.id!r} cannot reference itself as parent"
                    )
                if circle.parent not in circle_ids:
                    raise ValueError(
                        f"circle {circle.id!r} references unknown parent circle {circle.parent!r}"
                    )
            for interaction in circle.interactions:
                if interaction.target == circle.id:
                    raise ValueError(
                        f"circle {circle.id!r} interaction cannot target itself"
                    )
                if interaction.target not in circle_ids:
                    raise ValueError(
                        f"circle {circle.id!r} interaction references unknown target circle {interaction.target!r}"
                    )

        role_ids: set[str] = set()
        for role in self.roles:
            if role.id in role_ids:
                raise ValueError(f"duplicate role id: {role.id!r}")
            if role.circle not in circle_ids:
                raise ValueError(
                    f"role {role.id!r} references unknown circle {role.circle!r}"
                )
            role_ids.add(role.id)

        post_ids: set[str] = set()
        for post in self.posts:
            if post.id in post_ids:
                raise ValueError(f"duplicate post id: {post.id!r}")
            if post.role not in role_ids:
                raise ValueError(
                    f"post {post.id!r} references unknown role {post.role!r}"
                )
            post_ids.add(post.id)

        return self

    def get_circle(self, circle_id: str) -> Circle | None:
        for circle in self.circles:
            if circle.id == circle_id:
                return circle
        return None

    def get_post(self, post_id: str) -> OrgPost | None:
        for post in self.posts:
            if post.id == post_id:
                return post
        return None

    def get_role(self, role_id: str) -> OrgRole | None:
        for role in self.roles:
            if role.id == role_id:
                return role
        return None


# ---------------------------------------------------------------------------
# Layer 2 — guardrails: Cedar-style Invariants & Agent Handoff Safety
# ---------------------------------------------------------------------------


@implements("COM-3140", "COM-3145")
class GuardrailPredicate(BaseModel):
    """Typed guardrail match predicate over principal post, action, resource, and context."""

    model_config = ConfigDict(extra="forbid")

    audience: Literal["team", "owner"] | None = None
    category: Literal["technical", "product"] | None = None
    kind: StrictStr | None = None
    kind_in: list[StrictStr] | None = None
    class_in: list[StrictStr] | None = None
    agent_in: list[StrictStr] | None = None
    source_prefix_in: list[StrictStr] | None = None
    tags_any: list[StrictStr] | None = None
    post_kind_in: list[PostKind] | None = None
    scope_in: list[PostScope] | None = None
    action_in: list[StrictStr] | None = None
    resource_outside: list[StrictStr] | None = None
    resource_matches: list[StrictStr] | None = None
    any_of: list[GuardrailPredicate] | None = None
    all_of: list[GuardrailPredicate] | None = None

    def matches(
        self,
        *,
        question: Question | None = None,
        post: OrgPost | None = None,
        resource: str | None = None,
        action: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> bool:
        """Return ``True`` when every populated condition in this predicate matches."""
        ctx = _merge_guardrail_context(question=question, context=context)

        if self.audience is not None:
            resolved_audience = (
                str(context["audience"]).strip().lower()
                if context and "audience" in context and context["audience"] is not None
                else (
                    str(getattr(question, "audience", "team")).strip().lower()
                    if question is not None
                    else str(ctx.get("audience") or "").strip().lower()
                )
            )
            if resolved_audience != self.audience:
                return False
        if self.category is not None:
            resolved_category = (
                str(context["category"]).strip().lower()
                if context and "category" in context and context["category"] is not None
                else (
                    (question.category or "").strip().lower()
                    if question is not None
                    else str(ctx.get("category") or "").strip().lower()
                )
            )
            if resolved_category != self.category:
                return False
        if self.kind is not None:
            q_kind = str(ctx.get("kind") or "").strip().lower()
            if q_kind != self.kind.strip().lower():
                return False
        if self.kind_in is not None:
            q_kind = str(ctx.get("kind") or "").strip().lower()
            if q_kind not in {k.strip().lower() for k in self.kind_in}:
                return False
        if self.class_in is not None:
            q_cls = (
                str(ctx.get("class") or ctx.get("escalation_class") or "")
                .strip()
                .lower()
            )
            if q_cls not in {c.strip().lower() for c in self.class_in}:
                return False
        if self.agent_in is not None:
            allowed_agents = {_normalize_agent_name(a) for a in self.agent_in}
            candidates = {
                _normalize_agent_name(str(ctx.get("agent") or "")),
                _normalize_agent_name(str(ctx.get("role") or "")),
            }
            if question is not None:
                candidates.add(_normalize_agent_name(question.agent))
            candidates.discard("")
            if not (candidates & allowed_agents):
                return False
        if self.source_prefix_in is not None:
            source_low = (
                str(context["source"]).strip().lower()
                if context and "source" in context and context["source"] is not None
                else (
                    (question.source or "").strip().lower()
                    if question is not None
                    else str(ctx.get("source") or "").strip().lower()
                )
            )
            if not any(source_low.startswith(p.lower()) for p in self.source_prefix_in):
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
        if self.post_kind_in is not None:
            resolved_kind = (
                post.post_kind
                if post is not None
                else str(ctx.get("post_kind") or "").strip().lower()
            )
            if resolved_kind not in self.post_kind_in:
                return False
        if self.scope_in is not None:
            resolved_scope = (
                post.scope
                if post is not None
                else str(ctx.get("scope") or "").strip().lower()
            )
            if resolved_scope not in self.scope_in:
                return False
        if self.action_in is not None:
            resolved_action = (action or str(ctx.get("action") or "")).strip().lower()
            if resolved_action not in {a.strip().lower() for a in self.action_in}:
                return False
        if self.resource_outside is not None:
            resolved_res = (
                resource if resource is not None else str(ctx.get("resource") or "")
            )
            if not resolved_res:
                return False
            if any(
                _resource_matches_glob(resolved_res, pat)
                for pat in self.resource_outside
            ):
                return False
        if self.resource_matches is not None:
            resolved_res = (
                resource if resource is not None else str(ctx.get("resource") or "")
            )
            if not resolved_res:
                return False
            if not any(
                _resource_matches_glob(resolved_res, pat)
                for pat in self.resource_matches
            ):
                return False
        if self.any_of is not None:
            if not any(
                sub.matches(
                    question=question,
                    post=post,
                    resource=resource,
                    action=action,
                    context=context,
                )
                for sub in self.any_of
            ):
                return False
        if self.all_of is not None:
            if not all(
                sub.matches(
                    question=question,
                    post=post,
                    resource=resource,
                    action=action,
                    context=context,
                )
                for sub in self.all_of
            ):
                return False
        return True


GuardrailPredicate.model_rebuild()


@implements("COM-3140", "COM-3145")
class GuardrailRule(BaseModel):
    """Single Cedar-style guardrail invariant."""

    model_config = ConfigDict(extra="forbid")

    id: StrictStr = Field(min_length=1)
    effect: GuardrailEffect
    when: GuardrailPredicate
    reason: StrictStr | None = None

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _require_non_blank(value, "id")


@implements("COM-3140", "COM-3148")
class GuardrailsSection(BaseModel):
    """Layer 2 guardrails and A2A delegation safety settings."""

    model_config = ConfigDict(extra="forbid")

    max_delegation_depth: StrictInt = Field(default=3, ge=1)
    enforce_chain_custody: StrictBool = True
    no_borrowed_authority: StrictBool = True
    max_tokens_per_element: StrictInt | None = Field(default=None, ge=1)
    max_retries_per_element: StrictInt | None = Field(default=None, ge=0)
    rules: list[GuardrailRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_unique_guardrail_ids(self) -> GuardrailsSection:
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"duplicate guardrail rule id: {rule.id!r}")
            seen.add(rule.id)
        return self


# ---------------------------------------------------------------------------
# Layer 3 — routing: DMN FIRST-hit & Alertmanager Inhibit Rules
# ---------------------------------------------------------------------------


@implements("COM-3140", "COM-3149")
class OrgRoutingMatch(MatchPredicate):
    """Typed Layer 3 match predicate extending ``MatchPredicate`` with ``post_kind_in``."""

    model_config = ConfigDict(extra="forbid")

    post_kind_in: list[PostKind] | None = None
    any_of: Sequence[OrgRoutingMatch] | None = None

    def matches(self, question: Question, *, post: OrgPost | None = None) -> bool:
        if self.any_of is not None:
            base = self.model_copy(update={"any_of": None})
            if not super(OrgRoutingMatch, base).matches(question):
                return False
        elif not super().matches(question):
            return False
        if self.post_kind_in is not None:
            ctx = question.context or {}
            resolved_kind = (
                post.post_kind
                if post is not None
                else str(ctx.get("post_kind") or "").strip().lower()
            )
            if resolved_kind not in self.post_kind_in:
                return False
        if self.any_of is not None:
            if not any(sub.matches(question, post=post) for sub in self.any_of):
                return False
        return True


OrgRoutingMatch.model_rebuild()


@implements("COM-3140", "COM-3150")
class InhibitRule(BaseModel):
    """Alertmanager-style inhibition rule suppressing secondary symptoms during active root causes."""

    model_config = ConfigDict(extra="forbid")

    source_match: OrgRoutingMatch
    target_match: OrgRoutingMatch
    equal: list[StrictStr] = Field(default_factory=list)

    def inhibits(
        self,
        question: Question,
        active_signals: Sequence[Question],
        *,
        post: OrgPost | None = None,
    ) -> Question | None:
        """Return the active root-cause signal that inhibits ``question``, or ``None``."""
        if not self.target_match.matches(question, post=post):
            return None
        q_ctx = question.context or {}
        for signal in active_signals:
            if not self.source_match.matches(signal):
                continue
            s_ctx = signal.context or {}
            if all(
                k in s_ctx and k in q_ctx and s_ctx[k] == q_ctx[k] for k in self.equal
            ):
                return signal
        return None


@implements("COM-3140", "COM-3149")
class OrgRoutingRule(BaseModel):
    """Declarative Layer 3 routing rule (supports both flat blueprint fields and nested ``action``)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: StrictStr = Field(min_length=1)
    match: OrgRoutingMatch = Field(default_factory=OrgRoutingMatch)
    owner: RoutingOwner = "operator-on-duty"
    mode: RoutingMode = "propose"
    escalate_after_attempts: StrictInt | None = Field(default=None, ge=0)
    escalate_to: StrictStr | None = None
    on_repeat: OnRepeatAction | None = None
    never_auto: StrictBool = False
    continue_eval: StrictBool = Field(default=False, alias="continue")

    @model_validator(mode="before")
    @classmethod
    def _unpack_nested_action(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "action" not in data:
            return data
        action = data.get("action")
        if not isinstance(action, dict):
            return data
        merged = {k: v for k, v in data.items() if k != "action"}
        for key, value in action.items():
            merged.setdefault(key, value)
        return merged


@implements("COM-3140", "COM-3149", "COM-3150")
class OrgRoutingSection(BaseModel):
    """Layer 3 routing section with DMN ``FIRST`` hit policy and Alertmanager ``inhibit_rules``."""

    model_config = ConfigDict(extra="forbid")

    hit_policy: Literal["first"] = "first"
    inhibit_rules: list[InhibitRule] = Field(default_factory=list)
    group_by: list[StrictStr] = Field(default_factory=list)
    rules: list[OrgRoutingRule] = Field(default_factory=list)
    fallback: OrgRoutingRule | None = None

    @model_validator(mode="after")
    def _validate_unique_rule_ids(self) -> OrgRoutingSection:
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"duplicate org routing rule id: {rule.id!r}")
            seen.add(rule.id)
        if self.fallback is not None and self.fallback.id in seen:
            raise ValueError(
                f"fallback rule id {self.fallback.id!r} collides with a routing rule id"
            )
        return self


# ---------------------------------------------------------------------------
# Layer 4 — escalation: PagerDuty Ladders, BPMN 2.0 Semantics & DACI
# ---------------------------------------------------------------------------


@implements("COM-3140", "COM-3147")
class EscalationOnRepeat(BaseModel):
    """Deterministic on-repeat controls for an escalation tier."""

    model_config = ConfigDict(extra="forbid")

    file_bug: StrictBool = False
    auto_approve_if_technical: StrictBool = False
    close_question: StrictBool = False


@implements("COM-3140", "COM-3147", "COM-3151")
class EscalationTier(BaseModel):
    """Single tier in a PagerDuty-style escalation ladder with BPMN 2.0 ``interrupting`` semantics."""

    model_config = ConfigDict(extra="forbid")

    level: StrictInt = Field(ge=1)
    owner: RoutingOwner
    max_attempts: StrictInt = Field(default=0, ge=0)
    timeout_minutes: StrictInt | None = Field(default=None, ge=1)
    interrupting: StrictBool = False
    on_repeat: EscalationOnRepeat | None = None


@implements("COM-3140", "COM-3147")
class DaciMap(BaseModel):
    """Optional DACI accountability map separating execution drivers from approvers."""

    model_config = ConfigDict(extra="forbid")

    driver: StrictStr = Field(min_length=1)
    approver: StrictStr = Field(min_length=1)
    contributor: list[StrictStr] = Field(default_factory=list)
    informed: list[StrictStr] = Field(default_factory=list)

    @field_validator("driver", "approver")
    @classmethod
    def _validate_non_blank_roles(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator("contributor", "informed")
    @classmethod
    def _validate_non_blank_entries(
        cls, values: list[str], info: ValidationInfo
    ) -> list[str]:
        field_name = info.field_name or "item"
        return [_require_non_blank(v, field_name) for v in values]

    @model_validator(mode="after")
    def _validate_driver_not_approver(self) -> DaciMap:
        if self.driver.strip().lower() == self.approver.strip().lower():
            raise ValueError(
                f"daci driver and approver must be distinct roles; got {self.driver!r}"
            )
        return self


@implements("COM-3140", "COM-3147", "COM-3151")
class EscalationLadder(BaseModel):
    """Ordered escalation ladder with tiers and optional DACI map."""

    model_config = ConfigDict(extra="forbid")

    tiers: list[EscalationTier] = Field(min_length=1)
    daci: DaciMap | None = None

    @model_validator(mode="after")
    def _validate_monotonic_levels(self) -> EscalationLadder:
        prev_level = 0
        for tier in self.tiers:
            if tier.level <= prev_level:
                raise ValueError(
                    f"escalation ladder tiers must have strictly increasing levels; "
                    f"got {tier.level} after {prev_level}"
                )
            prev_level = tier.level
        return self


@implements("COM-3140")
class EscalationSection(BaseModel):
    """Layer 4 escalation ladders."""

    model_config = ConfigDict(extra="forbid")

    ladders: dict[StrictStr, EscalationLadder] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Unified 4-Section Root Schema
# ---------------------------------------------------------------------------


@implements("COM-3140")
class OrgGovernanceConfig(BaseModel):
    """Unified four-section declarative org governance configuration."""

    model_config = ConfigDict(extra="forbid")

    version: StrictStr = Field(default="1.0", min_length=1)
    org: OrgSection
    guardrails: GuardrailsSection
    routing: OrgRoutingSection
    escalation: EscalationSection

    @model_validator(mode="before")
    @classmethod
    def _require_mapping(cls, data: Any) -> Any:
        if not isinstance(data, (dict, OrgGovernanceConfig)):
            raise ValueError("org_governance must be a mapping")
        return data

    @model_validator(mode="after")
    def _validate_cross_section_references(self) -> OrgGovernanceConfig:
        ladders = self.escalation.ladders
        all_rules = list(self.routing.rules)
        if self.routing.fallback is not None:
            all_rules.append(self.routing.fallback)
        for rule in all_rules:
            target = rule.escalate_to
            if target is None:
                continue
            if target not in VALID_ROUTING_OWNERS and target not in ladders:
                raise ValueError(
                    f"routing rule {rule.id!r} references unknown escalate_to target {target!r} "
                    f"(unknown escalation target or ladder)"
                )
        return self


def _resolve_preset_path(filename: str) -> Path:
    """Resolve a preset YAML from ``presets/`` or any installed ``plugins/*/presets/``."""
    repo_root = Path(__file__).resolve().parents[2]
    direct = repo_root / "presets" / filename
    if direct.is_file():
        return direct
    plugins_dir = repo_root / "plugins"
    if plugins_dir.is_dir():
        for pdir in sorted(plugins_dir.iterdir()):
            candidate = pdir / "presets" / filename
            if candidate.is_file():
                return candidate
    return direct


DEFAULT_ENTERPRISE_PRESET_PATH = _resolve_preset_path("enterprise.yaml")
DEFAULT_SOLO_PRESET_PATH = Path(__file__).resolve().parents[2] / "presets" / "solo.yaml"
DEFAULT_TEAM_PRESET_PATH = _resolve_preset_path("team.yaml")


@implements("COM-3196")
def load_enterprise_preset(
    path: str | Path | None = None,
) -> OrgGovernanceConfig:
    """Load and validate the declarative Enterprise topology preset."""
    preset_path = (
        _resolve_preset_path("enterprise.yaml") if path is None else Path(path)
    )
    data = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"enterprise preset {preset_path} must contain a YAML mapping")
    raw_org_gov = data.get("org_governance", data)
    config = load_org_governance(raw_org_gov)
    verify_guardrail_precedence(config)
    return config


@implements("COM-3204", "COM-3209")
def load_solo_preset(
    path: str | Path | None = None,
) -> OrgGovernanceConfig:
    """Load and validate the declarative Solo single-shot preset."""
    preset_path = DEFAULT_SOLO_PRESET_PATH if path is None else Path(path)
    data = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"solo preset {preset_path} must contain a YAML mapping")
    raw_org_gov = data.get("org_governance", data)
    config = load_org_governance(raw_org_gov)
    verify_guardrail_precedence(config)
    return config


@implements("COM-3210")
def load_team_preset(
    path: str | Path | None = None,
) -> OrgGovernanceConfig:
    """Load and validate the declarative Team topology preset."""
    preset_path = _resolve_preset_path("team.yaml") if path is None else Path(path)
    data = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"team preset {preset_path} must contain a YAML mapping")
    raw_org_gov = data.get("org_governance", data)
    config = load_org_governance(raw_org_gov)
    verify_guardrail_precedence(config)
    return config


@implements("COM-3140", "COM-3144", "COM-3147")
def load_org_governance(raw: Any) -> OrgGovernanceConfig:
    """Validate a four-section ``org_governance`` YAML string, mapping, or model via Pydantic v2."""
    if isinstance(raw, OrgGovernanceConfig):
        return raw
    data = yaml.safe_load(raw) if isinstance(raw, str) else raw
    if (
        isinstance(data, dict)
        and set(data.keys()) == {"org_governance"}
        and isinstance(data["org_governance"], dict)
    ):
        data = data["org_governance"]
    return OrgGovernanceConfig.model_validate(data)


# ---------------------------------------------------------------------------
# Static Guardrail Precedence Verification
# ---------------------------------------------------------------------------


def _expand_guardrail_branches(pred: GuardrailPredicate) -> list[dict[str, Any]]:
    """Flatten ``any_of``/``all_of`` into atomic conjunction dicts for static overlap analysis."""
    base: dict[str, Any] = {}
    for field_name in (
        "audience",
        "category",
        "kind",
        "kind_in",
        "class_in",
        "agent_in",
        "source_prefix_in",
        "tags_any",
        "post_kind_in",
        "scope_in",
        "action_in",
        "resource_outside",
        "resource_matches",
    ):
        val = getattr(pred, field_name)
        if val is not None:
            base[field_name] = val

    branches: list[dict[str, Any]] = [base]

    if pred.all_of:
        for sub in pred.all_of:
            sub_branches = _expand_guardrail_branches(sub)
            next_branches: list[dict[str, Any]] = []
            for b in branches:
                for sb in sub_branches:
                    merged = dict(b)
                    merged.update(sb)
                    next_branches.append(merged)
            branches = next_branches

    if pred.any_of:
        next_branches = []
        for b in branches:
            for sub in pred.any_of:
                for sb in _expand_guardrail_branches(sub):
                    merged = dict(b)
                    merged.update(sb)
                    next_branches.append(merged)
        branches = next_branches

    return [b for b in branches if b]


def _expand_routing_branches(pred: OrgRoutingMatch) -> list[dict[str, Any]]:
    """Flatten routing match predicate (including ``any_of``) into atomic conjunction dicts."""
    base: dict[str, Any] = {}
    for field_name in (
        "audience",
        "category",
        "kind",
        "kind_in",
        "class_in",
        "agent_in",
        "source_prefix_in",
        "tags_any",
        "post_kind_in",
    ):
        val = getattr(pred, field_name)
        if val is not None:
            base[field_name] = val

    if not pred.any_of:
        return [base]

    out: list[dict[str, Any]] = []
    for sub in pred.any_of:
        for sb in _expand_routing_branches(sub):
            merged = dict(base)
            merged.update(sb)
            out.append(merged)
    return out


def _as_lower_set(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value.strip().lower()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(v).strip().lower() for v in value if str(v).strip()}
    return set()


def _branch_targets_guardrail(
    routing_branch: dict[str, Any], guardrail_branch: dict[str, Any]
) -> bool:
    """Return True when ``routing_branch`` statically targets or overrides ``guardrail_branch``."""
    # Empty wildcard routing rule in routing.rules overlaps any guardrail.
    if not routing_branch:
        return True

    # Check if routing_branch explicitly contradicts any constrained guardrail field (disjoint).
    for scalar_key in ("audience", "category"):
        if scalar_key in routing_branch and scalar_key in guardrail_branch:
            if (
                str(routing_branch[scalar_key]).lower()
                != str(guardrail_branch[scalar_key]).lower()
            ):
                return False

    # Normalize kind / kind_in into a single set comparison.
    r_kinds = _as_lower_set(routing_branch.get("kind")) | _as_lower_set(
        routing_branch.get("kind_in")
    )
    g_kinds = _as_lower_set(guardrail_branch.get("kind")) | _as_lower_set(
        guardrail_branch.get("kind_in")
    )
    if r_kinds and g_kinds and not (r_kinds & g_kinds):
        return False

    # Check if routing_branch explicitly matches at least one protected dimension of guardrail_branch.
    if "audience" in routing_branch and "audience" in guardrail_branch:
        if (
            str(routing_branch["audience"]).lower()
            == str(guardrail_branch["audience"]).lower()
        ):
            return True
    if "category" in routing_branch and "category" in guardrail_branch:
        if (
            str(routing_branch["category"]).lower()
            == str(guardrail_branch["category"]).lower()
        ):
            return True
    if r_kinds and g_kinds and (r_kinds & g_kinds):
        return True

    for set_key in (
        "class_in",
        "agent_in",
        "source_prefix_in",
        "tags_any",
        "post_kind_in",
    ):
        if set_key in routing_branch and set_key in guardrail_branch:
            if _as_lower_set(routing_branch[set_key]) & _as_lower_set(
                guardrail_branch[set_key]
            ):
                return True

    return False


def _rule_overrides_guardrail(rule: OrgRoutingRule, guardrail: GuardrailRule) -> bool:
    """Return True when ``rule``'s action violates a ``forbid`` or ``require_human`` guardrail."""
    if guardrail.effect == "require_human":
        return (
            rule.owner != "human"
            or rule.mode != "escalate_owner"
            or not rule.never_auto
        )
    if guardrail.effect == "forbid":
        return rule.mode == "answer" or not rule.never_auto
    return False


@implements("COM-3140")
def verify_guardrail_precedence(config: OrgGovernanceConfig) -> None:
    """Statically verify that no routing or escalation rule overrides a ``forbid`` or ``require_human`` guardrail.

    Raises :class:`GuardrailPrecedenceError` (a ``ValueError`` subclass) with a descriptive
    message naming the conflicting rule/ladder and guardrail ID.
    """
    blocking_guardrails = [
        g for g in config.guardrails.rules if g.effect in ("forbid", "require_human")
    ]
    has_require_human = any(g.effect == "require_human" for g in blocking_guardrails)

    # 1. Verify no routing rule statically overrides a forbid or require_human guardrail.
    for rule in config.routing.rules:
        r_branches = _expand_routing_branches(rule.match)
        for guardrail in blocking_guardrails:
            g_branches = _expand_guardrail_branches(guardrail.when)
            overlaps = any(
                _branch_targets_guardrail(rb, gb)
                for rb in r_branches
                for gb in g_branches
            )
            if not overlaps:
                continue
            if _rule_overrides_guardrail(rule, guardrail):
                raise GuardrailPrecedenceError(
                    f"routing rule {rule.id!r} (owner={rule.owner!r}, mode={rule.mode!r}, "
                    f"never_auto={rule.never_auto}) overrides {guardrail.effect} guardrail {guardrail.id!r}"
                )
            # Even if owner == "human", escalating into a ladder with non-human tiers or auto-approve violates require_human.
            if (
                guardrail.effect == "require_human"
                and rule.escalate_to is not None
                and rule.escalate_to in config.escalation.ladders
            ):
                ladder = config.escalation.ladders[rule.escalate_to]
                for tier in ladder.tiers:
                    if tier.owner != "human" or (
                        tier.on_repeat is not None
                        and tier.on_repeat.auto_approve_if_technical
                    ):
                        raise GuardrailPrecedenceError(
                            f"routing rule {rule.id!r} escalates to ladder {rule.escalate_to!r} "
                            f"(tier {tier.level} owner={tier.owner!r}) which overrides "
                            f"require_human guardrail {guardrail.id!r}"
                        )

    # 2. Verify no escalation ladder overrides a forbid or require_human guardrail.
    for ladder_id, ladder in config.escalation.ladders.items():
        seen_human_tier = False
        for tier in ladder.tiers:
            if seen_human_tier and tier.owner != "human":
                raise GuardrailPrecedenceError(
                    f"escalation ladder {ladder_id!r} tier {tier.level} delegates back from human "
                    f"to non-human owner {tier.owner!r}, overriding require_human guardrails"
                )
            if tier.owner == "human":
                seen_human_tier = True
                if (
                    tier.on_repeat is not None
                    and tier.on_repeat.auto_approve_if_technical
                ):
                    raise GuardrailPrecedenceError(
                        f"escalation ladder {ladder_id!r} tier {tier.level} (owner='human') sets "
                        f"on_repeat.auto_approve_if_technical=True, overriding require_human guardrails"
                    )
            if (
                has_require_human
                and tier.on_repeat is not None
                and tier.on_repeat.auto_approve_if_technical
                and tier.owner == "human"
            ):
                raise GuardrailPrecedenceError(
                    f"escalation ladder {ladder_id!r} tier {tier.level} overrides require_human guardrail"
                )


# ---------------------------------------------------------------------------
# Runtime Evaluators for Unit Matrix (DAO Posts, Cedar, DMN + Inhibit, BPMN)
# ---------------------------------------------------------------------------


@implements("COM-3140", "COM-3145", "COM-3148")
@dataclass(frozen=True)
class GuardrailEvaluation:
    """Result of evaluating Layer 2 guardrails and DAO post isolation."""

    allowed: bool
    effect: GuardrailEffect | None = None
    rule_id: str | None = None
    reason: str = ""
    never_auto: bool = False


@implements("COM-3140", "COM-3146")
@dataclass(frozen=True)
class EffectiveAuthority:
    """Effective authority computed across a delegation chain (A2A no-borrowed-authority)."""

    allowed: bool
    authority_cap: AuthorityCap | None
    scope: PostScope | None
    delegation_depth: int
    reason: str = ""
    chain_id: str | None = None
    initiator: str | None = None


@implements("COM-3140", "COM-3149", "COM-3150")
@dataclass(frozen=True)
class OrgGovernanceDecision:
    """Result of evaluating Cedar guardrails -> Alertmanager inhibit_rules -> DMN FIRST-hit routing."""

    allowed: bool
    owner: RoutingOwner | None
    mode: RoutingMode | None
    rule_id: str
    never_auto: bool = False
    escalate_to: str | None = None
    guardrail_effect: GuardrailEffect | None = None
    guardrail_rule_id: str | None = None
    inhibited: bool = False
    inhibited_by: str | None = None
    observer_rule_ids: tuple[str, ...] = ()
    group_key: str | None = None


@implements("COM-3140", "COM-3147", "COM-3151")
@dataclass(frozen=True)
class EscalationTransition:
    """Result of advancing a PagerDuty/BPMN 2.0 escalation ladder."""

    ladder_id: str
    from_level: int
    to_level: int
    owner: RoutingOwner
    interrupting: bool
    workflow_action: Literal["retry_current_tier", "continue_or_pause", "abort_plan"]
    escalated: bool
    exhausted: bool = False
    on_repeat: EscalationOnRepeat | None = None
    daci: DaciMap | None = None


_DAO_PRIVILEGED_ENV_VALUES: frozenset[str] = frozenset(
    {"privileged", "prod", "production", "root", "host", "admin"}
)


def _is_privileged_verification_env(ctx: dict[str, Any]) -> bool:
    if ctx.get("privileged") is True or ctx.get("privileged_env") is True:
        return True
    if ctx.get("unprivileged") is False:
        return True
    for key in ("verification_env", "env"):
        raw = ctx.get(key)
        if isinstance(raw, str) and raw.strip().lower() in _DAO_PRIVILEGED_ENV_VALUES:
            return True
    return False


def _check_builtin_dao_resource_boundary(
    config: OrgGovernanceConfig,
    *,
    post: OrgPost | None = None,
    resource: str | None = None,
    context: dict[str, Any] | None = None,
) -> GuardrailEvaluation | None:
    ctx = context or {}
    is_dao = (
        post.post_kind == "dao_contributor"
        if post is not None
        else str(ctx.get("post_kind") or "").strip().lower() == "dao_contributor"
    )
    if not is_dao:
        return None
    principal_label = post.id if post is not None else "dao_contributor"
    if _is_privileged_verification_env(ctx):
        return GuardrailEvaluation(
            allowed=False,
            effect="forbid",
            rule_id="builtin-dao-unprivileged-env",
            reason=(
                f"dao_contributor post {principal_label!r} requires an unprivileged "
                "verification environment"
            ),
            never_auto=True,
        )
    resolved_res = resource if resource is not None else str(ctx.get("resource") or "")
    if not resolved_res:
        return None
    if any(
        _resource_matches_glob(resolved_res, pat)
        for pat in _DAO_FORBIDDEN_RESOURCE_PATTERNS
    ):
        return GuardrailEvaluation(
            allowed=False,
            effect="forbid",
            rule_id="builtin-dao-oss-isolation",
            reason=f"dao_contributor post {principal_label!r} cannot access private resource {resolved_res!r}",
            never_auto=True,
        )
    if post is not None:
        role = config.org.get_role(post.role)
        if role is not None and role.domains:
            if not any(
                _resource_matches_glob(resolved_res, dom) for dom in role.domains
            ):
                return GuardrailEvaluation(
                    allowed=False,
                    effect="forbid",
                    rule_id="builtin-dao-domain-boundary",
                    reason=(
                        f"dao_contributor post {post.id!r} resource {resolved_res!r} "
                        f"is outside role domains {role.domains}"
                    ),
                    never_auto=True,
                )
    return None


@implements("COM-3140", "COM-3145")
def check_post_access(
    config: OrgGovernanceConfig,
    post_id: str,
    *,
    resource: str | None = None,
    action: str | None = None,
    context: dict[str, Any] | None = None,
) -> GuardrailEvaluation:
    """Evaluate DAO Post isolation, built-in human-owner locks, and Cedar guardrails for a post."""
    post = config.org.get_post(post_id)
    if post is None:
        return GuardrailEvaluation(
            allowed=False,
            effect="forbid",
            rule_id="builtin-unknown-post",
            reason=f"unknown post_id: {post_id!r}",
            never_auto=True,
        )

    # 1. Custom forbid guardrails.
    for rule in config.guardrails.rules:
        if rule.effect != "forbid":
            continue
        if rule.when.matches(
            post=post, resource=resource, action=action, context=context
        ):
            return GuardrailEvaluation(
                allowed=False,
                effect="forbid",
                rule_id=rule.id,
                reason=rule.reason or f"blocked by guardrail {rule.id}",
                never_auto=True,
            )

    # 2. Built-in DAO Post isolation: dao_contributor posts cannot read secrets, local YAML config,
    #    release keys, or escape their role's declared OSS domains.
    dao_block = _check_builtin_dao_resource_boundary(
        config, post=post, resource=resource, context=context
    )
    if dao_block is not None:
        return dao_block

    # 3. Custom require_human guardrails.
    for rule in config.guardrails.rules:
        if rule.effect != "require_human":
            continue
        if rule.when.matches(
            post=post, resource=resource, action=action, context=context
        ):
            return GuardrailEvaluation(
                allowed=False,
                effect="require_human",
                rule_id=rule.id,
                reason=rule.reason or f"blocked by guardrail {rule.id}",
                never_auto=True,
            )

    # 4. Built-in human-owner lock (non-overridable even when guardrails.rules is empty).
    lock_reason = _matches_builtin_human_owner_lock(action=action, context=context)
    if lock_reason is not None:
        return GuardrailEvaluation(
            allowed=False,
            effect="require_human",
            rule_id="builtin-human-owner-lock",
            reason=lock_reason,
            never_auto=True,
        )

    # 5. Custom circuit_break guardrails.
    for rule in config.guardrails.rules:
        if rule.effect != "circuit_break":
            continue
        if rule.when.matches(
            post=post, resource=resource, action=action, context=context
        ):
            return GuardrailEvaluation(
                allowed=False,
                effect="circuit_break",
                rule_id=rule.id,
                reason=rule.reason or f"blocked by guardrail {rule.id}",
                never_auto=True,
            )

    return GuardrailEvaluation(allowed=True)


@implements("COM-3140", "COM-3146")
def resolve_delegation_authority(
    config: OrgGovernanceConfig,
    chain_post_ids: Sequence[str],
    *,
    chain_id: str | None = None,
    elevated_by_gate: bool = False,
) -> EffectiveAuthority:
    """Compute effective authority across a delegation chain enforcing A2A no-borrowed-authority."""
    resolved_chain_id = chain_id.strip() if isinstance(chain_id, str) else None
    if not chain_post_ids:
        return EffectiveAuthority(
            allowed=False,
            authority_cap=None,
            scope=None,
            delegation_depth=0,
            reason="delegation chain must not be empty",
            chain_id=resolved_chain_id or None,
            initiator=None,
        )

    initiator = chain_post_ids[0]
    depth = len(chain_post_ids) - 1

    if config.guardrails.enforce_chain_custody:
        if chain_id is not None and not resolved_chain_id:
            return EffectiveAuthority(
                allowed=False,
                authority_cap=None,
                scope=None,
                delegation_depth=depth,
                reason="chain_id must be a non-empty string when enforce_chain_custody is enabled",
                chain_id=None,
                initiator=initiator,
            )
        if not str(initiator).strip():
            return EffectiveAuthority(
                allowed=False,
                authority_cap=None,
                scope=None,
                delegation_depth=depth,
                reason="delegation initiator must be a non-empty post_id when enforce_chain_custody is enabled",
                chain_id=resolved_chain_id or None,
                initiator=None,
            )

    if depth > config.guardrails.max_delegation_depth:
        return EffectiveAuthority(
            allowed=False,
            authority_cap=None,
            scope=None,
            delegation_depth=depth,
            reason=(
                f"delegation depth {depth} exceeds max_delegation_depth="
                f"{config.guardrails.max_delegation_depth}"
            ),
            chain_id=resolved_chain_id or None,
            initiator=initiator,
        )

    posts: list[OrgPost] = []
    for pid in chain_post_ids:
        post = config.org.get_post(pid)
        if post is None:
            return EffectiveAuthority(
                allowed=False,
                authority_cap=None,
                scope=None,
                delegation_depth=depth,
                reason=f"unknown post_id in delegation chain: {pid!r}",
                chain_id=resolved_chain_id or None,
                initiator=initiator,
            )
        posts.append(post)

    if config.guardrails.no_borrowed_authority and not elevated_by_gate:
        min_level = min(AUTHORITY_CAP_LEVELS[p.authority_cap] for p in posts)
        eff_cap = _LEVEL_TO_AUTHORITY_CAP[min_level]
        eff_scope: PostScope = (
            "oss_only" if any(p.scope == "oss_only" for p in posts) else "full"
        )
    else:
        eff_cap = posts[-1].authority_cap
        eff_scope = posts[-1].scope

    return EffectiveAuthority(
        allowed=True,
        authority_cap=eff_cap,
        scope=eff_scope,
        delegation_depth=depth,
        chain_id=resolved_chain_id or None,
        initiator=initiator,
    )


@implements("COM-3148")
def check_cost_retry_circuit_breaker(
    config: OrgGovernanceConfig,
    *,
    tokens_spent: int = 0,
    retries_spent: int = 0,
) -> GuardrailEvaluation:
    """Enforce per-element cost and retry circuit breakers configured on ``GuardrailsSection``."""
    max_tokens = config.guardrails.max_tokens_per_element
    if max_tokens is not None and tokens_spent >= max_tokens:
        return GuardrailEvaluation(
            allowed=False,
            effect="circuit_break",
            rule_id="builtin-cost-circuit-breaker",
            reason=(
                f"tokens_spent ({tokens_spent}) reached max_tokens_per_element ({max_tokens})"
            ),
            never_auto=True,
        )

    max_retries = config.guardrails.max_retries_per_element
    if max_retries is not None and retries_spent >= max_retries:
        return GuardrailEvaluation(
            allowed=False,
            effect="circuit_break",
            rule_id="builtin-retry-circuit-breaker",
            reason=(
                f"retries_spent ({retries_spent}) reached max_retries_per_element ({max_retries})"
            ),
            never_auto=True,
        )

    return GuardrailEvaluation(allowed=True)


def _resolve_group_by_field(
    field: str,
    question: Question,
    *,
    post: OrgPost | None = None,
) -> str:
    key = field.strip()
    if not key:
        return ""
    ctx = question.context or {}
    if key in ctx and ctx[key] is not None:
        raw_val = ctx[key]
        if isinstance(raw_val, (list, tuple, set, frozenset)):
            return ",".join(
                sorted(str(v).strip().lower() for v in raw_val if str(v).strip())
            )
        return str(raw_val).strip().lower()
    if (
        key == "class"
        and "escalation_class" in ctx
        and ctx["escalation_class"] is not None
    ):
        return str(ctx["escalation_class"]).strip().lower()
    if post is not None:
        if key == "post_id":
            return post.id.strip().lower()
        if key == "post_kind":
            return post.post_kind.strip().lower()
        if key == "role":
            return post.role.strip().lower()
        if key == "scope":
            return post.scope.strip().lower()
    if key == "agent":
        return _normalize_agent_name(question.agent)
    if key in ("audience", "category", "source", "status", "id"):
        return str(getattr(question, key, "") or "").strip().lower()
    return ""


@implements("COM-3150")
def compute_group_dedup_key(
    config: OrgGovernanceConfig,
    question: Question,
    *,
    post: OrgPost | None = None,
) -> str | None:
    """Compute a deterministic deduplication key from ``routing.group_by`` over ``question`` and ``post``."""
    if not config.routing.group_by:
        return None
    parts = [
        f"{field.strip()}={_resolve_group_by_field(field, question, post=post)}"
        for field in config.routing.group_by
        if field.strip()
    ]
    if not parts:
        return None
    return "|".join(parts)


@implements("COM-3140", "COM-3145", "COM-3148", "COM-3149", "COM-3150")
def evaluate_org_governance(
    config: OrgGovernanceConfig,
    question: Question,
    *,
    post_id: str | None = None,
    resource: str | None = None,
    action: str | None = None,
    context: dict[str, Any] | None = None,
    active_signals: Sequence[Question] = (),
    tokens_spent: int | None = None,
    retries_spent: int | None = None,
) -> OrgGovernanceDecision:
    """Evaluate Cedar guardrails (forbid > require_human > routing), Alertmanager inhibit_rules, and DMN FIRST-hit routing."""
    post = config.org.get_post(post_id) if post_id is not None else None
    merged_ctx = _merge_guardrail_context(question=question, context=context)

    # Layer 2 — Cedar guardrails and built-in mandatory invariants always take precedence over Layer 3 routing.
    # 1. Custom forbid rules.
    for rule in config.guardrails.rules:
        if rule.effect != "forbid":
            continue
        if rule.when.matches(
            question=question,
            post=post,
            resource=resource,
            action=action,
            context=context,
        ):
            return OrgGovernanceDecision(
                allowed=False,
                owner=None,
                mode=None,
                rule_id=rule.id,
                never_auto=True,
                guardrail_effect="forbid",
                guardrail_rule_id=rule.id,
            )

    # 2. Built-in DAO resource boundary.
    dao_block = _check_builtin_dao_resource_boundary(
        config, post=post, resource=resource, context=merged_ctx
    )
    if dao_block is not None:
        return OrgGovernanceDecision(
            allowed=False,
            owner=None,
            mode=None,
            rule_id=dao_block.rule_id or "builtin-dao-oss-isolation",
            never_auto=True,
            guardrail_effect="forbid",
            guardrail_rule_id=dao_block.rule_id or "builtin-dao-oss-isolation",
        )

    # 3. Custom require_human rules.
    for rule in config.guardrails.rules:
        if rule.effect != "require_human":
            continue
        if rule.when.matches(
            question=question,
            post=post,
            resource=resource,
            action=action,
            context=context,
        ):
            return OrgGovernanceDecision(
                allowed=True,
                owner="human",
                mode="escalate_owner",
                rule_id=rule.id,
                never_auto=True,
                guardrail_effect="require_human",
                guardrail_rule_id=rule.id,
            )

    # 4. Built-in human-owner lock (aligned with enforce_tier3_human_invariant).
    if (
        _matches_builtin_human_owner_lock(
            question=question, action=action, context=context
        )
        is not None
    ):
        return OrgGovernanceDecision(
            allowed=True,
            owner="human",
            mode="escalate_owner",
            rule_id="builtin-human-owner-lock",
            never_auto=True,
            guardrail_effect="require_human",
            guardrail_rule_id="builtin-human-owner-lock",
        )

    # 5. Custom circuit_break rules.
    for rule in config.guardrails.rules:
        if rule.effect != "circuit_break":
            continue
        if rule.when.matches(
            question=question,
            post=post,
            resource=resource,
            action=action,
            context=context,
        ):
            return OrgGovernanceDecision(
                allowed=False,
                owner="operator-on-duty",
                mode="propose",
                rule_id=rule.id,
                never_auto=True,
                guardrail_effect="circuit_break",
                guardrail_rule_id=rule.id,
            )

    # 6. Built-in per-element cost and retry circuit breakers.
    resolved_tokens = (
        tokens_spent
        if tokens_spent is not None
        else (
            merged_ctx["tokens_spent"]
            if isinstance(merged_ctx.get("tokens_spent"), int)
            and not isinstance(merged_ctx.get("tokens_spent"), bool)
            else None
        )
    )
    resolved_retries = (
        retries_spent
        if retries_spent is not None
        else (
            merged_ctx["retries_spent"]
            if isinstance(merged_ctx.get("retries_spent"), int)
            and not isinstance(merged_ctx.get("retries_spent"), bool)
            else None
        )
    )
    if resolved_tokens is not None or resolved_retries is not None:
        cb_tokens = resolved_tokens if resolved_tokens is not None else 0
        cb_retries = resolved_retries if resolved_retries is not None else 0
        if resolved_retries is None and config.guardrails.max_retries_per_element == 0:
            cb_eval = (
                check_cost_retry_circuit_breaker(
                    config, tokens_spent=cb_tokens, retries_spent=-1
                )
                if resolved_tokens is not None
                else GuardrailEvaluation(allowed=True)
            )
        else:
            cb_eval = check_cost_retry_circuit_breaker(
                config,
                tokens_spent=cb_tokens,
                retries_spent=cb_retries,
            )
        if not cb_eval.allowed:
            return OrgGovernanceDecision(
                allowed=False,
                owner="operator-on-duty",
                mode="propose",
                rule_id=cb_eval.rule_id or "builtin-cost-retry-circuit-breaker",
                never_auto=True,
                guardrail_effect=cb_eval.effect or "circuit_break",
                guardrail_rule_id=cb_eval.rule_id
                or "builtin-cost-retry-circuit-breaker",
            )

    # Layer 3a — Alertmanager inhibit_rules suppress secondary symptoms during active root causes.
    for inhibit in config.routing.inhibit_rules:
        inhibitor = inhibit.inhibits(question, active_signals, post=post)
        if inhibitor is not None:
            return OrgGovernanceDecision(
                allowed=False,
                owner=None,
                mode=None,
                rule_id="inhibited",
                inhibited=True,
                inhibited_by=inhibitor.id or inhibitor.source,
            )

    group_key = compute_group_dedup_key(config, question, post=post)

    # Layer 3b — DMN FIRST-hit routing rules with optional continue fan-out observers.
    observer_rule_ids: list[str] = []
    for routing_rule in config.routing.rules:
        if routing_rule.match.matches(question, post=post):
            if routing_rule.continue_eval:
                observer_rule_ids.append(routing_rule.id)
                continue
            return OrgGovernanceDecision(
                allowed=True,
                owner=routing_rule.owner,
                mode=routing_rule.mode,
                rule_id=routing_rule.id,
                never_auto=routing_rule.never_auto,
                escalate_to=routing_rule.escalate_to,
                observer_rule_ids=tuple(observer_rule_ids),
                group_key=group_key,
            )

    if config.routing.fallback is not None:
        fb = config.routing.fallback
        return OrgGovernanceDecision(
            allowed=True,
            owner=fb.owner,
            mode=fb.mode,
            rule_id=fb.id,
            never_auto=fb.never_auto,
            escalate_to=fb.escalate_to,
            observer_rule_ids=tuple(observer_rule_ids),
            group_key=group_key,
        )

    return OrgGovernanceDecision(
        allowed=True,
        owner="operator-on-duty",
        mode="answer",
        rule_id="fallback-operator-on-duty",
        never_auto=False,
        observer_rule_ids=tuple(observer_rule_ids),
        group_key=group_key,
    )


@implements("COM-3140", "COM-3147", "COM-3151")
def advance_escalation_ladder(
    config: OrgGovernanceConfig,
    ladder_id: str,
    *,
    current_level: int = 0,
    attempts_at_level: int = 0,
    timed_out: bool = False,
    elapsed_minutes: float | None = None,
) -> EscalationTransition:
    """Advance an escalation ladder with BPMN 2.0 interrupting / non-interrupting semantics."""
    if ladder_id not in config.escalation.ladders:
        raise KeyError(f"unknown escalation ladder: {ladder_id!r}")
    ladder = config.escalation.ladders[ladder_id]
    tiers = ladder.tiers

    if current_level == 0:
        first = tiers[0]
        return EscalationTransition(
            ladder_id=ladder_id,
            from_level=0,
            to_level=first.level,
            owner=first.owner,
            interrupting=first.interrupting,
            workflow_action="abort_plan" if first.interrupting else "continue_or_pause",
            escalated=True,
            exhausted=False,
            on_repeat=first.on_repeat,
            daci=ladder.daci,
        )

    idx = next((i for i, t in enumerate(tiers) if t.level == current_level), None)
    if idx is None:
        raise ValueError(
            f"level {current_level} not found in escalation ladder {ladder_id!r}"
        )

    current = tiers[idx]
    timeout_reached = (
        elapsed_minutes is not None
        and current.timeout_minutes is not None
        and elapsed_minutes >= current.timeout_minutes
    )
    should_escalate = (
        timed_out
        or timeout_reached
        or (current.max_attempts > 0 and attempts_at_level >= current.max_attempts)
    )
    if not should_escalate:
        return EscalationTransition(
            ladder_id=ladder_id,
            from_level=current.level,
            to_level=current.level,
            owner=current.owner,
            interrupting=current.interrupting,
            workflow_action="retry_current_tier",
            escalated=False,
            exhausted=False,
            on_repeat=current.on_repeat,
            daci=ladder.daci,
        )

    if idx + 1 >= len(tiers):
        return EscalationTransition(
            ladder_id=ladder_id,
            from_level=current.level,
            to_level=current.level,
            owner=current.owner,
            interrupting=current.interrupting,
            workflow_action="abort_plan"
            if current.interrupting
            else "continue_or_pause",
            escalated=False,
            exhausted=True,
            on_repeat=current.on_repeat,
            daci=ladder.daci,
        )

    nxt = tiers[idx + 1]
    return EscalationTransition(
        ladder_id=ladder_id,
        from_level=current.level,
        to_level=nxt.level,
        owner=nxt.owner,
        interrupting=nxt.interrupting,
        workflow_action="abort_plan" if nxt.interrupting else "continue_or_pause",
        escalated=True,
        exhausted=False,
        on_repeat=nxt.on_repeat,
        daci=ladder.daci,
    )


@implements("COM-3144")
def bind_post_incumbent(
    config: OrgGovernanceConfig,
    post_id: str,
    incumbent: PostIncumbent | None,
) -> OrgPost:
    """Bind or unbind a :class:`PostIncumbent` on an :class:`OrgPost` without mutating its :class:`OrgRole`."""
    if not isinstance(config, OrgGovernanceConfig):
        raise TypeError(
            f"config must be an OrgGovernanceConfig, got {type(config).__name__}"
        )
    if incumbent is not None and not isinstance(incumbent, PostIncumbent):
        raise TypeError(
            f"incumbent must be a PostIncumbent or None, got {type(incumbent).__name__}"
        )

    post = config.org.get_post(post_id)
    if post is None:
        raise KeyError(f"unknown post_id: {post_id!r}")
    if config.org.get_role(post.role) is None:
        raise KeyError(f"post {post_id!r} references unknown role: {post.role!r}")

    bound_incumbent = incumbent.model_copy(deep=True) if incumbent is not None else None
    updated_post = post.model_copy(update={"incumbent": bound_incumbent})
    for idx, existing in enumerate(config.org.posts):
        if existing.id == post_id:
            config.org.posts[idx] = updated_post
            break
    return updated_post


@implements("COM-3144")
def resolve_post_binding(
    config: OrgGovernanceConfig,
    post_id: str,
) -> tuple[OrgRole, OrgPost, PostIncumbent | None]:
    """Resolve the separated ``(OrgRole, OrgPost, PostIncumbent | None)`` triple for ``post_id``."""
    if not isinstance(config, OrgGovernanceConfig):
        raise TypeError(
            f"config must be an OrgGovernanceConfig, got {type(config).__name__}"
        )

    post = config.org.get_post(post_id)
    if post is None:
        raise KeyError(f"unknown post_id: {post_id!r}")
    role = config.org.get_role(post.role)
    if role is None:
        raise KeyError(f"post {post_id!r} references unknown role: {post.role!r}")
    return role, post, post.incumbent


@implements("COM-3212")
def evaluate_org_dsl_governance(
    project_path: Path,
    config: OrgGovernanceConfig,
    question: Question,
    *,
    post_id: str | None = None,
    resource: str | None = None,
    action: str | None = None,
    tokens_spent: int | None = None,
    retries_spent: int | None = None,
) -> dict[str, Any]:
    """Evaluate Enterprise ``org_dsl`` governance with static/runtime guardrails,
    DACI escalation, cost/retry circuit-breakers, and a signed operation receipt.
    """
    from src.extensions.symbols import plugin_symbol

    try:
        guardrail_denied_kind = plugin_symbol(
            "governance.org_governance_audit", "GUARDRAIL_DENIED_KIND"
        )
        question_escalated_kind = plugin_symbol(
            "governance.org_governance_audit", "QUESTION_ESCALATED_KIND"
        )
        question_routed_kind = plugin_symbol(
            "governance.org_governance_audit", "QUESTION_ROUTED_KIND"
        )
        emit_org_governance_event = plugin_symbol(
            "governance.org_governance_audit", "emit_org_governance_event"
        )
    except Exception:
        guardrail_denied_kind = "org_governance/guardrail_denied"
        question_escalated_kind = "org_governance/question_escalated"
        question_routed_kind = "org_governance/question_routed"
        emit_org_governance_event = None

    if not isinstance(config, OrgGovernanceConfig):
        raise TypeError(
            f"config must be an OrgGovernanceConfig, got {type(config).__name__}"
        )

    verify_guardrail_precedence(config)

    circuit_breaker = check_cost_retry_circuit_breaker(
        config,
        tokens_spent=tokens_spent or 0,
        retries_spent=retries_spent or 0,
    )

    decision = evaluate_org_governance(
        config,
        question,
        post_id=post_id,
        resource=resource,
        action=action,
        tokens_spent=tokens_spent,
        retries_spent=retries_spent,
    )

    transition: EscalationTransition | None = None
    daci: DaciMap | None = None
    escalation_level: int | None = None
    interrupting = False
    if decision.escalate_to and decision.escalate_to in config.escalation.ladders:
        transition = advance_escalation_ladder(
            config,
            decision.escalate_to,
            current_level=0,
        )
        daci = transition.daci
        escalation_level = transition.to_level
        interrupting = transition.interrupting

    chain_id = str(
        (question.context or {}).get("chain_id") or question.id or "org-dsl"
    ).strip()

    if not decision.allowed or decision.guardrail_effect in ("forbid", "circuit_break"):
        event_kind = guardrail_denied_kind
    elif decision.mode == "escalate_owner" or decision.escalate_to is not None:
        event_kind = question_escalated_kind
    else:
        event_kind = question_routed_kind

    receipt_payload: dict[str, Any] = {
        "mode": "org_dsl",
        "chain_id": chain_id,
        "question_id": question.id,
        "post_id": post_id,
        "resource": resource,
        "action": action,
        "allowed": decision.allowed,
        "owner": decision.owner,
        "decision_mode": decision.mode,
        "rule_id": decision.rule_id,
        "guardrail_effect": decision.guardrail_effect,
        "guardrail_rule_id": decision.guardrail_rule_id,
        "escalate_to": decision.escalate_to,
        "escalation_level": escalation_level,
        "daci": daci.model_dump() if daci is not None else None,
        "tokens_spent": tokens_spent,
        "retries_spent": retries_spent,
    }
    canonical = json.dumps(
        receipt_payload, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    payload_sha256 = hashlib.sha256(canonical).hexdigest()
    signing_key = (
        os.environ.get("SPEC_EDITOR_RECEIPT_KEY")
        or f"org-dsl:{Path(project_path).name}"
    ).encode("utf-8")
    signature = hmac.new(signing_key, canonical, hashlib.sha256).hexdigest()
    receipt: dict[str, Any] = {
        "algorithm": "hmac-sha256",
        "payload_sha256": payload_sha256,
        "signature": signature,
        "signed": True,
        "payload": receipt_payload,
    }

    if emit_org_governance_event is not None:
        emit_org_governance_event(
            Path(project_path),
            kind=event_kind,
            chain_id=chain_id,
            post_id=post_id,
            rule_id=decision.rule_id,
            escalation_level=escalation_level,
            interrupting=interrupting,
            extra={
                "governance_mode": "org_dsl",
                "owner": decision.owner,
                "guardrail_effect": decision.guardrail_effect,
                "receipt_sha256": payload_sha256,
                "receipt_signature": signature,
                "receipt": receipt,
            },
        )

    return {
        "mode": "org_dsl",
        "decision": decision,
        "circuit_breaker": circuit_breaker,
        "escalation": transition,
        "daci": daci,
        "event_kind": event_kind,
        "receipt": receipt,
        "circles": [circle.id for circle in config.org.circles],
    }


@implements("COM-3219")
class OperationReceiptError(ValueError):
    """Raised when governance enforcement rejects signing an operation receipt."""


def _normalize_signing_key(signing_key: str | bytes) -> bytes:
    if isinstance(signing_key, bytes):
        key_bytes = signing_key
    elif isinstance(signing_key, str):
        key_bytes = signing_key.encode("utf-8")
    else:
        raise OperationReceiptError("signing_key must be non-empty str or bytes")
    if not key_bytes or (isinstance(signing_key, str) and not signing_key.strip()):
        raise OperationReceiptError("signing_key must be non-empty")
    return key_bytes


@implements("COM-3219")
def sign_operation_receipt(
    config: OrgGovernanceConfig,
    *,
    actor: str,
    post_id: str,
    circle: str,
    daci_role: DaciRole,
    action: str,
    signing_key: str | bytes,
    timestamp: str | None = None,
    required_authority_cap: AuthorityCap | None = None,
    delegation_chain: Sequence[str] | None = None,
    chain_id: str | None = None,
    ladder_id: str | None = None,
    elevated_by_gate: bool = False,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Enforce circle, DACI, and ``no_borrowed_authority`` rules and return an HMAC-SHA256 signed receipt."""
    if not isinstance(config, OrgGovernanceConfig):
        raise TypeError(
            f"config must be an OrgGovernanceConfig, got {type(config).__name__}"
        )

    actor_str = _require_non_blank(actor, "actor")
    post_id_str = _require_non_blank(post_id, "post_id")
    circle_str = _require_non_blank(circle, "circle")
    action_str = _require_non_blank(action, "action")
    if daci_role not in _VALID_DACI_ROLES:
        raise OperationReceiptError(
            f"invalid daci_role {daci_role!r}; expected one of {sorted(_VALID_DACI_ROLES)}"
        )
    key_bytes = _normalize_signing_key(signing_key)

    post = config.org.get_post(post_id_str)
    if post is None:
        raise OperationReceiptError(f"unknown post_id: {post_id_str!r}")
    role = config.org.get_role(post.role)
    if role is None:
        raise OperationReceiptError(
            f"post {post_id_str!r} references unknown role: {post.role!r}"
        )

    if config.org.get_circle(circle_str) is None:
        raise OperationReceiptError(f"unknown circle: {circle_str!r}")
    if role.circle != circle_str:
        raise OperationReceiptError(
            f"post {post_id_str!r} (role {role.id!r}) belongs to circle {role.circle!r}, "
            f"not {circle_str!r}"
        )

    if ladder_id is not None:
        ladder = config.escalation.ladders.get(ladder_id)
        if ladder is None:
            raise OperationReceiptError(f"unknown escalation ladder: {ladder_id!r}")
        if ladder.daci is None:
            raise OperationReceiptError(
                f"escalation ladder {ladder_id!r} has no DACI map"
            )
        daci = ladder.daci
        if daci_role == "approver" and daci.approver.strip().lower() == "human":
            if post.post_kind != "human_owner":
                raise OperationReceiptError(
                    f"daci approver on ladder {ladder_id!r} requires a human_owner post; "
                    f"got {post.post_kind!r} ({post_id_str!r})"
                )
        elif daci_role == "driver":
            allowed_drivers = {daci.driver.strip().lower()}
            if (
                role.id.lower() not in allowed_drivers
                and post_id_str.lower() not in allowed_drivers
                and actor_str.lower() not in allowed_drivers
            ):
                raise OperationReceiptError(
                    f"post {post_id_str!r} (role {role.id!r}, actor {actor_str!r}) is not "
                    f"the DACI driver ({daci.driver!r}) on ladder {ladder_id!r}"
                )
        elif daci_role == "contributor":
            allowed_contributors = {c.strip().lower() for c in daci.contributor}
            if (
                role.id.lower() not in allowed_contributors
                and post_id_str.lower() not in allowed_contributors
                and actor_str.lower() not in allowed_contributors
            ):
                raise OperationReceiptError(
                    f"post {post_id_str!r} (role {role.id!r}, actor {actor_str!r}) is not "
                    f"listed as a DACI contributor on ladder {ladder_id!r}"
                )
        elif daci_role == "informed":
            allowed_informed = {i.strip().lower() for i in daci.informed}
            if (
                role.id.lower() not in allowed_informed
                and post_id_str.lower() not in allowed_informed
                and actor_str.lower() not in allowed_informed
            ):
                raise OperationReceiptError(
                    f"post {post_id_str!r} (role {role.id!r}, actor {actor_str!r}) is not "
                    f"listed as DACI informed on ladder {ladder_id!r}"
                )

    if delegation_chain is not None:
        chain = [str(pid) for pid in delegation_chain]
        if not chain or chain[-1] != post_id_str:
            raise OperationReceiptError(
                f"delegation_chain must end with acting post {post_id_str!r}; got {chain!r}"
            )
    else:
        chain = [post_id_str]

    effective = resolve_delegation_authority(
        config,
        chain,
        chain_id=chain_id,
        elevated_by_gate=elevated_by_gate,
    )
    if not effective.allowed or effective.authority_cap is None:
        raise OperationReceiptError(effective.reason or "delegation authority denied")

    if required_authority_cap is not None:
        if required_authority_cap not in AUTHORITY_CAP_LEVELS:
            raise OperationReceiptError(
                f"unknown required_authority_cap: {required_authority_cap!r}"
            )
        if (
            AUTHORITY_CAP_LEVELS[effective.authority_cap]
            < AUTHORITY_CAP_LEVELS[required_authority_cap]
        ):
            raise OperationReceiptError(
                f"effective authority_cap {effective.authority_cap!r} does not satisfy "
                f"required {required_authority_cap!r} "
                f"(no_borrowed_authority={config.guardrails.no_borrowed_authority})"
            )

    ts = (
        _require_non_blank(timestamp, "timestamp")
        if timestamp is not None
        else datetime.now(UTC).isoformat()
    )

    payload: dict[str, Any] = {
        "actor": actor_str,
        "post": post_id_str,
        "role": role.id,
        "circle": circle_str,
        "daci_role": daci_role,
        "action": action_str,
        "timestamp": ts,
        "authority_cap": post.authority_cap,
        "effective_authority_cap": effective.authority_cap,
        "effective_scope": effective.scope,
        "delegation_chain": chain,
        "chain_id": effective.chain_id,
        "no_borrowed_authority": config.guardrails.no_borrowed_authority,
    }
    if ladder_id is not None:
        payload["ladder_id"] = ladder_id
    if extra is not None:
        payload["extra"] = dict(extra)

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    payload_sha256 = hashlib.sha256(canonical).hexdigest()
    signature = hmac.new(key_bytes, canonical, hashlib.sha256).hexdigest()
    return {
        "algorithm": "hmac-sha256",
        "payload_sha256": payload_sha256,
        "signature": signature,
        "signed": True,
        "payload": payload,
    }


@implements("COM-3219")
def verify_operation_receipt(
    receipt: Mapping[str, Any],
    *,
    signing_key: str | bytes,
) -> bool:
    """Validate an operation receipt's HMAC-SHA256 signature and required fields offline."""
    if not isinstance(receipt, Mapping):
        return False
    if receipt.get("algorithm") != "hmac-sha256":
        return False
    if receipt.get("signed") is not True:
        return False

    payload = receipt.get("payload")
    payload_sha256 = receipt.get("payload_sha256")
    signature = receipt.get("signature")
    if (
        not isinstance(payload, Mapping)
        or not isinstance(payload_sha256, str)
        or not isinstance(signature, str)
        or not payload_sha256
        or not signature
    ):
        return False

    for field in _REQUIRED_RECEIPT_FIELDS:
        val = payload.get(field)
        if not isinstance(val, str) or not val.strip():
            return False

    try:
        key_bytes = _normalize_signing_key(signing_key)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    except (OperationReceiptError, TypeError, ValueError):
        return False

    expected_sha256 = hashlib.sha256(canonical).hexdigest()
    expected_signature = hmac.new(key_bytes, canonical, hashlib.sha256).hexdigest()
    return hmac.compare_digest(payload_sha256, expected_sha256) and hmac.compare_digest(
        signature, expected_signature
    )
