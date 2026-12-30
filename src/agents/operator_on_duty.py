"""Operator-on-duty: evidence-backed answers to manager escalation questions.

Role: an in-server, always-on agent that reads each open team question with its context and returns a strict
JSON decision (class, decision, risk, reason). Classes (``_CLASSES``): 3a environment, 3b criterion selects
nothing, 3c0 empty cross-validation, 3c cross-validation findings, 3d out of attempts, 3e stale, 3f source
intake, 3g no_edits. 3b/3c/3d need evidence.

Escalation ladder: duty agent -> human operator -> owner. The agent proposes (a note, options kept); the
operator answers what it leaves; owner-audience and close/not_a_bug/owner_approved/release-hold questions
are never answered automatically.

Dry-run gate: by default the role only proposes. A class answers only when ``duty.answer_mode`` is on in
local.yaml and the class has >= 90 % agreement over >= 20 human answers (disabled again below 70 %).

Answer mode answers through ``QuestionList.answer`` (the human ``answer_question`` path) with actor
``agent:operator-on-duty`` and journals ``question_id`` and ``cost_usd`` in ``question/auto-answered``.















"""

import math
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Any

from src.agents.question_routing import (
    RoutingMatch,
    enforce_tier3_human_invariant,
    handle_tier2_repeat_bug,
    match_routing_predicates,
    route_tier1_analysis_questions,
    route_tier1_delivery_questions,
)
from src.agents.questions import Question, QuestionList
from src.tracing import implements, implements_module

implements_module(
    "COM-1569",
    "COM-1570",
    "COM-1571",
    "COM-1572",
    "COM-1583",
    "COM-1671",
    "COM-1672",
    "COM-1693",
    "COM-1694",
    "COM-1885",
    "COM-1886",
    "COM-1983",
    "COM-2925",
    "COM-3028",
    "COM-3030",
    "COM-3031",
    "COM-3032",
    "COM-3034",
    "COM-3036",
    "COM-3037",
    "COM-3128",
    "COM-3129",
    "COM-3130",
    "COM-3132",
    "COM-3133",
    "COM-3134",
    "COM-3135",
    "COM-3136",
    "COM-3267",
    "COM-3268",
    "REQ-204",
)


ACTOR = "agent:operator-on-duty"
VERIFY_TIMEOUT_S = 120
BUDGET_PER_QUESTION_USD = 0.50
BUDGET_PER_DAY_USD = 10.0
MIN_CONFIDENCE = 0.6
EVIDENCE_REQUIRED = frozenset({"3b", "3c", "3d"})
ANSWER_MODE_MIN_AGREEMENT = 0.9
ANSWER_MODE_MIN_QUESTIONS = 20
TICK_AGREEMENT_FLOOR = 0.7

# class -> (marker in the question text, answer)
_CLASSES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("3a", ("econnrefused", "login-probe", "5xx"), "retry"),
    ("3b", ("criterion_selects_nothing", "selects nothing"), "retry"),
    # owner 21.10 (R5): a refusal with no finding at all is an empty validator verdict -- accept
    ("3c0", ("refused by cross-validation: no findings",), "accept"),
    ("3c", ("cross-validation", "cross_validation"), "retry"),
    ("3d", ("out of attempts", "out-of-attempts"), "retry"),
    # operator 24.10 (owner: close the critical tasks to speed delivery up; SRC-BUG-836): a task refused as
    # no_edits had no class, so nobody proposed anything and its elements stayed blocked.
    ("3g", ("refused as no_edits",), "retry"),
    # owner 22.10: the intake question of a source the owner already approved -- analyse it
    (
        "3f",
        ("which elements does this source affect", "elements this source affects"),
        "analyze",
    ),
    ("3e", ("stale", "already merged"), "dismiss"),
)
#: Duty decisions that are never applied automatically (COM-1570); the question text and its options never decide this.
_NEVER_DECISIONS = frozenset({"close", "not_a_bug", "owner_approved"})
#: Distinct fixed subtypes split out of the catch-all ``other`` bucket so high-agreement
#: notices earn their own auto-answer switch without being dragged down by low-agreement
#: classes such as ``failed_plan_no_remedy``.
OTHER_SUBTYPE_CLASSES: tuple[str, ...] = (
    "acknowledge_notice",
    "duty_limit_pause",
    "confirmed_element_change",
    "acceptance_failure",
    "failed_plan_no_remedy",
    "promotion_remedy",
    "idle_plan_resumed",
    "canary_hold",
    "composed_agent_exhausted",
    "plan_liveness_recovery",
)
#: Subtypes of ``OTHER_SUBTYPE_CLASSES`` that may be auto-answered by duty.
ACTIONABLE_QUESTION_CLASSES: frozenset[str] = frozenset(
    {
        "acknowledge_notice",
        "duty_limit_pause",
        "acceptance_failure",
        "failed_plan_no_remedy",
        "promotion_remedy",
        "idle_plan_resumed",
        "canary_hold",
        "composed_agent_exhausted",
        "plan_liveness_recovery",
    }
)
#: Subtypes of ``OTHER_SUBTYPE_CLASSES`` that require owner authority and are never auto-answered (COM-3031).
OWNER_ONLY_CLASSES: frozenset[str] = frozenset(
    {
        "confirmed_element_change",
    }
)
#: The fixed class list of the duty agent (COM-1571); any other name is recorded as ``other``.
FIXED_CLASSES = (
    "3a",
    "3b",
    "3c",
    "3c0",
    "3d",
    "3e",
    "3f",
    "3g",
    "accept_minor_at_round_limit",
    *OTHER_SUBTYPE_CLASSES,
    "other",
)
#: Action class of COM-2599: accept a cross-validation refusal at the round limit when every remark is minor.
MINOR_ACCEPT_CLASS = "accept_minor_at_round_limit"
ACKNOWLEDGE_NOTICE_CLASS = "acknowledge_notice"
ACKNOWLEDGE_NOTICE_AUTO_ANSWERS = frozenset({"acknowledge"})
ACCEPTANCE_FAILURE_CLASS = "acceptance_failure"
ACCEPTANCE_FAILURE_AUTO_ANSWERS = frozenset({"retry", "refine"})
IDLE_PLAN_RESUMED_CLASS = "idle_plan_resumed"
IDLE_PLAN_RESUMED_AUTO_ANSWERS = frozenset({"replan", "park"})
FAILED_PLAN_NO_REMEDY_CLASS = "failed_plan_no_remedy"
FAILED_PLAN_NO_REMEDY_AUTO_ANSWERS = frozenset({"replan", "acknowledge"})
FAILED_PLAN_NO_REMEDY_MAX_REPLANS_PER_PLAN = 1
PROMOTION_REMEDY_CLASS = "promotion_remedy"
PROMOTION_REMEDY_AUTO_ANSWERS = frozenset({"apply remedy", "hand to operator"})
CANARY_HOLD_CLASS = "canary_hold"
CANARY_HOLD_AUTO_ANSWERS = frozenset({"retry", "refine"})
CANARY_HOLD_MAX_ACTIONS_PER_TASK = 2
COMPOSED_AGENT_EXHAUSTED_CLASS = "composed_agent_exhausted"
COMPOSED_AGENT_EXHAUSTED_AUTO_ANSWERS = frozenset({"refine"})
COMPOSED_AGENT_EXHAUSTED_MAX_REFINES_PER_PLAN = 1
PLAN_LIVENESS_RECOVERY_CLASS = "plan_liveness_recovery"
PLAN_LIVENESS_RECOVERY_AUTO_ANSWERS = frozenset({"retry", "replan", "keep"})
_FIRE_CONTROL_CLASSES = frozenset(
    {
        CANARY_HOLD_CLASS,
        COMPOSED_AGENT_EXHAUSTED_CLASS,
        PLAN_LIVENESS_RECOVERY_CLASS,
    }
)
_PLAN_LIVENESS_RE = re.compile(
    r"^\[team(?::[^\]]+)?\](?:\[[^\]]+\])*\s+plan\s+plan-[a-z0-9-]+\s+in\s+state\s+\S+.*\bhas no task and no open question\b"
)
_TERMINAL_OR_SUPERSEDED_PLAN_STATES = frozenset(
    {
        "done",
        "closed",
        "terminal",
        "completed",
        "cancelled",
        "superseded",
        "deprecated",
    }
)
DETERMINISTIC_PROMOTION_REASONS = frozenset(
    {
        "server_release_check_failed",
        "release_canary_failed",
        "candidate_smoke_test_failed",
        "candidate_verification_failed",
        "public_tree_audit_failed",
        "config_unloadable",
        "deploy/stale-plugin-bundle",
        "removed_attribute_remains",
    }
)
#: Classes the duty agent answers itself when local.yaml sets duty.answer_mode (owner 21.10, R5):
#: empty findings -> accept, findings -> retry, environment -> retry. Everything else stays a proposal.
ANSWER_CLASSES = frozenset({"3a", "3c0", "3c", "3f", "3d", "3g"})
#: Classes retried at most once per plan task: a second escalation of the same task goes to the human
#: (24.10, SRC-BUG-836: the per-question counter let every new question of a failing task retry again).
RETRY_ONCE_CLASSES = frozenset({"3d", "3g"})


def task_ref(text: str) -> tuple[str | None, str | None]:
    """The (plan id, task id) a delivery escalation names, e.g. ``plan PLAN-X-1, task T2``."""
    import re

    plan = re.search(r"\b(PLAN-[A-Za-z0-9-]+?)(?:::|,|\s|$)", text or "")
    task = re.search(r"::([A-Z][\w-]*)", text or "") or re.search(
        r"\b[Tt]ask ([A-Z][\w-]*\d)\b", text or ""
    )
    return (plan.group(1) if plan else None, task.group(1) if task else None)


def prior_task_retries(ql: QuestionList, question: Question) -> int:
    """Duty retries already answered for the plan task this question names."""
    ref = task_ref(question.question or "")
    if ref[0] is None:
        return 0
    return sum(
        1
        for q in ql.list_answered()
        if ((q.context or {}).get("proposal") or {}).get("actor") == ACTOR
        and ((q.context or {}).get("proposal") or {}).get("class") in RETRY_ONCE_CLASSES
        and task_ref(q.question or "") == ref
    )


def elements_parked(project_path: Any, element_ids: list[str]) -> bool:
    """Whether any element carries the owner's ``parked`` attribute (deferred work is never retried)."""
    try:
        from src.storage.filesystem import shared_storage

        storage = shared_storage(project_path)
        for eid in element_ids or []:
            try:
                if (storage.read_element(eid).attributes or {}).get("parked"):
                    return True
            except KeyError:
                continue
    except Exception:
        return False
    return False


@implements("COM-1571")
def fixed_class(name: Any) -> str:
    """

    The duty agent's class name when it is on the fixed list, else ``other``.
    """
    return name if isinstance(name, str) and name in FIXED_CLASSES else "other"


@implements("COM-1571", "COM-3032", "COM-3267", "COM-3268")
def reclassify_other_subtype(question: Question) -> str | None:
    """Subtype in :data:`OTHER_SUBTYPE_CLASSES` for a question outside ``3a..3g``, else ``None``."""
    low = (question.question or "").lower()
    opts = [str(o).strip().lower() for o in (question.options or [])]
    ctx = question.context or {}
    if opts == ["acknowledge"]:
        return "acknowledge_notice"
    if (
        ctx.get("kind") == "duty_limit_pause"
        or opts == ["replan", "park", "reset limit & retry"]
        or ("hourly ceiling" in low and "duty actions" in low)
        or ("per-element limit" in low and "actions reached" in low)
    ):
        return "duty_limit_pause"
    if "would change the confirmed" in low or (
        bool(opts) and opts[0].startswith("apply (the new statement holds)")
    ):
        return "confirmed_element_change"
    if (
        "[team:delivery]" in low
        and "canary task" in low
        and "failed on the coder path" in low
        and ("retry" in opts or "refine" in opts)
    ):
        return CANARY_HOLD_CLASS
    if (
        "[team:delivery]" in low
        and "composed agent" in low
        and "also failed" in low
        and "refine" in opts
    ):
        return COMPOSED_AGENT_EXHAUSTED_CLASS
    if (
        _PLAN_LIVENESS_RE.search(low)
        and {"retry", "replan", "keep"}.issubset(set(opts))
    ) or (
        (
            ctx.get("kind") == "no_task_after_intake"
            or "has no queued or running task after intake" in low
        )
        and "retry" in opts
    ):
        return PLAN_LIVENESS_RECOVERY_CLASS
    if "acceptance keeps failing" in low:
        return "acceptance_failure"
    if "reconciliation posted no task or plan as a remedy" in low or (
        opts == ["replan", "acknowledge"] and "failed" in low
    ):
        return "failed_plan_no_remedy"
    if "consecutive blue promotions failed" in low or opts == [
        "apply remedy",
        "hand to operator",
    ]:
        return "promotion_remedy"
    if "idle_plan" in low or (
        "was resumed" in low and "no plan or task came of it" in low
    ):
        return "idle_plan_resumed"
    return None


@implements("COM-1571")
def classify_escalation(question: Question) -> str | None:
    """

    Class 3a-3g or distinct ``other`` subtype of an escalation question, or None when no class fits.
    """
    subtype = reclassify_other_subtype(question)
    if subtype == "acknowledge_notice" or subtype in _FIRE_CONTROL_CLASSES:
        return subtype
    text = (question.question or "").lower()
    ctx_kind = (question.context or {}).get("kind")
    is_delivery_question = ctx_kind == "doc_verification_park" or text.startswith(
        "[team:delivery]"
    )
    for cls, markers, _answer in _CLASSES:
        if is_delivery_question and cls in ("3c0", "3c"):
            continue
        if any(m in text for m in markers):
            return cls
    return subtype


def evidence_ok(cls: str, evidence: list[dict[str, Any]] | None) -> bool:
    """Classes 3b-3d need non-empty evidence; the manager rejects empty ones."""
    if cls in EVIDENCE_REQUIRED:
        return bool(evidence) and all(bool(e) for e in evidence or [])
    return True


