"""COM-2038: once an hour the Ops tick validates the model and journals the result.

One ``validation/continuous`` record holds the validation errors and warnings, the
model-quality metric values with their breaches (COM-2009) and the time of the run.
The tick starts it with no user action; the dashboard reads the record from the journal.







"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import multiprocessing
import re
import time
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from src.code_index.markers import (
    code_file_types,
    resolve_code_roots,
    resolve_marker_symbol,
    scan_markers,
)
from src.journal.reader import JournalReader
from src.link_drift import _walk_pruned
from src.mcp.invariants import evaluate_invariants
from src.storage.models import ElementStatus
from src.tracing import emit_op_event, implements, implements_module

implements_module(
    "COM-2038",
    "COM-2038.run_continuous_validation",
    "COM-2039",
    "COM-2041",
    "COM-2123",
    "COM-2153",
)


CONTINUOUS_VALIDATION_KIND = "validation/continuous"
RUN_EVERY = timedelta(hours=1)
CHILD_TIMEOUT_FACTOR = 3.0
CHILD_TIMEOUT_HISTORY = 10
FINDING_KIND = "validation_finding"
FLOOD_KIND = "validation_flood"
ANALYST_ROLE = "analysis-coordinator"
_ELEMENT_ID = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z]+)*-\d+\b")
_MARKER_LINE = re.compile(r"@implements[^\n]*")
_DEFINITION = re.compile(r"\b(?:def|class|function)\s+\w+")
_IDENTIFIER = re.compile(r"\w+")
_TEST_DIRS = frozenset({"tests", "test", "__tests__", "e2e"})


def _is_test_file(path: Path) -> bool:
    return (
        bool(_TEST_DIRS & set(path.parts))
        or path.stem.startswith("test_")
        or path.stem.endswith(("_test", ".test", ".spec"))
    )


@implements("COM-2360")
def _used_identifiers(text: str, path: Path) -> set[str]:
    """Read Python references without counting imports, comments or docstrings as callers."""
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return set()
        aliases = {
            alias.asname: alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.asname
        }
        return {
            aliases.get(node.id, node.id)
            for node in ast.walk(tree)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        } | {
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
        }
    used = _DEFINITION.sub("", _MARKER_LINE.sub("", text))
    return set(_IDENTIFIER.findall(used))


@implements("COM-2123", "COM-2123.report_uncalled_operation", "COM-2360")
def report_uncalled_operation(
    project_path: str | Path,
    *,
    element_ids: Collection[str] | None = None,
    outside_module: bool = True,
) -> list[dict[str, Any]]:
    """One finding per function of a confirmed element none of whose implementing functions is called.

    A function counts as called when its name is used in a code file other than its own
    module and outside tests. An element with any called implementing function is fine.
    ``element_ids`` restricts the scan to the supplied elements; setting
    ``outside_module=False`` also counts callers in the implementing module.




    """
    from src.storage.filesystem import shared_storage

    root = Path(project_path)
    confirmed = (
        set(element_ids)
        if element_ids is not None
        else {
            s.id
            for s in shared_storage(root).list_all()
            if s.status == ElementStatus.CONFIRMED
        }
    )
    if not confirmed:
        return []
    types = code_file_types(root)
    defined: dict[
        str, dict[str, set[Path]]
    ] = {}  # element -> function -> defining modules
    tokens: dict[Path, set[str]] = {}
    for code_root in resolve_code_roots(root):
        for path in _walk_pruned(code_root, root):
            if path.suffix not in types or _is_test_file(path.relative_to(code_root)):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for marker in scan_markers(text, str(path)):
                element = marker.element_id.split(".")[0]
                symbol = (
                    resolve_marker_symbol(text, marker.line)
                    if marker.form != "jsx"
                    else None
                )
                if element in confirmed and symbol and not symbol.startswith("__"):
                    defined.setdefault(element, {}).setdefault(symbol, set()).add(path)
            tokens[path] = _used_identifiers(text, path)
    findings: list[dict[str, Any]] = []
    for element, functions in sorted(defined.items()):
        uncalled = [
            name
            for name, modules in sorted(functions.items())
            if not any(
                name in used
                for path, used in tokens.items()
                if not outside_module or path not in modules
            )
        ]
        if len(uncalled) == len(functions):
            findings.extend({"element": element, "function": name} for name in uncalled)
    return findings


_LIVE_READ = re.compile(
    r"events\.db|(?:localhost|127\.0\.0\.1|0\.0\.0\.0):\d+|\bcurl\b[^|;&]*https?://"
)


@implements("COM-2392.check_post_promotion_mark")
def reads_live_state(command: str | None) -> bool:
    """True when ``command`` reads runtime/events.db or calls the running server."""
    return bool(command and _LIVE_READ.search(command))


@implements("COM-2392.check_post_promotion_mark")
def report_unmarked_post_promotion(project_path: str | Path) -> list[dict[str, str]]:
    """One finding per criterion in the model that reads runtime/events.db or calls
    the running server and is not marked ``post_promotion``, naming element and criterion.


    """
    from src.storage.filesystem import shared_storage

    findings: list[dict[str, str]] = []
    for element in shared_storage(Path(project_path)).list_all():
        for criterion in (element.attributes or {}).get("acceptance") or []:
            if (
                isinstance(criterion, dict)
                and reads_live_state(criterion.get("command"))
                and criterion.get("post_promotion") is not True
            ):
                findings.append(
                    {"element": element.id, "criterion": str(criterion.get("id") or "")}
                )
    return findings


def _finding_text(finding: Any) -> str:
    return (
        finding if isinstance(finding, str) else str(finding.get("message") or finding)
    )


def _finding_question(text: str, elements: list[str]) -> str:
    return (
        f"{ANALYST_ROLE}: {text}. Elements concerned: {', '.join(elements) or 'none named'}. "
        "Which bounded change to the model removes it?"
    )


def _rule_of(error: Any) -> str:
    """The validation rule of an error: its own ``rule``, else its message without element ids."""
    if isinstance(error, dict) and error.get("rule"):
        return str(error["rule"])
    return _ELEMENT_ID.sub("<element>", _finding_text(error)).strip()


def _rule_key(rule: str) -> str:
    return "error:" + hashlib.sha256(rule.encode()).hexdigest()[:16]


_LEGACY_PREFIX = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z]+)*-\d+(?:\.\w+)?: ")


def _legacy_rule(question: Any) -> str | None:
    """The rule of a per-finding error question raised before grouping; None for other keys."""
    key = str((question.context or {}).get("finding_key") or "")
    if not key.startswith("error:") or "validation error: " not in question.question:
        return None
    text = question.question.split("validation error: ", 1)[-1]
    text = text.split(". Elements concerned:", 1)[0]
    return _ELEMENT_ID.sub("<element>", _LEGACY_PREFIX.sub("", text)).strip()


def _flood_limit(project_path: str | Path) -> int:
    from src.config.layered_settings import load_settings

    value = load_settings(project_path).get_dict("validation").get("flood_limit")
    return value if isinstance(value, int) and value > 0 else 50


@implements("COM-2165", "COM-2165.summarize_validation_flood")
def summarize_validation_flood(
    questions: Any, count: int, limit: int, rules: list[str]
) -> str:
    """One owner question naming the rules and the count of a flood of findings."""
    question = questions.ask(
        "validation",
        f"The hourly validation found {count} findings at once (limit {limit}) for: "
        f"{', '.join(rules)}. Nothing more is raised until you answer.",
        ["review the new rules", "raise the limit"],
        audience="owner",
        category="product",
        source="validation-flood",
        context={"kind": FLOOD_KIND, "count": count, "limit": limit, "rules": rules},
        rule="COM-2165",
        boundary="Decide how to handle the flood of validation findings",
    )
    return question.id


@implements(
    "COM-2038.run_continuous_validation",
    "COM-2039",
    "COM-2039.raise_validation_findings",
    "COM-2153",
    "COM-2165",
    note="every error of one rule joins that rule's group.; groups, not single findings",
)
def raise_validation_findings(
    project_path: str | Path,
    errors: list[Any],
    breached: list[str],
    metrics: dict[str, Any],
    uncalled: list[dict[str, Any]] | None = None,
    invariants: list[dict[str, Any]] | None = None,
) -> dict[str, list[str]]:
    """One analysis-team task per validation error and metric breach; close those now gone."""
    from src.agents.questions import QuestionList

    findings: dict[str, tuple[str, list[str]]] = {}

    def add(key: str, text: str, elements: list[str]) -> None:
        old = findings.get(key)
        merged = sorted(set((old[1] if old else []) + elements))
        findings[key] = (old[0] if old else text, merged)

    for error in errors:
        rule = _rule_of(error)
        error_ids = set(_ELEMENT_ID.findall(_finding_text(error)))
        if isinstance(error, dict) and error.get("element_id"):
            error_ids.add(error["element_id"])
        add(_rule_key(rule), f"validation rule: {rule}", sorted(error_ids))
    for metric in breached:
        elements = list((metrics.get(metric) or {}).get("elements") or [])
        add(f"metric:{metric}", f"model-quality metric {metric} is in breach", elements)
    if uncalled:
        add(
            "uncalled",
            "confirmed operations whose functions have no caller outside their own "
            "module and tests",
            [i["element"] for i in uncalled],
        )
    for item in invariants or []:
        add(
            f"invariant:{item['element']}:{item['invariant']}",
            f"invariant {item['invariant']} of {item['element']} is breached "
            f"(predicate {item['predicate']})",
            list(item["offending"]),
        )
    questions = QuestionList(Path(project_path))
    open_all = questions.list_open()
    open_keys: dict[Any, Any] = {}
    folded: list[Any] = []
    for q in open_all:
        ctx = q.context or {}
        if ctx.get("kind") != FINDING_KIND:
            continue
        key = ctx.get("finding_key")
        legacy_rule = _legacy_rule(q)
        if legacy_rule is None or key == _rule_key(legacy_rule):
            open_keys[key] = q
            continue
        # a per-finding question raised before grouping: its elements move into the rule's group
        group = _rule_key(legacy_rule)
        if group in findings:
            add(group, findings[group][0], list(ctx.get("element_ids") or []))
        folded.append(q)
    parked_keys = {
        (q.context or {}).get("finding_key")
        for q in questions._filter(status="parked")
        if (q.context or {}).get("kind") == FINDING_KIND
    }
    for parked_key in parked_keys:  # a parked kind gets no new question (COM-2039)
        findings.pop(cast(str, parked_key), None)
    raised: list[Any] = []
    closed: list[Any] = []
    limit = _flood_limit(project_path)
    count = len(findings)
    flood_open = any((q.context or {}).get("kind") == FLOOD_KIND for q in open_all)
    if count > limit and not flood_open:
        raised.append(
            summarize_validation_flood(
                questions, count, limit, sorted(t for t, _ in findings.values())
            )
        )
        flood_open = True
    # the guard stops only new questions; open groups are still updated and closed
    updates = {}
    for key, (text, elements) in findings.items():
        if key in open_keys:
            q = open_keys[key]
            if (q.context or {}).get("element_ids") != elements:
                updates[q.id] = {
                    "context": {**q.context, "element_ids": elements},
                    "question": _finding_question(text, elements),
                }
            continue
        if flood_open:
            continue
        if key.startswith("metric:") and any(
            (q.context or {}).get("kind") == "model_quality_breach"
            and (q.context or {}).get("metric") == key[len("metric:") :]
            for q in open_all
        ):
            continue  # COM-2011 already has an open question for this metric
        question = questions.ask(
            ANALYST_ROLE,
            _finding_question(text, elements),
            ["investigate the named elements", "propose a bounded model change"],
            audience="team",
            category="technical",
            source=f"validation-finding:{key}",
            context={
                "kind": FINDING_KIND,
                "finding_key": key,
                "element_ids": elements,
                "owner_role": ANALYST_ROLE,
                "routing_tags": [f"role:{ANALYST_ROLE}"],
            },
            rule="COM-2039",
            boundary="Choose a bounded model change for the validation finding",
        )
        raised.append(question.id)
    if updates:
        questions.update_many(updates)
    for old in folded:
        questions.close_obsolete(old.id, "folded into the question of its rule group")
        closed.append(old.id)
    for open_key, open_question in open_keys.items():
        if open_key not in findings:
            questions.close_obsolete(
                open_question.id, "the rule has no findings in the later validation run"
            )
            closed.append(open_question.id)
    return {"raised": raised, "closed": closed}


@implements("COM-2165", "COM-2039")
def take_oldest_group(project_path: str | Path) -> Any | None:
    """The oldest open validation_finding group, the next one the analysis team works."""
    from src.agents.questions import QuestionList

    groups = [
        q
        for q in QuestionList(Path(project_path)).list_open()
        if (q.context or {}).get("kind") == FINDING_KIND
    ]
    return min(groups, key=lambda q: (_ts(q.timestamp), q.id), default=None)


@implements("COM-2165")
def group_age_hours(project_path: str | Path, now: datetime | None = None) -> float:
    """KPI: age in hours of the oldest open validation_finding group (0 when none)."""
    oldest = take_oldest_group(project_path)
    if oldest is None:
        return 0.0
    at = (now or datetime.now(UTC)).astimezone(UTC)
    return (at - _ts(oldest.timestamp)).total_seconds() / 3600


@implements("COM-2165")
def raise_group_age_incident(
    project_path: str | Path, now: datetime | None = None, limit_hours: float = 24
) -> bool:
    """One ``incident/validation-group-aged`` per window when the oldest group is over the limit."""
    age = group_age_hours(project_path, now)
    if age <= limit_hours:
        return False
    at = (now or datetime.now(UTC)).astimezone(UTC)
    since = (at - timedelta(hours=limit_hours)).isoformat()
    if any(
        True
        for _ in JournalReader(project_path).iter_events(
            kinds=["incident/validation-group-aged"], since_ts=since
        )
    ):
        return False
    emit_op_event(
        "incident/validation-group-aged",
        "error",
        "incident/validation-group-aged",
        {"age_hours": round(age, 2), "limit_hours": limit_hours},
        project_path=str(project_path),
        element_id="COM-2165",
        delivery=True,
        operation="incident/validation-group-aged",
        ts=at.isoformat(),
        outcome="error",
    )
    return True


@implements("COM-2041", "COM-2041.report_validation_failure")
def report_validation_failure(
    project_path: str | Path, cause: str, *, at: datetime | None = None
) -> str:
    """One report to the operator naming why a validation could not run; returns its id."""
    from src.agents.questions import QuestionList

    when = (at or datetime.now(UTC)).astimezone(UTC)
    question = QuestionList(Path(project_path)).ask(
        "validation",
        f"Model validation could not run: {cause}",
        ["investigate the failure", "ignore"],
        audience="team",
        category="technical",
        source="validation-failure",
        context={
            "kind": "validation_failure",
            "cause": cause,
            "failed_at": when.isoformat(),
        },
        rule="COM-2041",
        boundary="Decide how to restore model validation",
    )
    return question.id


@implements("COM-2038", "COM-2038.run_continuous_validation")
def default_validate(project_path: str | Path) -> dict[str, Any]:
    """The completed run_validate report on the project, from any thread."""
    from src.agents.tools import run_validate_tool
    from src.config.methodology import load_methodology
    from src.mcp.validation_requests import ValidationRequests
    from src.storage.filesystem import shared_storage

    path = Path(project_path)

    async def completed_report() -> dict[str, Any]:
        result = await run_validate_tool(
            shared_storage(path), load_methodology(path / "methodology.yaml")
        )
        if result.get("state") == "running":
            return await ValidationRequests(path).wait(result["run_id"], timeout=None)
        return result

    call = completed_report()
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(call)
    with ThreadPoolExecutor(max_workers=1) as pool:  # called from inside a running loop
        return pool.submit(asyncio.run, call).result()


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _due(project_path: str | Path, now: datetime) -> bool:
    since = (now - RUN_EVERY).isoformat()
    for event in JournalReader(project_path).iter_events(
        kinds=[CONTINUOUS_VALIDATION_KIND], since_ts=since
    ):
        if now - _ts(event.ts) < RUN_EVERY:
            return False
    return True


@implements(
    "COM-2752",
    "COM-2752.bind_child_to_parent",
    note="``bind_child_to_parent`` -- the child ends with its parent.",
)
def _exit_with_parent(parent_pid: int) -> None:
    """Poll the parent and end this process as soon as it is gone, kill included."""
    import os
    import threading

    def watch() -> None:
        while os.getppid() == parent_pid:
            time.sleep(0.5)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


@implements("COM-2751", "COM-2752")
def _child_main(work: Callable[[], Any], conn: Any, parent_pid: int) -> None:
    """Start the parent watch (COM-2752), then send the result of ``work`` to the parent."""
    _exit_with_parent(parent_pid)
    try:
        conn.send(("ok", work()))
    except BaseException as exc:  # reported to the parent as a cause string
        conn.send(("error", f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


@implements(
    "COM-2038.run_continuous_validation",
    "COM-2754",
    "COM-2754.derive_run_limit",
    note="the run limit is ``CHILD_TIMEOUT_FACTOR`` times the longest",
)
def _child_timeout_s(project_path: str | Path) -> float | None:
    """
    of the last ``CHILD_TIMEOUT_HISTORY`` measured successful runs; None (no limit)
    while nothing has been measured yet."""
    durations = [
        float(e.payload["duration_s"])
        for e in JournalReader(project_path).iter_events(
            kinds=[CONTINUOUS_VALIDATION_KIND]
        )
        if "failed" not in e.payload
        and isinstance(e.payload.get("duration_s"), int | float)
    ][-CHILD_TIMEOUT_HISTORY:]
    return max(durations) * CHILD_TIMEOUT_FACTOR if durations else None


class _ChildError(RuntimeError):
    """Error raised inside the validation child, already formatted as ``Type: message``."""


@implements(
    "COM-2038.run_continuous_validation",
    "COM-2751",
    "COM-2751.spawn_validation_child",
    "COM-2752",
    "COM-2817",
    note="``spawn_validation_child`` -- a fresh interpreter, never a fork,",
)
def _run_in_child(work: Callable[[], Any], timeout_s: float | None = None) -> Any:
    """Run the CPU-heavy ``work`` in a spawned child process and return its result.

    so no server thread lock, listening socket or journal database is inherited;
    ``work`` must therefore be picklable.

    The server's interpreter only waits on a pipe (the GIL is released), so a sweep
    of the engine that overlaps the run is not slowed by it. A child that does not
    answer within ``timeout_s`` is stopped and ``TimeoutError`` names the limit.
    """
    import os

    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    child = ctx.Process(
        target=_child_main, args=(work, sender, os.getpid()), daemon=True
    )
    child.start()
    sender.close()
    try:
        if timeout_s is not None and not receiver.poll(timeout_s):
            child.kill()
            child.join()
            raise TimeoutError(
                f"validation child did not answer within {timeout_s:g} s and was stopped"
            )
        status, value = receiver.recv()
    except EOFError:
        child.join()
        raise RuntimeError(
            f"validation child exited with code {child.exitcode}"
        ) from None
    finally:
        receiver.close()
    child.join()
    if status == "error":
        raise _ChildError(value)
    return value


@implements("COM-2742.store_validation_report", "COM-2038.run_continuous_validation")
def store_validation_report(
    project_path: str | Path, payload: Mapping[str, Any], at: datetime
) -> str:
    """Write the full hourly report once under runtime/ and return its project-relative path.


    The journal event and the operation event carry only ``validation_summary`` and this path.
    """
    relative = (
        Path("runtime")
        / "validation_reports"
        / f"{at.strftime('%Y%m%dT%H%M%S%fZ')}.json"
    )
    target = Path(project_path) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return relative.as_posix()


@implements(
    "COM-2038.run_continuous_validation",
    "COM-2742",
    note="the payload of both the journal event and the operation event.",
)
def validation_summary(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Counts, breached metric names and times of a report, plus its ``report`` reference."""
    return {
        "error_count": len(payload["errors"]),
        "warning_count": len(payload["warnings"]),
        "breached": list(payload["breached"])[:50],
        "breached_count": len(payload["breached"]),
        "uncalled_count": len(payload["uncalled"]),
        "unmarked_count": len(payload["unmarked_post_promotion"]),
        "invariant_count": len(payload["invariants"]),
        "invariant_error_count": len(payload["invariant_errors"]),
        "run_at": payload["run_at"],
        "started_at": payload["started_at"],
        "duration_s": payload["duration_s"],
        "report": payload["report"],
    }


