"""Resident operator-on-duty runtime: cycle, detectors, remedies, escalation, report.

Everything reads projections / injected callables; nothing scans the journal.







"""

from collections.abc import Callable, Sequence
from copy import deepcopy
from math import isfinite
from typing import Any
from uuid import uuid4

from src.tracing import implements, implements_module

implements_module(
    "COM-1572",
    "COM-1677",
    "COM-1678",
    "COM-1679",
    "COM-1680",
    "COM-1681",
    "COM-343",
    "COM-2882",
    "COM-3030",
    "COM-3034",
    "COM-3036",
    "COM-3037",
    "COM-3167",
    "COM-3266",
)


CADENCE_S = 120
SILENCE_INCIDENT_S = 600
REPORT_INTERVAL_S = 1800
TRIGGER_EVENTS = frozenset(
    {
        "question/asked",
        "delivery/incident",
        "loop/stopped",
        "delivery/blue-revision-promoted",
        "dispatch/skipped",
        "kpi/deviation",
    }
)
APPLY_MIN_AGREEMENT = 0.9
APPLY_MIN_ACTIONS = 20
ORPHAN_MIN_AGE_S = 1800
COST_LIMIT_USD = 0.50
DEFAULT_ACTION_CEILING_PER_HOUR = 10
DEFAULT_ACTION_LIMIT_PER_ELEMENT = 3
STALL_REMEDY_CLASSES = frozenset(
    {
        "replan-superseded-element",
        "requeue-orphaned-task",
        "requeue-promotion-cut-verify",
        "dispatch-unstarted-plan",
        "plan-unplanned-prerequisite",
    }
)
TASK_OR_PLAN_EFFECT_CLASSES = frozenset({"re-dispatch"}) | STALL_REMEDY_CLASSES
DEAD_ELEMENT_STATUSES = frozenset({"confirmed", "deprecated"})