def run_in_verify_copy(command: list[str], source_dir: str) -> dict[str, Any]:
    """Run ``command`` in a throw-away copy of ``source_dir`` (120 s limit)."""
    import shutil
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "verify"
        shutil.copytree(source_dir, copy, symlinks=True)
        try:
            done = subprocess.run(
                command,
                cwd=copy,
                capture_output=True,
                text=True,
                timeout=VERIFY_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return {
                "command": " ".join(command),
                "exit_code": None,
                "output_tail": "timeout",
            }
    return {
        "command": " ".join(command),
        "exit_code": done.returncode,
        "output_tail": (done.stdout + done.stderr)[-1000:],
    }


@implements("COM-1570", "COM-3031", "COM-3128", "COM-3136")
def guard_auto_answer(
    question: Question,
    *,
    confidence: float,
    spent_question_usd: float = 0.0,
    spent_day_usd: float = 0.0,
    prior_auto_answers: int = 0,
    allow_product: bool = False,
    decision: str | None = None,
    never_auto: bool = False,
) -> str | None:
    """Reason the question must go to the human untouched, or None if allowed.

    Only the category, the audience, owner-only classes, declarative ``never_auto``
    locks, Tier 3 Human Owner hard invariants, and the duty's own ``decision``
    exclude a question; words of the question text or its options never do otherwise.

    ``allow_product`` lets one product question through: the intake question of
    a source the owner already approved (class 3f).
    """
    decided = (decision or "").strip().lower()
    routing_meta = (question.context or {}).get("routing")
    stale_tier3_product_lock = (
        allow_product
        and isinstance(routing_meta, dict)
        and routing_meta.get("rule_id") == "tier3-human-owner-invariant"
        and getattr(question, "audience", "team") != "owner"
    )
    if never_auto or (
        isinstance(routing_meta, dict)
        and routing_meta.get("never_auto") is True
        and not stale_tier3_product_lock
    ):
        return "never-automatic"
    if question.category == "product" and not allow_product:
        return "product"
    if getattr(question, "audience", "team") == "owner":
        return "owner"
    if reclassify_other_subtype(question) in OWNER_ONLY_CLASSES:
        return "owner-only-class"
    tier3_target = (
        question.model_copy(update={"category": "technical"})
        if allow_product
        else question
    )
    if enforce_tier3_human_invariant(tier3_target) is not None:
        return "never-automatic"
    if decided in _NEVER_DECISIONS or (
        "release hold" in decided and "owner" in decided
    ):
        return "never-automatic"
    if prior_auto_answers >= 1:
        return "second-in-chain"
    if confidence < MIN_CONFIDENCE:
        return "low-confidence"
    if (
        spent_question_usd >= BUDGET_PER_QUESTION_USD
        or spent_day_usd >= BUDGET_PER_DAY_USD
    ):
        return "budget"
    return None


def source_owner_approved(project_path: Any, text: str) -> bool:
    """The ``[SRC-…]`` the question names has ``owner_approved: true`` in its file."""
    import re
    from pathlib import Path

    import yaml

    m = re.search(r"\[(SRC(?:-BUG)?-\d+)\]", text)
    if not m:
        return False
    source_id = m.group(1)
    sources_dir = Path(project_path) / "aspects" / "sources"
    path = sources_dir / f"{source_id}.md"
    if not path.is_file() and sources_dir.is_dir():
        nested = next(
            (p for p in sorted(sources_dir.rglob(f"{source_id}.md")) if p.is_file()),
            None,
        )
        if nested is not None:
            path = nested
    try:
        front = path.read_text(encoding="utf-8").split("---", 2)[1]
        return (yaml.safe_load(front) or {}).get("owner_approved") is True
    except (OSError, IndexError, yaml.YAMLError, AttributeError):
        return False


@implements("COM-1569", "COM-1971")
def propose_escalation_answer(
    ql: QuestionList,
    question_id: str,
    *,
    confidence: float,
    evidence: list[dict[str, Any]],
    cost_usd: float = 0.0,
    spent_day_usd: float = 0.0,
    mode: str = "propose",
) -> dict[str, Any] | None:
    """Classify, guard, and write the proposal as a note (options kept).

    Returns the proposal, or None when the question stays untouched.


    """
    from src.tracing import emit_op_event

    q = next((x for x in ql.list_open() if x.id == question_id), None)
    if q is None:
        return None
    cls = classify_escalation(q)
    prior = int((q.context or {}).get("auto_answers", 0))
    if cls in RETRY_ONCE_CLASSES:
        if elements_parked(
            ql._store.project_path, list((q.context or {}).get("element_ids") or [])
        ):
            return None
        prior = max(prior, prior_task_retries(ql, q))
    approved_intake = cls == "3f" and source_owner_approved(
        ql._store.project_path, q.question or ""
    )
    if cls == "3f" and not approved_intake:
        return None
    if cls is None or guard_auto_answer(
        q,
        confidence=confidence,
        spent_question_usd=cost_usd,
        spent_day_usd=spent_day_usd,
        prior_auto_answers=prior,
        allow_product=approved_intake,
    ):
        return None
    if not evidence_ok(cls, evidence):
        return None
    answer = next((a for c, _m, a in _CLASSES if c == cls), None)
    if answer is None or answer not in (q.options or []):
        return None
    proposal = {
        "question_id": q.id,
        "class": cls,
        "answer": answer,
        "evidence": evidence,
        "cost_usd": cost_usd,
        "confidence": confidence,
        "cause": (q.context or {}).get("cause"),
    }
    ql._store.update(
        q.id,
        context={
            **q.context,
            "proposal": {**proposal, "actor": ACTOR},
            "auto_answers": prior + 1,
            "note": f"{ACTOR} proposes {answer!r} ({cls})",
        },
    )
    emit_op_event(
        "question/auto-answered",
        "info",
        "question/auto-answered",
        proposal,
        project_path=str(ql._store.project_path),
        element_id="COM-1569",
        operation="propose_escalation_answer",
        delivery=True,
        outcome="ok",
    )
    if mode == "answer":
        return answer_as_operator(ql, q.id, proposal)
    return proposal


DUTY_DECISION_KEYS = frozenset({"class", "decision", "risk", "reason"})


@implements("COM-1971")
def parse_duty_decision(reply: str | None) -> dict[str, Any] | None:
    """Duty decision {class, decision, risk, reason} from a bare, fenced or text-surrounded JSON object.

    None when no object has exactly those keys.


    """
    import json

    text = reply or ""
    decoder = json.JSONDecoder()
    pos = text.find("{")
    while pos != -1:
        try:
            data, end = decoder.raw_decode(text, pos)
        except ValueError:
            pos = text.find("{", pos + 1)
            continue
        if isinstance(data, dict) and set(data) == DUTY_DECISION_KEYS:
            return data
        pos = text.find("{", end if isinstance(data, dict) else pos + 1)
    return None


BUDGET_PER_HOUR_USD = 1.0
DUTY_CALL_ESTIMATE_USD = 0.05
DISABLE_BELOW_AGREEMENT = TICK_AGREEMENT_FLOOR
DUTY_OUTCOMES = frozenset({"confirmed", "failed", "re-asked", "overridden", "reverted"})


#: Classes whose answer is a retry/accept of a passed round; everything else is high risk.
ROUTINE_CLASSES = frozenset({"3c0", "3d", "3g"})


@implements("REQ-333")
def is_lost_task_question(q: Question) -> bool:
    """

    A question about a task the manager found missing from the queue.
    """
    return "is not in the queue" in (q.question or "").lower()


@implements("COM-1947")
def duty_risk(q: Question) -> str:
    """

    Routing risk of a question: ``low`` for a retry or accept of a passed round,
    ``high`` for analysis refusals, incidents and questions without a class.
    """
    cls = classify_escalation(q)
    routine = cls in ROUTINE_CLASSES or (
        cls == "3c" and passed_rounds(q.context) is not None
    )
    return "low" if routine or is_lost_task_question(q) else "high"


@implements("COM-1569")
def bound_duty_budget(
    spent_hour_usd: float,
    next_cost_usd: float,
    limit_usd: float = BUDGET_PER_HOUR_USD,
) -> bool:
    """

    Whether the next duty call fits the per-hour budget; False when it would exceed it.
    """
    return spent_hour_usd + next_cost_usd <= limit_usd


def _emit_duty(
    ql: QuestionList, event: str, payload: dict[str, Any], level: str = "info"
) -> None:
    from src.tracing import emit_op_event

    emit_op_event(
        event,
        level,
        event,
        payload,
        project_path=str(ql._store.project_path),
        element_id="COM-1569",
        operation="propose_escalation_answer",
        delivery=True,
    )


def _class_state_path(ql: QuestionList) -> Any:
    from pathlib import Path

    return Path(ql._store.project_path) / "duty_classes.json"


def class_agreements(ql: QuestionList) -> dict[str, list[bool]]:
    """Per class: did the human answer equal the duty decision, for every human-answered proposal."""
    out: dict[Any, list[bool]] = {}
    for q in ql.list_answered():
        ctx = q.context or {}
        proposal = ctx.get("proposal") or {}
        if proposal.get("actor") != ACTOR or ctx.get("answered_by") in (None, ACTOR):
            continue
        cls = proposal.get("class")
        if cls == "other":
            sub = reclassify_other_subtype(q)
            if sub is not None:
                cls = sub
        out.setdefault(cls, []).append(
            (q.answer or "").strip() == proposal.get("answer")
        )
    return out


@implements("COM-3137")
def class_enabled_map(ql: QuestionList) -> dict[str, bool]:
    """Per-class answer switch: unified via ``resolve_routing_policy`` (COM-3137).

    When ``routing_rules`` is configured in ``local.yaml``, it governs auto-answer
    switches directly and ``duty_classes.json`` never silently overrides it.
    When ``routing_rules`` is omitted, agreement state updates ``duty_classes.json``
    and explicit ``duty.apply_classes`` takes precedence without silent conflicts.
    """
    import json
    from pathlib import Path

    from src.agents.question_routing_policy import resolve_routing_policy

    project_path = Path(ql._store.project_path)
    policy = resolve_routing_policy(project_path, ql)
    if policy.source == "routing_rules":
        return dict(policy.apply_classes)

    path = _class_state_path(ql)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    for cls in OWNER_ONLY_CLASSES:
        state.pop(cls, None)
    for cls, agreed in class_agreements(ql).items():
        if cls in OWNER_ONLY_CLASSES:
            continue
        if answer_enabled(agreed):
            state[cls] = True
        elif sum(agreed) / len(agreed) < DISABLE_BELOW_AGREEMENT:
            state[cls] = False
    path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    return dict(resolve_routing_policy(project_path, ql).apply_classes)


@implements("COM-1569", "COM-1946")
def journal_duty_outcome(
    ql: QuestionList, question_id: str, outcome: str, cost_usd: float = 0.0
) -> None:
    """

    Journal the outcome (confirmed, failed or re-asked) against the decision made for ``question_id``.
    """
    if outcome not in DUTY_OUTCOMES:
        raise ValueError(f"unknown duty outcome {outcome!r}")
    _emit_duty(
        ql,
        "duty/outcome",
        {"question_id": question_id, "outcome": outcome, "cost_usd": cost_usd},
    )


@implements("COM-1946")
def label_duty_outcomes(ql: QuestionList) -> dict[str, str]:
    """

    Label each duty proposal from the later action of a person on the same question:
    ``confirmed`` when the answer equals the proposal, ``overridden`` when a different
    answer was given, ``reverted`` when its effect was undone (``context.reverted``).
    Each proposal is journalled once as ``duty/outcome``; returns the labels written.
    """
    labels: dict[str, str] = {}
    for q in [
        Question(**row)
        for row in ql._store.list_all()
        if row.get("status") in {"answered", "consumed"}
    ]:
        ctx = q.context or {}
        proposal = ctx.get("proposal") or {}
        if proposal.get("actor") != ACTOR:
            continue
        if ctx.get("reverted"):
            label = "reverted"
        elif ctx.get("answered_by") in (None, ACTOR):
            continue
        elif (q.answer or "").strip() == proposal.get("answer"):
            label = "confirmed"
        else:
            label = "overridden"
        if ctx.get("outcome_labelled") == label:
            continue
        journal_duty_outcome(ql, q.id, label)
        ql._store.update(q.id, context={**ctx, "outcome_labelled": label})
        labels[q.id] = label
    return labels


MISSED_CASE_ACTIONS = frozenset({"manager_action", "question_answer", "status_change"})


@implements("COM-2199", note="COM-1946")
def _subject_proposals(ql: QuestionList, subject: str) -> list[dict[str, Any]]:
    """Earlier proposals on a question, plan or task."""
    proposals: dict[str, dict[str, Any]] = {}
    for q in [Question(**row) for row in ql._store.list_all()]:
        ctx = q.context or {}
        proposal = ctx.get("proposal") or {}
        subjects = {q.id, ctx.get("subject"), ctx.get("plan_id"), ctx.get("task_id")}
        if proposal.get("actor") == ACTOR and subject in subjects:
            proposals[q.id] = {**proposal, "question_id": q.id}
    if not subject.startswith("Q-"):
        from src.journal.reader import JournalReader

        for event in JournalReader(ql._store.project_path).iter_events(
            kinds=["duty/proposal", "duty/decision", "duty/action-proposed"]
        ):
            p = event.payload or {}
            if subject == (p.get("subject") or p.get("question_id")):
                key = str(p.get("action_id") or p.get("question_id") or subject)
                proposals[key] = p
    return list(proposals.values())


@implements("COM-2199", "COM-1946")
def journal_subject_intervention(
    ql: QuestionList,
    subject: str,
    fault: str,
    action: str,
    kind: str,
    *,
    actor: str = "operator",
) -> None:
    """Record human interventions and label prior proposals on their subject."""
    if actor not in {"operator", "owner", "human"} and not actor.startswith("human:"):
        return
    proposals = _subject_proposals(ql, subject)
    if not proposals:
        journal_missed_case(ql, subject, fault, action, kind)
        return
    # Question outcomes are labelled by the duty pass, including consumed answers.
    if kind == "question_answer":
        return
    for proposal in proposals:
        expected: Any = (
            proposal.get("answer") or proposal.get("action") or proposal.get("class")
        )
        expected = {"re-dispatch": "plan_approved"}.get(expected, expected)
        outcome = (
            "reverted"
            if action in {"revert", "reverted", "undo"}
            else ("confirmed" if action == expected else "overridden")
        )
        _emit_duty(
            ql,
            "duty/outcome",
            {
                "subject": subject,
                "question_id": proposal.get("question_id", subject),
                "action_id": proposal.get("action_id"),
                "outcome": outcome,
                "action": action,
            },
        )


@implements("COM-2199")
def journal_missed_case(
    ql: QuestionList,
    subject: str,
    fault: str,
    action: str,
    kind: str = "question_answer",
    *,
    proposed_subjects: frozenset[str] | set[str] = frozenset(),
) -> bool:
    """

    Journal ``duty/missed-case`` for an operator or owner intervention (``manager_action``,
    ``question_answer`` or ``status_change``) on ``subject`` that no earlier duty proposal
    covered, with the subject, the fault and the action taken. A subject that is a question
    carrying a duty proposal, or is listed in ``proposed_subjects`` (plans, tasks), is not a
    missed case. Returns whether a case was journalled.
    """
    if kind not in MISSED_CASE_ACTIONS:
        raise ValueError(f"unknown intervention kind {kind!r}")
    if subject in proposed_subjects:
        return False
    if _subject_proposals(ql, subject):
        return False
    _emit_duty(
        ql,
        "duty/missed-case",
        {"subject": subject, "fault": fault, "action": action, "kind": kind},
        "warn",
    )
    return True


@implements("COM-1569", "COM-1946")
def duty_kpis(
    decisions: list[dict[str, Any]], outcomes: dict[str, str]
) -> dict[str, Any]:
    """

    Per-class counts, agreement (confirmed / outcomes), total cost and cost per decision from journalled
    ``duty/decision`` rows and their ``duty/outcome`` by question id; the overall share is
    ``auto_answer_agreement``.
    """
    by_class: dict[str, dict[str, Any]] = {}
    for d in decisions:
        row = by_class.setdefault(
            d["class"], {"count": 0, "confirmed": 0, "judged": 0, "cost_usd": 0.0}
        )
        row["count"] += 1
        row["cost_usd"] += d.get("cost_usd", 0.0)
        outcome = outcomes.get(d["question_id"])
        if outcome:
            row["judged"] += 1
            row["confirmed"] += outcome == "confirmed"
    for row in by_class.values():
        row["agreement"] = row["confirmed"] / row["judged"] if row["judged"] else None
        row["cost_per_decision_usd"] = row["cost_usd"] / row["count"]
    judged = sum(r["judged"] for r in by_class.values())
    return {
        "by_class": by_class,
        "auto_answer_agreement": (
            sum(r["confirmed"] for r in by_class.values()) / judged if judged else None
        ),
    }


_LIVE_PLAN_TASK_KINDS = (
    "task/queued",
    "task/requeued",
    "task/claimed",
    "task/done",
    "task/failed",
    "task/duplicate-dropped",
    "provider/run_failure",
    "run/start",
    "run/end",
    "run/aborted",
)
_LIVE_TASK_STATUSES = frozenset({"claimed", "running", "queued"})
_TASK_KIND_TO_STATUS = {
    "task/queued": "queued",
    "task/requeued": "queued",
    "provider/run_failure": "queued",
    "task/claimed": "claimed",
    "run/start": "running",
    "run/end": "ended",
    "run/aborted": "aborted",
    "task/done": "done",
    "task/failed": "failed",
    "task/duplicate-dropped": "dropped",
}


def _is_replan_decision(decision: str | None) -> bool:
    decided = (decision or "").strip().lower()
    return decided in ("replan", "re-plan") or decided.startswith(
        ("replan:", "replan ", "re-plan:", "re-plan ")
    )


def _question_plan_id(question: Question) -> str | None:
    ctx = question.context or {}
    plan_id = ctx.get("plan_id")
    if isinstance(plan_id, str) and plan_id.strip():
        return plan_id.strip()
    subject = ctx.get("subject")
    if isinstance(subject, str) and subject.strip().startswith("PLAN-"):
        return subject.strip()
    ref_plan, _ = task_ref(question.question or "")
    if ref_plan:
        return ref_plan
    match = re.search(r"\b(PLAN-[A-Za-z0-9-]+)", question.question or "")
    return match.group(1) if match else None


@implements("COM-2925")
def guard_live_plan_replan(
    project_path: Any,
    plan_id: str | None,
    *,
    decision: str | None = "replan",
) -> str | None:
    """Return a block reason when ``decision`` is a re-plan for a plan that has
    any claimed, running or queued task (including a queued test deployment),
    or ``None`` when allowed."""
    if not _is_replan_decision(decision) or not plan_id or not project_path:
        return None
    from src.journal.reader import JournalReader

    prefix = f"{plan_id}::"
    task_status: dict[str, str] = {}
    run_to_task: dict[str, str] = {}
    for event in JournalReader(project_path).iter_events(kinds=_LIVE_PLAN_TASK_KINDS):
        payload = event.payload or {}
        ev_plan = str(payload.get("plan_id") or "")
        raw_task_id = str(payload.get("task_id") or "")
        ev_run_id = str(getattr(event, "run_id", None) or payload.get("run_id") or "")

        if (
            event.kind in ("run/end", "run/aborted")
            and ev_run_id
            and ev_run_id in run_to_task
        ):
            task_key = run_to_task.pop(ev_run_id)
            if task_status.get(task_key) == "running":
                task_status[task_key] = _TASK_KIND_TO_STATUS[event.kind]
            continue

        candidate_id = raw_task_id or (
            ev_run_id if event.kind in ("run/start", "run/end", "run/aborted") else ""
        )
        if not (candidate_id.startswith(prefix) or ev_plan == plan_id):
            continue
        if candidate_id.startswith(prefix):
            task_key = candidate_id[len(prefix) :]
        elif candidate_id:
            task_key = candidate_id
        else:
            continue

        status = _TASK_KIND_TO_STATUS[event.kind]
        if event.kind == "run/start" and ev_run_id:
            run_to_task[ev_run_id] = task_key
        elif event.kind in ("task/done", "task/failed", "task/duplicate-dropped"):
            if ev_run_id:
                run_to_task.pop(ev_run_id, None)
        task_status[task_key] = status

    live = {tid: st for tid, st in task_status.items() if st in _LIVE_TASK_STATUSES}
    if live:
        summary = ", ".join(f"{tid}={st}" for tid, st in sorted(live.items()))
        return f"plan {plan_id} has live task(s): {summary}"
    return None


def _duty_stop(
    ql: QuestionList,
    q: Question,
    error: str,
    *,
    count_failure: bool = True,
) -> None:
    """No answer: journal ``duty/failed`` and raise exactly one incident per question."""
    _emit_duty(ql, "duty/failed", {"question_id": q.id, "error": error})
    if count_failure:
        # the next call of this question climbs one rung of the ladder
        failures = int((q.context or {}).get("duty_failures", 0)) + 1
        ql._store.update(q.id, context={**q.context, "duty_failures": failures})
        q = next((x for x in ql.list_open() if x.id == q.id), q)
    if not (q.context or {}).get("duty_incident"):
        _emit_duty(
            ql,
            "delivery/incident",
            {"source": "duty", "summary": f"duty left {q.id} to the operator: {error}"},
            "error",
        )
        ql._store.update(q.id, context={**q.context, "duty_incident": True})


@implements(
    "COM-1569",
    "COM-1572",
    "COM-1885",
    "COM-1971",
    "COM-2925",
    "COM-3030",
    "COM-3034",
    "COM-3036",
    "COM-3037",
    "COM-3267",
    "COM-3268",
    "REQ-333",
    note="a low-risk retry for a lost task is applied at once, class switch or not.",
)
def propose_from_duty_agent(
    ql: QuestionList,
    question_id: str,
    agent: Callable[[Question], tuple[str | None, float]],
    *,
    spent_hour_usd: float = 0.0,
    evidence: list[dict[str, Any]] | None = None,
    mode: str = "propose",
    forbid_retry: bool = False,
) -> dict[str, Any] | None:
    """Ask the duty agent (``agent`` returns (reply, cost_usd)), then record its decision.

    A class not enabled gets a proposal note only. A missing/invalid reply, a decision outside the
    question's options, an exception or a call over the hourly budget writes no answer, journals
    ``duty/failed`` and leaves the question to the operator with one incident.
    With ``forbid_retry`` (the round limit, COM-1885) only the ``retry`` option is removed.



    """
    q = next((x for x in ql.list_open() if x.id == question_id), None)
    if q is None:
        return None
    if not bound_duty_budget(spent_hour_usd, DUTY_CALL_ESTIMATE_USD):
        _duty_stop(ql, q, "hourly duty budget would be exceeded")
        return None
    cost = 0.0
    decision = None
    live_plan_blocked = False
    try:
        reply, cost = agent(q)
        decision = parse_duty_decision(reply)
        error = None if decision else "missing or invalid duty decision"
        if decision and decision["decision"] not in (q.options or []):
            error = "decision is not one of the question's options"
        if decision and forbid_retry and decision["decision"] == "retry":
            error = "retry is not allowed at the round limit"
            # a substantive remark: the reason names the remark that decided it (COM-1885)
            ql._store.update(
                q.id,
                context={**q.context, "deciding_remark": str(decision["reason"])},
            )
            q = next((x for x in ql.list_open() if x.id == q.id), q)
        if (
            decision
            and fixed_class(decision["class"]) == MINOR_ACCEPT_CLASS
            and decision["decision"] != "accept"
        ):
            error = "minor accept is only an accept"
        if decision and not evidence_ok(fixed_class(decision["class"]), evidence):
            error = "evidence missing for the class"
        if decision and not error:
            candidate_cls = fixed_class(decision["class"])
            if candidate_cls == "other":
                inferred_cls = reclassify_other_subtype(q)
                if inferred_cls in _FIRE_CONTROL_CLASSES:
                    candidate_cls = inferred_cls
            if (
                candidate_cls == PLAN_LIVENESS_RECOVERY_CLASS
                and str(decision["decision"]).strip().lower()
                in PLAN_LIVENESS_RECOVERY_AUTO_ANSWERS
                and "keep" in (q.options or [])
                and _plan_should_keep_liveness(
                    ql._store.project_path, q, _question_plan_id(q)
                )
            ):
                decision = {**decision, "decision": "keep"}
            live_plan_error = guard_live_plan_replan(
                ql._store.project_path,
                _question_plan_id(q),
                decision=decision["decision"],
            )
            if live_plan_error:
                error = live_plan_error
                live_plan_blocked = True
    except Exception as exc:
        error = f"duty agent failed: {exc}"
    if error:
        quota_cooldown = _is_quota_cooldown_failure(error)
        _duty_stop(ql, q, error, count_failure=not quota_cooldown)
        if quota_cooldown:
            q = next((x for x in ql.list_open() if x.id == q.id), q)
            ql._store.update(
                q.id,
                context={
                    **q.context,
                    "duty_defer_until": _quota_cooldown_until(
                        error, now=time.time()
                    ),
                },
            )
        elif live_plan_blocked or _is_retryable_duty_failure(error):
            q = next((x for x in ql.list_open() if x.id == q.id), q)
            ql._store.update(
                q.id,
                context={
                    **q.context,
                    "duty_defer_until": time.time() + DUTY_FAILURE_RETRY_BACKOFF_S,
                },
            )
        report_unappliable_proposal(
            ql,
            q.id,
            fixed_class(decision["class"]) if decision else "other",
            error,
            decision["decision"] if decision else None,
        )
        return None
    assert decision is not None  # error is unset only for a parsed decision
    cls = fixed_class(decision["class"])
    if cls == "other":
        inferred_subtype = reclassify_other_subtype(q)
        if inferred_subtype in _FIRE_CONTROL_CLASSES:
            cls = inferred_subtype
    from pathlib import Path

    policy_fp = duty_policy_fingerprint(Path(ql._store.project_path))
    proposal = {
        "question_id": q.id,
        "class": cls,
        "answer": decision["decision"],
        "risk": decision["risk"],
        "reason": decision["reason"],
        "evidence": evidence or [],
        "cost_usd": cost,
        "cause": (q.context or {}).get("cause"),
        "policy_fingerprint": policy_fp,
    }
    _emit_duty(ql, "duty/decision", proposal)
    ql._store.update(
        q.id,
        context={
            **q.context,
            "proposal": {**proposal, "actor": ACTOR},
            "note": f"{ACTOR} proposes {proposal['answer']!r} ({cls}): {decision['reason']}",
        },
    )

    if cls == MINOR_ACCEPT_CLASS:
        return _apply_minor_accept(ql, q, proposal)
    if cls == ACKNOWLEDGE_NOTICE_CLASS and mode == "answer":
        return apply_acknowledge_notice_policy(ql, q, proposal)
    if cls == ACCEPTANCE_FAILURE_CLASS and mode == "answer":
        return apply_acceptance_failure_policy(ql, q, proposal)
    if cls == IDLE_PLAN_RESUMED_CLASS and mode == "answer":
        return apply_idle_plan_resumed_policy(ql, q, proposal)
    if cls == FAILED_PLAN_NO_REMEDY_CLASS and mode == "answer":
        return apply_failed_plan_no_remedy_policy(ql, q, proposal)
    if cls == PROMOTION_REMEDY_CLASS and mode == "answer":
        return apply_promotion_remedy_policy(ql, q, proposal)
    if cls in (CANARY_HOLD_CLASS, COMPOSED_AGENT_EXHAUSTED_CLASS) and mode == "answer":
        return apply_canary_and_composed_agent_policy(ql, q, proposal)
    if cls == PLAN_LIVENESS_RECOVERY_CLASS and mode == "answer":
        return apply_plan_liveness_recovery_policy(ql, q, proposal)
    enabled = class_enabled_map(ql).get(cls) is True or (
        is_lost_task_question(q)
        and proposal["risk"] == "low"
        and proposal["answer"] == "retry"
    )
    approved_intake = cls == "3f" and source_owner_approved(
        ql._store.project_path, q.question or ""
    )
    blocked = guard_auto_answer(
        q,
        confidence=DUTY_CONFIDENCE,
        decision=proposal["answer"],
        allow_product=approved_intake,
    )
    if cls in OWNER_ONLY_CLASSES:
        blocked = blocked or "owner-only-class"
    if mode == "answer" and enabled and not blocked:
        return answer_as_operator(ql, q.id, proposal)
    if mode == "answer" and (blocked == "never-automatic" or not enabled):
        report_unappliable_proposal(
            ql, q.id, cls, blocked or "class-off", proposal["answer"]
        )
    return proposal


@implements("COM-2599", "COM-1679", "COM-1946")
def _apply_minor_accept(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Answer ``accept`` for a round-limit refusal whose remarks are all minor.

    The class is its own entry of ``duty.apply_classes``: while off the decision stays a proposal;
    when on it is applied within ``duty.action_ceiling_per_hour`` (at the ceiling the question stays
    open). An applied accept is journalled as ``duty/action`` so a later operator review that
    disagrees counts as overridden in the duty KPI.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    project = Path(ql._store.project_path)
    try:
        enabled = duty_service._enabled_classes(project).get(MINOR_ACCEPT_CLASS) is True
        ceiling = duty_service._action_ceiling(project)
    except (ValueError, yaml.YAMLError):
        enabled, ceiling = False, 0
    if not enabled:
        report_unappliable_proposal(
            ql, q.id, MINOR_ACCEPT_CLASS, "class-off", proposal["answer"]
        )
        return proposal
    if guard_auto_answer(q, confidence=DUTY_CONFIDENCE, decision=proposal["answer"]):
        return proposal
    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    applied = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == MINOR_ACCEPT_CLASS
    )
    if applied >= ceiling:
        return proposal
    if answer_as_operator(ql, q.id, proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": MINOR_ACCEPT_CLASS,
            "subject": q.id,
            "question_id": q.id,
            "reason": proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": proposal["answer"]},
        },
        project_path=str(project),
        element_id="COM-2599",
        operation="accept_minor_at_round_limit",
        delivery=True,
        outcome="ok",
    )
    return proposal


