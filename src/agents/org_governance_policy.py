"""Backward-compatible mounting of ``org_governance.routing`` onto Layer 3 routing policy.

Mounts declarative ``org_governance.routing`` rules (such as ``r-tier1-delivery``)
into :class:`~src.agents.question_routing_dsl.RoutingRulesConfig` so they evaluate
through :func:`~src.agents.question_routing_dsl.evaluate_routing_rules` alongside
existing ``routing_rules`` and legacy ``duty.apply_classes`` resolution without
reworking ``COM-3126``..``COM-3139``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.agents.question_routing import VALID_ROUTING_OWNERS
from src.agents.question_routing_dsl import (
    RoutingRule,
    RoutingRulesConfig,
    default_fallback_rule,
)
from src.agents.question_routing_policy import (
    RoutingPolicy,
    _apply_classes_from_routing_rules,
    _read_duty_classes_json,
    _resolve_base_routing_policy,
)
from src.agents.questions import QuestionList
from src.config.layered_settings import load_settings
from src.tracing import implements, implements_module

implements_module("COM-3141")

__all__ = [
    "mount_org_governance_routing",
]


def _as_mapping(value: Any) -> dict[str, Any] | None:
    """Convert a mapping or Pydantic model into a plain ``dict``."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(exclude_none=True)
        if isinstance(dumped, dict):
            return dumped
    return None


def _normalize_on_repeat(raw: Any) -> dict[str, bool] | None:
    """Extract ``OnRepeatAction``-compatible fields from a raw ``on_repeat`` value."""
    mapping = _as_mapping(raw)
    if not mapping:
        return None
    out: dict[str, bool] = {}
    if "file_bug" in mapping:
        out["file_bug"] = bool(mapping["file_bug"])
    if "close_question" in mapping:
        out["close_question"] = bool(mapping["close_question"])
    return out or None


def _resolve_ladder_escalation(
    owner: str,
    escalate_to: Any,
    escalate_after_attempts: Any,
    on_repeat: Any,
    ladders: dict[str, Any],
    *,
    rule_id: str,
) -> tuple[str | None, int | None, dict[str, bool] | None]:
    """Resolve an escalation ladder name (e.g. ``l2-duty-ladder``) to a Layer 3 target."""
    normalized_repeat = _normalize_on_repeat(on_repeat)
    if escalate_to is None:
        return None, escalate_after_attempts, normalized_repeat
    target = str(escalate_to).strip()
    if not target:
        return None, escalate_after_attempts, normalized_repeat
    if target in VALID_ROUTING_OWNERS:
        return target, escalate_after_attempts, normalized_repeat

    ladder_raw = _as_mapping(ladders.get(target))
    if ladder_raw is None:
        if ladders:
            raise ValueError(
                f"org_governance.routing rule {rule_id!r} references unknown escalation target or ladder {target!r}"
            )
        return None, escalate_after_attempts, normalized_repeat

    raw_tiers = ladder_raw.get("tiers") or []
    tiers = [
        tier_map for item in raw_tiers if (tier_map := _as_mapping(item)) is not None
    ]
    tiers.sort(key=lambda t: int(t.get("level", 0)))

    resolved_owner: str | None = None
    resolved_attempts = escalate_after_attempts
    resolved_repeat = normalized_repeat

    matched_idx: int | None = None
    for idx, tier in enumerate(tiers):
        if str(tier.get("owner") or "").strip() == owner:
            matched_idx = idx
            if resolved_attempts is None and tier.get("max_attempts") is not None:
                resolved_attempts = int(tier["max_attempts"])
            if resolved_repeat is None and tier.get("on_repeat") is not None:
                resolved_repeat = _normalize_on_repeat(tier.get("on_repeat"))
            break

    if matched_idx is not None:
        for next_tier in tiers[matched_idx + 1 :]:
            candidate = str(next_tier.get("owner") or "").strip()
            if candidate in VALID_ROUTING_OWNERS:
                resolved_owner = candidate
                break
    else:
        for tier in tiers:
            candidate = str(tier.get("owner") or "").strip()
            if candidate in VALID_ROUTING_OWNERS and candidate != owner:
                resolved_owner = candidate
                break
        if resolved_owner is None and tiers:
            candidate = str(tiers[0].get("owner") or "").strip()
            if candidate in VALID_ROUTING_OWNERS:
                resolved_owner = candidate

    return resolved_owner, resolved_attempts, resolved_repeat


