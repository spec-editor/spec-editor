"""SRE on duty: triage of the incident batch (SRC-129).

The ``sre`` role reads incidents only (never raw logs), makes exactly one LLM
call per batch on the cheapest tier with low effort, and has read-only model
tools. Its verdicts are validated, applied, and suspicions / high severity are
escalated as one inbox question per incident.


"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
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


_STACK_FRAME_RE = re.compile(
    r'File\s+"(?P<file>[^"]+)",\s+line\s+(?P<line>\d+)\s+in\s+(?P<func>\S+)'
)
_WAIT_MARKERS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("sleep", "time.sleep", "asyncio.sleep"), "sleep", "blocking_sleep"),
    (
        ("lock", "acquire", "rlock", "mutex", "condition.wait"),
        "lock",
        "lock_contention",
    ),
    (
        ("file walk", "file_walk", "os.walk", "scandir", "rglob", "glob"),
        "file walk",
        "file_walk",
    ),
    (("journal", "sqlite", "events.db", "projection"), "journal read", "journal_read"),
    (("slow_mcp", "mcp"), "mcp", "slow_mcp_call"),
    (("kpi_breach", "kpi"), "kpi", "kpi_breach"),
)
_PROJECT_PATH_MARKERS = ("/src/", "/plugins/", "src/", "plugins/")


def _normalize_call_chain(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"\s*->\s*|\n", raw)
        return [p.strip() for p in parts if p.strip()]
    out: list[str] = []
    if isinstance(raw, Sequence):
        for item in raw:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                file_path = str(item.get("file") or item.get("path") or "").strip()
                line = item.get("line")
                func = str(
                    item.get("func") or item.get("function") or item.get("name") or ""
                ).strip()
                if file_path and line and func:
                    out.append(f"{file_path}:{line}:{func}")
                elif file_path and func:
                    out.append(f"{file_path}:{func}")
                elif func:
                    out.append(func)
    return out


_PROFILER_FRAMES = frozenset(
    {"dump_all_thread_stacks", "sample_threads", "sample_loop_stacks"}
)
_THREAD_HEADER_RE = re.compile(r"(?m)^(?:Current thread|Thread)\s+0x[0-9a-fA-F]+.*$")


def _extract_frames_from_stack_samples(
    samples: Any, *, rule_hint: str = ""
) -> tuple[list[str], str]:
    """Extract project frames above the wait and infer waited-on resource from stack dumps."""
    if not samples:
        return [], ""
    texts: list[str] = []
    if isinstance(samples, str):
        texts.append(samples)
    elif isinstance(samples, Sequence):
        for sample in samples:
            if isinstance(sample, str):
                texts.append(sample)
            elif isinstance(sample, dict):
                for key in ("stack", "traceback", "text"):
                    val = sample.get(key)
                    if isinstance(val, str):
                        texts.append(val)

    # Split multi-thread dumps into per-thread blocks and prefer the block
    # matching rule_hint (if any) while skipping the sampler's own thread.
    blocks: list[str] = []
    for text in texts:
        splits = _THREAD_HEADER_RE.split(text)
        candidates = [s for s in splits if _STACK_FRAME_RE.search(s)]
        if not candidates:
            candidates = [text]
        if rule_hint:
            matched = [c for c in candidates if rule_hint in c]
            if matched:
                blocks.extend(matched)
                continue
        non_profiler = [
            c for c in candidates if not any(pf in c for pf in _PROFILER_FRAMES)
        ]
        blocks.extend(non_profiler or candidates)

    project_frames: list[str] = []
    fallback_frames: list[str] = []
    waited_on = ""
    for text in blocks:
        low = text.lower()
        if not waited_on:
            for keywords, resource, _ in _WAIT_MARKERS:
                if any(kw in low for kw in keywords):
                    waited_on = resource
                    break
        for m in _STACK_FRAME_RE.finditer(text):
            fpath = m.group("file").replace("\\", "/")
            line = m.group("line")
            func = m.group("func")
            if func in _PROFILER_FRAMES or fpath.endswith("/src/profiling.py"):
                continue
            if func in {"<module>", "run", "_bootstrap", "_bootstrap_inner"}:
                continue
            rel = fpath
            for prefix in ("plugins/", "src/"):
                idx = fpath.find(prefix)
                if idx != -1:
                    rel = fpath[idx:]
                    break
            if any(marker in fpath for marker in _PROJECT_PATH_MARKERS) and (
                "/tests/" not in fpath or (rule_hint and rule_hint in func)
            ):
                frame = f"{rel}:{line}:{func}"
                if frame not in project_frames:
                    project_frames.append(frame)
            elif (
                "lib/python" not in fpath
                and "site-packages" not in fpath
                and not fpath.startswith("<")
            ):
                frame = f"{rel if rel != fpath else Path(fpath).name}:{line}:{func}"
                if frame not in fallback_frames:
                    fallback_frames.append(frame)
    return (project_frames or fallback_frames), waited_on


def _collect_evidence_refs(evidence: dict[str, Any]) -> list[str]:
    """Format run-evidence references using SRC-1929 citation syntax."""
    refs: list[str] = []

    def _add(ref: str) -> None:
        cleaned = ref.strip()
        if cleaned and cleaned not in refs:
            refs.append(cleaned)

    def _iter_vals(val: Any) -> list[Any]:
        if val is None:
            return []
        if isinstance(val, (list, tuple, set)):
            return list(val)
        return [val]

    for key in ("evidence_refs", "references"):
        for item in _iter_vals(evidence.get(key)):
            if isinstance(item, str):
                _add(item)
            elif isinstance(item, dict):
                kind = str(item.get("kind") or "").lower()
                val = item.get("value")
                if kind == "journal_seq" and val is not None:
                    _add(f"journal seq {val}")
                elif kind == "op_event_seq" and val is not None:
                    _add(f"op_event seq {val}")
                elif kind in {"span_id", "signature", "profile_id"} and val:
                    _add(f"{kind}={val}")

    for key in ("journal_seq", "journal_seqs", "event_seq", "event_seqs"):
        for val in _iter_vals(evidence.get(key)):
            if val is not None and str(val).strip():
                _add(f"journal seq {val}")

    for key in ("op_event_seq", "op_event_seqs"):
        for val in _iter_vals(evidence.get(key)):
            if val is not None and str(val).strip():
                _add(f"op_event seq {val}")

    for key in ("span_id", "span_ids"):
        for val in _iter_vals(evidence.get(key)):
            if val is not None and str(val).strip():
                _add(f"span_id={val}")

    for key in ("signature", "signatures"):
        for val in _iter_vals(evidence.get(key)):
            if val is not None and str(val).strip():
                _add(f"signature={val}")

    for key in ("profile_id", "profile_ids"):
        for val in _iter_vals(evidence.get(key)):
            if val is not None and str(val).strip():
                _add(f"profile_id={val}")

    profile = evidence.get("profile")
    if isinstance(profile, dict) and profile.get("id"):
        _add(f"profile_id={profile['id']}")
    elif isinstance(profile, str) and profile.strip():
        _add(f"profile_id={profile.strip()}")

    for rec in _iter_vals(evidence.get("trace_records")):
        if isinstance(rec, dict):
            if rec.get("span_id"):
                _add(f"span_id={rec['span_id']}")
            if rec.get("seq") is not None:
                _add(f"op_event seq {rec['seq']}")
            if rec.get("signature"):
                _add(f"signature={rec['signature']}")

    return refs


def _classify_stall_cause(
    waited_on: str,
    call_chain: Sequence[str],
    stack_samples: Any,
    trigger: str,
) -> str:
    haystack = " ".join(
        [
            waited_on,
            trigger,
            *call_chain,
            *(
                [stack_samples]
                if isinstance(stack_samples, str)
                else [str(s) for s in stack_samples]
                if isinstance(stack_samples, Sequence)
                else []
            ),
        ]
    ).lower()
    for keywords, _, cause_category in _WAIT_MARKERS:
        if any(kw in haystack for kw in keywords):
            return cause_category
    return "engine_stall"


def _infer_rule_name(explicit_rule: str, frame: str, call_chain: Sequence[str]) -> str:
    if explicit_rule:
        return explicit_rule
    candidate = frame or (call_chain[0] if call_chain else "")
    if ":" in candidate:
        return candidate.rsplit(":", 1)[-1]
    return candidate or "unknown_rule"


@implements("COM-3009", "MOD-011.diagnose_stall_evidence")
def diagnose_stall_evidence(
    evidence: dict[str, Any],
    *,
    storage: Any | None = None,
    project_path: str | Path | None = None,
    call_llm: Callable[[str, Sequence[str]], tuple[str, float]] | None = None,
    budget: SreBudget | None = None,
    estimate_usd: float = 0.01,
    now: str | None = None,
) -> dict[str, Any]:
    """Diagnose stall, slow-MCP or KPI-breach evidence and file/update one finding source.

    Classifies the cause category with explicit SRC-1929 run-evidence citations
    (event seq, span id, signature, profile id). A cause seen in a new call
    chain is filed as a new ``SRC-BUG-*`` source; a repeat with the same call
    chain adds its occurrence to the open source instead of filing a new one.
    """
    ev_sub = evidence.get("evidence")
    pl_sub = evidence.get("payload")
    payload: dict[str, Any] = (
        ev_sub
        if isinstance(ev_sub, dict)
        else (pl_sub if isinstance(pl_sub, dict) else evidence)
    )
    stack_samples = payload.get("stack_samples") or payload.get("stacks")
    explicit_rule = str(payload.get("rule") or "").strip()
    extracted_frames, inferred_wait = _extract_frames_from_stack_samples(
        stack_samples, rule_hint=explicit_rule
    )
    call_chain = _normalize_call_chain(payload.get("call_chain")) or extracted_frames
    explicit_frame = str(payload.get("frame") or "").strip()
    frame = explicit_frame or (call_chain[0] if call_chain else "")
    rule = _infer_rule_name(explicit_rule, frame, call_chain)
    if not frame:
        frame = rule
    if not call_chain:
        call_chain = [frame]

    waited_on = (
        str(
            payload.get("waited_on")
            or payload.get("waited_on_resource")
            or payload.get("resource")
            or ""
        ).strip()
        or inferred_wait
        or "unknown"
    )
    trigger = str(payload.get("trigger") or payload.get("kind") or "").strip()
    evidence_refs = _collect_evidence_refs(payload)
    if payload is not evidence:
        for ref in _collect_evidence_refs(evidence):
            if ref not in evidence_refs:
                evidence_refs.append(ref)

    cause_category = _classify_stall_cause(
        waited_on, call_chain, stack_samples, trigger
    )

    if call_llm is not None and (budget is None or budget.allow(estimate_usd)):
        prompt = (
            "Diagnose this stall/breach evidence. Reply with JSON "
            '{"cause_category","summary","evidence_refs"}.\n'
            + json.dumps(
                {
                    "rule": rule,
                    "frame": frame,
                    "call_chain": call_chain,
                    "waited_on": waited_on,
                    "trigger": trigger,
                    "evidence_refs": evidence_refs,
                }
            )
        )
        reply, cost = call_llm(prompt, SRE_TOOLS)
        if budget is not None:
            budget.record(cost)
        try:
            parsed = json.loads(reply)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            llm_cat = str(
                parsed.get("cause_category") or parsed.get("cause_class") or ""
            ).strip()
            if llm_cat:
                cause_category = llm_cat
            for ref in parsed.get("evidence_refs") or ():
                if (
                    isinstance(ref, str)
                    and ref.strip()
                    and ref.strip() not in evidence_refs
                ):
                    evidence_refs.append(ref.strip())

    call_chain_key = " -> ".join(call_chain)
    occurred_at = (
        now
        or str(payload.get("occurred_at") or payload.get("ts") or "").strip()
        or datetime.now(UTC).isoformat()
    )
    occurrence = {
        "ts": occurred_at,
        "waited_on": waited_on,
        "evidence_refs": list(evidence_refs),
    }

    if storage is None and project_path is not None:
        from src.storage.filesystem import shared_storage

        storage = shared_storage(Path(project_path))

    source_id: str | None = None
    action = "diagnosed"
    occurrence_count = 1

    if storage is not None:
        from src.storage.models import Element, ElementStatus

        closed_statuses = (ElementStatus.CONFIRMED, ElementStatus.DEPRECATED)
        open_source = next(
            (
                s
                for s in storage.list_aspect("sources")
                if isinstance((s.attributes or {}).get("stall_diagnosis"), dict)
                and s.attributes["stall_diagnosis"].get("call_chain_key")
                == call_chain_key
                and s.status not in closed_statuses
            ),
            None,
        )
        refs_text = ", ".join(evidence_refs) if evidence_refs else "none"
        if open_source is None:
            content = "\n".join(
                [
                    f"Rule: {rule}",
                    f"Frame: {frame}",
                    f"Call chain: {call_chain_key}",
                    f"Waited on: {waited_on}",
                    f"Cause category: {cause_category}",
                    f"Evidence: {refs_text}",
                    "Occurrences: 1",
                    f"- [{occurred_at}] {refs_text}",
                ]
            )
            element = Element(
                id="",
                aspect="sources",
                element_type="source",
                title=f"Stall in {rule}: {cause_category} ({frame})",
                content=content,
                tags=["trace-till-debug", "sre", "stall"],
                attributes={
                    "stall_diagnosis": {
                        "call_chain_key": call_chain_key,
                        "rule": rule,
                        "frame": frame,
                        "call_chain": list(call_chain),
                        "waited_on": waited_on,
                        "cause_category": cause_category,
                        "cause_class": cause_category,
                        "evidence_refs": list(evidence_refs),
                        "occurrences": [occurrence],
                        "occurrence_count": 1,
                    }
                },
            )
            written = storage.write_element(
                element,
                actor=f"agent:{SRE_ROLE}",
                intent="create",
                id_prefix="SRC-BUG",
                dedupe_by_title=False,
            )
            source_id = written.element_id
            action = "created"
            occurrence_count = 1
        else:
            existing = storage.read_element(open_source.id)
            diag = dict(existing.attributes.get("stall_diagnosis") or {})
            existing_occurrences = list(diag.get("occurrences") or [])
            existing_occurrences.append(occurrence)
            occurrence_count = len(existing_occurrences)
            merged_refs = list(diag.get("evidence_refs") or [])
            for ref in evidence_refs:
                if ref not in merged_refs:
                    merged_refs.append(ref)
            diag["occurrences"] = existing_occurrences
            diag["occurrence_count"] = occurrence_count
            diag["evidence_refs"] = merged_refs
            existing.attributes["stall_diagnosis"] = diag
            updated_content = re.sub(
                r"^Occurrences:\s*\d+",
                f"Occurrences: {occurrence_count}",
                existing.content or "",
                count=1,
                flags=re.MULTILINE,
            )
            existing.content = f"{updated_content}\n- [{occurred_at}] {refs_text}"
            storage.write_element(
                existing,
                actor=f"agent:{SRE_ROLE}",
                intent="update",
            )
            source_id = existing.id
            action = "updated"

    return {
        "action": action,
        "source_id": source_id,
        "rule": rule,
        "frame": frame,
        "call_chain": list(call_chain),
        "call_chain_key": call_chain_key,
        "waited_on": waited_on,
        "cause_category": cause_category,
        "cause_class": cause_category,
        "evidence_refs": list(evidence_refs),
        "occurrences": occurrence_count,
    }