def _question_element_id(q: Question) -> str:
    ctx = q.context or {}
    elem = ctx.get("element_id")
    if isinstance(elem, str) and elem.strip():
        return elem.strip()
    elems = ctx.get("element_ids")
    if isinstance(elems, (list, tuple)):
        for item in elems:
            if isinstance(item, str) and item.strip():
                return item.strip()
    match = re.match(r"^\[team:[^\]]+\]\[([^\]]+)\]", q.question or "")
    if match:
        for item in match.group(1).split(","):
            if item.strip():
                return item.strip()
    return _proposal_subject(q)


@implements("COM-1572", "COM-3028")
def apply_acknowledge_notice_policy(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Apply bounded auto-answers (``acknowledge``) for ``acknowledge_notice``.

    Enabled via ``duty.apply_classes.acknowledge_notice`` in ``local.yaml`` or
    ``duty_classes.json`` (``>= 90%`` agreement over ``>= 20`` human answers).
    Bounded by ``duty.action_ceiling_per_hour`` and ``duty.action_limit_per_element``.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    answer = str(proposal.get("answer") or "").strip().lower()
    blocked = guard_auto_answer(
        q, confidence=DUTY_CONFIDENCE, decision=proposal.get("answer")
    )
    if blocked:
        if blocked == "never-automatic":
            report_unappliable_proposal(
                ql, q.id, ACKNOWLEDGE_NOTICE_CLASS, blocked, proposal.get("answer")
            )
        return proposal
    if answer not in ACKNOWLEDGE_NOTICE_AUTO_ANSWERS:
        return proposal

    project = Path(ql._store.project_path)
    try:
        apply_classes = duty_service._enabled_classes(project)
        ceiling = duty_service._action_ceiling(project)
        element_limit = duty_service._action_limit_per_element(project)
    except (ValueError, yaml.YAMLError):
        return proposal

    cfg_enabled = apply_classes.get(ACKNOWLEDGE_NOTICE_CLASS)
    if cfg_enabled is None:
        enabled = class_enabled_map(ql).get(ACKNOWLEDGE_NOTICE_CLASS) is True
    else:
        enabled = cfg_enabled is True
    if not enabled:
        report_unappliable_proposal(
            ql, q.id, ACKNOWLEDGE_NOTICE_CLASS, "class-off", proposal.get("answer")
        )
        return proposal

    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    target_element = _question_element_id(q)
    applied_hour = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == ACKNOWLEDGE_NOTICE_CLASS
    )
    if applied_hour >= ceiling:
        return proposal
    applied_element = sum(
        1
        for e in JournalReader(project).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == ACKNOWLEDGE_NOTICE_CLASS
        and ((e.payload or {}).get("element_id") or (e.payload or {}).get("subject"))
        == target_element
    )
    if applied_element >= element_limit:
        return proposal

    if answer_as_operator(ql, q.id, proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": ACKNOWLEDGE_NOTICE_CLASS,
            "subject": q.id,
            "element_id": target_element,
            "question_id": q.id,
            "reason": proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": proposal["answer"]},
        },
        project_path=str(project),
        element_id="COM-1572",
        operation="apply_acknowledge_notice_policy",
        delivery=True,
        outcome="ok",
    )
    return proposal


@implements("COM-3030")
def apply_acceptance_failure_policy(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Apply bounded auto-answers (``retry`` / ``refine``) for ``acceptance_failure``.

    Enabled via ``duty.apply_classes.acceptance_failure`` in ``local.yaml`` or
    ``duty_classes.json``. Bounded by ``duty.action_ceiling_per_hour`` and
    ``duty.action_limit_per_element``. Decisions in ``_NEVER_DECISIONS`` (such as
    ``close``) are permanently forbidden.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    answer = str(proposal.get("answer") or "").strip().lower()
    blocked = guard_auto_answer(
        q, confidence=DUTY_CONFIDENCE, decision=proposal.get("answer")
    )
    if blocked:
        if blocked == "never-automatic":
            report_unappliable_proposal(
                ql, q.id, ACCEPTANCE_FAILURE_CLASS, blocked, proposal.get("answer")
            )
        return proposal
    if answer not in ACCEPTANCE_FAILURE_AUTO_ANSWERS:
        return proposal

    project = Path(ql._store.project_path)
    try:
        apply_classes = duty_service._enabled_classes(project)
        ceiling = duty_service._action_ceiling(project)
        element_limit = duty_service._action_limit_per_element(project)
    except (ValueError, yaml.YAMLError):
        return proposal

    cfg_enabled = apply_classes.get(ACCEPTANCE_FAILURE_CLASS)
    if cfg_enabled is None:
        enabled = class_enabled_map(ql).get(ACCEPTANCE_FAILURE_CLASS) is True
    else:
        enabled = cfg_enabled is True
    if not enabled:
        report_unappliable_proposal(
            ql, q.id, ACCEPTANCE_FAILURE_CLASS, "class-off", proposal.get("answer")
        )
        return proposal

    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    target_element = _question_element_id(q)
    applied_hour = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == ACCEPTANCE_FAILURE_CLASS
    )
    if applied_hour >= ceiling:
        return proposal
    applied_element = sum(
        1
        for e in JournalReader(project).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == ACCEPTANCE_FAILURE_CLASS
        and ((e.payload or {}).get("element_id") or (e.payload or {}).get("subject"))
        == target_element
    )
    if applied_element >= element_limit:
        return proposal

    if answer_as_operator(ql, q.id, proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": ACCEPTANCE_FAILURE_CLASS,
            "subject": q.id,
            "element_id": target_element,
            "question_id": q.id,
            "reason": proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": proposal["answer"]},
        },
        project_path=str(project),
        element_id="COM-3030",
        operation="apply_acceptance_failure_policy",
        delivery=True,
        outcome="ok",
    )
    return proposal


@implements("COM-3034")
def apply_idle_plan_resumed_policy(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Apply bounded auto-answers (``replan`` / ``park``) for ``idle_plan_resumed``.

    Enabled via ``duty.apply_classes.idle_plan_resumed`` in ``local.yaml`` or
    ``duty_classes.json``. Bounded by ``duty.action_ceiling_per_hour`` and
    ``duty.action_limit_per_element``. Decisions are strictly constrained to
    ``["replan", "park"]``.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    answer = str(proposal.get("answer") or "").strip().lower()
    blocked = guard_auto_answer(
        q,
        confidence=DUTY_CONFIDENCE,
        allow_product=True,
        decision=proposal.get("answer"),
    )
    if blocked:
        if blocked == "never-automatic":
            report_unappliable_proposal(
                ql, q.id, IDLE_PLAN_RESUMED_CLASS, blocked, proposal.get("answer")
            )
        return proposal
    if answer not in IDLE_PLAN_RESUMED_AUTO_ANSWERS:
        return proposal

    project = Path(ql._store.project_path)
    try:
        apply_classes = duty_service._enabled_classes(project)
        ceiling = duty_service._action_ceiling(project)
        element_limit = duty_service._action_limit_per_element(project)
    except (ValueError, yaml.YAMLError):
        return proposal

    cfg_enabled = apply_classes.get(IDLE_PLAN_RESUMED_CLASS)
    if cfg_enabled is None:
        enabled = class_enabled_map(ql).get(IDLE_PLAN_RESUMED_CLASS) is True
    else:
        enabled = cfg_enabled is True
    if not enabled:
        report_unappliable_proposal(
            ql, q.id, IDLE_PLAN_RESUMED_CLASS, "class-off", proposal.get("answer")
        )
        return proposal

    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    target_element = _question_element_id(q)
    applied_hour = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == IDLE_PLAN_RESUMED_CLASS
    )
    if applied_hour >= ceiling:
        return proposal
    applied_element = sum(
        1
        for e in JournalReader(project).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == IDLE_PLAN_RESUMED_CLASS
        and ((e.payload or {}).get("element_id") or (e.payload or {}).get("subject"))
        == target_element
    )
    if applied_element >= element_limit:
        return proposal

    if answer_as_operator(ql, q.id, proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": IDLE_PLAN_RESUMED_CLASS,
            "subject": q.id,
            "element_id": target_element,
            "question_id": q.id,
            "reason": proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": proposal["answer"]},
        },
        project_path=str(project),
        element_id="COM-3034",
        operation="apply_idle_plan_resumed_policy",
        delivery=True,
        outcome="ok",
    )
    return proposal


