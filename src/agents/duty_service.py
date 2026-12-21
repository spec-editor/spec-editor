"""Resident duty orchestration; effects belong to the delivery extension."""

import os
import signal
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from src.agents.duty_runtime import (
    ACTION_CLASSES,
    DEFAULT_ACTION_CEILING_PER_HOUR,
    DEFAULT_ACTION_LIMIT_PER_ELEMENT,
    LEARNING_DORMANCY_WINDOW_S,
    STALL_REMEDY_CLASSES,
    TASK_OR_PLAN_EFFECT_CLASSES,
    apply_duty_action,
    apply_stall_remedy,
    check_duplicate_execution_loops,
    check_learning_dormancy,
    has_task_or_plan_effect,
    publish_duty_report,
    run_duty_cycle,
)
from src.agents.questions import QuestionList
from src.extensions import get_extension
from src.extensions.registry import has_extension
from src.journal.projections import ProjectionGetError, get_projection
from src.journal.projections.base import apply
from src.journal.projections.cache import projection_saves_forbidden
from src.journal.projections.duty import DutyProjection, duty_kpis
from src.journal.reader import JournalReader
from src.mcp.kpi import materialize_kpi_values, raise_kpi_breach
from src.tracing import emit_op_event, implements, implements_module

implements_module(
    "COM-1679", "COM-1680", "COM-1681", "COM-2882", "COM-3032", "COM-3167"
)


ACTOR = "agent:operator-on-duty"
DUTY_LIMIT_PAUSE_OPTIONS: tuple[str, ...] = (
    "replan",
    "park",
    "reset limit & retry",
)


@implements("COM-1942", "COM-1679")
def load_duty_projection(project_path: str | Path) -> dict[str, Any]:
    """The stored duty projection, or one rebuilt by a fold when it cannot be restored.

    A duty pass never ends with ProjectionGetError: a failed restore drops
    the stored snapshot and folds the journal from the start.
    Reads fresh journal-folded state without screen-cache staleness.
    """
    try:
        return get_projection(project_path, "duty")
    except ProjectionGetError:
        projection = DutyProjection()
        reader = JournalReader(project_path)
        return apply(projection, reader.iter_events(), projection.initial())


def _stop_duplicate_loop_pid(pid: int, *, grace_s: float = 2.0) -> None:
    """Terminate an orphaned duplicate execution loop, escalating to SIGKILL if it ignores SIGTERM."""
    if pid <= 1 or pid == os.getpid():
        return

    def _send(sig: int) -> None:
        try:
            pgid = os.getpgid(pid)
            if pgid == pid:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    _send(signal.SIGTERM)
    deadline = time.monotonic() + max(0.0, grace_s)
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.1)
    _send(signal.SIGKILL)


@implements("COM-3137")
def _enabled_classes(project: Path) -> dict[str, bool]:
    from src.agents.question_routing_policy import resolve_routing_policy

    path = project / "local.yaml"
    if path.exists():
        config = yaml.safe_load(path.read_text())
        if config is not None and not isinstance(config, dict):
            raise ValueError("duty policy must be a mapping")
    return dict(resolve_routing_policy(project).apply_classes)


def _action_ceiling(project: Path) -> int:
    path = project / "local.yaml"
    config = yaml.safe_load(path.read_text()) if path.exists() else {}
    value = ((config or {}).get("duty") or {}).get(
        "action_ceiling_per_hour", DEFAULT_ACTION_CEILING_PER_HOUR
    )
    if type(value) is not int or value < 1:
        raise ValueError("duty.action_ceiling_per_hour must be a positive integer")
    return value


@implements("COM-1679")
def _action_limit_per_element(project: Path) -> int:
    path = project / "local.yaml"
    config = yaml.safe_load(path.read_text()) if path.exists() else {}
    value = ((config or {}).get("duty") or {}).get(
        "action_limit_per_element", DEFAULT_ACTION_LIMIT_PER_ELEMENT
    )
    if type(value) is not int or value < 1:
        raise ValueError("duty.action_limit_per_element must be a positive integer")
    return value


