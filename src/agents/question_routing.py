"""Declarative YAML routing DSL models and Tier 1 default team-question routing rules.

Provides Pydantic-validated routing action controls (``escalate_to``, ``on_repeat``,
``never_auto``) and Tier 1 domain-scoped default routing rules for
``analysis-coordinator`` and ``delivery-coordinator``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from src.agents.questions import Question, QuestionList
from src.tracing import implements, implements_module

implements_module(
    "COM-3128",
    "COM-3129",
    "COM-3130",
    "COM-3132",
    "COM-3133",
    "COM-3135",
    "COM-3136",
)

RoutingOwner = Literal[
    "analysis-coordinator",
    "delivery-coordinator",
    "operator-on-duty",
    "human",
]
RoutingMode = Literal["answer", "propose", "escalate_owner"]

VALID_ROUTING_OWNERS: frozenset[str] = frozenset(
    {
        "analysis-coordinator",
        "delivery-coordinator",
        "operator-on-duty",
        "human",
    }
)

_PLAN_ID_RE = re.compile(r"\bPLAN-[A-Za-z0-9-]+\b")


@implements("COM-3128")
class OnRepeatAction(BaseModel):
    """Typed action controls for recurring systemic or infrastructure failures."""

    model_config = ConfigDict(extra="forbid")

    file_bug: StrictBool = False
    close_question: StrictBool = False


@implements("COM-3128")
class RoutingAction(BaseModel):
    """Typed declarative routing rule action with escalation and safety controls."""

    model_config = ConfigDict(extra="forbid")

    owner: RoutingOwner = "operator-on-duty"
    mode: RoutingMode = "propose"
    escalate_after_attempts: StrictInt | None = Field(default=None, ge=0)
    escalate_to: RoutingOwner | None = None
    on_repeat: OnRepeatAction | None = None
    never_auto: StrictBool = False


def _normalize_agent_name(value: str) -> str:
    low = (value or "").strip().lower()
    if low.startswith("agent:"):
        low = low[len("agent:") :]
    return low


def _is_plan_scoped(question: Question) -> bool:
    ctx = question.context or {}
    if ctx.get("plan_id") or ctx.get("plan"):
        return True
    if str(ctx.get("scope") or "").strip().lower() == "plan":
        return True
    source_low = (question.source or "").strip().lower()
    if source_low.startswith(("plan-", "plan:", "delivery")):
        return True
    if _PLAN_ID_RE.search(question.question or ""):
        return True
    tags = [
        str(t).strip().lower()
        for t in (ctx.get("routing_tags") or []) + (ctx.get("tags") or [])
    ]
    return "team:delivery" in tags or "plan" in tags


@implements("COM-3132")
class RoutingMatch(BaseModel):
    """Typed match predicates for a declarative question-routing rule."""

    model_config = ConfigDict(extra="forbid")

    audience: Literal["team", "owner"] | None = None
    agent_in: list[str] | None = None
    source_prefix_in: list[str] | None = None
    category: Literal["technical", "product"] | None = None
    kind: str | None = None
    kind_in: list[str] | None = None
    tags_any: list[str] | None = None
    class_in: list[str] | None = None
    text_any: list[str] | None = None
    plan_scoped: StrictBool | None = None
    any_of: list[RoutingMatch] | None = None

    def matches(
        self,
        question: Question,
        *,
        escalation_class: str | None = None,
        element_tags: Collection[str] = (),
    ) -> bool:
        """Return True when every populated predicate matches ``question``."""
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
                    list(ctx.get("routing_tags") or [])
                    + list(ctx.get("tags") or [])
                    + list(element_tags or ())
                )
                if str(t).strip()
            }
            wanted_tags = {t.strip().lower() for t in self.tags_any if t.strip()}
            if not (q_tags & wanted_tags):
                return False
        if self.class_in is not None:
            q_cls = (escalation_class or str(ctx.get("class") or "")).strip().lower()
            allowed_classes = {c.strip().lower() for c in self.class_in}
            if q_cls not in allowed_classes:
                return False
        if self.text_any is not None:
            haystack = " ".join(
                part
                for part in (
                    question.question or "",
                    str(ctx.get("metric") or ""),
                    str(ctx.get("reason") or ""),
                    str(ctx.get("kind") or ""),
                    str(ctx.get("finding_key") or ""),
                )
                if part
            ).lower()
            if not any(marker.lower() in haystack for marker in self.text_any):
                return False
        if self.plan_scoped is not None:
            if _is_plan_scoped(question) is not self.plan_scoped:
                return False
        if self.any_of is not None:
            if not any(
                sub.matches(
                    question,
                    escalation_class=escalation_class,
                    element_tags=element_tags,
                )
                for sub in self.any_of
            ):
                return False
        return True


RoutingMatch.model_rebuild()


@implements("COM-3132")
def match_routing_predicates(
    predicate: RoutingMatch,
    question: Question,
    element_tags: Collection[str] = (),
) -> bool:
    """Evaluate typed ``RoutingMatch`` predicates against ``question`` and optional ``element_tags``."""
    return predicate.matches(question, element_tags=element_tags)


class RoutingRule(BaseModel):
    """A single named declarative question-routing rule."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    match: RoutingMatch = Field(default_factory=RoutingMatch)
    action: RoutingAction


