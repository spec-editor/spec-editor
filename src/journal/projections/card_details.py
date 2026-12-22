"""Small card facts not held by the delivery/task/version projections.

Folded once by the journal pipeline, never reconstructed by a card request.

"""

from typing import Any

from src.journal.models import JournalEvent
from src.tracing import implements_module

implements_module("COM-515")


class CardDetailsProjection:
    key = "card_details"

    def initial(self) -> dict[str, Any]:
        return {
            "version": 1,
            "elements": {},
            "plans": {},
            "attempt_ts": {},
            "last_seq": 0,
        }

    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        payload = event.payload
        from src.task_data.task_collector import record_from_event

        record = record_from_event(event)
        if record is not None:
            state["attempt_ts"].setdefault(record.task_id, {})[str(record.attempt)] = (
                event.ts
            )
        if event.kind == "plan/applied" and payload.get("plan_id"):
            tasks = [
                t
                for t in payload.get("tasks") or []
                if isinstance(t, dict) and t.get("id")
            ]
            fixed = [
                str(t.get("ac_ref") or "")
                for t in tasks
                if str(t["id"]).startswith("FIX-")
            ]
            state["plans"][payload["plan_id"]] = {
                str(t["id"]): {
                    "goal": (str(t.get("goal") or "").strip().splitlines() or [""])[0],
                    "fix_rounds": 0
                    if str(t["id"]).startswith("FIX-")
                    else sum(
                        bool(ref)
                        and ref
                        in {
                            *(str(a) for a in t.get("acceptance") or []),
                            str(t.get("ac_ref") or ""),
                        }
                        for ref in fixed
                    ),
                }
                for t in tasks
            }
        if event.kind in ("task/verify", "evaluation/run", "gate/decision"):
            for element_id in event.elements:
                entry = state["elements"].setdefault(element_id, {})
                entry["verify"] = {
                    "ts": event.ts,
                    "run_id": event.run_id,
                    "verdict": payload.get("verdict")
                    or payload.get("result")
                    or payload.get("decision"),
                    "failed_ac": payload.get("failed_ac") or [],
                    "acceptance_results": payload.get("acceptance_results") or [],
                }
        state["last_seq"] = event.seq
        return state
