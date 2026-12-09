"""SRE on duty: triage of the incident batch (SRC-129).

The ``sre`` role reads incidents only (never raw logs), makes exactly one LLM
call per batch on the cheapest tier with low effort, and has read-only model
tools. Its verdicts are validated, applied, and suspicions / high severity are
escalated as one inbox question per incident.


"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-959")


SRE_ROLE = "sre"
DEFAULT_HOURLY_BUDGET_USD = 0.20
DEFAULT_BATCH_INTERVAL_MIN = 10
#: The only model tools the role may use — none of them writes.
SRE_TOOLS = (
    "read_element",
    "search_elements",
    "list_all_elements",
    "find_related",
    "list_aspect",
    "journal_query",
)
VERDICTS = ("duplicate_of", "known", "new")
_ESCALATE_SEVERITY = ("high", "critical")


@implements("COM-959")
class SreBudget:
    """Hard per-hour spend cap; ``allow`` is False when the next call would exceed it."""

    def __init__(self, limit_usd: float = DEFAULT_HOURLY_BUDGET_USD, clock=time.time):
        self.limit = limit_usd
        self._clock = clock
        self._spent: list[tuple[float, float]] = []

    def spent(self) -> float:
        cutoff = self._clock() - 3600
        self._spent = [(t, c) for t, c in self._spent if t > cutoff]
        return sum(c for _, c in self._spent)

    def allow(self, estimate_usd: float) -> bool:
        return self.spent() + estimate_usd <= self.limit

    def record(self, cost_usd: float) -> None:
        self._spent.append((self._clock(), cost_usd))


@implements("COM-961")
def collect_sre_batch(
    incidents: Sequence[dict[str, Any]],
    since: float,
    match_sources: Callable[[dict[str, Any]], list[str]],
) -> list[dict[str, Any]]:
    """Open incidents created/updated after ``since``, with pre-matched sources.

    Incidents only: records without a signature are never batched.


    """
    batch = []
    for inc in incidents:
        if inc.get("status", "open") != "open" or not inc.get("signature"):
            continue
        if float(inc.get("updated_at", inc.get("created_at", 0)) or 0) <= since:
            continue
        batch.append(
            {
                "signature": inc["signature"],
                "count": inc.get("count", 1),
                "trend": inc.get("trend", ""),
                "samples": list(inc.get("samples", []))[:3],
                "component": inc.get("component", ""),
                "similar_sources": match_sources(inc),
            }
        )
    return batch


@implements("COM-962")
def validate_verdicts(
    raw: str, batch: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Parse and validate the one-call reply; invalid entries are dropped."""
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    known = {i["signature"]: i for i in batch}
    out = []
    for v in data if isinstance(data, list) else []:
        if not isinstance(v, dict) or v.get("signature") not in known:
            continue
        verdict = v.get("verdict")
        if verdict not in VERDICTS:
            continue
        target = str(v.get("target") or "")
        if verdict != "new" and not target:
            continue
        out.append(
            {
                "signature": v["signature"],
                "verdict": verdict,
                "target": target,
                "summary": str(v.get("summary") or ""),
                "severity": str(v.get("severity") or "low").lower(),
                "suspicion": bool(v.get("suspicion")),
            }
        )
    return out


@implements("COM-962")
def apply_sre_verdict(
    verdict: dict[str, Any],
    incident: dict[str, Any],
    *,
    link_and_close: Callable[[str, str], None],
    add_observation: Callable[[str, dict[str, Any]], None],
    file_bug: Callable[[str, str], str],
) -> None:
    """Apply one validated verdict through the injected effect functions.

    duplicate_of → link to the source and close; known → observation on the
    element; new → one SRC-BUG via incident intake (summary = title, samples =
    content).


    """
    kind, sig = verdict["verdict"], verdict["signature"]
    if kind == "duplicate_of":
        link_and_close(sig, verdict["target"])
    elif kind == "known":
        add_observation(verdict["target"], incident)
    else:
        file_bug(verdict["summary"], "\n".join(incident.get("samples", [])))


SRE_OPTIONS = ["file source", "known", "ignore"]


@implements("COM-963")
def escalate(
    verdicts: Sequence[dict[str, Any]],
    questions: Any,
    batch: Sequence[dict[str, Any]] = (),
) -> int:
    """One inbox question per incident for suspicions and high severity.

    ``questions`` is a :class:`~src.agents.questions.QuestionList`. The
    question is keyed by the incident signature (``source="sre:<signature>"``):
    a repeat while the question is still open rewrites it in place with the
    fresh summary and evidence instead of adding a second one. Escalation
    never changes a status and never files a source.


    """
    samples = {i["signature"]: i.get("samples", []) for i in batch}
    n = 0
    for v in verdicts:
        if not (v["suspicion"] or v["severity"] in _ESCALATE_SEVERITY):
            continue
        sig = v["signature"]
        evidence = "; ".join(samples.get(sig, [])) or sig
        text = (
            f"SRE on duty suspects {v['summary']}; evidence: {evidence}; options: "
            + " / ".join(SRE_OPTIONS)
        )
        context = {"signature": sig, "verdict": v["verdict"], "severity": v["severity"]}
        source = f"sre:{sig}"
        open_q = next((q for q in questions.list_open() if q.source == source), None)
        if open_q is not None:
            questions.refresh_open(
                open_q.id, text, list(SRE_OPTIONS), {**open_q.context, **context}
            )
        else:
            questions.ask(
                SRE_ROLE,
                text,
                list(SRE_OPTIONS),
                context=context,
                source=source,
                audience="owner",
            )
        n += 1
    return n


@implements("COM-959")
def sre_run_batch(
    batch: Sequence[dict[str, Any]],
    *,
    call_llm: Callable[[str, Sequence[str]], tuple[str, float]],
    budget: SreBudget,
    estimate_usd: float = 0.01,
) -> list[dict[str, Any]] | None:
    """One LLM call for the whole batch; ``None`` (no call) when over budget.

    ``call_llm(prompt, tools) -> (reply, cost_usd)`` runs on the cheapest tier
    at low effort with the read-only :data:`SRE_TOOLS`. Incidents stay open
    when paused.


    """
    if not batch or not budget.allow(estimate_usd):
        return None
    prompt = (
        "Triage these incidents. Reply with a JSON list of "
        '{"signature","verdict":"duplicate_of|known|new","target","summary",'
        '"severity","suspicion"}.\n' + json.dumps(list(batch))
    )
    reply, cost = call_llm(prompt, SRE_TOOLS)
    budget.record(cost)
    return validate_verdicts(reply, batch)
