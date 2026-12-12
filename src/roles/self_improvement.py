"""Self-improvement mechanisms for every LLM role, through one code path.





:func:`enable_mechanisms_for_role` gives any role every mechanism with no
per-role opt-in; a role without a SOUL is reported (COM-2074), never given
one automatically. :func:`check_mechanisms_daily` reads the live journal and
files one ``mechanism/finding`` per silent mechanism of a role that ran that
day. :func:`confirm_by_live_event` moves a mechanism element to ``confirmed``
only when tests pass and its event is in the live journal.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.roles.soul_loader import SoulAccessError, load_soul
from src.tracing import implements, implements_module

implements_module(
    "COM-2206",
    "COM-2207",
    "COM-2208",
    "COM-2748",
    note="a formula calls declared measures only.",
)


#: mechanism -> journal event kind that proves it ran.
MECHANISM_EVENTS: dict[str, str] = {
    "soul": "config/version",  # the SOUL version rides in config/version
    "memory_read": "memory/read",
    "memory_write": "memory/write",
    "config_version": "config/version",
    "outcome_labels": "outcome/labeled",
    "kpi": "kpi/value",
    "experiments": "experiment/assigned",  # eligible alone never confirms
}
MECHANISMS = tuple(MECHANISM_EVENTS)
FINDING_KIND = "mechanism/finding"
DEFAULT_OWNER = "operator"
MECHANISM_ELEMENTS = {
    "COM-101": "soul",
    "COM-2085": "memory_read",
    "COM-2206": "config_version",
    "COM-2369": "outcome_labels",
    "COM-2370": "kpi",
    "COM-2092": "experiments",
    "COM-2372": "experiments",
}
#: elements an experiment/assigned event confirms (COM-2372).
EXPERIMENT_ELEMENTS = ("COM-2372", "COM-2092")


@dataclass(frozen=True)
class RoleMechanisms:
    role: str
    enabled: tuple[str, ...] = MECHANISMS
    soul_missing: bool = False
    reports: list[str] = field(default_factory=list)
    soul_text: str = ""
    memory_text: str = ""
    memory_hits: int = 0

    @implements("COM-2206")
    def prepare_messages(self, messages):
        """Supply this run's frozen SOUL and role memory."""
        from src.providers.base import Message, MessageRole

        messages = list(messages)
        system_text = "\n\n".join(
            (m.get("content") if isinstance(m, dict) else m.content) or ""
            for m in messages
            if (m.get("role") if isinstance(m, dict) else m.role) == "system"
        )
        blocks = [
            text
            for text in (self.soul_text, self.memory_text)
            if text and text not in system_text
        ]
        if blocks:
            messages.insert(
                0, Message(role=MessageRole.SYSTEM, content="\n\n".join(blocks))
            )
        return messages


@dataclass(frozen=True)
class MechanismFinding:
    role: str
    mechanism: str
    owner: str
    day: str


@implements("COM-2206")
def enable_mechanisms_for_role(
    role: str, soul_roots=None, *, project_path=None
) -> RoleMechanisms:
    """Every mechanism is on; report a missing SOUL."""
    soul_text, reports = "", []
    try:
        soul_text = load_soul(role, soul_roots).text
    except SoulAccessError as exc:
        reports = [f"COM-2074: {exc}"]
    memory_text, memory_hits = "", 0
    if project_path is not None:
        import os

        from src.memory import _load_memory_config
        from src.memory.role_memory import RoleMemoryStore

        if (
            os.environ.get("SPEC_EDITOR_MEMORY", "").strip() != "0"
            and _load_memory_config(project_path).get("backend", "file") == "file"
        ):
            snapshot = RoleMemoryStore(project_path).snapshot(role)
            memory_text, memory_hits = snapshot.as_text(), len(snapshot.entries)
    return RoleMechanisms(
        role,
        soul_missing=bool(reports),
        reports=reports,
        soul_text=soul_text,
        memory_text=memory_text,
        memory_hits=memory_hits,
    )


def _day_events(project_path: str | Path, kinds, day: str):
    from src.journal.reader import JournalReader

    return [
        e
        for e in JournalReader(project_path).iter_events(
            kinds=kinds, since_ts=f"{day}T00:00:00", until_ts=f"{day}T23:59:59.999999Z"
        )
        if e.ts.startswith(day)
    ]


def _role_of(event) -> str | None:
    return (
        event.payload.get("role")
        or event.payload.get("owner_role")
        or event.agent
        or event.payload.get("agent")
    )


