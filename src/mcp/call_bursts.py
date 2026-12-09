"""Measured per-caller tool rates and persistent Ops findings."""

import json
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from statistics import median

from src.tracing import implements, implements_module

implements_module("COM-2405")


class CallBursts:
    """Keep a bounded recent rate history per project, caller and tool."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rates: OrderedDict[tuple, tuple[float, deque]] = OrderedDict()

    @implements("COM-2405")
    def report_call_burst(self, project_path: str, caller: dict, tool: str) -> None:
        """Raise one open finding when a rate exceeds its own measured envelope.

        The envelope is the recent median plus the recent maximum, so it scales
        with the caller's observed traffic; there is no fixed calls/s threshold.
        Persisted questions suppress duplicates even across dispatcher restarts.

        """
        from src.agents.questions import QuestionList
        from src.tracing import emit_op_event

        identity = json.dumps(caller, sort_keys=True)
        key = (project_path, identity, tool)
        now = time.monotonic()
        with self._lock:
            previous, rates = self._rates.get(key, (now, deque(maxlen=32)))
            self._rates[key] = (now, rates)
            self._rates.move_to_end(key)
            while len(self._rates) > 1024:
                self._rates.popitem(last=False)
            if now <= previous:
                return
            rate = 1 / (now - previous)
            threshold = median(rates) + max(rates) if len(rates) >= 4 else None
            rates.append(rate)
            if threshold is None or rate <= threshold:
                return

            questions = QuestionList(Path(project_path))
            finding_key = json.dumps([caller, tool], sort_keys=True)
            if any(
                q.context.get("finding_key") == finding_key
                for q in questions.list_open()
            ):
                return
            evidence = {
                "caller": caller,
                "tool": tool,
                "rate": rate,
                "threshold": threshold,
            }
            question = questions.ask(
                "devops",
                f"Investigate MCP call burst: {tool} from {identity}",
                [
                    "trace the caller's repeated reads",
                    "inspect the caller's screen load",
                ],
                audience="team",
                category="technical",
                source="COM-2405",
                context={
                    "kind": "mcp_call_burst",
                    "finding_key": finding_key,
                    **evidence,
                },
                rule="COM-2405",
                boundary="Diagnose the named caller and tool burst",
            )
            emit_op_event(
                "duty/finding",
                "warning",
                "MCP call burst",
                {
                    "check": "mcp-call-burst",
                    "subject": finding_key,
                    "evidence": evidence,
                    "question_id": question.id,
                },
                element_id="COM-2405",
                operation="report_call_burst",
                project_path=project_path,
                telemetry=True,
                batched=True,
            )