@implements("COM-3036")
def apply_failed_plan_no_remedy_policy(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Apply bounded opt-in auto-answers (``replan`` / ``acknowledge``) for ``failed_plan_no_remedy``.

    Enabled via ``duty.apply_classes.failed_plan_no_remedy`` in ``local.yaml`` or
    ``duty_classes.json``. Bounded by ``duty.action_ceiling_per_hour``,
    ``duty.action_limit_per_element``, and at most 1 automatic ``replan`` per failed plan.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    answer = str(proposal.get("answer") or "").strip().lower()
    blocked = guard_auto_answer(
        q, confidence=DUTY_CONFIDENCE, decision=proposal.get("answer")
    )
    if blocked:
        if blocked == "never-automatic":
            report_unappliable_proposal(
                ql, q.id, FAILED_PLAN_NO_REMEDY_CLASS, blocked, proposal.get("answer")
            )
        return proposal
    if answer not in FAILED_PLAN_NO_REMEDY_AUTO_ANSWERS:
        return proposal

    project = Path(ql._store.project_path)
    try:
        apply_classes = duty_service._enabled_classes(project)
        ceiling = duty_service._action_ceiling(project)
        element_limit = duty_service._action_limit_per_element(project)
    except (ValueError, yaml.YAMLError):
        return proposal

    cfg_enabled = apply_classes.get(FAILED_PLAN_NO_REMEDY_CLASS)
    if cfg_enabled is None:
        enabled = class_enabled_map(ql).get(FAILED_PLAN_NO_REMEDY_CLASS) is True
    else:
        enabled = cfg_enabled is True
    if not enabled:
        report_unappliable_proposal(
            ql, q.id, FAILED_PLAN_NO_REMEDY_CLASS, "class-off", proposal.get("answer")
        )
        return proposal

    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    target_element = _question_element_id(q)
    plan_id = _question_plan_id(q)

    applied_hour = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == FAILED_PLAN_NO_REMEDY_CLASS
    )
    if applied_hour >= ceiling:
        return proposal
    applied_element = sum(
        1
        for e in JournalReader(project).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == FAILED_PLAN_NO_REMEDY_CLASS
        and ((e.payload or {}).get("element_id") or (e.payload or {}).get("subject"))
        == target_element
    )
    if applied_element >= element_limit:
        return proposal

    if answer == "replan" and plan_id:
        prior_journal_replans = sum(
            1
            for e in JournalReader(project).iter_events(kinds=["duty/action"])
            if (e.payload or {}).get("class") == FAILED_PLAN_NO_REMEDY_CLASS
            and (e.payload or {}).get("plan_id") == plan_id
            and str(((e.payload or {}).get("after") or {}).get("answer") or "")
            .strip()
            .lower()
            == "replan"
        )
        prior_answered_replans = sum(
            1
            for aq in ql.list_answered()
            if ((aq.context or {}).get("proposal") or {}).get("actor") == ACTOR
            and ((aq.context or {}).get("proposal") or {}).get("class")
            == FAILED_PLAN_NO_REMEDY_CLASS
            and _question_plan_id(aq) == plan_id
            and str(aq.answer or "").strip().lower() == "replan"
        )
        if (
            max(prior_journal_replans, prior_answered_replans)
            >= FAILED_PLAN_NO_REMEDY_MAX_REPLANS_PER_PLAN
        ):
            return proposal

    if answer_as_operator(ql, q.id, proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": FAILED_PLAN_NO_REMEDY_CLASS,
            "subject": q.id,
            "element_id": target_element,
            "plan_id": plan_id,
            "question_id": q.id,
            "reason": proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": proposal["answer"]},
        },
        project_path=str(project),
        element_id="COM-3036",
        operation="apply_failed_plan_no_remedy_policy",
        delivery=True,
        outcome="ok",
    )
    return proposal


def _extract_promotion_reason(q: Question) -> str:
    ctx = q.context or {}
    reason = str(ctx.get("reason") or "").strip()
    if reason:
        return reason
    cause_key = str(ctx.get("cause_key") or "").strip()
    if cause_key.startswith("promotion-failure::"):
        parts = cause_key.split("::", 2)
        if len(parts) >= 2 and parts[1].strip():
            return parts[1].strip()
    text = str(q.question or "")
    match = re.search(r"failed with ([^\s]+)", text)
    if match:
        return match.group(1).rstrip(".,;:")
    for candidate in DETERMINISTIC_PROMOTION_REASONS:
        if candidate in text or candidate in cause_key:
            return candidate
    return ""


def _is_deterministic_promotion_defect(q: Question) -> bool:
    ctx = q.context or {}
    if ctx.get("ambiguous") is True:
        return False
    reason = _extract_promotion_reason(q)
    return reason in DETERMINISTIC_PROMOTION_REASONS


@implements("COM-3037")
def apply_promotion_remedy_policy(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Apply bounded auto-answers for ``promotion_remedy`` questions.

    Enabled via ``duty.apply_classes.promotion_remedy`` in ``local.yaml`` or
    ``duty_classes.json``. Clear deterministic source-code defects blocking
    promotion allow ``"apply remedy"`` (at most once per failure signature;
    duty never edits code directly), while ambiguous failures cannot auto-apply
    ``"apply remedy"`` and remain ``"hand to operator"``.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    answer = str(proposal.get("answer") or "").strip().lower()
    blocked = guard_auto_answer(
        q, confidence=DUTY_CONFIDENCE, decision=proposal.get("answer")
    )
    if blocked:
        if blocked == "never-automatic":
            report_unappliable_proposal(
                ql, q.id, PROMOTION_REMEDY_CLASS, blocked, proposal.get("answer")
            )
        return proposal
    if answer not in PROMOTION_REMEDY_AUTO_ANSWERS:
        return proposal

    project = Path(ql._store.project_path)
    try:
        apply_classes = duty_service._enabled_classes(project)
        ceiling = duty_service._action_ceiling(project)
        element_limit = duty_service._action_limit_per_element(project)
    except (ValueError, yaml.YAMLError):
        return proposal

    cfg_enabled = apply_classes.get(PROMOTION_REMEDY_CLASS)
    if cfg_enabled is None:
        enabled = class_enabled_map(ql).get(PROMOTION_REMEDY_CLASS) is True
    else:
        enabled = cfg_enabled is True
    if not enabled:
        report_unappliable_proposal(
            ql, q.id, PROMOTION_REMEDY_CLASS, "class-off", proposal.get("answer")
        )
        return proposal

    if answer == "apply remedy" and not _is_deterministic_promotion_defect(q):
        report_unappliable_proposal(
            ql,
            q.id,
            PROMOTION_REMEDY_CLASS,
            "ambiguous-promotion-failure",
            proposal.get("answer"),
        )
        return proposal

    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    ctx = q.context or {}
    signature = str(ctx.get("signature") or ctx.get("cause_key") or "").strip()
    target_subject = signature or _question_element_id(q)

    applied_hour = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == PROMOTION_REMEDY_CLASS
    )
    if applied_hour >= ceiling:
        return proposal
    applied_subject = sum(
        1
        for e in JournalReader(project).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == PROMOTION_REMEDY_CLASS
        and ((e.payload or {}).get("element_id") or (e.payload or {}).get("subject"))
        == target_subject
    )
    if applied_subject >= element_limit:
        return proposal

    if answer == "apply remedy" and signature:
        prior_sig_journal = sum(
            1
            for e in JournalReader(project).iter_events(kinds=["duty/action"])
            if (e.payload or {}).get("class") == PROMOTION_REMEDY_CLASS
            and (e.payload or {}).get("signature") == signature
            and str(((e.payload or {}).get("after") or {}).get("answer") or "")
            .strip()
            .lower()
            == "apply remedy"
        )
        prior_sig_answered = sum(
            1
            for aq in ql.list_answered()
            if ((aq.context or {}).get("proposal") or {}).get("actor") == ACTOR
            and ((aq.context or {}).get("proposal") or {}).get("class")
            == PROMOTION_REMEDY_CLASS
            and str(
                (aq.context or {}).get("signature")
                or (aq.context or {}).get("cause_key")
                or ""
            ).strip()
            == signature
            and str(aq.answer or "").strip().lower() == "apply remedy"
        )
        if max(prior_sig_journal, prior_sig_answered) >= 1:
            return proposal

    if answer_as_operator(ql, q.id, proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": PROMOTION_REMEDY_CLASS,
            "subject": q.id,
            "element_id": target_subject,
            "signature": signature or None,
            "question_id": q.id,
            "reason": proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": proposal["answer"]},
        },
        project_path=str(project),
        element_id="COM-3037",
        operation="apply_promotion_remedy_policy",
        delivery=True,
        outcome="ok",
    )
    return proposal


def _question_plan_task_pair(q: Question) -> tuple[str | None, str | None]:
    """Extract normalized ``(plan_id, task_id)`` from context or question text."""
    ctx = q.context or {}
    raw_canary = ctx.get("canary_refused")
    canary_ctx: dict[str, Any] = raw_canary if isinstance(raw_canary, dict) else {}
    plan_id = _question_plan_id(q)
    if not plan_id:
        raw_canary_plan = canary_ctx.get("plan_id")
        if isinstance(raw_canary_plan, str) and raw_canary_plan.strip():
            plan_id = raw_canary_plan.strip()

    raw_task: str | None = None
    for candidate in (ctx.get("task_id"), canary_ctx.get("task_id")):
        if isinstance(candidate, str) and candidate.strip():
            raw_task = candidate.strip()
            break
    if not raw_task:
        ref_plan, ref_task = task_ref(q.question or "")
        if not plan_id and ref_plan:
            plan_id = ref_plan
        if ref_task:
            raw_task = ref_task
    if not raw_task:
        match = re.search(
            r"\bcanary task\s+([A-Za-z0-9_:-]+)", q.question or "", re.IGNORECASE
        )
        if match:
            token = match.group(1).rstrip(".,;:")
            if "::" in token:
                left, right = token.split("::", 1)
                if not plan_id and left.startswith("PLAN-"):
                    plan_id = left
                raw_task = right or None
            elif not token.startswith("PLAN-"):
                raw_task = token

    if raw_task and "::" in raw_task:
        left, right = raw_task.split("::", 1)
        if not plan_id and left:
            plan_id = left
        if plan_id and left == plan_id and right:
            raw_task = right
    return plan_id, raw_task


def _fire_control_element_id(q: Question, plan_id: str | None) -> str:
    """Resolve the per-element duty limit subject, falling back to ``plan_id`` before ``q.id``."""
    ctx = q.context or {}
    elem = ctx.get("element_id")
    if isinstance(elem, str) and elem.strip():
        return elem.strip()
    elems = ctx.get("element_ids")
    if isinstance(elems, (list, tuple)):
        for item in elems:
            if isinstance(item, str) and item.strip():
                return item.strip()
    match = re.match(r"^\[team:[^\]]+\]\[([^\]]+)\]", q.question or "")
    if match:
        for item in match.group(1).split(","):
            if item.strip():
                return item.strip()
    if plan_id:
        return plan_id
    return _proposal_subject(q)


def _answered_or_consumed_questions(ql: QuestionList) -> list[Question]:
    return [
        Question(**row)
        for row in ql._store.list_all()
        if row.get("status") in {"answered", "consumed"}
    ]


@implements("COM-3267")
def apply_canary_and_composed_agent_policy(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Apply bounded default-on fire-control policies for ``canary_hold`` and ``composed_agent_exhausted``.

    - ``canary_hold``: auto-answers ``"retry"`` on the first failure for a ``(plan_id, task_id)``
      pair and ``"refine"`` on the second failure; never ``"close"``.
    - ``composed_agent_exhausted``: auto-answers ``"refine"`` at most once per ``plan_id``,
      escalating on repeat; never ``"close"``.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    cls = str(proposal.get("class") or "").strip()
    if cls not in (CANARY_HOLD_CLASS, COMPOSED_AGENT_EXHAUSTED_CLASS):
        inferred = reclassify_other_subtype(q)
        if inferred not in (CANARY_HOLD_CLASS, COMPOSED_AGENT_EXHAUSTED_CLASS):
            return proposal
        cls = inferred

    raw_answer = str(proposal.get("answer") or "").strip().lower()
    blocked = guard_auto_answer(
        q, confidence=DUTY_CONFIDENCE, decision=proposal.get("answer")
    )
    if blocked:
        if blocked == "never-automatic":
            report_unappliable_proposal(ql, q.id, cls, blocked, proposal.get("answer"))
        return proposal

    project = Path(ql._store.project_path)
    if not duty_answer_mode(project):
        return proposal
    try:
        apply_classes = duty_service._enabled_classes(project)
        ceiling = duty_service._action_ceiling(project)
        element_limit = duty_service._action_limit_per_element(project)
    except (ValueError, yaml.YAMLError):
        return proposal

    if apply_classes.get(cls) is False:
        report_unappliable_proposal(ql, q.id, cls, "class-off", proposal.get("answer"))
        return proposal

    plan_id, task_id = _question_plan_task_pair(q)
    target_element = _fire_control_element_id(q, plan_id)
    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    applied_hour = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == cls
    )
    if applied_hour >= ceiling:
        return proposal
    applied_element = sum(
        1
        for e in JournalReader(project).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == cls
        and ((e.payload or {}).get("element_id") or (e.payload or {}).get("subject"))
        == target_element
    )
    if applied_element >= element_limit:
        return proposal

    options = list(q.options or [])
    if cls == CANARY_HOLD_CLASS:
        if raw_answer not in CANARY_HOLD_AUTO_ANSWERS:
            return proposal
        pair_key = (plan_id or "", task_id or "")
        prior_journal = (
            sum(
                1
                for e in JournalReader(project).iter_events(kinds=["duty/action"])
                if (e.payload or {}).get("class") == CANARY_HOLD_CLASS
                and (
                    str((e.payload or {}).get("plan_id") or ""),
                    str((e.payload or {}).get("task_id") or ""),
                )
                == pair_key
            )
            if any(pair_key)
            else 0
        )
        prior_answered = (
            sum(
                1
                for aq in _answered_or_consumed_questions(ql)
                if ((aq.context or {}).get("proposal") or {}).get("actor") == ACTOR
                and ((aq.context or {}).get("proposal") or {}).get("class")
                == CANARY_HOLD_CLASS
                and tuple(x or "" for x in _question_plan_task_pair(aq)) == pair_key
            )
            if any(pair_key)
            else 0
        )
        prior_count = max(prior_journal, prior_answered)
        if prior_count >= CANARY_HOLD_MAX_ACTIONS_PER_TASK:
            escalated = {**proposal, "class": cls, "escalated": True}
            fresh_q = next((x for x in ql.list_open() if x.id == q.id), q)
            ql._store.update(
                q.id,
                context={
                    **(fresh_q.context or {}),
                    "proposal": {**escalated, "actor": ACTOR},
                },
            )
            report_unappliable_proposal(
                ql, q.id, cls, "canary-limit-reached", proposal.get("answer")
            )
            _emit_duty(
                ql,
                "duty/escalated",
                {
                    "question_id": q.id,
                    "class": cls,
                    "plan_id": plan_id,
                    "task_id": task_id,
                    "reason": "canary-limit-reached",
                },
            )
            return escalated
        if prior_count == 0:
            effective_answer = "retry" if "retry" in options else "refine"
        else:
            effective_answer = "refine"
        if (
            effective_answer not in CANARY_HOLD_AUTO_ANSWERS
            or effective_answer not in options
        ):
            return proposal
    else:
        if raw_answer not in {"refine", "retry"} or "refine" not in options:
            return proposal
        prior_journal_refines = (
            sum(
                1
                for e in JournalReader(project).iter_events(kinds=["duty/action"])
                if (e.payload or {}).get("class") == COMPOSED_AGENT_EXHAUSTED_CLASS
                and (e.payload or {}).get("plan_id") == plan_id
                and str(((e.payload or {}).get("after") or {}).get("answer") or "")
                .strip()
                .lower()
                == "refine"
            )
            if plan_id
            else 0
        )
        prior_answered_refines = (
            sum(
                1
                for aq in _answered_or_consumed_questions(ql)
                if ((aq.context or {}).get("proposal") or {}).get("actor") == ACTOR
                and ((aq.context or {}).get("proposal") or {}).get("class")
                == COMPOSED_AGENT_EXHAUSTED_CLASS
                and _question_plan_id(aq) == plan_id
                and str(aq.answer or "").strip().lower() == "refine"
            )
            if plan_id
            else 0
        )
        if (
            plan_id
            and max(prior_journal_refines, prior_answered_refines)
            >= COMPOSED_AGENT_EXHAUSTED_MAX_REFINES_PER_PLAN
        ):
            escalated = {**proposal, "class": cls, "escalated": True}
            fresh_q = next((x for x in ql.list_open() if x.id == q.id), q)
            ql._store.update(
                q.id,
                context={
                    **(fresh_q.context or {}),
                    "proposal": {**escalated, "actor": ACTOR},
                },
            )
            report_unappliable_proposal(
                ql, q.id, cls, "refine-limit-reached", proposal.get("answer")
            )
            _emit_duty(
                ql,
                "duty/escalated",
                {
                    "question_id": q.id,
                    "class": cls,
                    "plan_id": plan_id,
                    "reason": "refine-limit-reached",
                },
            )
            return escalated
        effective_answer = "refine"

    applied_proposal = {
        **proposal,
        "class": cls,
        "answer": effective_answer,
        "cost_usd": proposal.get("cost_usd", 0.0),
        "reason": proposal.get("reason", ""),
    }
    fresh_q = next((x for x in ql.list_open() if x.id == q.id), q)
    ql._store.update(
        q.id,
        context={
            **(fresh_q.context or {}),
            "proposal": {**applied_proposal, "actor": ACTOR},
            "note": f"{ACTOR} proposes {effective_answer!r} ({cls}): {applied_proposal['reason']}",
        },
    )
    if answer_as_operator(ql, q.id, applied_proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": cls,
            "subject": q.id,
            "element_id": target_element,
            "plan_id": plan_id,
            "task_id": task_id,
            "question_id": q.id,
            "reason": applied_proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": effective_answer},
        },
        project_path=str(project),
        element_id="COM-3267",
        operation="apply_canary_and_composed_agent_policy",
        delivery=True,
        outcome="ok",
    )
    return applied_proposal