@implements("COM-2207")
def check_mechanisms_daily(
    project_path: str | Path,
    roles: list[str] | None,
    day: str,
    owners: dict[str, str] | None = None,
) -> list[MechanismFinding]:
    """One finding per active role and silent mechanism."""
    from src.journal.reader import JournalReader
    from src.journal.writer import JournalWriter

    ran = {
        _role_of(e)
        for e in _day_events(project_path, ["run/start", "config/version"], day)
    }
    seen = {
        (_role_of(e), mechanism)
        for e in _day_events(project_path, list(MECHANISM_EVENTS.values()), day)
        for mechanism, kind in MECHANISM_EVENTS.items()
        if e.kind == kind
        and (
            mechanism != "soul"
            or e.payload.get("soul_version") not in (None, "none", "")
        )
    }
    findings: list[MechanismFinding] = []
    for role in sorted(r for r in ran if r is not None) if roles is None else roles:
        if role not in ran:
            continue
        for mechanism, kind in MECHANISM_EVENTS.items():
            if (role, mechanism) in seen:
                continue
            owner = (owners or {}).get(role, DEFAULT_OWNER)
            findings.append(MechanismFinding(role, mechanism, owner, day))
    writer = JournalWriter(project_path)
    recorded = {
        (_role_of(e), e.payload.get("mechanism"))
        for e in JournalReader(project_path).iter_events(kinds=[FINDING_KIND])
        if e.payload.get("day") == day
    }
    for f in findings:
        if (f.role, f.mechanism) in recorded:
            continue
        writer.append(
            FINDING_KIND,
            {"role": f.role, "mechanism": f.mechanism, "owner": f.owner, "day": f.day},
            agent=f.role,
        )
    return findings


def confirm_by_live_event(
    project_path: str | Path,
    element_id: str,
    mechanism: str,
    *,
    tests_passed: bool,
    prior_status: str,
    promoted_at: str | None = None,
) -> str:
    """``confirmed`` only with passing tests and a live event dated after ``promoted_at``."""
    from src.journal.reader import JournalReader

    if not tests_passed:
        return prior_status
    kind = MECHANISM_EVENTS[mechanism]
    for event in JournalReader(project_path).iter_events(
        kinds=[kind], element=element_id, since_ts=promoted_at
    ):
        if promoted_at and event.ts <= promoted_at:
            continue
        return "confirmed"
    return prior_status


# ── Shared role layer: one path for every LLM role (COM-2206) ──


def _emit(project_path, kind: str, role: str, payload: dict, run_id=None, elements=()):
    from src.journal.writer import JournalWriter

    return JournalWriter(project_path).append(
        kind, {"role": role, **payload}, agent=role, run_id=run_id, elements=elements
    )


@implements("COM-2206")
def begin_role_run(
    project_path,
    role: str,
    *,
    run_id=None,
    soul_version: str | None = None,
    prompt_variant: str = "default",
    memory_hits: int = 0,
    soul_roots=None,
) -> RoleMechanisms:
    """Start of every role run: exactly one config/version event.

    memory/read is written only when memory was actually read; the SOUL
    version rides in config/version, soul/loaded is never written.

    """
    mech = enable_mechanisms_for_role(role, soul_roots, project_path=project_path)
    memory_hits += mech.memory_hits
    if soul_version is None and mech.soul_text:
        from src.llm.gateway import _current_soul_version

        soul_version = _current_soul_version(role)
    if mech.reports:
        from src.config import get_logger

        get_logger(__name__).warning(
            "role_soul_missing", role=role, reports=mech.reports
        )
    _emit(
        project_path,
        "config/version",
        role,
        {
            "run_id": run_id,
            "soul_version": soul_version or "none",
            "variant": prompt_variant,
            "memory_hits": memory_hits,
        },
        run_id,
    )
    if memory_hits:
        _emit(project_path, "memory/read", role, {"hits": memory_hits}, run_id)
    _emit(
        project_path, "experiment/eligible", role, {"variant": prompt_variant}, run_id
    )
    return mech


def label_outcome(
    project_path, role: str, decision_id: str, positive: bool, *, run_id=None, **extra
) -> str:
    """Shared outcome labeler: label a decision of ``role`` and emit it."""
    label = "positive" if positive else "negative"
    _emit(
        project_path,
        "outcome/labeled",
        role,
        {"run_id": run_id, "decision": decision_id, "label": label, **extra},
        run_id,
    )
    return label


def _outcome_is_correction(kind: str, payload: dict) -> bool:
    """A human or duty correction of a role artefact: replan after operator
    review, an overridden answer, or a revert."""
    if kind == "manager_action":
        return payload.get("action") == "replan" and bool(
            payload.get("operator_review")
        )
    return kind in ("answer/overridden", "revert")


@implements("COM-2369")
def label_journal_outcome(
    project_path, role: str, kind: str, payload: dict, *, run_id=None
) -> str | None:
    """Shared labeler: turn one journal outcome of any ``role`` into a label.

    A correction (manager_action replan with operator_review, overridden
    answer, revert) is negative and holds the original and the corrected
    artefact; ``payload["accepted_first_pass"]`` is positive. Anything else
    is not an outcome and gives ``None``. The label is journaled as
    outcome/labeled and written to the role's memory.
    """
    decision_id = str(payload.get("decision") or payload.get("id") or f"{role}-{kind}")
    if _outcome_is_correction(kind, payload):
        original, corrected = payload.get("original"), payload.get("corrected")
        label = label_outcome(
            project_path,
            role,
            decision_id,
            False,
            run_id=run_id,
            original=original,
            corrected=corrected,
            source=kind,
        )
        lesson = (
            f"{kind} on {decision_id}: original {original!r} corrected to {corrected!r}"
        )
    elif payload.get("accepted_first_pass"):
        label = label_outcome(
            project_path, role, decision_id, True, run_id=run_id, source=kind
        )
        lesson = f"{kind} on {decision_id}: accepted at first pass"
    else:
        return None
    from src.memory.role_memory import (
        MemorySource,
        StatementFormatError,
        create_role_memory_store,
    )

    try:
        create_role_memory_store(project_path).add(
            role, lesson.replace("\n", " ")[:240], MemorySource.RUN_LESSON
        )
    except StatementFormatError:
        pass
    return label