class RoutingDecision(BaseModel):
    """Resolved routing outcome for a matched question."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    owner: RoutingOwner
    mode: RoutingMode
    escalate_after_attempts: StrictInt | None = Field(default=None, ge=0)
    escalate_to: RoutingOwner | None = None
    on_repeat: OnRepeatAction | None = None
    never_auto: StrictBool = False

    def to_context_dict(self) -> dict[str, Any]:
        """Serialize the decision for storage on ``question.context['routing']``."""
        return self.model_dump(exclude_none=True)


@implements("COM-3128")
def validate_routing_action_controls(action: dict[str, Any]) -> RoutingAction:
    """Validate declarative routing action control fields via Pydantic."""
    return RoutingAction.model_validate(action)


_TIER1_ANALYSIS_ACTION = RoutingAction(
    owner="analysis-coordinator",
    mode="answer",
    escalate_after_attempts=2,
    escalate_to="operator-on-duty",
    never_auto=False,
)

_TIER1_DELIVERY_ACTION = RoutingAction(
    owner="delivery-coordinator",
    mode="answer",
    escalate_after_attempts=2,
    escalate_to="operator-on-duty",
    never_auto=False,
)

DEFAULT_TIER1_ANALYSIS_RULES: tuple[RoutingRule, ...] = (
    RoutingRule(
        id="tier1-analysis-workers",
        match=RoutingMatch(
            audience="team",
            agent_in=["analyst", "analysis-validator"],
        ),
        action=_TIER1_ANALYSIS_ACTION,
    ),
    RoutingRule(
        id="tier1-analysis-continuous-validation",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(
                    kind_in=[
                        "validation_finding",
                        "validation_flood",
                        "continuous_validation",
                        "continuous_validation_breach",
                    ]
                ),
                RoutingMatch(source_prefix_in=["continuous-validation"]),
                RoutingMatch(text_any=["continuous validation"]),
            ],
        ),
        action=_TIER1_ANALYSIS_ACTION,
    ),
    RoutingRule(
        id="tier1-analysis-model-quality",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(kind="model_quality_breach"),
                RoutingMatch(source_prefix_in=["model-quality"]),
                RoutingMatch(
                    text_any=[
                        "orphan_elements",
                        "connectivity_index",
                        "model-quality",
                        "model_quality",
                    ]
                ),
            ],
        ),
        action=_TIER1_ANALYSIS_ACTION,
    ),
    RoutingRule(
        id="tier1-analysis-refinement",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(
                    kind_in=[
                        "requirement_refinement",
                        "element_refinement",
                        "refinement",
                    ]
                ),
                RoutingMatch(
                    text_any=[
                        "requirement refinement",
                        "element refinement",
                        "refine requirement",
                        "refine element",
                    ]
                ),
            ],
        ),
        action=_TIER1_ANALYSIS_ACTION,
    ),
)

DEFAULT_TIER1_DELIVERY_RULES: tuple[RoutingRule, ...] = (
    RoutingRule(
        id="tier1-delivery-workers",
        match=RoutingMatch(
            audience="team",
            agent_in=["coding", "tester"],
        ),
        action=_TIER1_DELIVERY_ACTION,
    ),
    RoutingRule(
        id="tier1-delivery-plan-devops",
        match=RoutingMatch(
            audience="team",
            agent_in=["devops"],
            plan_scoped=True,
        ),
        action=_TIER1_DELIVERY_ACTION,
    ),
    RoutingRule(
        id="tier1-delivery-plan-validation",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(
                    kind_in=[
                        "plan_validation",
                        "plan_validation_failure",
                        "preflight",
                        "preflight_failure",
                        "program_missing",
                    ]
                ),
                RoutingMatch(source_prefix_in=["plan-validation", "preflight"]),
                RoutingMatch(
                    text_any=[
                        "program_missing",
                        "preflight",
                        "plan validation",
                    ]
                ),
            ],
        ),
        action=_TIER1_DELIVERY_ACTION,
    ),
    RoutingRule(
        id="tier1-delivery-verify-failures",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(
                    kind_in=[
                        "verify_failure",
                        "verification_failure",
                    ]
                ),
                RoutingMatch(source_prefix_in=["verify", "verification"]),
                RoutingMatch(
                    text_any=[
                        "verify failed",
                        "verify failure",
                        "verification failed",
                        "verification failure",
                    ]
                ),
            ],
        ),
        action=_TIER1_DELIVERY_ACTION,
    ),
    RoutingRule(
        id="tier1-delivery-task-blockers",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(
                    kind_in=[
                        "task_blocker",
                        "task_blocked",
                        "blocker",
                    ]
                ),
                RoutingMatch(
                    text_any=[
                        "task-level blocker",
                        "task blocker",
                        "task blocked",
                    ]
                ),
            ],
        ),
        action=_TIER1_DELIVERY_ACTION,
    ),
)


def evaluate_routing_rules(
    question: Question,
    rules: Sequence[RoutingRule],
    *,
    escalation_class: str | None = None,
) -> RoutingDecision | None:
    """Evaluate ``rules`` top-to-bottom (first match wins) for ``question``."""
    for rule in rules:
        if rule.match.matches(question, escalation_class=escalation_class):
            act = rule.action
            return RoutingDecision(
                rule_id=rule.id,
                owner=act.owner,
                mode=act.mode,
                escalate_after_attempts=act.escalate_after_attempts,
                escalate_to=act.escalate_to,
                on_repeat=act.on_repeat,
                never_auto=act.never_auto,
            )
    return None


@implements("COM-3129")
def route_tier1_analysis_questions(
    question: Question,
    rules: list[RoutingRule] | None = None,
) -> RoutingDecision | None:
    """Route Tier 1 intra-team analysis questions to ``analysis-coordinator``."""
    active_rules: Sequence[RoutingRule] = (
        DEFAULT_TIER1_ANALYSIS_RULES if rules is None else rules
    )
    decision = evaluate_routing_rules(question, active_rules)
    if decision is None or decision.owner != "analysis-coordinator":
        return None
    return decision


@implements("COM-3130")
def route_tier1_delivery_questions(
    question: Question,
    rules: list[RoutingRule] | None = None,
) -> RoutingDecision | None:
    """Route Tier 1 intra-team delivery questions to ``delivery-coordinator``."""
    active_rules: Sequence[RoutingRule] = (
        DEFAULT_TIER1_DELIVERY_RULES if rules is None else rules
    )
    decision = evaluate_routing_rules(question, active_rules)
    if decision is None or decision.owner != "delivery-coordinator":
        return None
    return decision


TIER2_RUNTIME_SOURCE_PREFIXES: tuple[str, ...] = (
    "duty",
    "call-burst",
    "server-processes",
    "provider_outage",
)

_TIER2_DUTY_ACTION = RoutingAction(
    owner="operator-on-duty",
    mode="answer",
    escalate_after_attempts=2,
    escalate_to="human",
    on_repeat=OnRepeatAction(file_bug=True, close_question=True),
    never_auto=False,
)

DEFAULT_TIER2_DUTY_RULES: tuple[RoutingRule, ...] = (
    RoutingRule(
        id="tier2-duty-runtime-infra",
        match=RoutingMatch(
            audience="team",
            source_prefix_in=list(TIER2_RUNTIME_SOURCE_PREFIXES),
        ),
        action=_TIER2_DUTY_ACTION,
    ),
    RoutingRule(
        id="tier2-duty-cross-team-deadlock",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(kind_in=["cross_team_deadlock", "deadlock"]),
                RoutingMatch(tags_any=["cross-team-deadlock", "deadlock"]),
                RoutingMatch(
                    text_any=[
                        "cross-team deadlock",
                        "cross_team_deadlock",
                        "deadlock",
                    ]
                ),
            ],
        ),
        action=_TIER2_DUTY_ACTION,
    ),
    RoutingRule(
        id="tier2-duty-limit-pause",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(class_in=["duty_limit_pause"]),
                RoutingMatch(kind="duty_limit_pause"),
                RoutingMatch(
                    text_any=[
                        "duty_limit_pause",
                        "hourly ceiling",
                        "per-element limit",
                    ]
                ),
            ],
        ),
        action=_TIER2_DUTY_ACTION,
    ),
    RoutingRule(
        id="tier2-duty-unresolved-tier1-escalation",
        match=RoutingMatch(
            audience="team",
            any_of=[
                RoutingMatch(
                    kind_in=[
                        "tier1_escalation",
                        "unresolved_tier1_escalation",
                        "tier1_unresolved",
                        "escalation_backstop",
                    ]
                ),
                RoutingMatch(source_prefix_in=["tier1-escalation", "escalation"]),
                RoutingMatch(tags_any=["tier1-escalation", "escalated-to-duty"]),
                RoutingMatch(
                    text_any=[
                        "unresolved tier-1",
                        "unresolved tier 1",
                        "tier-1 escalation",
                        "tier 1 escalation",
                        "escalated from analysis-coordinator",
                        "escalated from delivery-coordinator",
                    ]
                ),
            ],
        ),
        action=_TIER2_DUTY_ACTION,
    ),
)

_CONTRADICTION_KINDS: frozenset[str] = frozenset(
    {
        "requirement_contradiction",
        "element_contradiction",
        "contradiction",
        "spec_contradiction",
    }
)


def _is_confirmed_element_change(question: Question) -> bool:
    ctx = question.context or {}
    if str(ctx.get("kind") or "").strip().lower() == "confirmed_element_change":
        return True
    if str(ctx.get("class") or "").strip().lower() == "confirmed_element_change":
        return True
    low = (question.question or "").lower()
    if "would change the confirmed" in low:
        return True
    opts = [str(o).strip().lower() for o in (question.options or [])]
    return bool(opts) and opts[0].startswith("apply (the new statement holds)")


def _is_requirement_or_element_contradiction(question: Question) -> bool:
    ctx = question.context or {}
    if str(ctx.get("kind") or "").strip().lower() in _CONTRADICTION_KINDS:
        return True
    if str(ctx.get("class") or "").strip().lower() in _CONTRADICTION_KINDS:
        return True
    haystack = " ".join(
        part
        for part in (
            question.question or "",
            str(ctx.get("reason") or ""),
            str(ctx.get("kind") or ""),
        )
        if part
    ).lower()
    has_contradiction = any(
        token in haystack
        for token in ("contradiction", "contradicts", "contradicting", "contradictory")
    )
    if not has_contradiction:
        return False
    return any(
        subject in haystack
        for subject in ("requirement", "element", "req-", "com-", "spec")
    )


def _is_unresolved_tier1_escalation(question: Question) -> bool:
    ctx = question.context or {}
    if str(ctx.get("escalated_from") or "").strip().lower() in (
        "analysis-coordinator",
        "delivery-coordinator",
    ):
        return True
    if ctx.get("tier1_escalated") is True:
        return True
    routing_meta = ctx.get("routing")
    if (
        isinstance(routing_meta, dict)
        and routing_meta.get("escalate_to") == "operator-on-duty"
    ):
        if routing_meta.get("escalated") is True:
            return True
        attempts = ctx.get("attempts")
        threshold = routing_meta.get("escalate_after_attempts")
        if (
            isinstance(attempts, int)
            and not isinstance(attempts, bool)
            and isinstance(threshold, int)
            and not isinstance(threshold, bool)
            and threshold > 0
            and attempts >= threshold
        ):
            return True
    return False


@implements("COM-3136")
def enforce_tier3_human_invariant(question: Question) -> RoutingDecision | None:
    """Enforce the non-overridable Tier 3 Human Owner ``never_auto: true`` invariant."""
    if (
        getattr(question, "audience", "team") == "owner"
        or (question.category or "").strip().lower() == "product"
        or _is_confirmed_element_change(question)
        or _is_requirement_or_element_contradiction(question)
    ):
        return RoutingDecision(
            rule_id="tier3-human-owner-invariant",
            owner="human",
            mode="escalate_owner",
            never_auto=True,
        )
    return None


@implements("COM-3133")
def route_tier2_duty_questions(
    question: Question,
    rules: list[RoutingRule] | None = None,
) -> RoutingDecision | None:
    """Route Tier 2 cross-team, runtime/infra, and escalation-backstop questions to ``operator-on-duty``."""
    if enforce_tier3_human_invariant(question) is not None:
        return None
    escalation_class: str | None = None
    try:
        from src.agents.operator_on_duty import reclassify_other_subtype

        escalation_class = reclassify_other_subtype(question)
    except Exception:
        escalation_class = None
    active_rules: Sequence[RoutingRule] = (
        DEFAULT_TIER2_DUTY_RULES if rules is None else rules
    )
    decision = evaluate_routing_rules(
        question,
        active_rules,
        escalation_class=escalation_class,
    )
    if (
        decision is None
        and rules is None
        and getattr(question, "audience", "team") == "team"
        and _is_unresolved_tier1_escalation(question)
    ):
        return RoutingDecision(
            rule_id="tier2-duty-unresolved-tier1-escalation",
            owner=_TIER2_DUTY_ACTION.owner,
            mode=_TIER2_DUTY_ACTION.mode,
            escalate_after_attempts=_TIER2_DUTY_ACTION.escalate_after_attempts,
            escalate_to=_TIER2_DUTY_ACTION.escalate_to,
            on_repeat=_TIER2_DUTY_ACTION.on_repeat,
            never_auto=_TIER2_DUTY_ACTION.never_auto,
        )
    if decision is None or decision.owner != "operator-on-duty":
        return None
    return decision


def _resolve_on_repeat(question: Question) -> OnRepeatAction | None:
    routing_meta = (question.context or {}).get("routing")
    if isinstance(routing_meta, dict) and isinstance(
        routing_meta.get("on_repeat"), dict
    ):
        try:
            return OnRepeatAction.model_validate(routing_meta["on_repeat"])
        except Exception:
            return None
    decision = route_tier2_duty_questions(question)
    if decision is not None:
        return decision.on_repeat
    return None


def _is_repeated_systemic_failure(ql: QuestionList, question: Question) -> bool:
    ctx = question.context or {}
    for flag in ("is_repeat", "repeated", "repeat"):
        if ctx.get(flag) is True:
            return True
    for key in ("repeat_count", "occurrence_count", "attempts"):
        val = ctx.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 2:
            return True
    occurrences = ctx.get("occurrences")
    if (
        isinstance(occurrences, int)
        and not isinstance(occurrences, bool)
        and occurrences >= 2
    ):
        return True
    if isinstance(occurrences, (list, tuple)) and len(occurrences) >= 2:
        return True

    history: list[Question] = []
    try:
        history.extend(ql.list_open())
        history.extend(ql.list_answered())
        if hasattr(ql, "_filter"):
            history.extend(ql._filter(status="consumed"))
    except Exception:
        history = []

    q_source = (question.source or "").strip().lower()
    q_finding_key = str(ctx.get("finding_key") or "").strip().lower()
    q_text = (question.question or "").strip().lower()
    for other in history:
        if other.id == question.id:
            continue
        other_ctx = other.context or {}
        if q_source and (other.source or "").strip().lower() == q_source:
            return True
        if (
            q_finding_key
            and str(other_ctx.get("finding_key") or "").strip().lower() == q_finding_key
        ):
            return True
        if q_text and (other.question or "").strip().lower() == q_text:
            return True
    return False


@implements("COM-3135")
def handle_tier2_repeat_bug(
    ql: QuestionList,
    question: Question,
    storage: Any,
) -> str | None:
    """Create an auto-approved technical ``SRC-BUG-*`` and close the alert on Tier 2 repeats."""
    if enforce_tier3_human_invariant(question) is not None:
        return None
    if storage is None:
        return None
    on_repeat = _resolve_on_repeat(question)
    if on_repeat is None or not on_repeat.file_bug:
        return None
    if not _is_repeated_systemic_failure(ql, question):
        return None

    from src.storage.models import Element

    raw_text = (question.question or "").strip()
    first_line = raw_text.splitlines()[0] if raw_text else "Repeated Tier 2 alert"
    title_prefix = f"[{question.source}] " if question.source else ""
    title = f"{title_prefix}{first_line}"[:160]
    content = "\n".join(
        [
            f"Source alert: {question.source or 'unknown'}",
            f"Question ID: {question.id}",
            f"Agent: {question.agent}",
            "",
            raw_text,
        ]
    ).strip()
    element = Element(
        id="",
        aspect="sources",
        element_type="source",
        title=title,
        content=content,
        tags=["operator-on-duty", "tier2-repeat", "technical"],
        attributes={
            "owner_approved": True,
            "category": "technical",
            "source_question_id": question.id,
            "alert_source": question.source,
        },
    )
    written = storage.write_element(
        element,
        actor="agent:operator-on-duty",
        intent="create",
        id_prefix="SRC-BUG",
        dedupe_by_title=False,
    )
    bug_id = (
        getattr(written, "element_id", None)
        or getattr(written, "id", None)
        or (written if isinstance(written, str) else None)
    )
    if not bug_id:
        return None

    if on_repeat.close_question:
        ql.answer(question.id, f"filed {bug_id}", actor="agent:operator-on-duty")
        ql.mark_consumed(question.id)
    return str(bug_id)