def _plan_should_keep_liveness(
    project_path: Any, q: Question, plan_id: str | None
) -> bool:
    """Return True when ``plan_id`` is terminal, superseded, or has an in-flight or queued task."""
    ctx = q.context or {}
    if ctx.get("terminal") is True or ctx.get("superseded") is True:
        return True
    if ctx.get("superseded_by"):
        return True
    if ctx.get("in_flight") is True or ctx.get("has_live_task") is True:
        return True
    queued = ctx.get("queued")
    if queued is True or (
        isinstance(queued, int) and not isinstance(queued, bool) and queued > 0
    ):
        return True
    if ctx.get("in_flight_tasks") or ctx.get("queued_tasks"):
        return True
    for key in ("plan_status", "state", "status"):
        val = str(ctx.get(key) or "").strip().lower()
        if val in _TERMINAL_OR_SUPERSEDED_PLAN_STATES:
            return True

    state_match = re.search(
        r"\bin\s+state\s+([A-Za-z0-9_-]+)", q.question or "", re.IGNORECASE
    )
    if (
        state_match
        and state_match.group(1).strip().lower() in _TERMINAL_OR_SUPERSEDED_PLAN_STATES
    ):
        return True

    if not plan_id or not project_path:
        return False
    if guard_live_plan_replan(project_path, plan_id, decision="replan") is not None:
        return True

    from src.journal.reader import JournalReader

    terminal_state = False
    superseded_state = False
    for event in JournalReader(project_path).iter_events(
        kinds=(
            "plan/terminal",
            "plan/superseded",
            "plan/closed",
            "delivery/plan-closed",
            "plan/applied",
            "plan/transition-recorded",
        )
    ):
        payload = event.payload or {}
        ev_plan = str(payload.get("plan_id") or "")
        if event.kind == "plan/terminal" and ev_plan == plan_id:
            terminal_state = bool(payload.get("terminal", True))
        elif (
            event.kind in ("plan/closed", "delivery/plan-closed") and ev_plan == plan_id
        ):
            terminal_state = True
        elif event.kind == "plan/superseded" and (
            ev_plan == plan_id
            or str(payload.get("superseded_plan_id") or "") == plan_id
        ):
            superseded_state = True
        elif event.kind == "plan/applied":
            superseded_list = (
                payload.get("superseded_plans") or payload.get("supersedes") or ()
            )
            if (
                isinstance(superseded_list, (list, tuple))
                and plan_id in superseded_list
            ):
                superseded_state = True
            if ev_plan == plan_id:
                if payload.get("terminal") is True:
                    terminal_state = True
                if payload.get("superseded_by"):
                    superseded_state = True
        elif event.kind == "plan/transition-recorded" and ev_plan == plan_id:
            to_state = (
                str(payload.get("to_state") or payload.get("to") or "").strip().lower()
            )
            if to_state:
                terminal_state = to_state in _TERMINAL_OR_SUPERSEDED_PLAN_STATES
    return terminal_state or superseded_state


@implements("COM-3268")
def apply_plan_liveness_recovery_policy(
    ql: QuestionList, q: Question, proposal: dict[str, Any]
) -> dict[str, Any]:
    """Apply bounded default-on fire-control policy for ``plan_liveness_recovery``.

    Auto-answers ``"keep"`` when the plan is terminal, superseded, or has an in-flight
    or queued task; otherwise auto-answers ``"retry"`` once per ``plan_id`` and
    ``"replan"`` on repeat within the per-element duty ceiling.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from uuid import uuid4

    import yaml

    from src.agents import duty_service
    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    raw_answer = str(proposal.get("answer") or "").strip().lower()
    blocked = guard_auto_answer(
        q, confidence=DUTY_CONFIDENCE, decision=proposal.get("answer")
    )
    if blocked:
        if blocked == "never-automatic":
            report_unappliable_proposal(
                ql,
                q.id,
                PLAN_LIVENESS_RECOVERY_CLASS,
                blocked,
                proposal.get("answer"),
            )
        return proposal
    if raw_answer not in PLAN_LIVENESS_RECOVERY_AUTO_ANSWERS:
        return proposal

    project = Path(ql._store.project_path)
    if not duty_answer_mode(project):
        return proposal
    try:
        apply_classes = duty_service._enabled_classes(project)
        ceiling = duty_service._action_ceiling(project)
        element_limit = duty_service._action_limit_per_element(project)
    except (ValueError, yaml.YAMLError):
        return proposal

    if apply_classes.get(PLAN_LIVENESS_RECOVERY_CLASS) is False:
        report_unappliable_proposal(
            ql,
            q.id,
            PLAN_LIVENESS_RECOVERY_CLASS,
            "class-off",
            proposal.get("answer"),
        )
        return proposal

    plan_id = _question_plan_id(q)
    target_element = _fire_control_element_id(q, plan_id)
    since = (
        (datetime.now(UTC) - timedelta(hours=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    applied_hour = sum(
        1
        for e in JournalReader(project).iter_events(
            kinds=["duty/action"], since_ts=since
        )
        if (e.payload or {}).get("class") == PLAN_LIVENESS_RECOVERY_CLASS
    )
    if applied_hour >= ceiling:
        return proposal
    applied_element = sum(
        1
        for e in JournalReader(project).iter_events(kinds=["duty/action"])
        if (e.payload or {}).get("class") == PLAN_LIVENESS_RECOVERY_CLASS
        and ((e.payload or {}).get("element_id") or (e.payload or {}).get("subject"))
        == target_element
    )
    if applied_element >= element_limit:
        return proposal

    if _plan_should_keep_liveness(project, q, plan_id):
        effective_answer = "keep"
    else:
        prior_journal_recoveries = (
            sum(
                1
                for e in JournalReader(project).iter_events(kinds=["duty/action"])
                if (e.payload or {}).get("class") == PLAN_LIVENESS_RECOVERY_CLASS
                and (e.payload or {}).get("plan_id") == plan_id
                and str(((e.payload or {}).get("after") or {}).get("answer") or "")
                .strip()
                .lower()
                in {"retry", "replan"}
            )
            if plan_id
            else 0
        )
        prior_answered_recoveries = (
            sum(
                1
                for aq in _answered_or_consumed_questions(ql)
                if ((aq.context or {}).get("proposal") or {}).get("actor") == ACTOR
                and ((aq.context or {}).get("proposal") or {}).get("class")
                == PLAN_LIVENESS_RECOVERY_CLASS
                and _question_plan_id(aq) == plan_id
                and str(aq.answer or "").strip().lower() in {"retry", "replan"}
            )
            if plan_id
            else 0
        )
        effective_answer = (
            "retry"
            if max(prior_journal_recoveries, prior_answered_recoveries) == 0
            else "replan"
        )
        if (
            effective_answer == "replan"
            and "replan" not in (q.options or [])
            and "refine" in (q.options or [])
        ):
            effective_answer = "refine"

    if effective_answer not in (q.options or []):
        return proposal

    applied_proposal = {
        **proposal,
        "class": PLAN_LIVENESS_RECOVERY_CLASS,
        "answer": effective_answer,
        "cost_usd": proposal.get("cost_usd", 0.0),
        "reason": proposal.get("reason", ""),
    }
    fresh_q = next((x for x in ql.list_open() if x.id == q.id), q)
    ql._store.update(
        q.id,
        context={
            **(fresh_q.context or {}),
            "proposal": {**applied_proposal, "actor": ACTOR},
            "note": f"{ACTOR} proposes {effective_answer!r} ({PLAN_LIVENESS_RECOVERY_CLASS}): {applied_proposal['reason']}",
        },
    )
    if answer_as_operator(ql, q.id, applied_proposal) is None:
        return proposal
    emit_op_event(
        "duty/action",
        "info",
        "duty/action",
        {
            "action_id": uuid4().hex,
            "class": PLAN_LIVENESS_RECOVERY_CLASS,
            "subject": q.id,
            "element_id": target_element,
            "plan_id": plan_id,
            "question_id": q.id,
            "reason": applied_proposal["reason"],
            "before": {"status": "open"},
            "after": {"status": "answered", "answer": effective_answer},
        },
        project_path=str(project),
        element_id="COM-3268",
        operation="apply_plan_liveness_recovery_policy",
        delivery=True,
        outcome="ok",
    )
    return applied_proposal


def _proposal_subject(q: Question, subject: str | None = None) -> str:
    if subject:
        return subject
    ctx = q.context or {}
    if ctx.get("subject"):
        return str(ctx["subject"])
    if ctx.get("plan_id") and ctx.get("task_id"):
        return f"{ctx['plan_id']}::{ctx['task_id']}"
    for key in ("task_id", "plan_id"):
        if ctx.get(key):
            return str(ctx[key])
    if q.source and q.source != q.agent:
        return q.source
    return q.id


@implements("COM-2100", "COM-3031")
def report_unappliable_proposal(
    ql: QuestionList,
    question_id: str,
    cls: str,
    reason: str,
    answer: str | None = None,
    subject: str | None = None,
) -> bool:
    """Hand to the operator, at once and once, a decision the duty cannot apply (never automatic,
    class off, duty agent failed, round limit): a notification names the question id and the
    proposed answer; a switched-off class decision is reported once per subject across repeated
    cycles and names the ``duty.apply_classes`` setting that would let it apply.
    """
    q = next((x for x in ql.list_open() if x.id == question_id), None)
    if q is None or (q.context or {}).get("unappliable_reported"):
        return False
    subj = _proposal_subject(q, subject)
    if reason == "class-off":
        for row in ql._store.list_all():
            row_ctx = row.get("context") or {}
            if (
                row_ctx.get("unappliable_reported")
                and row_ctx.get("unappliable_class") == cls
                and row_ctx.get("unappliable_subject") == subj
            ):
                return False
    from pathlib import Path

    policy_fp = duty_policy_fingerprint(Path(ql._store.project_path))
    ql._store.update(
        q.id,
        context={
            **q.context,
            "unappliable_reported": True,
            "unappliable_class": cls,
            "unappliable_subject": subj,
            "unappliable_reason": reason,
            "unappliable_policy_fingerprint": policy_fp,
        },
    )
    from src.agents.duty_runtime import ACTION_CLASSES

    proposed = answer or ((q.context or {}).get("proposal") or {}).get("answer")
    is_owner_only = (
        cls in OWNER_ONLY_CLASSES or reclassify_other_subtype(q) in OWNER_ONLY_CLASSES
    )
    setting = (
        f"duty.apply_classes.{cls}"
        if reason == "class-off" and not is_owner_only and cls in ACTION_CLASSES
        else None
    )
    setting_hint = f"; enable {setting} to apply" if setting else ""
    summary = (
        f"duty could not apply its decision on {question_id} ({reason}); "
        f"proposed answer: {proposed if proposed else 'none'}{setting_hint}"
    )
    payload: dict[str, Any] = {
        "question_id": question_id,
        "subject": subj,
        "class": cls,
        "reason": reason,
        "answer": proposed,
    }
    if setting:
        payload["setting"] = setting
    _emit_duty(ql, "duty/unappliable", payload, "warning")
    _emit_duty(
        ql,
        "operator/notification",
        {**payload, "to": "operator", "summary": summary},
        "warning",
    )
    return True


@implements("COM-2679")
def raise_blocked_question_incident(ql: QuestionList, now: Any = None) -> list[str]:
    """Raise one incident to owner and operator for a team question that blocks approved work
    and stays unanswered beyond ``duty.blocked_question_limit_hours`` (at most 24); no second
    incident while it is open; answering it closes the incident. Run on every duty pass.
    """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    from src.agents.questions import _parse_iso
    from src.config.layered_settings import load_settings

    moment = now or datetime.now(UTC)
    value = (
        load_settings(Path(ql._store.project_path))
        .get_dict("duty")
        .get("blocked_question_limit_hours")
    )
    hours = (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        else 4
    )
    limit = timedelta(hours=min(hours, 24))
    raised: list[str] = []
    for q in ql.list_open():
        ctx = q.context or {}
        if q.audience != "team" or ctx.get("blocked_incident_at"):
            continue
        blocked = ctx.get("blocks") or re.findall(
            r"\b(?:SRC(?:-BUG)?|COM|MOD|REQ)-\d+\b", q.question or ""
        )
        if isinstance(blocked, str):
            blocked = [blocked]
        asked = _parse_iso(q.timestamp)
        if not blocked or asked is None or moment - asked < limit:
            continue
        work = ", ".join(sorted(set(blocked)))
        _emit_duty(
            ql,
            "delivery/incident",
            {
                "source": "duty",
                "kind": "blocked_question",
                "question_id": q.id,
                "blocked_work": work,
                "to": ["owner", "operator"],
                "summary": f"team question {q.id} blocks approved work {work} and is unanswered for {limit}",
            },
            "error",
        )
        ql._store.update(
            q.id, context={**ctx, "blocked_incident_at": moment.isoformat()}
        )
        raised.append(q.id)
    for q in ql.list_answered():
        ctx = q.context or {}
        if ctx.get("blocked_incident_at") and not ctx.get("blocked_incident_closed"):
            _emit_duty(
                ql,
                "delivery/incident-closed",
                {"source": "duty", "kind": "blocked_question", "question_id": q.id},
            )
            ql._store.update(q.id, context={**ctx, "blocked_incident_closed": True})
    return raised


DUTY_CONFIDENCE = 0.8


#: Context kinds raised by the hourly validation (COM-2039, COM-2165); the duty pass never selects them.
VALIDATION_FINDING_KINDS = frozenset({"validation_finding", "validation_flood"})

_TEAM_AUDIENCE_MATCH = RoutingMatch(audience="team")
_VALIDATION_FINDING_MATCHES = tuple(
    RoutingMatch(kind=kind) for kind in VALIDATION_FINDING_KINDS
)


@implements("COM-1975", "COM-3129", "COM-3130", "COM-3132")
def _is_team_escalation(q: Question) -> bool:
    """

    Select by team audience, whatever component raised the question; product, close and owner
    questions stay excluded (COM-1570).
    """
    if not match_routing_predicates(_TEAM_AUDIENCE_MATCH, q):
        return False
    if any(match_routing_predicates(m, q) for m in _VALIDATION_FINDING_MATCHES):
        return False  # validation findings are work for the analysts (COM-2039), no duty model call
    routing_decision = route_tier1_analysis_questions(
        q
    ) or route_tier1_delivery_questions(q)
    blocked = guard_auto_answer(
        q,
        confidence=1.0,
        allow_product=classify_escalation(q) in ("3f", IDLE_PLAN_RESUMED_CLASS),
        never_auto=bool(routing_decision and routing_decision.never_auto),
    )
    return blocked not in ("product", "owner")


@implements("COM-3134")
def enable_tier2_answer_mode(project_path: Any) -> bool:
    """Resolve whether Tier 2 operator-on-duty runs in answer mode (default True)."""
    from src.config.layered_settings import load_settings

    value = load_settings(project_path).get_dict("duty").get("answer_mode")
    if isinstance(value, bool):
        return value
    return True


@implements("COM-3134")
def duty_answer_mode(project_path: Any) -> bool:
    """``duty.answer_mode`` from the project's local.yaml, re-read on every pass; on by default."""
    return enable_tier2_answer_mode(project_path)


from src.config.layered_settings import DEFAULTS as _SETTINGS_DEFAULTS

DEFAULT_MAX_RETRY_ROUNDS = _SETTINGS_DEFAULTS["duty"]["max_retry_rounds"]


def max_retry_rounds(project_path: Any) -> int:
    """``duty.max_retry_rounds`` from local.yaml (default 2)."""
    from src.config.layered_settings import load_settings

    value = load_settings(project_path).get_dict("duty").get("max_retry_rounds")
    return value if isinstance(value, int) and value >= 0 else DEFAULT_MAX_RETRY_ROUNDS


@implements("COM-2599")
def minor_remark_rule(project_path: Any) -> str:
    """The minor-remark rule text: ``duty.minor_remark_rule`` from local.yaml, else the default."""
    from src.config.layered_settings import load_settings

    value = load_settings(project_path).get_dict("duty").get("minor_remark_rule")
    if isinstance(value, str) and value.strip():
        return value
    return _SETTINGS_DEFAULTS["duty"]["minor_remark_rule"]


@implements("COM-1885")
def passed_rounds(context: dict[str, Any] | None) -> int | None:
    """

    Validator-to-human rounds already passed, read from the question context's ``verdict_ref``
    (``attempt`` and ``max_attempts``), never from the question text (None if unreadable).
    """
    ref = (context or {}).get("verdict_ref")
    if not isinstance(ref, dict):
        return None
    attempt, limit = ref.get("attempt"), ref.get("max_attempts")
    for v in (attempt, limit):
        if isinstance(v, bool) or not isinstance(v, int):
            return None
    return attempt if attempt is not None and attempt >= 0 else None


@implements("COM-1885")
def round_limit_handover(q: Question, rounds: int | None) -> str:
    """


    Handover text for the operator: source, round count and the remarks of the question.
    """
    text = q.question or ""
    src = re.search(r"\[(SRC(?:-BUG)?-\d+)\]", text)
    remarks = (
        text.split("remarks", 1)[1].strip()[:500] if "remarks" in text else text[:500]
    )
    passed = "unreadable number of" if rounds is None else str(rounds)
    note = (
        f"{ACTOR}: not retrying {src.group(1) if src else 'source'} -- {passed} validator rounds "
        f"already passed on this revision. Repeated remarks: {remarks}"
    )
    deciding = (q.context or {}).get("deciding_remark")
    return f"{note}. Deciding remark: {deciding}" if deciding else note


@implements("COM-1885")
def _hand_over_round_limit(ql: QuestionList, q: Question, rounds: int | None) -> None:
    """

    Leave a 3c question to the operator with source, round count and repeated remarks.
    """
    from src.tracing import emit_op_event

    q = next((x for x in ql.list_open() if x.id == q.id), q)
    note = round_limit_handover(q, rounds)
    ql._store.update(
        q.id,
        context={
            **q.context,
            "proposal": {
                "escalated": True,
                "class": "3c",
                "cause": (q.context or {}).get("cause"),
            },
            "note": note,
        },
    )
    emit_op_event(
        "duty/escalated",
        "info",
        "duty/escalated",
        {"question_id": q.id, "rounds": rounds, "note": note},
        project_path=str(ql._store.project_path),
        element_id="COM-1677",
        operation="run_duty_proposals",
        delivery=True,
        outcome="ok",
    )