@implements("COM-2206")
def finish_role_run(
    project_path,
    role: str,
    decision_id: str,
    positive: bool,
    *,
    run_id=None,
    memory_written: bool = False,
    **extra,
) -> str:
    """Label each outcome; journal actual memory writes."""
    if memory_written:
        _emit(project_path, "memory/write", role, {"positive": positive}, run_id)
    return label_outcome(
        project_path, role, decision_id, positive, run_id=run_id, **extra
    )


@dataclass
class RoleLayerRun:
    """The open shared role layer of one run; the caller sets ``positive``."""

    role: str
    run_id: str | None
    mechanisms: RoleMechanisms
    positive: bool = False
    memory_written: bool = False


_ACTIVE_LAYER: ContextVar[RoleLayerRun | None] = ContextVar("role_layer", default=None)


@implements("COM-2767")
def report_role_kpi_failure(project_path, role: str, *, run_id=None) -> dict:
    """Run define_role_kpis; any failure is journalled and never raised.

    The role's run keeps the outcome its work had and its task is
    acknowledged: a KPI failure replaces neither. One ``kpi/failure`` event
    names the role, the kpi and the error.

    """
    try:
        return define_role_kpis(project_path, role, run_id=run_id)
    except Exception as exc:  # noqa: BLE001 - KPI bookkeeping must not fail a run
        kpi = getattr(exc, "kpi", None) or "define_role_kpis"
        try:
            _emit(
                project_path,
                "kpi/failure",
                role,
                {"kpi": str(kpi), "error": f"{type(exc).__name__}: {exc}"[:400]},
                run_id,
            )
        except Exception:  # noqa: BLE001 - the journal itself may be the failure
            pass
        return {}


@contextmanager
@implements("COM-2206")
def role_layer(
    project_path, role: str, *, run_id=None, decision_id: str | None = None, **start
) -> Iterator[RoleLayerRun]:
    """The one role layer every LLM role run enters: loop entry and gateway alike.

    Writes config/version at start and outcome/labeled at the end (negative
    when the body raises). A nested run of the same role inside an open layer
    reuses it, so a role run carries exactly one config/version.

    """
    outer = _ACTIVE_LAYER.get()
    if outer is not None and outer.role == role:
        yield outer
        return
    layer = RoleLayerRun(
        role, run_id, begin_role_run(project_path, role, run_id=run_id, **start)
    )
    token = _ACTIVE_LAYER.set(layer)
    try:
        yield layer
    except BaseException:
        layer.positive = False
        raise
    finally:
        try:
            _ACTIVE_LAYER.reset(token)
        except ValueError:  # exited in another context (ExitStack held run)
            _ACTIVE_LAYER.set(outer)
        finish_role_run(
            project_path,
            role,
            decision_id or f"{role}-run",
            layer.positive,
            run_id=run_id,
            memory_written=layer.memory_written,
        )
        report_role_kpi_failure(project_path, role, run_id=run_id)


@implements("COM-2206")
def run_role(project_path, role: str, work, *, run_id=None, **start) -> bool:
    """Loop entry with a label even when work raises."""
    if run_id is None:
        from src.llm.gateway import new_run_id

        run_id = new_run_id(role)
    _emit(project_path, "run/start", role, {}, run_id)
    with role_layer(project_path, role, run_id=run_id, **start) as layer:
        layer.positive = bool(work())
        return layer.positive


# ── Role KPIs ──


SWEEP_KPI_TITLE = "Sweep cycle time"


def _share(hits: int, total: int) -> float | None:
    return hits / total if total else None


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _window_plans(ctx: dict) -> dict[str, list]:
    """plan_id -> the plan/applied events of the window, in journal order."""
    plans: dict[str, list] = {}
    for e in ctx["events"].get("plan/applied", []):
        if e.payload.get("plan_id"):
            plans.setdefault(str(e.payload["plan_id"]), []).append(e)
    return plans


def _has_independent_fix_pair(tasks: list) -> bool:
    """Two or more FIX tasks of which neither depends, even transitively, on the other."""
    deps = {
        str(t["id"]): [str(d) for d in t.get("depends_on") or []]
        for t in tasks
        if isinstance(t, dict) and t.get("id")
    }
    fixes = [t for t in deps if t.startswith("FIX-")]

    def ancestors(tid: str) -> set[str]:
        seen: set[str] = set()
        stack = list(deps.get(tid, []))
        while stack:
            d = stack.pop()
            if d not in seen:
                seen.add(d)
                stack.extend(deps.get(d, []))
        return seen

    up = {f: ancestors(f) for f in fixes}
    return any(
        b not in up[a] and a not in up[b]
        for i, a in enumerate(fixes)
        for b in fixes[i + 1 :]
    )


@implements("COM-2370")
def _m_plan_parallelism(ctx: dict) -> float | None:
    """Share of the window's plans whose latest revision has two or more independent FIX tasks."""
    plans = _window_plans(ctx)
    hits = sum(
        _has_independent_fix_pair(evs[-1].payload.get("tasks") or [])
        for evs in plans.values()
    )
    return _share(hits, len(plans))