def _convert_org_routing_rule(
    raw_rule: Any,
    ladders: dict[str, Any],
) -> RoutingRule:
    """Convert one ``org_governance.routing`` rule into a :class:`RoutingRule`."""
    if isinstance(raw_rule, RoutingRule):
        return raw_rule
    rule = _as_mapping(raw_rule)
    if rule is None:
        raise ValueError("org_governance.routing rule must be a mapping")

    rule_id = rule.get("id")
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise ValueError(
            "org_governance.routing rule must define a non-empty string 'id'"
        )

    match_raw = _as_mapping(rule.get("match")) if rule.get("match") is not None else {}
    if match_raw is None:
        raise ValueError(f"org_governance.routing rule {rule_id!r} has invalid 'match'")

    if "action" in rule and rule["action"] is not None:
        action_src = _as_mapping(rule["action"])
        if action_src is None:
            raise ValueError(
                f"org_governance.routing rule {rule_id!r} has invalid 'action'"
            )
        owner = str(action_src.get("owner", "operator-on-duty"))
        mode = action_src.get("mode", "propose")
        escalate_to = action_src.get("escalate_to")
        escalate_after_attempts = action_src.get("escalate_after_attempts")
        on_repeat = action_src.get("on_repeat")
        never_auto = action_src.get("never_auto", False)
    else:
        owner = str(rule.get("owner", "operator-on-duty"))
        mode = rule.get("mode", "propose")
        escalate_to = rule.get("escalate_to")
        escalate_after_attempts = rule.get("escalate_after_attempts")
        on_repeat = rule.get("on_repeat")
        never_auto = rule.get("never_auto", False)

    resolved_escalate_to, resolved_attempts, resolved_repeat = (
        _resolve_ladder_escalation(
            owner,
            escalate_to,
            escalate_after_attempts,
            on_repeat,
            ladders,
            rule_id=rule_id,
        )
    )

    action_payload: dict[str, Any] = {
        "owner": owner,
        "mode": mode,
        "never_auto": never_auto,
    }
    if resolved_attempts is not None:
        action_payload["escalate_after_attempts"] = resolved_attempts
    if resolved_escalate_to is not None:
        action_payload["escalate_to"] = resolved_escalate_to
    if resolved_repeat is not None:
        action_payload["on_repeat"] = resolved_repeat

    return RoutingRule.model_validate(
        {
            "id": rule_id,
            "match": match_raw,
            "action": action_payload,
        }
    )


def _extract_ladders(org_gov: dict[str, Any]) -> dict[str, Any]:
    escalation = _as_mapping(org_gov.get("escalation"))
    if escalation is None:
        return {}
    ladders = _as_mapping(escalation.get("ladders"))
    return ladders or {}