@implements("COM-2164")
def duty_policy_fingerprint(project_path: Any) -> str:
    """Deterministic SHA-256 fingerprint of duty.apply_classes and ACTIONABLE_QUESTION_CLASSES."""
    import hashlib
    import json
    from pathlib import Path

    import yaml

    from src.agents import duty_service

    try:
        enabled = duty_service._enabled_classes(Path(project_path))
    except (ValueError, yaml.YAMLError):
        enabled = {}
    payload = {
        "apply_classes": sorted((str(k), bool(v)) for k, v in enabled.items()),
        "actionable_classes": sorted(ACTIONABLE_QUESTION_CLASSES),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


_POLICY_REEVAL_CLEAR_KEYS = (
    "proposal",
    "note",
    "unappliable_reported",
    "unappliable_class",
    "unappliable_subject",
    "unappliable_reason",
    "unappliable_policy_fingerprint",
)

MAX_DUTY_FAILURE_RETRIES = 3
MAX_DUTY_QUOTA_RETRIES = 6
DUTY_FAILURE_RETRY_BACKOFF_S = 300.0
DUTY_QUOTA_JITTER_S = 15.0
_QUOTA_RESET_UNTIL_RE = re.compile(
    r"session_limit\s+until\s+([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z?)",
    re.IGNORECASE,
)
_QUOTA_RESET_IN_RE = re.compile(
    r"resets?\s+in\s+(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?",
    re.IGNORECASE,
)
_TRANSIENT_FAILURE_CLEAR_KEYS = (
    "unappliable_reported",
    "unappliable_class",
    "unappliable_subject",
    "unappliable_reason",
    "unappliable_policy_fingerprint",
    "duty_defer_until",
)


def _is_quota_cooldown_failure(reason: str) -> bool:
    low = (reason or "").lower()
    return any(
        marker in low
        for marker in (
            "session_limit",
            "resource_exhausted",
            "quota reached",
            "quota exceeded",
            "rate_limit",
            "code 429",
        )
    )


def _parse_quota_reset_until_ts(reason: str) -> float | None:
    from datetime import UTC, datetime

    m = _QUOTA_RESET_UNTIL_RE.search(reason or "")
    if not m:
        return None
    raw = m.group(1)
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return None


def _quota_cooldown_until(reason: str, *, now: float) -> float:
    candidates: list[float] = []
    until_ts = _parse_quota_reset_until_ts(reason)
    if until_ts is not None:
        candidates.append(until_ts + DUTY_QUOTA_JITTER_S)
    m = _QUOTA_RESET_IN_RE.search(reason or "")
    if m and any(m.groups()):
        delta = (
            int(m.group(1) or 0) * 3600
            + int(m.group(2) or 0) * 60
            + int(m.group(3) or 0)
        )
        if delta > 0:
            candidates.append(now + delta + DUTY_QUOTA_JITTER_S)
    return max(candidates) if candidates else now + DUTY_FAILURE_RETRY_BACKOFF_S


def _is_retryable_duty_failure(reason: str) -> bool:
    r = (reason or "").strip()
    return (
        r == "missing or invalid duty decision"
        or r.startswith("duty agent failed:")
        or (r.startswith("plan ") and "has live task(s):" in r)
    )


def reevaluate_duty_on_transient_failure(
    ql: QuestionList,
    q: Question,
    *,
    max_attempts: int = MAX_DUTY_FAILURE_RETRIES,
) -> bool:
    """Clear ``unappliable_*`` flags so a retryable duty failure climbs the ladder.

    Quota/session-limit cooldowns wait until their reset instant and track retries
    separately in ``duty_quota_retries`` without consuming ``duty_failures``.
    Non-quota retryable failures preserve ``duty_failures`` (so the next attempt
    climbs one rung) and ``duty_incident`` (so duplicate incidents are not emitted),
    stopping once ``duty_failures >= max_attempts``.
    """
    if q.status != "open" or getattr(q, "audience", "team") == "owner":
        return False
    ctx = q.context or {}
    routing = ctx.get("routing")
    if isinstance(routing, dict) and routing.get("never_auto") is True:
        return False
    approved_intake = classify_escalation(q) == "3f" and source_owner_approved(
        ql._store.project_path, q.question or ""
    )
    if not approved_intake and enforce_tier3_human_invariant(q) is not None:
        return False
    if ctx.get("unappliable_reported") is not True or ctx.get("proposal"):
        return False
    previous_reason = str(ctx.get("unappliable_reason") or "")
    if not _is_retryable_duty_failure(previous_reason):
        return False
    failures = int(ctx.get("duty_failures") or 0)
    if _is_quota_cooldown_failure(previous_reason):
        until_ts = _parse_quota_reset_until_ts(previous_reason)
        if until_ts is not None and until_ts > time.time():
            return False
        quota_retries = int(ctx.get("duty_quota_retries") or 0)
        if quota_retries >= MAX_DUTY_QUOTA_RETRIES:
            return False
        _emit_duty(
            ql,
            "duty/reevaluate",
            {
                "question_id": q.id,
                "reason": "quota_cooldown_retry",
                "duty_failures": failures,
                "duty_quota_retries": quota_retries,
                "previous_reason": previous_reason,
            },
        )
        cleaned = {
            k: v for k, v in ctx.items() if k not in _TRANSIENT_FAILURE_CLEAR_KEYS
        }
        cleaned["duty_quota_retries"] = quota_retries + 1
        ql._store.update(q.id, context=cleaned)
        return True
    if failures >= max_attempts:
        return False
    _emit_duty(
        ql,
        "duty/reevaluate",
        {
            "question_id": q.id,
            "reason": "transient_failure_retry",
            "duty_failures": failures,
            "previous_reason": previous_reason,
        },
    )
    ql._store.update(
        q.id,
        context={
            k: v for k, v in ctx.items() if k not in _TRANSIENT_FAILURE_CLEAR_KEYS
        },
    )
    return True


@implements("COM-2164")
def reevaluate_duty_on_policy_change(
    ql: QuestionList, q: Question, policy_fingerprint: str
) -> bool:
    """Clear stale proposal and unappliable flags when the duty policy fingerprint changes.

    Only open, non-owner-only, non-never-automatic questions with a recorded fingerprint
    that differs from ``policy_fingerprint`` are re-evaluated. Returns True when cleared.
    """
    if q.status != "open":
        return False
    if getattr(q, "audience", "team") == "owner":
        return False
    context = q.context or {}
    routing = context.get("routing")
    if isinstance(routing, dict) and routing.get("never_auto") is True:
        return False
    if enforce_tier3_human_invariant(q) is not None:
        return False
    proposal = context.get("proposal") or {}
    proposal_cls = str(proposal.get("class") or "").strip() if proposal else ""
    proposal_answer = (
        str(proposal.get("answer") or "").strip().lower() if proposal else ""
    )
    unappliable_cls = str(context.get("unappliable_class") or "").strip()
    unappliable_reason = str(context.get("unappliable_reason") or "").strip()
    if (
        proposal_cls in OWNER_ONLY_CLASSES
        or unappliable_cls in OWNER_ONLY_CLASSES
        or reclassify_other_subtype(q) in OWNER_ONLY_CLASSES
    ):
        return False
    if unappliable_reason == "never-automatic" or proposal_answer in _NEVER_DECISIONS:
        return False
    if guard_auto_answer(
        q,
        confidence=DUTY_CONFIDENCE,
        decision=proposal.get("answer") if proposal else None,
    ) in ("owner", "owner-only-class", "never-automatic"):
        return False
    proposal_fp = proposal.get("policy_fingerprint") if proposal else None
    unappliable_fp = context.get("unappliable_policy_fingerprint")
    fp_changed = (proposal_fp is not None and proposal_fp != policy_fingerprint) or (
        unappliable_fp is not None and unappliable_fp != policy_fingerprint
    )
    if not fp_changed:
        return False
    eligible = (
        unappliable_reason == "class-off"
        or proposal_cls == "other"
        or unappliable_cls == "other"
        or proposal_cls in ACTIONABLE_QUESTION_CLASSES
        or reclassify_other_subtype(q) in ACTIONABLE_QUESTION_CLASSES
    )
    if not eligible:
        return False
    old_fp = proposal_fp if proposal_fp is not None else unappliable_fp
    _emit_duty(
        ql,
        "duty/reevaluate",
        {
            "question_id": q.id,
            "reason": "policy_change",
            "old_policy_fingerprint": old_fp,
            "policy_fingerprint": policy_fingerprint,
        },
    )
    ql._store.update(
        q.id,
        context={
            k: v for k, v in context.items() if k not in _POLICY_REEVAL_CLEAR_KEYS
        },
    )
    return True


@implements("COM-2164")
def reevaluate_duty_on_cause_change(ql: QuestionList, q: Question) -> bool:
    """Drop the pending decision of ``q`` when the cause of its open deploy
    incident differs from the cause the decision was made on, so the next
    pass decides afresh and journals the new decision. True when dropped.


    """
    context = q.context or {}
    proposal = context.get("proposal") or {}
    cause = context.get("cause")
    if cause is None or cause == proposal.get("cause"):
        return False
    _emit_duty(
        ql,
        "duty/reevaluate",
        {"question_id": q.id, "old_cause": proposal.get("cause"), "cause": cause},
    )
    ql._store.update(
        q.id,
        context={k: v for k, v in context.items() if k not in ("proposal", "note")},
    )
    return True


@implements(
    "COM-1677",
    "COM-1946",
    "COM-3128",
    "COM-3129",
    "COM-3130",
    "COM-3133",
    "COM-3134",
    "COM-3135",
    "COM-3136",
    "COM-3137",
    "COM-3138",
    "COM-3139",
    note="later human actions are labelled every pass.",
)
def run_duty_proposals(
    ql: QuestionList,
    agent: Callable[[Question], tuple[str | None, float]] | None = None,
) -> list[dict[str, Any]]:
    """

    One duty pass: open delivery/analysis escalation questions get a proposal
    in propose mode, journaled as ``duty/proposal`` with class and evidence.
    Product, close/not_a_bug and owner questions are never proposed for
    (guard_auto_answer, COM-1570); a question already proposed for is skipped.
    With ``agent`` the duty agent decides every remaining open team question
    (``propose_from_duty_agent``, COM-1569).
    """
    from pathlib import Path

    from src.agents.question_routing_policy import (
        QUESTION_ESCALATED_KIND,
        QUESTION_ROUTED_KIND,
        emit_question_routing_event,
        record_question_routing_context,
        resolve_routing_policy,
    )
    from src.tracing import emit_op_event

    label_duty_outcomes(ql)
    out: list[dict[str, Any]] = []
    project_path = Path(ql._store.project_path)
    policy = resolve_routing_policy(project_path, ql)
    policy_fp = duty_policy_fingerprint(project_path)
    answer_mode = enable_tier2_answer_mode(project_path)
    for q in ql.list_open():
        approved_intake = classify_escalation(q) == "3f" and source_owner_approved(
            project_path, q.question or ""
        )
        tier3_decision = None if approved_intake else enforce_tier3_human_invariant(q)
        routing_decision: Any
        if tier3_decision is not None:
            routing_decision = tier3_decision
        else:
            routing_decision = policy.evaluate(q, skip_tier3=approved_intake)
        if routing_decision is not None:
            prev_ctx = q.context or {}
            raw_routing = prev_ctx.get("routing")
            prev_routing = raw_routing if isinstance(raw_routing, dict) else {}
            prev_owner = prev_routing.get("owner") or prev_ctx.get("owner")
            prev_rule_id = prev_routing.get("rule_id") or prev_ctx.get("rule_id")
            routing_payload = routing_decision.to_context_dict()
            needs_update = (
                prev_owner != routing_decision.owner
                or prev_rule_id != routing_decision.rule_id
                or any(prev_routing.get(k) != v for k, v in routing_payload.items())
            )
            if needs_update:
                ql.update_context(
                    q.id,
                    routing={**prev_routing, **routing_payload},
                )
                escalation_entry: dict[str, Any] | None = None
                escalation_reason: str | None = None
                if prev_owner is not None and prev_owner != routing_decision.owner:
                    escalation_reason = str(
                        prev_ctx.get("escalation_reason")
                        or (
                            "tier3_human_invariant"
                            if routing_decision.owner == "human"
                            else "tier_handoff"
                        )
                    )
                    escalation_entry = {
                        "from_owner": prev_owner,
                        "to_owner": routing_decision.owner,
                        "rule_id": routing_decision.rule_id,
                        "reason": escalation_reason,
                    }
                updated_q = record_question_routing_context(
                    ql,
                    q.id,
                    rule_id=routing_decision.rule_id,
                    owner=routing_decision.owner,
                    escalation_entry=escalation_entry,
                )
                if updated_q is not None:
                    q = updated_q
                if prev_owner is None:
                    emit_question_routing_event(
                        project_path,
                        kind=QUESTION_ROUTED_KIND,
                        question_id=q.id,
                        rule_id=routing_decision.rule_id,
                        owner=routing_decision.owner,
                    )
                elif prev_owner != routing_decision.owner:
                    emit_question_routing_event(
                        project_path,
                        kind=QUESTION_ESCALATED_KIND,
                        question_id=q.id,
                        rule_id=routing_decision.rule_id,
                        owner=routing_decision.owner,
                        from_owner=str(prev_owner),
                        reason=escalation_reason,
                    )
        if tier3_decision is not None or (
            routing_decision is not None and routing_decision.never_auto
        ):
            continue
        if (
            approved_intake
            and routing_decision is None
            and isinstance((q.context or {}).get("routing"), dict)
            and (q.context or {})["routing"].get("rule_id")
            == "tier3-human-owner-invariant"
        ):
            cleaned_ctx = {
                k: v
                for k, v in (q.context or {}).items()
                if k not in ("routing", "rule_id", "owner")
            }
            ql._store.update(q.id, context=cleaned_ctx)
            q = next((x for x in ql.list_open() if x.id == q.id), q)
        if (
            routing_decision is not None
            and routing_decision.owner == "operator-on-duty"
            and routing_decision.on_repeat is not None
            and routing_decision.on_repeat.file_bug
        ):
            storage = None
            try:
                from src.storage.filesystem import shared_storage

                storage = shared_storage(project_path)
            except Exception:
                storage = None
            if storage is not None:
                bug_id = handle_tier2_repeat_bug(ql, q, storage)
                if bug_id is not None:
                    record_question_routing_context(
                        ql,
                        q.id,
                        rule_id=routing_decision.rule_id,
                        owner=routing_decision.owner,
                        escalation_entry={
                            "from_owner": routing_decision.owner,
                            "to_owner": routing_decision.owner,
                            "reason": "on_repeat_file_bug",
                            "bug_id": bug_id,
                        },
                    )
                    emit_question_routing_event(
                        project_path,
                        kind=QUESTION_ESCALATED_KIND,
                        question_id=q.id,
                        rule_id=routing_decision.rule_id,
                        owner=routing_decision.owner,
                        from_owner=routing_decision.owner,
                        reason="on_repeat_file_bug",
                        bug_id=bug_id,
                    )
                    out.append(
                        {
                            "question_id": q.id,
                            "class": classify_escalation(q) or "other",
                            "answer": f"filed {bug_id}",
                            "bug_id": bug_id,
                        }
                    )
                    continue
        if not _is_team_escalation(q):
            continue
        defer_until = float((q.context or {}).get("duty_defer_until") or 0.0)
        if defer_until > time.time():
            continue
        existing_proposal = (q.context or {}).get("proposal")
        if existing_proposal or (q.context or {}).get("unappliable_reported"):
            effective_answer_mode = policy.answer_mode_for(
                routing_decision, default_answer_mode=answer_mode
            )
            if (
                approved_intake
                and isinstance(existing_proposal, dict)
                and effective_answer_mode
                and existing_proposal.get("class") == "3f"
                and existing_proposal.get("answer") in (q.options or [])
                and class_enabled_map(ql).get("3f") is True
                and not guard_auto_answer(
                    q,
                    confidence=DUTY_CONFIDENCE,
                    decision=str(existing_proposal["answer"]),
                    allow_product=True,
                )
            ):
                applied = answer_as_operator(
                    ql,
                    q.id,
                    {
                        **existing_proposal,
                        "cost_usd": float(existing_proposal.get("cost_usd", 0.0) or 0.0),
                    },
                )
                if applied is not None:
                    out.append(applied)
                    continue
            reevaluated = reevaluate_duty_on_cause_change(ql, q)
            if not reevaluated:
                reevaluated = reevaluate_duty_on_policy_change(ql, q, policy_fp)
            if not reevaluated:
                reevaluated = reevaluate_duty_on_transient_failure(ql, q)
            if not reevaluated:
                continue
            q = next((x for x in ql.list_open() if x.id == q.id), q)
        at_limit = False
        if classify_escalation(q) == "3c":
            rounds = passed_rounds(q.context)
            at_limit = rounds is None or rounds >= max_retry_rounds(project_path)
            if at_limit and (agent is None or rounds is None):
                _hand_over_round_limit(ql, q, rounds)
                continue
        evidence = [{"question_id": q.id, "text": (q.question or "")[:300]}]
        effective_answer_mode = policy.answer_mode_for(
            routing_decision, default_answer_mode=answer_mode
        )
        if agent is not None:
            proposal = propose_from_duty_agent(
                ql,
                q.id,
                agent,
                evidence=evidence,
                mode="answer" if effective_answer_mode else "propose",
                forbid_retry=at_limit,
            )
            if proposal is not None:
                out.append(proposal)
            elif at_limit:
                _hand_over_round_limit(ql, q, rounds)
            continue
        mode = (
            "answer"
            if effective_answer_mode and classify_escalation(q) in ANSWER_CLASSES
            else "propose"
        )
        proposal = propose_escalation_answer(
            ql, q.id, confidence=DUTY_CONFIDENCE, evidence=evidence, mode=mode
        )
        if proposal is None:
            continue
        emit_op_event(
            "duty/proposal",
            "info",
            "duty/proposal",
            {
                "question_id": q.id,
                "class": proposal["class"],
                "evidence": proposal["evidence"],
            },
            project_path=str(ql._store.project_path),
            element_id="COM-1677",
            operation="run_duty_proposals",
            delivery=True,
            outcome="ok",
        )
        out.append(proposal)
    return out


DUTY_INTERVAL_S = 60.0
DUTY_ROLE = "sre"


DUTY_COMPLETION_TOKENS = 4096
DUTY_RETRY_COMPLETION_TOKENS = 8192
DEFAULT_PROMPT_BUDGET_TOKENS = _SETTINGS_DEFAULTS["duty"]["prompt_budget_tokens"]


def prompt_budget_tokens(project_path: Any) -> int:
    """``duty.prompt_budget_tokens`` from local.yaml (default 8000)."""
    from src.config.layered_settings import load_settings

    value = load_settings(project_path).get_dict("duty").get("prompt_budget_tokens")
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
        else DEFAULT_PROMPT_BUDGET_TOKENS
    )