@implements("COM-2370")
def _m_coder_concurrency(ctx: dict) -> float | None:
    """Mean number of coder runs open at each coder run start of the window (itself included)."""
    runs = sorted(
        (
            e
            for kind in ("run/start", "run/end")
            for e in ctx["events"].get(kind, [])
            if _role_of(e) == CODE_SIZE_ROLE and e.run_id
        ),
        key=lambda e: e.seq,
    )
    open_runs: set[str] = set()
    samples: list[int] = []
    for e in runs:
        if e.kind == "run/start":
            open_runs.add(e.run_id)
            samples.append(len(open_runs))
        else:
            open_runs.discard(e.run_id)
    return sum(samples) / len(samples) if samples else None


@implements("COM-2370")
def _m_plan_lead_time(ctx: dict) -> float | None:
    """Median seconds from a plan's first plan/applied to its delivery/plan-closed done."""
    first = {pid: evs[0].ts for pid, evs in _window_plans(ctx).items()}
    leads = [
        (_parse_ts(e.ts) - _parse_ts(first[pid])).total_seconds()
        for e in ctx["events"].get("delivery/plan-closed", [])
        if e.payload.get("outcome") == "done"
        and (pid := str(e.payload.get("plan_id"))) in first
    ]
    return _median(leads)


def _m_open_finding_age(ctx: dict) -> float | None:
    """Hours since the last non-accepting validation of the oldest open source."""
    last: dict[str, tuple[str, str]] = {}
    for e in ctx["events"].get("analysis/validation", []):
        source = str(e.payload.get("source_id") or (e.elements or ["?"])[0])
        last[source] = (str(e.payload.get("verdict")), e.ts)
    open_ts = [ts for verdict, ts in last.values() if verdict != "accept"]
    if not open_ts:
        return None
    return (ctx["now"] - _parse_ts(min(open_ts))).total_seconds() / 3600


def _m_refusal_rate(ctx: dict) -> float | None:
    rounds = ctx["events"].get("analysis/validation", [])
    refused = [e for e in rounds if e.payload.get("verdict") in ("refused", "refuse")]
    return _share(len(refused), len(rounds))


def _role_cost(ctx: dict) -> float:
    return sum(
        float(e.payload.get("cost_usd") or 0)
        for e in ctx["own"].get("llm/call-finished", [])
    )


def _m_cost_per_confirmed_task(ctx: dict) -> float | None:
    done = ctx["own"].get("task/done", [])
    return _role_cost(ctx) / len(done) if done else None


def _verifies(ctx: dict) -> list:
    """The verifies of the role's own runs: journaled by the role, or of a task it did."""
    tasks = {e.payload.get("task_id") for e in ctx["own"].get("task/done", [])} - {None}
    return [
        e
        for e in ctx["events"].get("task/verify", [])
        if _role_of(e) == ctx["role"] or e.payload.get("task_id") in tasks
    ]


def _m_first_attempt_success(ctx: dict) -> float | None:
    first = [e for e in _verifies(ctx) if "::FIX-" not in str(e.payload.get("task_id"))]
    return _share(sum(e.payload.get("verdict") == "pass" for e in first), len(first))


def _m_verify_duration(ctx: dict) -> float | None:
    return _median(
        [
            float(e.payload["duration_s"])
            for e in _verifies(ctx)
            if e.payload.get("duration_s") is not None
        ]
    )


def _m_unverifiable_share(ctx: dict) -> float | None:
    verifies = _verifies(ctx)
    hits = [
        e for e in verifies if e.payload.get("verdict") in ("unable", "unverifiable")
    ]
    return _share(len(hits), len(verifies))


def _m_cost_per_source(ctx: dict) -> float | None:
    sources = {
        str(e.payload.get("source_id") or (e.elements or ["?"])[0])
        for e in ctx["events"].get("analysis/validation", [])
    }
    cost = sum(
        float(e.payload.get("cost_usd") or 0)
        for e in ctx["events"].get("llm/call-finished", [])
    )
    return cost / len(sources) if sources else None


def _m_sweep_cycle(ctx: dict) -> float | None:
    return _median(
        [
            float(e.payload["cycle_s"])
            for e in ctx["events"].get("engine/sweep-profile", [])
            if e.payload.get("cycle_s") is not None
        ]
    )


def _m_positive_share(ctx: dict) -> float | None:
    labels = ctx["own"].get("outcome/labeled", [])
    return _share(
        sum(e.payload.get("label") == "positive" for e in labels), len(labels)
    )


def _m_cost_per_run(ctx: dict) -> float | None:
    runs = ctx["own"].get("run/start", [])
    return _role_cost(ctx) / len(runs) if runs else None


@implements("COM-2623")
def scope_kpi_formula_to_role(
    spec: dict, role: str, events: dict[str, list], now: datetime
) -> float | None:
    """The kpi's value measured per role and per run, as its title says.

    The measure gets ``own``: only the role's own events, so a per-run cost is
    the role's spend over the role's runs and an outcome share or first-attempt
    success counts only the role's runs. A value that cannot be computed per
    role or run is None, never a pipeline-wide fallback.
    """
    own = {
        kind: [e for e in evs if _role_of(e) == role] for kind, evs in events.items()
    }
    return spec["measure"]({"role": role, "events": events, "own": own, "now": now})