@implements("COM-3167")
def _learning_enabled(project: Path) -> bool:
    path = project / "local.yaml"
    config = yaml.safe_load(path.read_text()) if path.exists() else {}
    return bool(((config or {}).get("learning") or {}).get("enabled", False))


@implements(
    "COM-1679",
    "COM-1862",
    "COM-2690",
    "COM-1744",
    "COM-1745",
    "COM-3032",
    "COM-3167",
    note="an unanswered team question becomes an operator incident.; no projection is saved during the pass.",
)
@projection_saves_forbidden()
def run_resident_duty_pass(
    project_path: str | Path, *, now: float | None = None
) -> None:
    """One pass, with journal-backed report cadence and per-class decisions."""
    now = time.time() if now is None else now
    project = Path(project_path)
    delivery = get_extension("delivery")
    snapshot = delivery.duty_snapshot(project)
    if snapshot is None:
        return
    state = load_duty_projection(project)
    questions = QuestionList(project)

    def emit(kind: str, payload: dict[str, Any]) -> None:
        emit_op_event(
            kind,
            "info",
            str(kind),
            payload,
            element_id="COM-1679",
            operation="delivery",
            delivery=True,
            project_path=project,
            agent=ACTOR,
            ts=datetime.fromtimestamp(now, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            outcome="ok",
        )

    def _is_limit_pause(text: str) -> bool:
        low = text.lower()
        return ("hourly ceiling" in low and "duty actions" in low) or (
            "per-element limit" in low and "actions reached" in low
        )

    def ask(
        text: str,
        *,
        action: dict[str, Any] | None = None,
        before_state: Any = None,
    ) -> None:
        if text in state["escalated_questions"]:
            return
        if any(
            q.source == "duty" and q.question == text for q in questions.list_open()
        ):
            return
        if _is_limit_pause(text):
            b = before_state if isinstance(before_state, dict) else {}
            act = action or {}
            remedy = str(act.get("class") or "")
            subject = str(act.get("subject") or "")
            element_id = (
                act.get("element_id")
                or b.get("element_id")
                or (subject if subject and not subject.startswith("PLAN-") else None)
            )
            plan_id = (
                act.get("plan_id")
                or b.get("plan_id")
                or (subject if subject.startswith("PLAN-") else None)
            )
            question = questions.ask(
                ACTOR,
                text,
                list(DUTY_LIMIT_PAUSE_OPTIONS),
                audience="team",
                category="technical",
                source="duty",
                context={
                    "kind": "duty_limit_pause",
                    "element_id": element_id,
                    "plan_id": plan_id,
                    "remedy": remedy,
                    "subject": subject,
                },
            )
        else:
            question = questions.ask(
                ACTOR,
                text,
                ["leave unchanged", "handle manually"],
                audience="owner",
                category="technical",
                source="duty",
                context={"kind": "duty_forbidden"},
            )
        emit("duty/escalated", {"question_id": question.id, "question": text})

    run_duty_cycle(now, state["last_cycle_at"], emit)
    if not has_extension("ops"):
        raise_kpi_breach(project, materialize_kpi_values(project))

    questions.escalate_unanswered_team(datetime.fromtimestamp(now, UTC))
    from src.agents.operator_on_duty import raise_blocked_question_incident

    raise_blocked_question_incident(questions, datetime.fromtimestamp(now, UTC))
    dup_loops = snapshot.get("execution_loops") or ()
    if len(dup_loops) >= 2:
        stopped_dups = check_duplicate_execution_loops(
            dup_loops,
            os.getpid(),
            stop=_stop_duplicate_loop_pid,
            ask=ask,
            keep_pid=snapshot.get("registered_loop_pid"),
        )
        if stopped_dups:
            emit(
                "duty/duplicate-loops-stopped",
                {
                    "server_pid": os.getpid(),
                    "stopped_pids": stopped_dups,
                    "loops": list(dup_loops),
                },
            )
    dormancy_finding: dict[str, Any] | None = None
    try:
        learning_enabled = _learning_enabled(project)
    except (ValueError, yaml.YAMLError):
        learning_enabled = False
    if learning_enabled:
        cutoff_iso = (
            datetime.fromtimestamp(now - LEARNING_DORMANCY_WINDOW_S, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        now_iso = (
            datetime.fromtimestamp(now, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        completed_tasks = 0
        rule_injections = 0
        for ev in JournalReader(project).iter_events(
            kinds=["run/end", "learning/rule-injected"],
            since_ts=cutoff_iso,
            until_ts=now_iso,
        ):
            if ev.kind == "learning/rule-injected":
                rule_injections += 1
            elif ev.kind == "run/end" and (ev.agent or "") in ("coding", "tester"):
                completed_tasks += 1
        dormancy_finding = check_learning_dormancy(
            {
                "learning": {
                    "enabled": True,
                    "completed_coding_tester_tasks_24h": completed_tasks,
                    "rule_injections_24h": rule_injections,
                }
            },
            lambda _k, _p: None,
        )
    all_findings = list(snapshot["findings"])
    if dormancy_finding is not None:
        all_findings.append(dormancy_finding)
    current_faults = {f"{f['check']}:{f['subject']}" for f in all_findings}
    for key in state["faults"].keys() - current_faults:
        check, subject = key.split(":", 1)
        emit("duty/fault-resolved", {"check": check, "subject": subject})
    for finding in all_findings:
        if f"{finding['check']}:{finding['subject']}" not in state["faults"]:
            emit("duty/finding", finding)
    if dormancy_finding is not None:
        ev_data = dormancy_finding["evidence"]
        alert_text = (
            f"Learning loop dormant: {ev_data['completed_coding_tester_tasks_24h']} "
            f"coding/tester tasks completed in the last 24h with 0 learning/rule-injected events."
        )
        if not any(
            q.source == "duty" and q.question == alert_text
            for q in questions.list_open()
        ):
            question = questions.ask(
                ACTOR,
                alert_text,
                ["investigate", "pause learning", "acknowledge"],
                audience="team",
                category="technical",
                source="duty",
                context={"kind": "learning_dormancy", "tier": 2, **ev_data},
            )
            emit("duty/escalated", {"question_id": question.id, "question": alert_text})

    try:
        enabled = _enabled_classes(project)
    except (ValueError, yaml.YAMLError) as exc:
        enabled = {}
        emit(
            "delivery/incident",
            {"source": "duty", "summary": f"invalid duty policy: {exc}"},
        )
    try:
        ceiling = _action_ceiling(project)
    except (ValueError, yaml.YAMLError) as exc:
        ceiling = DEFAULT_ACTION_CEILING_PER_HOUR
        emit(
            "delivery/incident",
            {"source": "duty", "summary": f"invalid duty policy: {exc}"},
        )
    try:
        element_limit = _action_limit_per_element(project)
    except (ValueError, yaml.YAMLError) as exc:
        element_limit = DEFAULT_ACTION_LIMIT_PER_ELEMENT
        emit(
            "delivery/incident",
            {"source": "duty", "summary": f"invalid duty policy: {exc}"},
        )
    applied_counts = {
        c: n
        for c, stamps in state["applied_at"].items()
        if (n := sum(1 for t in stamps if t > now - 3600))
    }
    for cls in state["ceiling_hit"].keys() - {
        c for c, n in applied_counts.items() if n >= ceiling
    }:
        emit("duty/fault-resolved", {"check": "action-ceiling", "subject": cls})
    ceiling_hit = set(state["ceiling_hit"]) & {
        c for c, n in applied_counts.items() if n >= ceiling
    }
    element_counts = dict(state["element_applied_counts"])
    element_limit_hit = set(state["element_limit_hit"])
    finding_causes = {
        f["subject"]: f["check"]
        for f in snapshot["findings"]
        if f.get("subject") and f.get("check")
    }
    no_effect = dict(state["no_effect"])
    current_proposals = {f"{a['class']}|{a['subject']}" for a in snapshot["remedies"]}
    open_proposals = set(state["open_proposals"])
    for key in open_proposals - current_proposals:
        emit("duty/proposal-cleared", {"key": key})
    open_proposals.intersection_update(current_proposals)
    for action in snapshot["remedies"]:
        cls, subject = action["class"], action["subject"]
        agreements = [
            d["agreed"] for d in state["decisions"].values() if d["class"] == cls
        ]
        last_before: list[Any] = [None]

        def _before(
            c: str = cls, s: str = subject, slot: list[Any] = last_before
        ) -> Any:
            val = delivery.duty_subject_state(project, c, s)
            slot[0] = val
            return val

        def _ask(
            text: str, a: dict[str, Any] = action, slot: list[Any] = last_before
        ) -> None:
            ask(text, action=a, before_state=slot[0])

        try:
            if cls in STALL_REMEDY_CLASSES:
                apply_stall_remedy(
                    cls,
                    subject,
                    kind=action.get("kind", cls),
                    cost_usd=action.get("cost_usd", 0),
                    owner_enabled=enabled.get(cls) is True,
                    agreements=agreements,
                    before=_before,
                    do=lambda: delivery.execute_duty_remedy(project, cls, subject),
                    after=lambda: delivery.duty_subject_state(project, cls, subject),
                    emit=emit,
                    ask=_ask,
                    open_proposals=open_proposals,
                    no_effect=no_effect,
                    applied_counts=applied_counts,
                    ceiling=ceiling,
                    ceiling_hit=ceiling_hit,
                    element_id=action.get("element_id"),
                    element_counts=element_counts,
                    element_limit=element_limit,
                    element_limit_hit=element_limit_hit,
                    cause=action.get("cause") or finding_causes.get(subject),
                )
            else:
                apply_duty_action(
                    cls,
                    subject,
                    kind=action.get("kind", cls),
                    cost_usd=action.get("cost_usd", 0),
                    owner_enabled=enabled.get(cls) is True,
                    agreements=agreements,
                    before=_before,
                    do=lambda: delivery.execute_duty_remedy(project, cls, subject),
                    after=lambda: delivery.duty_subject_state(project, cls, subject),
                    emit=emit,
                    ask=_ask,
                    open_proposals=open_proposals,
                    no_effect=no_effect,
                    applied_counts=applied_counts,
                    ceiling=ceiling,
                    ceiling_hit=ceiling_hit,
                    element_id=action.get("element_id"),
                    element_counts=element_counts,
                    element_limit=element_limit,
                    element_limit_hit=element_limit_hit,
                    effect_check=(
                        has_task_or_plan_effect
                        if cls in TASK_OR_PLAN_EFFECT_CLASSES
                        else None
                    ),
                    cause=action.get("cause") or finding_causes.get(subject),
                )
        except Exception as exc:
            emit(
                "delivery/incident",
                {
                    "source": "duty",
                    "class": cls,
                    "subject": subject,
                    "summary": str(exc),
                },
            )

    # Read the incremental projection after this pass's events, so the report
    # includes the actions just taken and survives a server restart.
    state = load_duty_projection(project)

    publish_duty_report(
        now,
        state["last_report_at"],
        snapshot["queues"],
        snapshot["rows"],
        state["findings"],
        state["actions"],
        duty_kpis(state, now),
        emit,
        through_seq=state["last_seq"],
    )


def review_duty_action(
    project_path: str | Path, action_id: str, agreed: bool, *, actor: str
) -> None:
    """Record one operator decision against a real proposal/applied action.

    Used when the operator applied a proposal manually, declined it, or
    reviewed an automatic action. Decisions cannot be counted twice.
    """
    if actor not in {"human", "operator", "owner"} or type(agreed) is not bool:
        raise ValueError("duty action reviews require an explicit human decision")
    state = load_duty_projection(project_path)
    if action_id in state["decisions"]:
        raise ValueError("duty action already reviewed")
    action = state["subjects"].get(action_id)
    if action is None:
        raise ValueError("unknown duty action")
    emit_op_event(
        "duty/action-reviewed",
        "info",
        "duty/action-reviewed",
        {
            "action_id": action_id,
            "class": action["class"],
            "agreed": agreed,
            "actor": actor,
        },
        element_id="COM-1679",
        operation="delivery",
        delivery=True,
        project_path=project_path,
        agent=actor,
        outcome="ok",
    )