@implements("COM-1983", "COM-1984", "COM-1569", "COM-1971", "COM-3030", "COM-3034")
def duty_prompt(
    q: Question,
    budget_tokens: int = DEFAULT_PROMPT_BUDGET_TOKENS,
    minor_rule: str | None = None,
) -> str:
    """



    The duty prompt: the question with its options and the validator remarks (for an analysis
    refusal, the remarks of that refusal) are kept whole; then the analysis document (cause,
    approach, point coverage), the acceptance criteria and recent journal evidence. The total is
    bounded by ``budget_tokens`` (``duty.prompt_budget_tokens``); over the bound the evidence is
    shortened first. The reply format puts the JSON decision first.
    """
    ctx = q.context or {}
    allowed = ", ".join(FIXED_CLASSES)
    head = [
        "Decide this escalation question. Reply with the strict JSON object "
        f"{{class, decision, risk, reason}} FIRST, before any explanation; "
        f"class MUST be one of [{allowed}]; decision MUST be strictly one of {list(q.options)}.",
        f"Question: {q.question}",
    ]
    if minor_rule is None:
        suggested = classify_escalation(q)
        if suggested is not None:
            head.append(f"Suggested class: {suggested}")
        if suggested == ACCEPTANCE_FAILURE_CLASS:
            head.append(
                "Acceptance failure policy: decide 'retry' for an environment error or "
                "a judge without evidence, and 'refine' for clear assertion fixes; "
                "'close' is never applied automatically."
            )
        if suggested == IDLE_PLAN_RESUMED_CLASS:
            head.append(
                "Idle plan resumed policy: decide 'replan' to re-plan the stuck element "
                "with its batch, or 'park' to park the element when re-planning cannot "
                "make progress; decisions are strictly constrained to ['replan', 'park']."
            )
        if suggested == FAILED_PLAN_NO_REMEDY_CLASS:
            head.append(
                "Failed plan no remedy policy: decide 'replan' (bounded to at most 1 automatic "
                "replan per failed plan) when re-planning can recover the failed plan, or "
                "'acknowledge' to close the notice without re-planning; decisions are strictly "
                "constrained to ['replan', 'acknowledge']."
            )
        if suggested == PROMOTION_REMEDY_CLASS:
            head.append(
                "Promotion remedy policy: decide 'apply remedy' only for a clear deterministic "
                "source-code defect blocking promotion (e.g. server_release_check_failed naming "
                "file, line, and error) so the conveyor enqueues a hotfix task; duty never edits "
                "code directly. Leave ambiguous or environmental failures as 'hand to operator'; "
                "decisions are strictly constrained to ['apply remedy', 'hand to operator']."
            )
        if suggested == CANARY_HOLD_CLASS:
            head.append(
                "Canary hold policy: decide 'retry' on the first canary failure for a "
                "(plan_id, task_id) pair and 'refine' on a second failure; 'close' is never "
                "applied automatically."
            )
        if suggested == COMPOSED_AGENT_EXHAUSTED_CLASS:
            head.append(
                "Composed agent exhausted policy: decide 'refine' (bounded to at most one "
                "automatic refine per plan_id); 'close' is never applied automatically."
            )
        if suggested == PLAN_LIVENESS_RECOVERY_CLASS:
            head.append(
                "Plan liveness recovery policy: decide 'keep' when the plan is terminal, "
                "superseded, or has an in-flight or queued task; otherwise decide 'retry' "
                "first and 'replan' on repeat within the per-element ceiling."
            )
    if ctx.get("element_id"):
        head.append(f"Element: {ctx['element_id']}")
    remarks = [str(r) for r in ctx.get("validator_remarks") or []]
    if remarks:
        head.append("Validator remarks:\n" + "\n".join(f"- {r}" for r in remarks))
    if minor_rule:
        head.append(
            "Round limit reached: retry is not allowed. When every remark is minor, reply class "
            f"{MINOR_ACCEPT_CLASS!r} with decision 'accept'; when any remark is substantive, "
            "decide 'retry' and name that remark in the reason.\n"
            f"Minor-remark rule: {minor_rule}"
        )
    body = []
    doc = ctx.get("doc") or {}
    if doc.get("cause") or doc.get("approach"):
        body.append(
            f"Analysis summary:\n- cause: {doc.get('cause', '')}\n- approach: {doc.get('approach', '')}"
        )
    coverage = [str(c) for c in ctx.get("point_coverage") or []]
    if coverage:
        body.append("Point coverage:\n" + "\n".join(f"- {c}" for c in coverage))
    criteria = [
        str(c) for c in (ctx.get("failing_criteria") or ctx.get("criteria") or [])
    ]
    if criteria:
        body.append("Acceptance criteria:\n" + "\n".join(f"- {c}" for c in criteria))
    evidence = [str(e) for e in ctx.get("journal_evidence") or []]
    kept = "\n\n".join(head)
    header = "Recent journal evidence:"
    if evidence:
        # chars left for evidence lines: separators, the header and each "\n- " prefix count too
        room = budget_tokens * 4 - len("\n\n".join([kept, *body, header]))
        lines: list[str] = []
        for e in reversed(evidence):  # most recent first
            room -= 3  # "\n- "
            if room <= 0:
                break
            lines.append("- " + e[:room])
            room -= len(lines[-1]) - 2
        if lines:
            body.append(header + "\n" + "\n".join(reversed(lines)))
    return "\n\n".join([kept, *body])


@implements("COM-1967", "COM-1946", "COM-1947", "COM-700")
def build_duty_agent(
    project_path: Any,
) -> Callable[[Question], tuple[str | None, float]]:
    """



    The duty agent: question in, (reply, cost_usd) out. Its model comes from the role layer
    (``roles.sre.llm`` and the ladder of delivery/routing.yaml) by the question's risk; each
    earlier failed or invalid decision of the question is one attempt, one rung up.
    Every call is journalled once through ``LlmGateway`` as ``llm/call-finished`` with role,
    model and cost.
    """

    def _agent(q: Question) -> tuple[str | None, float]:
        import asyncio

        from src.llm.gateway import LlmGateway, role_provider
        from src.providers.base import Message, MessageRole

        provider = role_provider(
            project_path,
            DUTY_ROLE,
            attempt=int((q.context or {}).get("duty_failures", 0)) + 1,
            risk=duty_risk(q),
            task_id=q.id,
        )
        rounds = passed_rounds(q.context)
        at_limit = classify_escalation(q) == "3c" and (
            rounds is not None and rounds >= max_retry_rounds(project_path)
        )
        prompt = duty_prompt(
            q,
            prompt_budget_tokens(project_path),
            minor_remark_rule(project_path) if at_limit else None,
        )
        messages = [Message(role=MessageRole.USER, content=prompt)]
        reply: str | None = None
        with LlmGateway(project_path=project_path).run(
            DUTY_ROLE, task_id=q.id, provider=provider
        ) as run:
            for cap in (DUTY_COMPLETION_TOKENS, DUTY_RETRY_COMPLETION_TOKENS):
                resp = asyncio.run(
                    run.complete(messages, temperature=0.0, max_tokens=cap)
                )
                reply = resp.content
                if parse_duty_decision(reply) is not None:
                    break
                if getattr(resp.usage, "completion_tokens", 0) < cap:
                    break  # not cut off at the cap: a re-prompt would not help
                # cut off at the completion cap: re-ask with a larger budget, JSON only
                messages = [
                    Message(
                        role=MessageRole.USER,
                        content=prompt
                        + "\n\nYour previous reply was cut off. Keep reasoning minimal and "
                        "output the JSON decision object immediately.",
                    )
                ]
        return reply, run.total_cost

    return _agent


def deepest_project_frame(exc: BaseException) -> str:
    """The deepest traceback frame inside the project, as module:function:line."""
    import traceback
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    frames = traceback.extract_tb(exc.__traceback__)
    inside = [f for f in frames if Path(f.filename).resolve().is_relative_to(root)]
    frame = (inside or frames)[-1] if (inside or frames) else None
    if frame is None:
        return "unknown"
    module = Path(frame.filename).with_suffix("").name
    return f"{module}.{frame.name}:{frame.lineno}"


@implements("COM-1931")
def report_duty_pass_failure(
    project_path: Any, exc: BaseException, episode: set[str] | None = None
) -> None:
    """

    A failed duty pass raises an operator incident naming the exception class,
    its message and the deepest project frame (module, function, line); a
    failure is never only a log warning. Passes failing on the same database
    lock raise one incident per episode: ``episode`` holds the open lock
    episode and the caller clears it when a pass completes.
    """
    from src.tracing import emit_op_event

    if episode is not None and "database is locked" in str(exc).lower():
        if "locked" in episode:
            return
        episode.add("locked")

    summary = (
        f"duty pass failed: {type(exc).__name__}: {exc} at {deepest_project_frame(exc)}"
    )
    emit_op_event(
        "delivery/incident",
        "error",
        "delivery/incident",
        {"source": "duty", "summary": summary},
        project_path=str(project_path),
        element_id="COM-1931",
        operation="report_duty_pass_failure",
        delivery=True,
        outcome="error",
    )


@implements("COM-2270")
def run_duty_pass_with_lock_wait(duty_pass: Any) -> Any:
    """

    Run one duty pass, retrying while the database is locked within the same
    bound as the projection loads; only a still-locked store fails the pass.
    """
    import time

    from src.journal.projections import _LOAD_LOCK_RETRY_S, _load_lock_wait_s

    bound = _load_lock_wait_s()
    started = time.monotonic()
    while True:
        try:
            return duty_pass()
        except Exception as exc:
            if "database is locked" not in str(exc).lower():
                raise
            if time.monotonic() - started >= bound:
                raise
        time.sleep(_LOAD_LOCK_RETRY_S)


@implements("COM-1677")
def start_duty_loop(
    project_path: Any, interval_s: float = DUTY_INTERVAL_S
) -> threading.Thread:
    """

    Run resident remedies/reports and escalation proposals on a daemon thread.
    """
    import logging
    import time
    from pathlib import Path

    def _loop() -> None:
        from src.agents.duty_service import run_resident_duty_pass

        ql = QuestionList(Path(project_path))
        episode: set[str] = set()
        while True:
            for duty_pass in (
                lambda: run_resident_duty_pass(project_path),
                lambda: run_duty_proposals(ql, build_duty_agent(project_path)),
            ):
                try:
                    run_duty_pass_with_lock_wait(duty_pass)
                    episode.clear()
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "duty_pass_failed", exc_info=True
                    )
                    report_duty_pass_failure(project_path, exc, episode)
            time.sleep(interval_s)

    thread = threading.Thread(target=_loop, name="operator-on-duty", daemon=True)
    thread.start()
    return thread


def answer_enabled(agreements: list[bool]) -> bool:
    """Per-class answer mode: >= 90 % agreement over >= 20 questions."""
    n = len(agreements)
    return (
        n >= ANSWER_MODE_MIN_QUESTIONS
        and sum(agreements) / n >= ANSWER_MODE_MIN_AGREEMENT
    )


@implements("COM-1572", "COM-1971", "COM-3028")
def answer_as_operator(
    ql: QuestionList, question_id: str, proposal: dict[str, Any]
) -> dict[str, Any] | None:
    """Apply the proposal through the human answer path, as the operator agent."""
    from src.tracing import emit_op_event

    q = next((x for x in ql.list_open() if x.id == question_id), None)
    if q is None or proposal.get("answer") not in (q.options or []):
        return None
    class_enabled_map(ql)  # human answers so far decide whether this class may answer
    done = ql.answer(question_id, proposal["answer"], actor=ACTOR)
    if done is None:
        return None
    if reclassify_other_subtype(done) == "acknowledge_notice":
        ql.mark_consumed(question_id)
    emit_op_event(
        "question/auto-answered",
        "info",
        "question/auto-answered",
        {
            "question_id": question_id,
            "cost_usd": proposal["cost_usd"],
            "actor": ACTOR,
            "correction": f"{ACTOR} answered {proposal['answer']!r}: {proposal.get('reason', '')}",
        },
        project_path=str(ql._store.project_path),
        element_id="COM-1572",
        operation="answer_as_operator",
        delivery=True,
        outcome="ok",
    )
    return proposal


def ops_tick_incidents(
    by_class: dict[str, list[tuple[str, bool]]], emit_incident: Callable[[str], None]
) -> None:
    """Incident for a class repeated on the same element or agreeing < 70 %.

    ``by_class`` maps a class to (element_id, agreed) rows.
    """
    for cls, rows in by_class.items():
        elements = [e for e, _ in rows]
        if len(elements) != len(set(elements)):
            emit_incident(f"repeated-class:{cls}")
        if rows and sum(a for _, a in rows) / len(rows) < TICK_AGREEMENT_FLOOR:
            emit_incident(f"low-agreement:{cls}")


@implements("COM-1886")
def detect_looping_sources(
    rounds_by_source: dict[str, int],
    emit_incident: Callable[[str], None],
    *,
    limit: int = DEFAULT_MAX_RETRY_ROUNDS,
) -> None:
    """


    Incident for a source analysed more than ``limit`` rounds on one revision.
    ``rounds_by_source`` is keyed ``"<source>@<revision>"`` (or the bare source).
    """
    for source, rounds in rounds_by_source.items():
        if rounds > limit:
            emit_incident(f"source-round-loop:{source}:{rounds}")


@implements("COM-1583")
def detect_persistent_dispatch_pause(
    paused_now: bool,
    paused_prev: bool,
    consumers: list[tuple[str, int]],
    emit_incident: Callable[[str], None],
    *,
    top: int = 3,
) -> bool:
    """

    Exactly one incident when runtime/dispatch_paused.json is present on two
    consecutive ticks, naming the largest disk consumers (path, bytes).
    A single-tick presence raises nothing. Returns whether it raised.
    """
    if not (paused_now and paused_prev):
        return False
    largest = sorted(consumers, key=lambda c: c[1], reverse=True)[:top]
    names = ", ".join(f"{path} ({size} B)" for path, size in largest) or "unknown"
    emit_incident(f"dispatch-pause-persistent: largest consumers: {names}")
    return True


CLAIM_UNDER_PAUSE_SOURCE = "SRC-BUG-675"
WILDCARD_CLAIM_WINDOW_S = 120.0


@implements("COM-1671")
def report_claim_under_pause(
    role: str,
    task_id: str,
    claimed_at: float,
    paused: set[str],
    wildcard_paused_at: float | None,
    emit_incident: Callable[[str], None],
) -> bool:
    """

    A task/claimed for ``role`` while its pause is set, individually or by the
    "*" wildcard (both are keys of ``paused``), journals one delivery/incident
    with source SRC-BUG-675. A claim within 2 minutes after the "*" pause
    carries the Ops signature ``wildcard-claim<2m``. Returns whether it raised.
    """
    if role not in paused and "*" not in paused:
        return False
    signature = ""
    if (
        wildcard_paused_at is not None
        and 0 <= claimed_at - wildcard_paused_at <= WILDCARD_CLAIM_WINDOW_S
    ):
        signature = " signature: wildcard-claim<2m"
    emit_incident(
        f"claim-under-pause: task {task_id} claimed by {role} "
        f"source {CLAIM_UNDER_PAUSE_SOURCE}{signature}"
    )
    return True


LAGGING_PROJECTION_PERIODS = 2


@implements("COM-2726")
def detect_lagging_projections(
    behind_since: dict[str, float],
    now: float,
    writer_period_s: float,
    emit_incident: Callable[[str], None],
) -> bool:
    """

    ``behind_since`` maps each projection stored behind the journal to the time
    it was first seen behind. Projections behind for over two writer periods
    raise exactly one incident naming them (Ops signature
    ``lagging-projections``); none behind that long raises nothing.
    Returns whether it raised.
    """
    limit = LAGGING_PROJECTION_PERIODS * writer_period_s
    lagging = sorted(k for k, since in behind_since.items() if now - since > limit)
    if not lagging:
        return False
    emit_incident(
        f"lagging-projections: {', '.join(lagging)} behind the journal for over "
        f"{LAGGING_PROJECTION_PERIODS} writer periods signature: lagging-projections"
    )
    return True


ARCHIVE_FOLD_WINDOW_S = 3600.0


@implements("COM-2735")
def flag_repeated_archive_fold(
    folds_by_projection: dict[str, list[float]],
    now: float,
    emit_incident: Callable[[str], None],
) -> list[str]:
    """

    ``folds_by_projection`` maps a projection to the times its reads folded
    from the archive. A projection folded more than once within the last hour
    raises one finding naming it (Ops signature ``repeated-archive-fold``); a
    single fold raises none. Returns the projections it raised for.
    """
    flagged = sorted(
        key
        for key, times in folds_by_projection.items()
        if sum(1 for t in times if 0 <= now - t <= ARCHIVE_FOLD_WINDOW_S) > 1
    )
    for key in flagged:
        emit_incident(
            f"repeated-archive-fold: projection {key} folded from the archive "
            f"more than once in an hour signature: repeated-archive-fold"
        )
    return flagged


STUCK_UNPAUSE_SOURCE = "SRC-BUG-664"
STUCK_UNPAUSE_IDLE_S = 600.0
SET_PAUSED_ERROR_WINDOW_S = 300.0
_EXECUTION_ROLES = ("coder", "tester", "devops")