def _kpi(key, title, unit, formula, window, target, direction, measure) -> dict:
    return {
        "key": key,
        "title": title,
        "unit": unit,
        "formula": formula,
        "window": window,
        "target": target,
        "direction": direction,
        "tolerance": 20,
        "measure": measure,
    }


#: Zone KPIs by role; a role without an entry gets ``_GENERIC_KPIS``. The
#: formulas are the Ops tick's pipeline_metrics formulas (kpi_values); the
#: measures compute the same facts from the journal inside the role layer.
ROLE_KPIS: dict[str, list[dict]] = {
    "delivery-coordinator": [
        _kpi(
            "plan_parallelism",
            "Plan parallelism",
            "share",
            "ratio(count(plan_applied, plan with >=2 independent FIX tasks), "
            "count(plan_applied, plan)) over 7d",
            "7d",
            0.5,
            "max",
            _m_plan_parallelism,
        ),
        _kpi(
            "coder_concurrency",
            "Mean concurrent coder runs",
            "runs",
            "mean(count(open_runs_at_run_start, coding)) over 7d",
            "7d",
            2.0,
            "max",
            _m_coder_concurrency,
        ),
        _kpi(
            "plan_lead_time",
            "Lead time to confirmation",
            "s",
            "median(count(plan_closed, done seconds_since_first_plan_applied)) over 7d",
            "7d",
            3600.0,
            "min",
            _m_plan_lead_time,
        ),
    ],
    "analyst": [
        _kpi(
            "open_finding_age",
            "Age of open validation-finding groups",
            "h",
            "max(stage_minutes(analysis)) over 24h",
            "24h",
            24.0,
            "min",
            _m_open_finding_age,
        ),
        _kpi(
            "refusal_rate",
            "Cross-validation refusal rate",
            "share",
            "ratio(count(validation_rounds, round/refused), count(validation_rounds, round)) over 24h",
            "24h",
            0.1,
            "min",
            _m_refusal_rate,
        ),
    ],
    "coding": [
        _kpi(
            "cost_per_confirmed_task",
            "Coding cost per confirmed task",
            "USD",
            "ratio(cost_usd(coding), count(stage_minutes, coding)) over 24h",
            "24h",
            2.0,
            "min",
            _m_cost_per_confirmed_task,
        ),
        _kpi(
            "first_attempt_success",
            "First-attempt success rate",
            "share",
            "ratio(count(fix_stats, coding verify/pass), count(fix_stats, coding verify))"
            " over 24h",
            "24h",
            0.7,
            "max",
            _m_first_attempt_success,
        ),
    ],
    "tester": [
        _kpi(
            "verify_duration",
            "Verify duration",
            "s",
            "median(stage_minutes(tester)) over 24h",
            "24h",
            600.0,
            "min",
            _m_verify_duration,
        ),
        _kpi(
            "unverifiable_share",
            "Share of verifies ended unverifiable",
            "share",
            "ratio(count(fix_stats, tester verify/unverifiable), "
            "count(fix_stats, tester verify)) over 24h",
            "24h",
            0.05,
            "min",
            _m_unverifiable_share,
        ),
    ],
    "operator": [
        _kpi(
            "cost_per_source",
            "Pipeline cost per source",
            "USD",
            "ratio(cost_usd(), count(validation_rounds, source)) over 24h",
            "24h",
            5.0,
            "min",
            _m_cost_per_source,
        ),
        _kpi(
            "sweep_cycle_time",
            SWEEP_KPI_TITLE,
            "s",
            "median(count(sweep, cycle_s)) over 1h",
            "1h",
            2.0,
            "min",
            _m_sweep_cycle,
        ),
    ],
}
_GENERIC_KPIS = [
    _kpi(
        "positive_outcome_share",
        "Positive outcome share",
        "share",
        "ratio(count(outcome_labeled, role positive), count(outcome_labeled, role)) over 24h",
        "24h",
        0.7,
        "max",
        _m_positive_share,
    ),
    _kpi(
        "cost_per_run",
        "Cost per run",
        "USD",
        "ratio(cost_usd(role), count(run_start, role)) over 24h",
        "24h",
        2.0,
        "min",
        _m_cost_per_run,
    ),
]
_KPI_EVENT_KINDS = (
    "analysis/validation",
    "llm/call-finished",
    "task/done",
    "task/verify",
    "engine/sweep-profile",
    "outcome/labeled",
    "run/start",
    "run/end",
    "plan/applied",
    "delivery/plan-closed",
)
_WINDOWS = {
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}


#: Consecutive failures of one tool in one run that record an installation finding.
TOOL_FAILURE_FINDING_THRESHOLD = 3
REENGINEER_BLOCKED_ASPECTS = frozenset({"sources", "roles", "runs"})
REENGINEER_BLOCKED_TYPES = frozenset({"source", "role", "kpi", "run"})


@implements("REQ-490")
def reengineer_tool_own_element_refusal(
    aspect: str = "",
    element_type: str = "",
    *,
    element_id: str = "",
    attributes: dict | None = None,
) -> str | None:
    """Return a refusal message when a reengineer write targets a tool-own element
    that must stay in the installation store rather than project aspects."""
    norm_aspect = (aspect or "").strip().lower()
    norm_type = (element_type or "").strip().lower()
    norm_id = (element_id or "").strip().upper()
    if norm_aspect == "sources" or norm_type == "source" or norm_id.startswith("SRC-"):
        return "the run writes no sources"
    if (
        norm_aspect in REENGINEER_BLOCKED_ASPECTS
        or norm_type in REENGINEER_BLOCKED_TYPES
        or norm_id.startswith(("ROLE-", "KPI-", "RUN-"))
        or (isinstance(attributes, dict) and bool(attributes.get("owner_role")))
    ):
        kind = f"{aspect}/{element_type}".strip("/") or element_id or "tool-own"
        return (
            f"tool-own element ({kind}) belongs in the installation store, "
            "not in project aspects"
        )
    return None