def _build_org_routing_config(
    org_gov: dict[str, Any],
    legacy_rules: RoutingRulesConfig | None,
) -> tuple[RoutingRulesConfig | None, list[dict[str, Any]]]:
    """Build a unified :class:`RoutingRulesConfig` from ``org_governance.routing``."""
    raw_routing = org_gov.get("routing")
    if raw_routing is None:
        return None, []

    ladders = _extract_ladders(org_gov)
    if isinstance(raw_routing, RoutingRulesConfig):
        org_rules = list(raw_routing.rules)
        org_fallback: RoutingRule | None = raw_routing.fallback
    elif isinstance(raw_routing, list):
        org_rules = [_convert_org_routing_rule(item, ladders) for item in raw_routing]
        org_fallback = None
    else:
        routing_map = _as_mapping(raw_routing)
        if routing_map is None:
            raise ValueError("org_governance.routing must be a mapping or rule list")
        raw_rule_list = routing_map.get("rules")
        if raw_rule_list is None:
            org_rules = []
        elif isinstance(raw_rule_list, list):
            org_rules = [
                _convert_org_routing_rule(item, ladders) for item in raw_rule_list
            ]
        else:
            raise ValueError("org_governance.routing.rules must be a list")
        raw_fallback = routing_map.get("fallback")
        org_fallback = (
            _convert_org_routing_rule(raw_fallback, ladders)
            if raw_fallback is not None
            else None
        )

    if not org_rules and org_fallback is None:
        return None, []

    merged_rules: list[RoutingRule] = list(org_rules)
    seen_ids = {rule.id for rule in merged_rules}
    conflicts: list[dict[str, Any]] = []

    if legacy_rules is not None:
        for legacy_rule in legacy_rules.rules:
            if legacy_rule.id in seen_ids:
                conflicts.append(
                    {
                        "rule_id": legacy_rule.id,
                        "source": "routing_rules",
                        "ignored_owner": legacy_rule.action.owner,
                        "resolved_source": "org_governance",
                    }
                )
                continue
            merged_rules.append(legacy_rule)
            seen_ids.add(legacy_rule.id)

    fallback = (
        org_fallback
        if org_fallback is not None
        else (
            legacy_rules.fallback
            if legacy_rules is not None
            else default_fallback_rule()
        )
    )
    return RoutingRulesConfig(rules=merged_rules, fallback=fallback), conflicts


@implements("COM-3141")
def mount_org_governance_routing(
    project_path: Path,
    ql: QuestionList | None = None,
) -> RoutingPolicy:
    """Mount ``org_governance.routing`` cleanly alongside legacy ``routing_rules`` and ``duty.apply_classes``.

    - When ``org_governance.routing`` is present in ``local.yaml``, its rules are
      compiled into a :class:`RoutingRulesConfig` evaluated through
      :func:`~src.agents.question_routing_dsl.evaluate_routing_rules`. Any
      non-colliding legacy ``routing_rules`` rules are appended after
      ``org_governance.routing`` (first-match-wins), while rule-ID or
      per-class conflicts with legacy ``routing_rules``, ``duty.apply_classes``,
      and ``duty_classes.json`` are recorded explicitly in
      :attr:`RoutingPolicy.conflicts`.
    - When ``org_governance`` (or ``org_governance.routing``) is absent, falls back
      directly to the existing ``COM-3137`` policy resolution for legacy
      ``routing_rules`` and ``duty.apply_classes`` without modification.
    """
    project = Path(project_path)
    settings = load_settings(project)
    raw_org_gov = settings.get("org_governance")
    if raw_org_gov is None:
        return _resolve_base_routing_policy(project, settings)

    org_gov_map = _as_mapping(raw_org_gov)
    if org_gov_map is None:
        raise ValueError("org_governance must be a mapping")

    raw_legacy_rules = settings.get("routing_rules")
    legacy_rules = (
        raw_legacy_rules if isinstance(raw_legacy_rules, RoutingRulesConfig) else None
    )
    mounted_config, conflicts = _build_org_routing_config(org_gov_map, legacy_rules)
    if mounted_config is None:
        return _resolve_base_routing_policy(project, settings)

    derived = _apply_classes_from_routing_rules(mounted_config)
    raw_duty = settings.get("duty")
    json_classes = _read_duty_classes_json(project)

    if legacy_rules is not None:
        legacy_derived = _apply_classes_from_routing_rules(legacy_rules)
        for cls, val in legacy_derived.items():
            if cls in derived and derived[cls] != val:
                conflicts.append(
                    {
                        "class": cls,
                        "source": "routing_rules",
                        "ignored_value": val,
                        "resolved_value": derived[cls],
                    }
                )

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
        source="org_governance",
        routing_rules=mounted_config,
        apply_classes=derived,
        conflicts=tuple(conflicts),
    )
