"""Incremental duty approvals, report cursor and UTC daily KPIs."""

from datetime import UTC, datetime
from typing import Any

from src.agents.constants import PROJECT_MANAGER
from src.agents.duty_runtime import normalize_no_effect_state
from src.journal.models import JournalEvent
from src.tracing import implements, implements_module

implements_module(
    "COM-1679",
    "COM-1681",
    "COM-1283",
    "COM-1761",
    "COM-3033",
    note="duty/escalated without question text folds, so the projection loads.; initial() carries state version 1 (open_proposals included).",
)


class DutyProjection:
    key = "duty"

    def initial(self) -> dict[str, Any]:
        return {
            # SRC-689 added open_proposals; SRC-2120 added per-day unappliable
            # decision share and operator compensating action counters.
            "version": 4,
            "last_report_at": None,
            "last_cycle_at": None,
            "last_seq": 0,
            "findings": [],
            "actions": [],
            "decisions": {},
            "subjects": {},
            "days": {},
            "faults": {},
            "escalated_questions": {},
            "detection_seconds": [],
            "open_proposals": {},
            "no_effect": {},
            "applied_at": {},
            "ceiling_hit": {},
            "element_applied_counts": {},
            "element_limit_hit": {},
        }

    @implements("COM-2353", "COM-3033")
    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        # The cache watermark advances on every event, or a journal without
        # duty events is refolded from scratch on each read (REQ-216).
        state["last_seq"] = event.seq
        if event.kind == "task/done":
            p = event.payload or {}
            role = str(p.get("role") or "").strip()
            agent = str(event.agent or "").strip()
            payload_agent = str(p.get("agent") or "").strip()
            if PROJECT_MANAGER in (role, agent, payload_agent):
                return state
            task_id = str(p.get("task_id") or "").strip()
            if "::" not in task_id:
                return state
            left, right = task_id.split("::", 1)
            if not left.strip() or not right.strip():
                return state
            plan_id = str(p.get("plan_id") or "").strip() or left.strip()
            ek = f"re-dispatch|{plan_id}"
            state["element_applied_counts"].pop(ek, None)
            state["element_limit_hit"].pop(ek, None)
            state["no_effect"].pop(ek, None)
            return state
        if not event.kind.startswith("duty/") and event.kind != "operator/intervention":
            return state
        p = event.payload or {}
        day = event.ts[:10]
        daily = state["days"].setdefault(
            day,
            {
                "actions": 0,
                "false_actions": 0,
                "escalations": 0,
                "decisions": 0,
                "unappliable": 0,
                "operator_compensating_actions": 0,
            },
        )
        if event.kind == "duty/heartbeat":
            state["last_cycle_at"] = p["at"]
        elif event.kind == "duty/report":
            state["last_report_at"] = p["at"]
            state["findings"] = [
                f for f in state["findings"] if f["seq"] > p["through_seq"]
            ]
            state["actions"] = [
                a for a in state["actions"] if a["seq"] > p["through_seq"]
            ]
            state["detection_seconds"] = [
                d for d in state["detection_seconds"] if d["seq"] > p["through_seq"]
            ]
        elif event.kind == "duty/finding":
            state["findings"].append({**p, "seq": event.seq})
            if p["check"] == "action-ceiling":
                state["ceiling_hit"][p["subject"]] = True
                return state
            if p["check"] == "element-action-limit":
                ek = f"{(p.get('evidence') or {}).get('class', '')}|{p['subject']}"
                state["element_limit_hit"][ek] = True
                return state
            key = f"{p['check']}:{p['subject']}"
            if key not in state["faults"]:
                state["faults"][key] = True
                if p.get("fault_at") is not None:
                    detected = datetime.fromisoformat(
                        event.ts.replace("Z", "+00:00")
                    ).timestamp()
                    state["detection_seconds"].append(
                        {"seq": event.seq, "seconds": max(0, detected - p["fault_at"])}
                    )
        elif event.kind == "duty/fault-resolved":
            state["ceiling_hit"].pop(p["subject"], None)
            if p.get("check") == "element-action-limit":
                ek = f"{p.get('class', '')}|{p['subject']}"
                state["element_limit_hit"].pop(ek, None)
            state["faults"].pop(f"{p['check']}:{p['subject']}", None)
        elif event.kind == "duty/limit-reset":
            elem = str(p.get("element_id") or "").strip()
            cls = str(p.get("class") or p.get("remedy") or "").strip()
            subject = str(p.get("subject") or p.get("plan_id") or "").strip()
            if elem:
                if cls:
                    ek = f"{cls}|{elem}"
                    state["element_applied_counts"].pop(ek, None)
                    state["element_limit_hit"].pop(ek, None)
                    state["no_effect"].pop(ek, None)
                else:
                    suffix = f"|{elem}"
                    for k in [
                        k for k in state["element_applied_counts"] if k.endswith(suffix)
                    ]:
                        state["element_applied_counts"].pop(k, None)
                    for k in [
                        k for k in state["element_limit_hit"] if k.endswith(suffix)
                    ]:
                        state["element_limit_hit"].pop(k, None)
                    for k in [k for k in state["no_effect"] if k.endswith(suffix)]:
                        state["no_effect"].pop(k, None)
            if subject and cls:
                state["no_effect"].pop(f"{cls}|{subject}", None)
            if cls:
                state["ceiling_hit"].pop(cls, None)
                state["applied_at"].pop(cls, None)
            elif not elem:
                state["ceiling_hit"].clear()
                state["applied_at"].clear()
                state["element_applied_counts"].clear()
                state["element_limit_hit"].clear()
            else:
                state["ceiling_hit"].clear()
                state["applied_at"].clear()
            qid = p.get("question_id")
            if qid:
                for q_text in [
                    t
                    for t, existing_id in state["escalated_questions"].items()
                    if existing_id == qid
                ]:
                    state["escalated_questions"].pop(q_text, None)
        elif event.kind == "duty/proposal-cleared":
            state["open_proposals"].pop(p["key"], None)
        elif event.kind in {
            "duty/action",
            "duty/action-proposed",
            "duty/action-failed",
        }:
            state["actions"].append(
                {**p, "seq": event.seq, "outcome": event.kind.removeprefix("duty/")}
            )
            state["subjects"][p["action_id"]] = {
                "class": p["class"],
                "applied": event.kind == "duty/action",
                "day": day,
            }
            if event.kind == "duty/action":
                daily["actions"] += 1
                stamp = datetime.fromisoformat(event.ts.replace("Z", "+00:00"))
                state["applied_at"].setdefault(p["class"], []).append(stamp.timestamp())
                elem = p.get("element_id") or p["subject"]
                ek = f"{p['class']}|{elem}"
                state["element_applied_counts"][ek] = (
                    state["element_applied_counts"].get(ek, 0) + 1
                )
                nk = f"{p['class']}|{p['subject']}"
                if "before" in p:
                    before_norm = normalize_no_effect_state(p["before"])
                    if before_norm == normalize_no_effect_state(p.get("after")):
                        state["no_effect"][nk] = before_norm
                    else:
                        state["no_effect"].pop(nk, None)
                else:
                    state["no_effect"].pop(nk, None)
            if event.kind == "duty/action-proposed":
                state["open_proposals"][f"{p['class']}|{p['subject']}"] = p["action_id"]
        elif event.kind == "duty/escalated":
            daily["escalations"] += 1
            # The round-limit handover (COM-1677) names no question text.
            if "question" in p:
                state["escalated_questions"][p["question"]] = p["question_id"]
            state["actions"].append(
                {
                    "seq": event.seq,
                    "class": "escalate",
                    "subject": p["question_id"],
                    "outcome": "human-escalation",
                }
            )
        elif event.kind == "duty/action-reviewed":
            action_id = p.get("action_id")
            action = state["subjects"].get(action_id)
            # Only one human decision per actual proposal/action, in its class.
            if (
                action
                and action["class"] == p.get("class")
                and p.get("actor") in {"human", "owner", "operator"}
                and type(p.get("agreed")) is bool
                and action_id not in state["decisions"]
            ):
                state["decisions"][action_id] = {
                    "class": p["class"],
                    "agreed": p["agreed"],
                }
                if not p["agreed"] and action["applied"]:
                    state["days"][action["day"]]["false_actions"] += 1
        elif event.kind == "duty/decision":
            daily["decisions"] = daily.get("decisions", 0) + 1
        elif event.kind == "duty/unappliable":
            daily["unappliable"] = daily.get("unappliable", 0) + 1
        elif event.kind in {"duty/missed-case", "operator/intervention"}:
            daily["operator_compensating_actions"] = (
                daily.get("operator_compensating_actions", 0) + 1
            )
        return state


@implements("COM-1946")
def duty_kpis(state: dict[str, Any], now: float) -> dict[str, Any]:
    day = datetime.fromtimestamp(now, UTC).date().isoformat()
    daily = state["days"].get(day, {})
    delays = state["detection_seconds"]
    unappliable = daily.get("unappliable", 0)
    total_decisions = daily.get("actions", 0) + max(
        daily.get("decisions", 0), unappliable
    )
    return {
        "fault_to_detection_s": sum(d["seconds"] for d in delays) / len(delays)
        if delays
        else None,
        "actions_per_day": daily.get("actions", 0),
        "false_actions": daily.get("false_actions", 0),
        "escalations_per_day": daily.get("escalations", 0),
        "unappliable_share": (
            unappliable / total_decisions if total_decisions else None
        ),
        "operator_compensating_actions": daily.get("operator_compensating_actions", 0),
    }