@implements("REQ-490")
def _tool_store_dir(project_path) -> Path:
    """The installation's own store dir of one project (never inside the project)."""
    import hashlib

    from src.config.project_registry import registry_home

    resolved = str(Path(project_path).resolve())
    key = hashlib.sha256(resolved.encode()).hexdigest()[:16]
    return registry_home() / "tool-store" / f"{Path(resolved).name}-{key}"


def _role_kpi_store_path(project_path) -> Path:
    return _tool_store_dir(project_path) / "role_kpis.json"


def _load_role_kpi_store(project_path) -> dict[str, dict]:
    import json

    try:
        data = json.loads(
            _role_kpi_store_path(project_path).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    kpis = data.get("kpis") if isinstance(data, dict) else None
    return kpis if isinstance(kpis, dict) else {}


def _save_role_kpi_store(project_path, kpis: dict[str, dict]) -> None:
    import json

    path = _role_kpi_store_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kpis": kpis}, indent=2), encoding="utf-8")


@implements("REQ-490", "COM-2076")
def record_tool_finding(
    project_path, tool: str, role: str, detail: str, *, once_key: str | None = None
) -> None:
    """Record a finding about a spec-editor tool, role or run (e.g. a tool that
    fails repeatedly) in the installation's store, never as a project element.

    With ``once_key`` the finding is recorded only if the store holds none of
    the same tool and key.
    """
    import json

    path = _tool_store_dir(project_path) / "findings.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    if once_key is not None and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            seen = json.loads(line)
            if seen["tool"] == tool and seen.get("once_key") == once_key:
                return
    row = {
        "ts": datetime.now(UTC).isoformat(),
        "tool": tool,
        "role": role,
        "detail": detail[:400],
    }
    if once_key is not None:
        row["once_key"] = once_key
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


@implements("REQ-490")
def _ensure_kpi_elements(project_path, role: str, specs: list[dict]) -> dict[str, str]:
    """Define the role's kpis once in the tool's own store; key -> kpi id.

    A role's kpi is never written into the project's aspects: the definition
    lives in the installation's own store (``role_kpis.json``).

    """
    store = _load_role_kpi_store(project_path)
    ids: dict[str, str] = {}
    changed = False
    for spec in specs:
        kpi_id = f"KPI-{role}-{spec['key']}"
        if kpi_id not in store:
            formula = spec.get("formula")
            if isinstance(formula, str) and "role" in formula:
                import re

                formula = re.sub(
                    r"(?<=cost_usd\()role(?=\))|(?<=, )role(?=[ )])",
                    role,
                    formula,
                )
            store[kpi_id] = {
                **{
                    k: (formula if k == "formula" else spec[k])
                    for k in (
                        "formula",
                        "window",
                        "unit",
                        "target",
                        "direction",
                        "tolerance",
                    )
                    if k in spec
                },
                "title": spec["title"],
                "key": spec["key"],
                "owner_role": role,
                "value": None,
            }
            changed = True
        ids[spec["key"]] = kpi_id
    if changed:
        _save_role_kpi_store(project_path, store)
    return ids


@implements("COM-2370", "REQ-490")
def _record_role_kpi_value(project_path, kpi_id: str, value) -> None:
    """Keep a role kpi's latest value, daily history and trend in the tool's own store.

    A computation with no value adds no history point.

    """
    from src.mcp.kpi import daily_history, kpi_trend

    store = _load_role_kpi_store(project_path)
    entry = store.get(kpi_id)
    if entry is None:
        return
    now = datetime.now(UTC)
    history = entry.get("history", [])
    if value is not None:
        history = daily_history(history, now, value)
    entry["value"] = value
    entry["computed_at"] = now.isoformat()
    entry["history"] = history
    entry["trend"] = kpi_trend(history)
    _save_role_kpi_store(project_path, store)


#: (project, role) -> (last folded seq, folded facts by kind) of the previous computation.
_KPI_FACTS: dict[tuple[str, str], tuple[int, dict[str, list]]] = {}


@implements("COM-2648")
def _read_kpi_facts_once(
    reader, project_path, role: str, specs: list[dict], now
) -> dict:
    """One journal read for all of the role's KPIs, incremental from the last seq.

    Folded facts of the previous computation are kept and only events journaled
    since are read; facts older than the widest window are dropped.
    """
    widest = max(_WINDOWS[s["window"]] for s in specs)
    since = (now - widest).strftime("%Y-%m-%dT%H:%M:%S")
    key = (str(Path(project_path).resolve()), role)
    last_seq, folded = _KPI_FACTS.get(key, (0, {}))
    if last_seq:
        fresh = reader.iter_events(kinds=_KPI_EVENT_KINDS, min_seq=last_seq + 1)
    else:
        fresh = reader.iter_events(kinds=_KPI_EVENT_KINDS, since_ts=since)
    folded = {k: list(v) for k, v in folded.items()}
    for e in fresh:
        folded.setdefault(e.kind, []).append(e)
        last_seq = max(last_seq, e.seq)
    folded = {k: [e for e in v if e.ts >= since] for k, v in folded.items()}
    _KPI_FACTS[key] = (last_seq, folded)
    return folded


@implements("COM-2370", "COM-2623")
def define_role_kpis(project_path, role: str, *, run_id=None) -> dict:
    """Define the role's zone kpi elements (once) and journal kpi/value for each.

    Called by the shared role layer for every LLM role run, so no role has
    its own code. Each value is computed from the journal facts of the kpi's
    window, scoped to the role and its runs (scope_kpi_formula_to_role); a kpi
    that cannot be computed per role or run journals value None, never a
    pipeline-wide value. Returns ``{key: value}`` of the computed ones.

    """
    from src.journal.reader import JournalReader

    specs = ROLE_KPIS.get(role, _GENERIC_KPIS)
    ids = _ensure_kpi_elements(project_path, role, specs)
    now = datetime.now(UTC)
    facts = _read_kpi_facts_once(
        JournalReader(project_path), project_path, role, specs, now
    )
    kpis: dict[str, float] = {}
    for spec in specs:
        since = (now - _WINDOWS[spec["window"]]).strftime("%Y-%m-%dT%H:%M:%S")
        events: dict[str, list] = {
            kind: [e for e in rows if e.ts >= since] for kind, rows in facts.items()
        }
        value = scope_kpi_formula_to_role(spec, role, events, now)
        if value is not None:
            kpis[spec["key"]] = value
        _record_role_kpi_value(project_path, ids[spec["key"]], value)
        _emit(
            project_path,
            "kpi/value",
            role,
            {
                "kpi": ids[spec["key"]],
                "key": spec["key"],
                "value": value,
                "window": spec["window"],
                "target": spec["target"],
            },
            run_id,
        )
    if role == CODE_SIZE_ROLE:
        kpis.update(define_code_size_kpis(project_path, role, run_id=run_id))
    return kpis


# ── Coder code-size KPIs ──

#: The confirmed task's record journaled by record_task_code_size (COM-2605, COM-2607).
TASK_CODE_SIZE_KIND = "task/code_size"
CODE_SIZE_ROLE = "coding"
CODE_SIZE_WINDOW = "7d"


def _task_net_lines(record: dict) -> float:
    return float(record.get("product_net", 0)) + float(record.get("tests_net", 0))


def _task_added_lines(record: dict) -> int:
    return int(record.get("product_added", 0)) + int(record.get("tests_added", 0))


def _task_rework_share(record: dict) -> float | None:
    return _share(int(record.get("rework_lines", 0)), _task_added_lines(record))


def _m_net_lines_per_task(records: list[dict]) -> float | None:
    return sum(map(_task_net_lines, records)) / len(records) if records else None


def _m_rework_share(records: list[dict]) -> float | None:
    return _share(
        sum(int(r.get("rework_lines", 0)) for r in records),
        sum(map(_task_added_lines, records)),
    )


#: (spec, per-task value) -- the target is the median per-task value measured
#: when the kpi element is first defined, never typed in advance.
CODE_SIZE_KPIS: list[tuple[dict, Callable[[dict], float | None]]] = [
    (
        _kpi(
            "net_lines_per_confirmed_task",
            "Net lines per confirmed task",
            "lines",
            "mean(task_code_size, product_net + tests_net) over 7d",
            CODE_SIZE_WINDOW,
            None,
            "min",
            _m_net_lines_per_task,
        ),
        _task_net_lines,
    ),
    (
        _kpi(
            "rework_share",
            "Rework share",
            "share",
            "ratio(sum(task_code_size, rework_lines), "
            "sum(task_code_size, product_added + tests_added)) over 7d",
            CODE_SIZE_WINDOW,
            None,
            "min",
            _m_rework_share,
        ),
        _task_rework_share,
    ),
]


@implements("COM-2608")
def define_code_size_kpis(
    project_path, role: str = CODE_SIZE_ROLE, *, run_id=None
) -> dict:
    """Define the coder kpi elements net lines per confirmed task and rework
    share from the task records of the window, and journal kpi/value for each.

    A kpi with no measured value in its window is neither defined nor
    journaled; its target is derived from the values measured when its element
    is created and kept on the element. Returns ``{key: value}``.
    """
    from src.journal.reader import JournalReader

    since = (datetime.now(UTC) - _WINDOWS[CODE_SIZE_WINDOW]).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    records = [
        e.payload
        for e in JournalReader(project_path).iter_events(
            kinds=[TASK_CODE_SIZE_KIND], since_ts=since
        )
    ]
    measured: list[tuple[dict, float]] = []
    for spec, per_task in CODE_SIZE_KPIS:
        value = spec["measure"](records)
        if value is None:
            continue
        values = [v for v in map(per_task, records) if v is not None]
        measured.append(({**spec, "target": _median(values)}, value))
    if not measured:
        return {}
    ids = _ensure_kpi_elements(project_path, role, [spec for spec, _ in measured])
    store = _load_role_kpi_store(project_path)
    kpis: dict[str, float] = {}
    for spec, value in measured:
        kpis[spec["key"]] = value
        _record_role_kpi_value(project_path, ids[spec["key"]], value)
        _emit(
            project_path,
            "kpi/value",
            role,
            {
                "kpi": ids[spec["key"]],
                "key": spec["key"],
                "value": value,
                "window": spec["window"],
                "target": store[ids[spec["key"]]].get("target"),
            },
            run_id,
        )
    return kpis


# ── Learned rules from labels ──

RULE_THRESHOLD = 0.9
RULE_MIN_CASES = 20


def propose_rules_from_labels(labels: list[dict]) -> list[dict]:
    """A rule is proposed when a pattern has >= 20 labeled cases and >= 0.9 positive."""
    by_pattern: dict[str, list[bool]] = {}
    for item in labels:
        by_pattern.setdefault(item["pattern"], []).append(item["label"] == "positive")
    return [
        {"pattern": p, "cases": len(v), "rate": sum(v) / len(v)}
        for p, v in by_pattern.items()
        if len(v) >= RULE_MIN_CASES and sum(v) / len(v) >= RULE_THRESHOLD
    ]


def accept_rule(
    soul_learned: list[str], version: int, rule: dict
) -> tuple[list[str], int]:
    """Accepting a learned rule appends it and bumps the config version."""
    return [*soul_learned, rule["pattern"]], version + 1


# ── Variant experiments ──

PLANNER_RULE = (
    "Tasks touch disjoint files/elements; depends_on only for a real data "
    "dependency; verification is its own task; effort medium for large batches."
)


@implements("COM-2370", "REQ-490")
def computed_role_kpis(project_path) -> dict[str, dict]:
    """Every role's computed kpis from the tool's own store, value None included."""
    return {
        kpi_id: entry
        for kpi_id, entry in _load_role_kpi_store(project_path).items()
        if entry.get("computed_at")
    }


@implements("REQ-490")
def role_kpi_values(project_path, role: str) -> dict[str, dict]:
    """The recorded values of the role's kpis in the tool's own store."""
    kpis = _load_role_kpi_store(project_path)
    return {
        kpi_id: entry
        for kpi_id, entry in kpis.items()
        if entry.get("owner_role") == role and entry.get("value") is not None
    }


def _kpi_gain(entry: dict, current: float, variant: float) -> float:
    """Positive when ``variant`` is better than ``current`` for the kpi's direction."""
    direction = entry.get("direction")
    if direction == "min":
        return current - variant
    if direction == "max":
        return variant - current
    target = float(entry.get("target") or 0.0)
    return abs(current - target) - abs(variant - target)


@implements(
    "COM-2370", "COM-2372", note="the live event that confirms run_role_experiment"
)
def run_role_experiment(
    project_path, role: str, current: dict, variant: dict, *, run_id=None
) -> str:
    """Variant vs current prompt, decided by the role's KPIs and cost.

    The current prompt's KPIs are the ``kpi_values`` of the role's kpi
    elements; ``variant["kpis"]`` holds the same kpis measured on the
    variant's runs. The variant wins when it is better on at least one kpi
    and worse on none without a higher cost, or equal on every kpi and
    cheaper. A role without kpi values keeps the current prompt. A winning
    variant journals experiment/assigned (with the KPIs and cost of both
    sides); only that live event lets the experiments mechanism confirm.
    """
    _emit(
        project_path, "experiment/eligible", role, {"variant": variant["name"]}, run_id
    )
    entries = role_kpi_values(project_path, role)
    measured = {k: v for k, v in variant["kpis"].items() if k in entries}
    gains = [
        _kpi_gain(entries[k], float(entries[k]["value"]), float(v))
        for k, v in measured.items()
    ]
    better = bool(gains) and min(gains) >= 0 and max(gains) > 0
    tie = bool(gains) and all(g == 0 for g in gains)
    cheaper_or_equal = variant["cost"] <= current["cost"]
    winner = (
        "variant"
        if (better and cheaper_or_equal) or (tie and variant["cost"] < current["cost"])
        else "current"
    )
    if winner == "variant":
        _emit(
            project_path,
            "experiment/assigned",
            role,
            {
                "variant": variant["name"],
                "kpis": measured,
                "cost": variant["cost"],
                "current_kpis": {k: entries[k]["value"] for k in measured},
                "current_cost": current["cost"],
            },
            run_id,
            elements=EXPERIMENT_ELEMENTS,
        )
    return winner


def run_planner_rule_experiment(project_path, current: dict, variant: dict) -> str:
    """The planner rule (PLANNER_RULE) as the first variant."""
    return run_role_experiment(
        project_path, "planner", current, {**variant, "name": "planner-rule"}
    )


# ── Daily engine call (COM-2207) ──


@implements("COM-2207")
def run_daily_engine_check(
    project_path,
    roles: list[str] | None,
    day: str,
    confirmed: dict[str, str],
    *,
    owners: dict[str, str] | None = None,
) -> list[str]:
    """Engine entry: run the daily check; reopen confirmed elements whose mechanism is silent.

    ``confirmed`` maps element id -> mechanism; returns ids reopened.

    """
    silent = {
        (f.role, f.mechanism)
        for f in check_mechanisms_daily(project_path, roles, day, owners)
    }
    silent_mechs = {m for _, m in silent}
    return sorted(e for e, m in confirmed.items() if m in silent_mechs)