ACTION_CLASSES = (
    frozenset(
        {
            "re-dispatch",
            "terminate-plan",
            "human-answer-retry",
            "restart-loop",
            "restore-dead-role",
            "kill-orphans",
            "disk-reclaim",
            "stop-stale-stand-loops",
            "hold-promotions",
            "consume-closed-source-answers",
            "gate-advisory",
            "accept_minor_at_round_limit",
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
    | STALL_REMEDY_CLASSES
)

RESTART_HELD_S = 300
RESTART_HEARTBEAT_S = 300
STALE_STAND_LOOP_S = 600
REFUSED_CHECKS_HOLD = 2
LEARNING_DORMANCY_MIN_TASKS = 20
LEARNING_DORMANCY_WINDOW_S = 86400

Emit = Callable[[str, dict[str, Any]], None]


@implements("COM-1677")
def run_duty_cycle(
    now: float,
    last_cycle_at: float | None,
    emit: Emit,
    *,
    event: str | None = None,
    detect: Callable[[], list[dict[str, Any]]] = lambda: [],
) -> dict[str, Any]:
    """

    One duty cycle (every 2 minutes, or on a TRIGGER_EVENTS event): journals a
    heartbeat, raises an Ops incident when the previous cycle was more than
    10 minutes ago, then runs the detectors.
    """
    silent = last_cycle_at is not None and now - last_cycle_at > SILENCE_INCIDENT_S
    if silent and last_cycle_at is not None:
        emit(
            "delivery/incident",
            {
                "source": "duty",
                "summary": f"duty-silent: no cycle for {int(now - last_cycle_at)} s",
            },
        )
    emit("duty/heartbeat", {"at": now, "event": event})
    findings = detect()
    return {"silent": silent, "findings": findings}


LOOP_DOWN_INCIDENT_S = 180


@implements("COM-1687", "COM-1688", "COM-1689")
def report_loop_down_incident(
    now: float,
    loop_down_at: float | None,
    started_since_down: bool,
    emit: Emit,
) -> bool:
    """Report a delivery/incident (source SRC-BUG-691) when loop/down has had
    no loop/started for 3 minutes. Returns True when reported.


    """
    if loop_down_at is None or started_since_down:
        return False
    age = now - loop_down_at
    if age < LOOP_DOWN_INCIDENT_S:
        return False
    emit(
        "delivery/incident",
        {
            "source": "SRC-BUG-691",
            "summary": f"loop/down for {int(age)} s without loop/started",
        },
    )
    return True


@implements("COM-3167")
def check_learning_dormancy(proj: dict[str, Any], emit: Emit) -> dict[str, Any] | None:
    """Detect when learning is enabled and >= 20 coding/tester tasks complete in 24h
    with 0 learning/rule-injected events; emit a duty/finding when dormant."""
    learning = proj.get("learning")
    if not isinstance(learning, dict) or not learning.get("enabled"):
        return None
    completed_tasks = int(learning.get("completed_coding_tester_tasks_24h", 0) or 0)
    rule_injections = int(learning.get("rule_injections_24h", 0) or 0)
    if completed_tasks < LEARNING_DORMANCY_MIN_TASKS or rule_injections > 0:
        return None
    finding = {
        "check": "learning-dormancy",
        "subject": "learning",
        "evidence": {
            "completed_coding_tester_tasks_24h": completed_tasks,
            "rule_injections_24h": rule_injections,
            "window_hours": 24,
            "threshold": LEARNING_DORMANCY_MIN_TASKS,
        },
    }
    emit("duty/finding", finding)
    return finding


@implements("COM-1678")
def detect_duty_findings(proj: dict[str, Any], emit: Emit) -> list[dict[str, Any]]:
    """

    Deterministic detectors over a projection snapshot ``proj``; journals one
    duty/finding {check, subject, evidence} per detection.
    """
    out: list[dict[str, Any]] = []

    def found(check: str, subject: str, evidence: Any) -> None:
        f = {"check": check, "subject": subject, "evidence": evidence}
        out.append(f)
        emit("duty/finding", f)

    # (1) loop liveness and build
    loop = proj.get("loop") or {}
    if not loop.get("alive"):
        found(
            "loop-down",
            "loop",
            {"stale_drain_file": bool(loop.get("stale_drain_file")), "alive": False},
        )
    elif loop.get("build") and loop.get("build") != loop.get("current_build"):
        found(
            "loop-old-build",
            "loop",
            {"build": loop["build"], "current": loop.get("current_build")},
        )
    # (2) queues and dispatch
    for p in proj.get("plans", []):
        if p.get("waits_for_terminal"):
            found("waits-for-terminal", p["id"], {"waits_for": p["waits_for_terminal"]})
        if p.get("ready") and not p.get("queued"):
            found("zero-dispatch", p["id"], {"ready": p["ready"]})
        if p.get("fingerprint_duplicate"):
            found(
                "fingerprint-seen", p["id"], {"fingerprint": p["fingerprint_duplicate"]}
            )
    for push in proj.get("held_pushes", []):
        if not push.get("live_worker"):
            found("held-push-no-live-worker", push["id"], push)
    if proj.get("dispatch_paused"):
        found("dispatch-paused", "dispatch", {"reason": proj["dispatch_paused"]})
    # (3) questions
    for q in proj.get("questions", []):
        if q.get("kind"):
            found(f"question-{q['kind']}", q["id"], {"text": q.get("text", "")})
    # (4) environment
    for proc in proj.get("orphans", []):
        found("orphan-process", str(proc["pid"]), proc)
    if proj.get("disk_below_guard"):
        found("disk-below-guard", "disk", proj["disk_below_guard"])
    # (5) builds and promotions
    rev = proj.get("revisions") or {}
    if rev.get("control") and rev.get("loop") and rev["control"] != rev["loop"]:
        found("revision-mismatch", "loop", rev)
    # (6) cost and limits
    cost = proj.get("cost") or {}
    if cost.get("spend_30m_usd", 0) > cost.get("limit_30m_usd", float("inf")):
        found("spend-above-limit", "cost", cost)
    for role in proj.get("default_provider_roles", []):
        found("default-provider-fallback", role, {"role": role})
    # (7) learning loop dormancy
    dormancy = check_learning_dormancy(proj, emit)
    if dormancy is not None:
        out.append(dormancy)
    return out


@implements("COM-343")
def check_duplicate_execution_loops(
    loops: Sequence[dict[str, Any]],
    server_pid: int,
    *,
    stop: Callable[[int], Any],
    ask: Callable[[str], None],
    keep_pid: int | None = None,
) -> list[int]:
    """

    ``loops`` are the live execution loops of one project, ``{"pid", "parent_pid"}``.
    With two or more, raises one incident naming both pids and stops the loop
    that is not the control server's child. Returns the stopped pids.
    """
    if len(loops) < 2:
        return []
    pids = [int(x["pid"]) for x in loops]
    ask(
        f"Duplicate execution loops for one project: pids {pids[0]} and {pids[1]}. "
        "The loop that is not the control server's child is stopped."
    )
    has_child = any(x.get("parent_pid") == server_pid for x in loops)
    if has_child:
        stopped = [int(x["pid"]) for x in loops if x.get("parent_pid") != server_pid]
    else:
        survivor = keep_pid if keep_pid in pids else max(pids)
        stopped = [pid for pid in pids if pid != survivor]
    for pid in stopped:
        stop(pid)
    return stopped


_FORBIDDEN = {
    "product-question",
    "owner-question",
    "close-element",
    "deprecate-element",
    "config-edit",
    "promote",
    "rollback",
    "delete-outside-retention",
    "git",
}


@implements("COM-1680")
def escalate_duty_forbidden(
    kind: str, cost_usd: float, ask: Callable[[str], None]
) -> bool:
    """

    For forbidden matters (or cost above the limit) takes no action and asks
    exactly one question. Returns True when escalated.
    """
    if (
        kind not in _FORBIDDEN
        and isfinite(cost_usd)
        and 0 <= cost_usd <= COST_LIMIT_USD
    ):
        return False
    ask(
        f"Duty cannot decide {kind} (estimated cost {cost_usd:.2f} USD). What should be done?"
    )
    return True


def class_apply_enabled(owner_enabled: bool, agreements: Sequence[bool]) -> bool:
    """Apply a class when the owner enabled it or agreement >= 90 % over >= 20."""
    n = len(agreements)
    return owner_enabled or (
        n >= APPLY_MIN_ACTIONS and sum(agreements) / n >= APPLY_MIN_AGREEMENT
    )


def plan_is_dead(state: dict[str, Any]) -> bool:
    """A plan is dead when superseded or all its elements are confirmed/deprecated."""
    statuses = state.get("element_statuses") or []
    return bool(state.get("superseded")) or (
        bool(statuses) and all(s in DEAD_ELEMENT_STATUSES for s in statuses)
    )


@implements("COM-2353", "COM-2882", "COM-3030", "COM-3266")
def remedy_is_bounded(cls: str, state: dict[str, Any]) -> bool:
    """

    Check fresh subject state, even when the owner enabled the class.
    """
    if cls == "re-dispatch":
        return (
            not plan_is_dead(state)
            and bool(state.get("ready"))
            and state.get("queued") == 0
            and state.get("terminal") is False
        )
    if cls == "terminate-plan":
        return (
            state.get("terminal") is False
            and not state.get("in_flight", False)
            and bool(state.get("duplicate") or state.get("dead_end"))
        )
    if cls == "human-answer-retry":
        return (
            state.get("environmental") is True
            and state.get("out_of_attempts") is True
            and state.get("category") == "technical"
            and state.get("audience") == "team"
            and state.get("status") == "open"
        )
    if cls == "restart-loop":
        # COM-1751: pushes of any worker role held for no_live_worker or a
        # stale heartbeat also qualify.
        held = max(
            [state.get("held_no_live_worker_s", 0)]
            + list((state.get("held_no_live_worker_by_role") or {}).values())
        )
        if (
            held >= RESTART_HELD_S
            or state.get("heartbeat_age_s", 0) > RESTART_HEARTBEAT_S
        ):
            return True
        return (
            state.get("alive") is False
            and bool(state.get("current_build"))
            and state.get("stale_drain_file") is True
        )
    if cls == "restore-dead-role":
        return (
            state.get("running") is False
            and state.get("operator_stopped") is False
            and not state.get("provider_pause")
            and state.get("pool_usable") is True
            and (
                bool(state.get("open_dead_role_question"))
                or (
                    bool(state.get("has_prior_stop"))
                    and int(state.get("waiting", 0) or 0) > 0
                )
            )
        )
    if cls == "kill-orphans":
        return (
            state.get("age_seconds", 0) > ORPHAN_MIN_AGE_S
            and state.get("has_task_ancestor") is False
            and state.get("fixture_or_test") is True
            and state.get("project_owned") is True
            and isinstance(state.get("pid"), int)
            and state["pid"] > 1
        )
    if cls == "stop-stale-stand-loops":
        return (
            state.get("mode") == "full_system"
            and ".release-check" in str(state.get("path", ""))
            and state.get("parent_alive") is False
            and state.get("age_seconds", 0) > STALE_STAND_LOOP_S
        )
    if cls == "hold-promotions":
        return state.get("consecutive_refused", 0) >= REFUSED_CHECKS_HOLD
    if cls == "consume-closed-source-answers":
        return bool(state.get("answered_closed"))
    if cls == "gate-advisory":
        return bool(state.get("gate")) and state.get("mode") != "advisory"
    if cls == "disk-reclaim":
        return bool(state.get("reclaimers")) and set(state["reclaimers"]) <= {
            "stale-verify-copies",
            "retained-revisions",
        }
    if cls == "accept_minor_at_round_limit":
        return (
            state.get("status") == "open"
            and state.get("minor_only") is True
            and state.get("at_round_limit") is True
        )
    if cls == "acknowledge_notice":
        return (
            state.get("status") == "open"
            and state.get("category") == "technical"
            and state.get("audience") == "team"
            and state.get("decision") == "acknowledge"
        )
    if cls == "acceptance_failure":
        return (
            state.get("status") == "open"
            and state.get("category") == "technical"
            and state.get("audience") == "team"
            and state.get("decision") in {"retry", "refine"}
        )
    if cls == "idle_plan_resumed":
        return (
            state.get("status") == "open"
            and state.get("audience") == "team"
            and state.get("decision") in {"replan", "park"}
        )
    if cls == "duty_limit_pause":
        return (
            state.get("status") == "open"
            and state.get("audience") == "team"
            and state.get("decision") in {"replan", "park", "reset limit & retry"}
        )
    if cls == "failed_plan_no_remedy":
        return (
            state.get("status") == "open"
            and state.get("category") == "technical"
            and state.get("audience") == "team"
            and state.get("decision") in {"replan", "acknowledge"}
            and int(state.get("prior_replans", 0)) < 1
        )
    if cls == "promotion_remedy":
        return (
            state.get("status") == "open"
            and state.get("audience") == "team"
            and state.get("decision") in {"apply remedy", "hand to operator"}
        )
    if cls == "canary_hold":
        return (
            state.get("status") == "open"
            and state.get("audience") == "team"
            and state.get("decision") in {"retry", "refine"}
        )
    if cls == "composed_agent_exhausted":
        return (
            state.get("status") == "open"
            and state.get("audience") == "team"
            and state.get("decision") == "refine"
        )
    if cls == "plan_liveness_recovery":
        return (
            state.get("status") == "open"
            and state.get("audience") == "team"
            and state.get("decision") in {"retry", "replan", "keep"}
        )
    if cls == "replan-superseded-element":
        return (
            state.get("superseded_plan") is True
            and state.get("has_live_plan") is False
            and bool(state.get("unfinished_work"))
            and state.get("element_status") not in DEAD_ELEMENT_STATUSES
        )
    if cls == "requeue-orphaned-task":
        return (
            state.get("after_restart") is True
            and state.get("has_heartbeat") is False
            and state.get("claimed") is False
            and state.get("ended") is False
        )
    if cls == "requeue-promotion-cut-verify":
        return (
            state.get("verification") is True
            and state.get("cut_by_promotion") is True
            and not state.get("requeued", False)
        )
    if cls == "dispatch-unstarted-plan":
        return (
            not plan_is_dead(state)
            and state.get("intake_complete") is True
            and state.get("task_count") == 0
            and state.get("terminal") is False
        )
    if cls == "plan-unplanned-prerequisite":
        return (
            state.get("is_prerequisite") is True
            and state.get("has_plan") is False
            and state.get("element_status") not in DEAD_ELEMENT_STATUSES
        )
    raise ValueError(f"unknown duty action class: {cls}")


@implements("COM-1679")
def has_task_or_plan_effect(after_state: Any) -> bool:
    """Return True when the post-action state shows a task or a plan exists."""
    if not isinstance(after_state, dict):
        return False
    if after_state.get("task_exists") or after_state.get("plan_exists"):
        return True
    if after_state.get("task_id") or after_state.get("plan_id"):
        return True
    if after_state.get("tasks") or after_state.get("plans"):
        return True
    if after_state.get("in_flight") is True:
        return True
    queued = after_state.get("queued")
    return isinstance(queued, int) and queued > 0


@implements("COM-2354")
def normalize_no_effect_state(state: Any) -> Any:
    """Drop volatile snapshot keys before storing or comparing no-effect state."""
    if isinstance(state, dict):
        return {k: v for k, v in state.items() if k != "fault_at"}
    return state


@implements(
    "COM-1679",
    "COM-2354",
    "COM-1746",
    note='`no_effect` maps "class|subject" to the state an; `open_proposals` holds the faults with a journaled',
)
def apply_duty_action(
    cls: str,
    subject: str,
    *,
    kind: str,
    cost_usd: float = 0.0,
    owner_enabled: bool = False,
    agreements: Sequence[bool] = (),
    before: Callable[[], Any],
    do: Callable[[], Any],
    after: Callable[[], Any],
    emit: Emit,
    ask: Callable[[str], None],
    open_proposals: set[str] | None = None,
    no_effect: dict[str, Any] | None = None,
    applied_counts: dict[str, int] | None = None,
    ceiling: int | None = None,
    ceiling_hit: set[str] | None = None,
    element_id: str | None = None,
    element_counts: dict[str, int] | None = None,
    element_limit: int | None = None,
    element_limit_hit: set[str] | None = None,
    effect_check: Callable[[Any], bool] | None = None,
    cause: str | None = None,
) -> str:
    """

    applied action left unchanged; the action is not repeated for that state
    and one duty/finding names the subject.
    Per-class hourly ceiling: `applied_counts` holds applied actions in the
    last hour; at `ceiling` the class is not applied, one finding is journaled
    (`ceiling_hit` dedups) and the operator is asked once.
    Per-element limit: `element_counts` holds applied actions per
    `class|element`; at `element_limit` the action is not applied, one finding
    is journaled (`element_limit_hit` dedups) and one question names the cause.
    Post-action effect check: when `effect_check` is given, verifies that a
    task or plan exists afterwards; otherwise emits a no-effect finding and
    returns "no-effect".

    proposal; the same fault and proposal journals nothing again until the
    caller drops the key (fault cleared).

    Routes through escalate_duty_forbidden first. Dry-run by default: journals
    duty/action-proposed; applies (duty/action with before/after) only for an
    enabled class. Returns "escalated", "proposed", "no-effect", "ceiling",
    "element-limit" or "applied".
    """

    def ask_for_subject(text: str) -> None:
        ask(f"{subject}: {text}")

    if escalate_duty_forbidden(kind, cost_usd, ask_for_subject):
        return "escalated"
    if cls not in ACTION_CLASSES:
        raise ValueError(f"unknown duty action class: {cls}")
    b = deepcopy(before())
    # Questions and build deletion remain forbidden even if a caller supplies
    # an innocuous `kind` for them. Bounds are checked only on a structured
    # (mapping) snapshot; an opaque snapshot is journaled as is.
    if isinstance(b, dict):
        state_kind = (
            "product-question"
            if b.get("category") == "product"
            else "owner-question"
            if b.get("audience") == "owner"
            else "delete-outside-retention"
            if b.get("outside_retention")
            else kind
        )
        if escalate_duty_forbidden(state_kind, cost_usd, ask_for_subject):
            return "escalated"
        if not remedy_is_bounded(cls, b):
            emit(
                "duty/action-skipped",
                {
                    "class": cls,
                    "subject": subject,
                    "before": b,
                    "reason": "outside-class-bounds",
                },
            )
            return "skipped"
    action_id = uuid4().hex
    if not class_apply_enabled(owner_enabled, list(agreements)):
        key = f"{cls}|{subject}"
        if open_proposals is not None:
            if key in open_proposals:
                return "proposed"
        emit(
            "duty/action-proposed",
            {"action_id": action_id, "class": cls, "subject": subject, "before": b},
        )
        if open_proposals is not None:
            open_proposals.add(key)
        return "proposed"
    key = f"{cls}|{subject}"
    target_element = (
        element_id or (b.get("element_id") if isinstance(b, dict) else None) or subject
    )
    element_key = f"{cls}|{target_element}"
    b_norm = normalize_no_effect_state(b)
    if (
        no_effect is not None
        and key in no_effect
        and normalize_no_effect_state(no_effect[key]) == b_norm
    ):
        return "no-effect"
    if (
        element_limit is not None
        and element_counts is not None
        and element_counts.get(element_key, 0) >= element_limit
    ):
        if element_limit_hit is None or element_key not in element_limit_hit:
            limit_cause = (
                cause
                or (b.get("cause") if isinstance(b, dict) else None)
                or (b.get("reason") if isinstance(b, dict) else None)
                or f"repeated {cls}"
            )
            emit(
                "duty/finding",
                {
                    "check": "element-action-limit",
                    "subject": target_element,
                    "evidence": {
                        "class": cls,
                        "limit_per_element": element_limit,
                        "cause": limit_cause,
                    },
                },
            )
            if element_limit_hit is not None:
                element_limit_hit.add(element_key)
            ask(
                f"{target_element}: per-element limit of {element_limit} {cls} actions "
                f"reached (cause: {limit_cause}); what should be done?"
            )
        return "element-limit"
    if (
        ceiling is not None
        and applied_counts is not None
        and applied_counts.get(cls, 0) >= ceiling
    ):
        if ceiling_hit is None or cls not in ceiling_hit:
            emit(
                "duty/finding",
                {
                    "check": "action-ceiling",
                    "subject": cls,
                    "evidence": {"ceiling_per_hour": ceiling},
                },
            )
            if ceiling_hit is not None:
                ceiling_hit.add(cls)
            ask(
                f"{cls}: hourly ceiling of {ceiling} applied duty actions reached; "
                "raise duty.action_ceiling_per_hour or leave the class paused?"
            )
        return "ceiling"
    try:
        do()
        a = deepcopy(after())
    except Exception as exc:
        emit(
            "duty/action-failed",
            {
                "action_id": action_id,
                "class": cls,
                "subject": subject,
                "before": b,
                "error": str(exc),
            },
        )
        raise
    had_effect = True if effect_check is None else bool(effect_check(a))
    payload: dict[str, Any] = {
        "action_id": action_id,
        "class": cls,
        "subject": subject,
        "before": b,
        "after": a,
    }
    if element_id is not None:
        payload["element_id"] = element_id
    if effect_check is not None:
        payload["effect"] = had_effect
    emit("duty/action", payload)
    if applied_counts is not None:
        applied_counts[cls] = applied_counts.get(cls, 0) + 1
    if element_counts is not None:
        element_counts[element_key] = element_counts.get(element_key, 0) + 1
    if effect_check is not None:
        if not had_effect:
            if no_effect is not None:
                no_effect[key] = b_norm
            emit(
                "duty/finding",
                {
                    "check": "no-effect-action",
                    "subject": subject,
                    "evidence": {
                        "class": cls,
                        "action_id": action_id,
                        "reason": "no-task-or-plan-after-action",
                    },
                },
            )
            return "no-effect"
        if no_effect is not None:
            if normalize_no_effect_state(a) == b_norm:
                no_effect[key] = b_norm
                emit(
                    "duty/finding",
                    {
                        "check": "no-effect-action",
                        "subject": subject,
                        "evidence": {"class": cls, "action_id": action_id},
                    },
                )
                return "no-effect"
            no_effect.pop(key, None)
    elif no_effect is not None:
        if normalize_no_effect_state(a) == b_norm:
            no_effect[key] = b_norm
            emit(
                "duty/finding",
                {
                    "check": "no-effect-action",
                    "subject": subject,
                    "evidence": {"class": cls, "action_id": action_id},
                },
            )
        else:
            no_effect.pop(key, None)
    return "applied"


@implements("COM-2882")
def apply_stall_remedy(
    cls: str,
    subject: str,
    *,
    before: Callable[[], Any],
    do: Callable[[], Any],
    after: Callable[[], Any],
    emit: Emit,
    ask: Callable[[str], None],
    kind: str | None = None,
    cost_usd: float = 0.0,
    owner_enabled: bool = False,
    agreements: Sequence[bool] = (),
    open_proposals: set[str] | None = None,
    no_effect: dict[str, Any] | None = None,
    applied_counts: dict[str, int] | None = None,
    ceiling: int | None = None,
    ceiling_hit: set[str] | None = None,
    element_id: str | None = None,
    element_counts: dict[str, int] | None = None,
    element_limit: int | None = None,
    element_limit_hit: set[str] | None = None,
    cause: str | None = None,
) -> str:
    """Execute one of the five named pipeline stall remedies through apply_duty_action."""
    if cls not in STALL_REMEDY_CLASSES:
        raise ValueError(f"unknown stall remedy class: {cls}")

    def _stall_effect(after_state: Any) -> bool:
        if not has_task_or_plan_effect(after_state):
            return False
        if cls == "requeue-promotion-cut-verify" and isinstance(after_state, dict):
            if after_state.get("counted_as_failure"):
                return False
        return True

    return apply_duty_action(
        cls,
        subject,
        kind=kind or cls,
        cost_usd=cost_usd,
        owner_enabled=owner_enabled,
        agreements=agreements,
        before=before,
        do=do,
        after=after,
        emit=emit,
        ask=ask,
        open_proposals=open_proposals,
        no_effect=no_effect,
        applied_counts=applied_counts,
        ceiling=ceiling,
        ceiling_hit=ceiling_hit,
        element_id=element_id,
        element_counts=element_counts,
        element_limit=element_limit,
        element_limit_hit=element_limit_hit,
        effect_check=_stall_effect,
        cause=cause or cls,
    )


@implements("COM-1681", "COM-1829")
def publish_duty_report(
    now: float,
    last_report_at: float | None,
    queues: dict[str, dict[str, Any]],
    rows: list[dict[str, Any]],
    findings: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    kpis: dict[str, Any],
    emit: Emit,
    *,
    through_seq: int = 0,
) -> bool:
    """


    Every 30 minutes journals one ``duty/report`` for the Ops feed (queue
    lines, table, findings and actions since the last report) and records
    the KPIs. The report is a log record: no question is stored.
    """
    if last_report_at is not None and now - last_report_at < REPORT_INTERVAL_S:
        return False

    def cell(value: Any) -> str:
        return (
            str(value if value is not None else "")
            .replace("|", "\\|")
            .replace("\r", " ")
            .replace("\n", " ")
        )

    lines = [
        f"{cell(q)}: in work {v.get('in_work', 0)}, waiting {v.get('waiting', 0)}"
        for q, v in queues.items()
    ]
    table = [
        "| number | priority | source | subtask | summary |",
        "|---|---|---|---|---|",
    ]
    table += [
        "| "
        + " | ".join(
            cell(r.get(k))
            for k in ("number", "priority", "source", "subtask", "summary")
        )
        + " |"
        for r in rows
    ]
    body = "\n".join(
        [
            *lines,
            "",
            *table,
            "",
            "Findings: "
            + ("; ".join(f"{f['check']} {f['subject']}" for f in findings) or "none"),
            "Actions: "
            + (
                "; ".join(
                    f"{a['class']} {a['subject']} ({a.get('outcome', 'applied')})"
                    for a in actions
                )
                or "none"
            ),
        ]
    )
    values = {
        k: kpis.get(k)
        for k in (
            "fault_to_detection_s",
            "actions_per_day",
            "false_actions",
            "escalations_per_day",
            "unappliable_share",
            "operator_compensating_actions",
        )
    }
    emit("duty/kpi", values)
    emit(
        "duty/report",
        {
            "at": now,
            "since": last_report_at,
            "through_seq": through_seq,
            "body": body,
            "kpis": values,
        },
    )
    return True