class _HeavyWork:
    """The picklable body of one validation run, sent to the spawned child."""

    def __init__(
        self,
        project_path: str | Path,
        metrics: Callable[[], dict[str, Any]],
        validate: Callable[[], dict[str, Any]] | None,
        predicates: Mapping[str, Callable[..., list[str]]] | None,
        now: datetime,
    ) -> None:
        self.project_path = project_path
        self.metrics = metrics
        self.validate = validate
        self.predicates = predicates
        self.now = now

    def __call__(self) -> dict[str, Any]:
        project_path = self.project_path
        return {
            "result": (self.validate or (lambda: default_validate(project_path)))(),
            "quality": self.metrics(),
            "uncalled": report_uncalled_operation(project_path),
            "unmarked": report_unmarked_post_promotion(project_path),
            "invariants": evaluate_invariants(
                project_path, predicates=self.predicates, now=self.now
            ),  # COM-2153
        }


@implements(
    "COM-2038.run_continuous_validation", "COM-2123", "COM-2392", "COM-2165", "COM-2695"
)
def run_continuous_validation(
    project_path: str | Path,
    *,
    metrics: Callable[[], dict[str, Any]],
    validate: Callable[[], dict[str, Any]] | None = None,
    tick_at: datetime | None = None,
    run_id: str | None = None,
    predicates: Mapping[str, Callable[..., list[str]]] | None = None,
) -> dict[str, Any] | None:
    """Journal one validation + metrics record per hour; None when one is not yet due.

    ``metrics`` returns ``{"metrics": ..., "breached": [...]}`` (the COM-2009 values).
    ``predicates`` adds invariant predicates a plugin owns (COM-2153).


    """
    now = (tick_at or datetime.now(UTC)).astimezone(UTC)
    if not _due(project_path, now):
        return None
    from src.mcp.restart import hold_until_startup_recovery

    hold_until_startup_recovery(project_path)
    started_at = datetime.now(UTC)
    began = time.monotonic()

    heavy_work = _HeavyWork(project_path, metrics, validate, predicates, now)
    try:
        done = _run_in_child(heavy_work, _child_timeout_s(project_path))
        result, quality = done["result"], done["quality"]
        uncalled, unmarked = done["uncalled"], done["unmarked"]
        invariants = done["invariants"]
    except Exception as exc:  # recorded with its time like a result, and reported
        cause = (
            str(exc) if isinstance(exc, _ChildError) else f"{type(exc).__name__}: {exc}"
        )
        payload: dict[str, Any] = {
            "failed": cause,
            "run_at": now.isoformat(),
            "started_at": started_at.isoformat(),
            "duration_s": round(time.monotonic() - began, 3),
        }
        emit_op_event(
            CONTINUOUS_VALIDATION_KIND,
            "error",
            CONTINUOUS_VALIDATION_KIND,
            payload,
            project_path=project_path,
            run_id=run_id,
            element_id="COM-2041",
            delivery=True,
            operation="report_validation_failure",
            ts=now.isoformat(),
            outcome="error",
        )
        report_validation_failure(project_path, cause, at=now)
        return payload
    payload = {
        "errors": list(result.get("errors") or []),
        "warnings": list(result.get("warnings") or []),
        "metrics": quality["metrics"],
        "breached": list(quality["breached"]),
        "uncalled": uncalled,
        "unmarked_post_promotion": unmarked,
        "invariants": invariants["findings"],
        "invariant_errors": invariants["errors"],
        "run_at": now.isoformat(),
        "started_at": started_at.isoformat(),
        "duration_s": round(time.monotonic() - began, 3),
    }
    payload["report"] = store_validation_report(project_path, payload, now)
    emit_op_event(
        CONTINUOUS_VALIDATION_KIND,
        "warn"
        if payload["errors"]
        or payload["breached"]
        or payload["invariants"]
        or payload["invariant_errors"]
        else "info",
        CONTINUOUS_VALIDATION_KIND,
        validation_summary(payload),
        project_path=project_path,
        run_id=run_id,
        element_id="COM-2038",
        delivery=True,
        operation="run_continuous_validation",
        ts=now.isoformat(),
    )
    raise_validation_findings(
        project_path,
        payload["errors"],
        payload["breached"],
        payload["metrics"],
        uncalled,
        payload["invariants"],
    )
    raise_group_age_incident(project_path, now)
    for item in payload[
        "invariant_errors"
    ]:  # never satisfied: reported as a validation failure
        report_validation_failure(
            project_path,
            f"invariant {item['invariant']} of {item['element']} cannot be evaluated: {item['cause']}",
            at=now,
        )
    return payload