@implements("COM-1663")
def report_stuck_unpause(
    refused_at: float,
    now: float,
    running_roles: set[str],
    set_agent_paused_error_times: list[float],
    emit_incident: Callable[[str], None],
) -> bool:
    """

    A refused unpause (``refused_at``) with no coder, tester or devops task
    running for 10 minutes journals one delivery/incident with source
    SRC-BUG-664. Two set_agent_paused errors within 5 minutes add the Ops
    signature ``set-agent-paused-error x2<5m``. Returns whether it raised.
    """
    if now - refused_at < STUCK_UNPAUSE_IDLE_S:
        return False
    if any(role in running_roles for role in _EXECUTION_ROLES):
        return False
    errors = sorted(set_agent_paused_error_times)
    twice = any(b - a <= SET_PAUSED_ERROR_WINDOW_S for a, b in zip(errors, errors[1:]))
    signature = " signature: set-agent-paused-error x2<5m" if twice else ""
    emit_incident(f"stuck-unpause: source {STUCK_UNPAUSE_SOURCE}{signature}")
    return True


@implements("COM-1661")
def escalate_repeated_no_edits(
    task_id: str,
    refusals: list[str],
    report: str,
    emit_incident: Callable[[str], None],
    send_to_operator: Callable[[str, str], None],
) -> bool:
    """

    ``refusals`` holds the report hashes of the task's no_edits refusals, oldest
    first. When the last two are equal, journals one incident naming the task,
    sends the report to the operator and returns True: the caller must not
    return the task to the coder a third time. Otherwise raises nothing and
    returns False.
    """
    if len(refusals) < 2 or refusals[-1] != refusals[-2]:
        return False
    emit_incident(
        f"no-edits-repeated: task {task_id} refused twice, report {refusals[-1]}"
    )
    send_to_operator(task_id, report)
    return True


SN1_SUITE_WORKERS_DEFAULT = 10


@implements("REQ-385")
def suite_runner_workers(project_path: str | None = None) -> int:
    """xdist workers of the runner-host suite run: local.yaml ``suite_health.sn1_workers``, else 10."""
    from pathlib import Path

    from src.config.layered_settings import read_project_settings

    try:
        data = read_project_settings(Path(project_path or "."))
        value = int(((data or {}).get("suite_health") or {}).get("sn1_workers"))  # type: ignore[arg-type]  # None is expected: int(None) raises TypeError, handled below
    except (OSError, ValueError, TypeError, AttributeError):
        return SN1_SUITE_WORKERS_DEFAULT
    return value if value > 0 else SN1_SUITE_WORKERS_DEFAULT


@implements(
    "COM-1672",
    "REQ-384",
    "REQ-385",
    "REQ-294",
    "REQ-295",
    "REQ-296",
    note="the suite runs on a runner host, locally only when none is online.; the runner's worker count is read from the setting at run time.; plugin trees are discovered by their pyproject.toml,",
)
def run_suite_health(
    project_dir: str,
    previous_failed: int | None,
    emit_incident: Callable[[str], None],
    emit_record: Callable[[str, dict[str, Any]], None],
    *,
    runner: Callable[..., Any] = subprocess.run,
    timeout_s: int = 3600,
    revision: str,
    remote: Callable[[list[str], int], dict[str, Any]] | None = None,
    project_path: str | None = None,
) -> dict[str, Any]:
    """Run both test trees from a resolved build and journal its JUnit report.

    ``remote(pytest_args, workers)`` runs them on a runner host and returns
    ``{"junit": <xml text>, "returncode": int}``, or ``{"reason": ...}`` when no
    runner is online; the suite then runs locally and the record says why.







    so the public tree names no private plugin.
    """
    import os
    import time
    import xml.etree.ElementTree as ET
    from pathlib import Path

    build = Path(project_dir).resolve(strict=True)
    plugins = sorted(marker.parent for marker in build.glob("plugins/*/pyproject.toml"))
    started = time.monotonic()
    counts = dict.fromkeys(("passed", "failed", "errored", "skipped"), 0)
    groups: dict[str, dict[str, Any]] = {}
    failure = ""
    returncode = None
    with tempfile.TemporaryDirectory(prefix="spec-editor-suite-") as scratch:
        workspace = Path(scratch)
        project = workspace / "project"
        project.mkdir()
        (project / "project.yaml").write_text("key: suite\n", encoding="utf-8")
        report = workspace / "results.xml"
        env = {
            **os.environ,
            "SPEC_EDITOR_HOME": str(workspace / "home"),
            "SPEC_EDITOR_LOOP_STATE_DIR": str(workspace / "loop"),
            "SPEC_EDITOR_QUEUE_URL": f"file://{workspace / 'queue'}",
            "SPEC_EDITOR_PROJECT": str(project),
            "PYTHONPATH": os.pathsep.join(
                [str(build), *(str(p / "src") for p in plugins)]
            ),
            "PYTEST_ADDOPTS": "",
        }
        env.pop("PYTEST_CURRENT_TEST", None)

        def pytest_args(workers: int) -> list[str]:
            return [
                "tests/",
                *(
                    str(p.relative_to(build) / "tests")
                    for p in plugins
                    if (p / "tests").is_dir()
                ),
                "-n",
                str(workers),
                "--dist",
                "loadgroup",
                "--max-worker-restart=0",
                "-q",
                "--tb=short",
                "-p",
                "no:cacheprovider",
            ]

        ran_on, local_reason = "local", ""
        try:
            if remote is not None:
                workers = suite_runner_workers(project_path)
                try:
                    sent = remote(pytest_args(workers), workers)
                except Exception as exc:  # noqa: BLE001 - a dispatch failure keeps the suite local
                    sent = {"reason": f"{type(exc).__name__}: {exc}"}
                if sent.get("junit") is not None:
                    report.write_text(sent["junit"], encoding="utf-8")
                    returncode = sent.get("returncode", 0)
                    ran_on = "runner"
                else:
                    local_reason = sent.get("reason") or "no runner host online"
            if ran_on == "local":
                done = runner(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        *pytest_args(4),
                        f"--junitxml={report}",
                    ],
                    cwd=str(build),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                )
                returncode = done.returncode
        except (subprocess.TimeoutExpired, OSError) as exc:
            failure = f"{type(exc).__name__}: {exc}"
        try:
            tree = ET.parse(report)
            for case in tree.iter("testcase"):
                error, failed, skipped = (
                    case.find("error"),
                    case.find("failure"),
                    case.find("skipped"),
                )
                kind = (
                    "errored"
                    if error is not None
                    else "failed"
                    if failed is not None
                    else "skipped"
                    if skipped is not None
                    else "passed"
                )
                counts[kind] += 1
                if kind in {"failed", "errored"}:
                    name = (
                        case.get("classname")
                        or case.get("file")
                        or case.get("name")
                        or "collection"
                    )
                    group = groups.setdefault(
                        name, {"failed": 0, "errored": 0, "first_error": ""}
                    )
                    group[kind] += 1
                    detail = error if error is not None else failed
                    if detail is not None and not group["first_error"]:
                        group["first_error"] = (
                            detail.get("message") or detail.text or ""
                        )[:2000]
        except (OSError, ET.ParseError) as exc:
            failure = failure or f"JUnit report unavailable: {exc}"
        if returncode != 0 and not (counts["failed"] or counts["errored"]):
            failure = failure or f"pytest exited with {returncode}"
        if failure:
            counts["errored"] += 1
            groups["runner"] = {"failed": 0, "errored": 1, "first_error": failure}
    record = {
        **counts,
        "revision": revision,
        "build_root": str(build),
        "duration_s": time.monotonic() - started,
        "returncode": returncode,
        "failing_groups": dict(sorted(groups.items())),
    }
    if remote is not None:
        record["ran_on"] = ran_on
        if ran_on == "local":
            record["note"] = f"ran locally: {local_reason}"
    emit_record("ops/test-suite", record)
    total_failed = counts["failed"] + counts["errored"]
    if previous_failed is not None and total_failed > previous_failed:
        names = "; ".join(
            f"{name}: {group['first_error']}" for name, group in groups.items()
        )
        emit_incident(
            f"suite-failures-rose: {previous_failed} -> {total_failed}: {names}"
        )
    return record


REVISIONS_SLACK = 2


@implements("COM-1584")
def report_revisions_folder(
    folder_bytes: int,
    snapshots: int,
    keep_revisions: int,
    emit_record: Callable[[str, dict[str, Any]], None],
    emit_incident: Callable[[str], None],
) -> bool:
    """

    Ops tick: journals ``ops/revisions-size {bytes, snapshots}`` and raises the
    signature ``revisions-over-keep`` when the folder holds more than
    keep_revisions + 2 snapshots (not at exactly keep + 2). Returns whether it raised.
    """
    emit_record("ops/revisions-size", {"bytes": folder_bytes, "snapshots": snapshots})
    if snapshots <= keep_revisions + REVISIONS_SLACK:
        return False
    emit_incident(
        f"revisions-over-keep: {snapshots} snapshots, {folder_bytes} B, "
        f"limit {keep_revisions + REVISIONS_SLACK} signature: revisions-over-keep"
    )
    return True


FOREIGN_WRITE_LIMIT = 100
FOREIGN_WRITE_WINDOW_S = 900.0


@implements("COM-1597")
def report_foreign_writes(
    events: list[Any],
    blob_exists: Callable[[str], bool],
    emit_incident: Callable[[str], None],
    emit_record: Callable[[str, dict[str, Any]], None],
) -> bool:
    """

    Ops tick: journals ``ops/foreign-writes {count}`` (the daily count of
    ``element/changed`` events without a stored blob in ``events``) and raises
    one incident naming the writer (pid and copy) when at least 100 such
    events fall within 15 minutes. Returns whether it raised.
    """
    from datetime import datetime

    blobless = [
        (datetime.fromisoformat(e.ts.replace("Z", "+00:00")).timestamp(), e.payload)
        for e in events
        if e.kind == "element/changed"
        and not ((h := e.payload.get("after_hash")) and blob_exists(h))
    ]
    blobless.sort(key=lambda row: row[0])
    emit_record("ops/foreign-writes", {"count": len(blobless)})
    for i in range(len(blobless) - FOREIGN_WRITE_LIMIT + 1):
        first, last = blobless[i], blobless[i + FOREIGN_WRITE_LIMIT - 1]
        if last[0] - first[0] <= FOREIGN_WRITE_WINDOW_S:
            writer = last[1]
            emit_incident(
                f"foreign-write-burst: writer pid {writer.get('pid') or 'unknown'} "
                f"copy {writer.get('copy') or 'unknown'}: "
                f"{FOREIGN_WRITE_LIMIT}+ blob-less element/changed in 15 minutes"
            )
            return True
    return False


SWEEP_PROFILE_SILENCE_S = 180.0


@implements("COM-1694")
def ops_tick_plugin_incidents(
    load_failures: list[dict[str, str]],
    last_sweep_profile_at: float | None,
    now: float,
    emit_incident: Callable[[str], None],
) -> int:
    """

    One incident per ``plugins/load-failed`` event of the tick, and one
    ``ops/incident`` when no engine/sweep-profile was journaled for 3 minutes.
    Returns the number of incidents raised.
    """
    raised = 0
    for failure in load_failures:
        emit_incident(f"plugin-load-failed: {failure['plugin']}: {failure['error']}")
        raised += 1
    if (
        last_sweep_profile_at is None
        or now - last_sweep_profile_at > SWEEP_PROFILE_SILENCE_S
    ):
        emit_incident("ops/incident: no engine/sweep-profile for 3 minutes")
        raised += 1
    return raised


LIVE_SWEEP_GATE_WINDOW_S = 3600.0
LIVE_SWEEP_GATE_LIMIT_S = 2.0


@implements("COM-1800")
def verify_live_sweep_gate(
    samples: list[tuple[float, float]], now: float
) -> tuple[bool, str]:
    """

    Sweep gate (SRC-685): confirmed only on the live one-hour average sweep time
    under 2 s. ``samples`` are (timestamp, sweep seconds) pairs read from the
    live project's engine/sweep-profile; synthetic or criteria tests never
    confirm the gate. Returns (confirmed, reason).
    """
    window = [s for ts, s in samples if now - LIVE_SWEEP_GATE_WINDOW_S <= ts <= now]
    if not window:
        return False, "no live engine/sweep-profile sample within the last hour"
    avg = sum(window) / len(window)
    if avg >= LIVE_SWEEP_GATE_LIMIT_S:
        return (
            False,
            f"live one-hour average sweep {avg:.2f} s is not under {LIVE_SWEEP_GATE_LIMIT_S:.0f} s",
        )
    return (
        True,
        f"live one-hour average sweep {avg:.2f} s under {LIVE_SWEEP_GATE_LIMIT_S:.0f} s",
    )


@implements("COM-2370", "COM-1800")
def verify_sweep_kpi_gate(project_path: str) -> tuple[bool, str]:
    """The SRC-685 release gate on the sweep cycle time KPI of ``kpi_values``.

    Confirmed only when the KPI's current value is under the live limit.
    """
    import json
    from pathlib import Path

    from src.roles.self_improvement import SWEEP_KPI_TITLE, _load_role_kpi_store

    path = Path(project_path) / "runtime" / "kpi_values.json"
    try:
        kpis = json.loads(path.read_text(encoding="utf-8")).get("kpis", {})
    except (OSError, ValueError):
        kpis = {}
    # the operator's own kpi lives in the tool's store, not in the project's aspects
    kpis = {**kpis, **_load_role_kpi_store(project_path)}
    if not kpis:
        return False, "no kpi_values: the sweep cycle time KPI is not computed"
    entry = next((v for v in kpis.values() if v.get("title") == SWEEP_KPI_TITLE), None)
    if not entry or entry.get("value") is None:
        return False, "the sweep cycle time KPI has no value in kpi_values"
    value = float(entry["value"])
    if value >= LIVE_SWEEP_GATE_LIMIT_S:
        return (
            False,
            f"sweep cycle time KPI {value:.2f} s is not under {LIVE_SWEEP_GATE_LIMIT_S:.0f} s",
        )
    return (
        True,
        f"sweep cycle time KPI {value:.2f} s under {LIVE_SWEEP_GATE_LIMIT_S:.0f} s",
    )


SCREEN_CALLS = ("economy_get", "pool_records_get", "agent_health", "run_metrics")
SCREEN_CALL_P95_LIMIT_MS = 2000.0


@implements("REQ-099", note="REQ-099")
def screen_call_p95(durations_ms: dict[str, list[float]]) -> dict[str, float]:
    """

    p95 (nearest rank) of ``mcp/tool_called.duration_ms`` per screen call;
    calls without samples are omitted.
    """
    out: dict[str, float] = {}
    for tool in SCREEN_CALLS:
        samples = sorted(durations_ms.get(tool) or [])
        if samples:
            out[tool] = samples[max(0, math.ceil(0.95 * len(samples)) - 1)]
    return out


VERIFY_COPY_P90_LIMIT_S = 30.0


@implements("REQ-204")
def verify_copy_kpi(
    copy_seconds: list[float], ended_by_environment: int, verifies: int
) -> dict[str, float | None]:
    """

    Ops tick KPIs: p90 (nearest rank) of verify copy seconds (norm < 30 s) and
    the share of verifies ended by an environment cause (norm 0).
    """
    samples = sorted(copy_seconds)
    p90 = samples[max(0, math.ceil(0.9 * len(samples)) - 1)] if samples else None
    return {
        "verify_copy_p90_s": p90,
        "verify_env_ended_share": ended_by_environment / verifies if verifies else 0.0,
    }


@implements("COM-1693")
def check_candidate_plugins(
    blue_loaded: set[str],
    candidate_loaded: set[str],
    load_errors: dict[str, str],
    sweep_profile_journaled: bool = True,
    blue_durations_ms: dict[str, list[float]] | None = None,
    candidate_durations_ms: dict[str, list[float]] | None = None,
) -> str | None:
    """

    Release check on the started candidate: returns the refusal text, or None
    to allow promotion. Refuses when ``plugins/loaded`` misses a plugin the
    current blue loaded, when any plugin load raised, when no engine/sweep-profile
    was journaled within the cold-start budget, or when the p95 of a screen call
    exceeds 2 s on the candidate; the text carries the error. The p95 of
    both blue and candidate is always reported, so a slow blue is visible.
    """
    reasons = [f"{plugin}: {error}" for plugin, error in sorted(load_errors.items())]
    reasons += [
        f"{plugin}: missing from candidate plugins/loaded"
        for plugin in sorted(blue_loaded - candidate_loaded)
        if plugin not in load_errors
    ]
    if not sweep_profile_journaled:
        reasons.append("no engine/sweep-profile journaled within the cold-start budget")
    blue_p95 = screen_call_p95(blue_durations_ms or {})
    candidate_p95 = screen_call_p95(candidate_durations_ms or {})
    for tool, p95 in candidate_p95.items():
        if p95 > SCREEN_CALL_P95_LIMIT_MS:
            reasons.append(
                f"{tool}: p95 {p95:.0f} ms on candidate (blue "
                f"{blue_p95.get(tool, float('nan')):.0f} ms) exceeds {SCREEN_CALL_P95_LIMIT_MS:.0f} ms"
            )
    return "candidate refused: " + "; ".join(reasons) if reasons else None


@implements("COM-1673")
def check_suite_regression(
    candidate_failed: int,
    blue_failed: int,
    emit_record: Callable[[str, dict[str, Any]], None],
) -> str | None:
    """

    Promotion check: returns the refusal text, or None to allow promotion. Refuses
    a candidate whose full-suite failure count is higher than the running blue's
    and journals one ``release/suite-regression {candidate_failed, blue_failed}``.
    """
    if candidate_failed <= blue_failed:
        return None
    emit_record(
        "release/suite-regression",
        {"candidate_failed": candidate_failed, "blue_failed": blue_failed},
    )
    return f"candidate refused: suite failures {candidate_failed} exceed blue's {blue_failed}"
