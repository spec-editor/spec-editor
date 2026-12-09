"""KPI elements: formula lint and starting-KPI proposal."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

from src.config.methodology import Methodology
from src.storage.models import Element, ElementStatus, Provenance
from src.tracing import implements, implements_module

implements_module("COM-1156", "COM-2197", "COM-1744")


#: Journal measures a KPI formula may reference.
DECLARED_MEASURES = frozenset(
    {
        "cost_usd", "stage_minutes", "count", "ratio", "median", "mean", "sum",
        "p90", "max", "streak",
    }
)  # fmt: skip

_CALL = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(")


@implements("COM-1156.lint_kpi_formula")
def undeclared_measures(formula: str) -> list[str]:
    """Names called in `formula` that are not declared measures."""
    seen: list[str] = []
    for name in _CALL.findall(formula or ""):
        if name not in DECLARED_MEASURES and name not in seen:
            seen.append(name)
    return seen


@implements("COM-1156.lint_kpi_formula")
def lint_kpi_formula(element: Element) -> list[str]:
    """Lint errors for a `kpi` element whose formula uses undeclared measures."""
    if element.element_type != "kpi":
        return []
    return [
        f"kpi_formula_undeclared_measure: '{name}' is not a declared measure"
        for name in undeclared_measures(str(element.attributes.get("formula", "")))
    ]


@implements("COM-2748.write_product_kpi", "COM-2748")
def write_product_kpi(storage: Any, element: Element) -> Element:
    """Write a `kpi` element the product itself creates in a project.

    The element must pass the strict validation of the project's methodology:
    a formula with an undeclared measure is refused before anything is
    written, so the product never leaves a kpi that `validate --strict`
    reports.

    """
    errors = lint_kpi_formula(element)
    if errors:
        raise ValueError(f"{element.id}: " + "; ".join(errors))
    storage.write_element(element, dedupe_by_title=False, intent="create")
    return element


STARTING_PREFIX = "start-"


@implements("COM-1742.seed_starting_kpis")
def seed_starting_kpis(methodology: Methodology) -> list[dict[str, Any]]:
    """The starting KPI templates of the role zones (devops, tester, delivery,
    analysis, duty): formula, window, target, tolerance and owner role each.


    """
    return [
        tpl
        for tpl in methodology.kpi_templates
        if str(tpl.get("id", "")).startswith(STARTING_PREFIX)
    ]


@implements("COM-1156.propose_starting_kpis", "COM-1743")
def propose_starting_kpis(
    methodology: Methodology,
    existing_ids: set[str] | None = None,
    existing_templates: set[str] | None = None,
) -> list[Element]:
    """Draft `kpi` elements from the methodology's templates, each carrying
    its template id as provenance. The host applies them. Idempotent: a
    template already present as a `kpi` element is not proposed again.



    """
    taken = set(existing_ids or ())
    proposals: list[Element] = []
    seen_templates: set[str] = set(existing_templates or ())
    for tpl in methodology.kpi_templates:
        tpl_id = str(tpl.get("id", ""))
        if not tpl_id or tpl_id in seen_templates:
            continue
        seen_templates.add(tpl_id)
        n = 1
        while f"KPI-{n:03d}" in taken:
            n += 1
        kpi_id = f"KPI-{n:03d}"
        taken.add(kpi_id)
        attrs: dict[str, Any] = {
            k: v for k, v in tpl.items() if k not in {"id", "aspect", "title"}
        }
        attrs["template"] = tpl_id
        proposals.append(
            Element(
                aspect="metrics",
                element_type="kpi",
                id=kpi_id,
                title=str(tpl.get("title", tpl_id)),
                status=ElementStatus.DRAFT,
                provenance=Provenance(source=f"kpi_template:{tpl_id}"),
                attributes=attrs,
            )
        )
    return proposals


@implements(
    "COM-1743", "COM-600", note="``dry_run`` returns the proposals and writes nothing."
)
def propose_missing_starting_kpis(
    project_path: Any, methodology: Methodology, *, dry_run: bool = False
) -> list[Element]:
    """Write the not yet present starting KPIs as draft elements the owner
    confirms; running it again proposes nothing new.



    """
    from src.storage.filesystem import shared_storage

    storage = shared_storage(project_path)
    # Storage may have been initialized before the project's methodology existed.
    storage.reload_schema()
    summaries = storage.list_all()
    templates = {
        str(storage.read_element(e.id).attributes.get("template") or "")
        for e in summaries
        if e.element_type == "kpi"
    }
    proposals = propose_starting_kpis(
        methodology, {e.id for e in summaries}, templates - {""}
    )
    if dry_run:
        return proposals
    for element in proposals:
        write_product_kpi(storage, element)
    if proposals:
        from src.tracing import emit_op_event

        emit_op_event(
            "kpi/proposed",
            "info",
            "kpi/proposed",
            {
                "element_ids": [e.id for e in proposals],
                "templates": [e.attributes["template"] for e in proposals],
            },
            project_path=project_path,
            element_id="COM-1743",
            operation="propose_missing_starting_kpis",
            delivery=True,
            outcome="ok",
        )
    return proposals


#: The duty-coordinator zone kpi elements: formula, window, target,
#: direction, tolerance and owner role each. Keyed by a stable template id.
DUTY_ZONE_KPIS: tuple[dict[str, Any], ...] = (
    {
        "template": "duty-incident-resolution",
        "title": "Incident detected within one engine tick, resolved within 30 minutes",
        "formula": "max(stage_minutes(incident_to_resolution)) over 24h",
        "detection_target_ticks": 1,
        "breach_condition": {
            "formula": "count(duty, incident_detection_late) over 24h > 0"
        },
        "window": "24h",
        "unit": "min",
        "target": 30,
        "direction": "min",
        "tolerance": 0,
    },
    {
        "template": "duty-plan-without-live-work",
        "title": "Open plan without live work (no queued or running task, no verify)",
        "formula": "max(stage_minutes(plan_without_live_work)) over 1h",
        "window": "1h",
        "unit": "min",
        "target": 30,
        "direction": "min",
        "tolerance": 0,
    },
    {
        "template": "duty-team-questions-unanswered",
        "title": "Team questions unanswered beyond 4 hours",
        "formula": "count(question, team_unanswered_4h) over 1h",
        "window": "1h",
        "unit": "questions",
        "target": 0,
        "direction": "min",
        "tolerance": 0,
    },
    {
        "template": "duty-decision-agreement",
        "title": "Duty decision agreement",
        "formula": "ratio(count(duty, outcome_confirmed), count(duty, decision)) over 7d",
        "window": "7d",
        "unit": "ratio",
        "target": 0.9,
        "direction": "max",
        "tolerance": 0,
    },
    {
        "template": "duty-false-findings-share",
        "title": "Share of false duty findings and incidents",
        "formula": "ratio(count(duty, false_finding), count(duty, finding)) over 7d",
        "window": "7d",
        "unit": "ratio",
        "target": 0.1,
        "direction": "min",
        "tolerance": 0,
    },
    {
        "template": "duty-cost-per-resolution",
        "title": "Duty cost per resolved fault or question",
        "formula": "ratio(cost_usd(sre), count(duty, resolved)) over 7d",
        "window": "7d",
        "unit": "USD",
        "target": 0.5,
        "direction": "min",
        "tolerance": 20,
    },
)


@implements("COM-2197", "COM-1744", "COM-1745")
def seed_duty_kpis(project_path: Any) -> list[Element]:
    """Create the six duty-coordinator zone kpi elements; a second run
    creates none (a kpi carrying the same `template` is not written again).

    """
    from src.storage.filesystem import shared_storage

    storage = shared_storage(project_path)
    # Storage may have been initialized before the project's methodology existed.
    storage.reload_schema()
    summaries = storage.list_all()
    taken = {e.id for e in summaries}
    present = {
        str(storage.read_element(e.id).attributes.get("template") or "")
        for e in summaries
        if e.element_type == "kpi"
    }
    created: list[Element] = []
    for tpl in DUTY_ZONE_KPIS:
        if tpl["template"] in present:
            continue
        n = 1
        while f"KPI-{n:03d}" in taken:
            n += 1
        kpi_id = f"KPI-{n:03d}"
        taken.add(kpi_id)
        attrs = {k: v for k, v in tpl.items() if k != "title"}
        attrs["owner_role"] = "duty-coordinator"
        attrs["review_every"] = "7d"
        element = Element(
            aspect="metrics",
            element_type="kpi",
            id=kpi_id,
            title=str(tpl["title"]),
            status=ElementStatus.DRAFT,
            provenance=Provenance(source=f"kpi_template:{tpl['template']}"),
            attributes=attrs,
        )
        write_product_kpi(storage, element)
        created.append(element)
    return created


_WINDOW_HOURS = {"h": 1.0, "d": 24.0}


def window_hours(window: str) -> float:
    """Hours of a window such as ``1h``, ``24h`` or ``7d``."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([hd])\s*", str(window or ""))
    if not m:
        return 24.0
    return float(m.group(1)) * _WINDOW_HOURS[m.group(2)]


@implements("COM-1745")
def min_samples(attributes: dict[str, Any]) -> int:
    """Samples a KPI needs before it is active: half the events its window
    is expected to hold (window hours x ``expected_rate_per_hour``), at least
    one. ``active_when: always`` makes a single sample enough.

    """
    if str(attributes.get("active_when") or "").strip().lower() == "always":
        return 1
    rate = float(attributes.get("expected_rate_per_hour") or 0)
    return max(1, math.ceil(window_hours(attributes.get("window", "")) * rate / 2))


#: Days of daily history a KPI value keeps.
HISTORY_DAYS = 30


@implements("COM-1157", "COM-2370")
def daily_history(
    previous: list[dict[str, Any]], now: datetime, value: float
) -> list[dict[str, Any]]:
    """The stored history with today's point set, at most ``HISTORY_DAYS`` days back."""
    today = now.date().isoformat()
    oldest = (now.date() - timedelta(days=HISTORY_DAYS - 1)).isoformat()
    days = {
        str(p["day"]): p["value"] for p in previous if oldest <= str(p["day"]) < today
    }
    days[today] = value
    return [{"day": day, "value": days[day]} for day in sorted(days)]


@implements("COM-1157", "COM-2370")
def kpi_trend(history: list[dict[str, Any]]) -> str:
    """``up``, ``down`` or ``flat``: the last daily point against the one before."""
    if len(history) < 2 or history[-1]["value"] == history[-2]["value"]:
        return "flat"
    return "up" if history[-1]["value"] > history[-2]["value"] else "down"


def _normalize_direction(direction: Any) -> str:
    raw = str(direction or "min").strip().lower()
    if raw in ("max", "maximise", "maximize"):
        return "max"
    if raw in ("min", "minimise", "minimize"):
        return "min"
    return raw


@implements("COM-1744")
def trailing_baseline_update(
    previous: float | None,
    value: float | None,
    direction: Any,
    tolerance: float = 0.0,
) -> tuple[bool, float | None]:
    """Compare a targetless KPI value against its trailing baseline.

    A value worse than the trailing baseline (beyond ``tolerance`` percent)
    raises a deviation; an improving value raises none, and the trailing
    baseline moves only in the good direction.
    """
    norm_dir = _normalize_direction(direction)
    if value is None or norm_dir not in ("min", "max"):
        return False, previous
    if previous is None:
        return False, float(value)
    margin = abs(previous) * float(tolerance or 0) / 100
    if norm_dir == "max":
        return value < previous - margin, max(previous, float(value))
    return value > previous + margin, min(previous, float(value))


@implements("COM-1745", "COM-1744")
def kpi_breach(
    attributes: dict[str, Any],
    value: float | None,
    samples: int,
    *,
    trailing_baseline: float | None = None,
) -> bool:
    """A breach needs a value, an active KPI (enough samples) and a deviation
    from the target (or trailing baseline when targetless) beyond tolerance.

    """
    if value is None or samples < min_samples(attributes):
        return False
    raw_target = attributes.get("target")
    tolerance = float(attributes.get("tolerance") or 0)
    if raw_target is None or raw_target == "":
        deviated, _ = trailing_baseline_update(
            trailing_baseline, value, attributes.get("direction"), tolerance
        )
        return deviated
    target = float(raw_target)
    slack = abs(target) * tolerance / 100
    norm_dir = _normalize_direction(attributes.get("direction"))
    if norm_dir == "max":
        return value < target - slack
    if norm_dir == "range":
        return abs(value - target) > slack
    return value > target + slack


def _read_previous_store(project_path: Any) -> dict[str, Any]:
    path = Path(project_path) / "runtime" / "kpi_values.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_previous_kpis(project_path: Any) -> dict[str, dict[str, Any]]:
    kpis = _read_previous_store(project_path).get("kpis")
    return kpis if isinstance(kpis, dict) else {}


def _projection_samples(project_path: Any) -> dict[str, list[dict[str, Any]]]:
    from src.journal.projections import ProjectionGetError, load_projection

    try:
        state = load_projection(project_path, "kpi_samples")
    except ProjectionGetError:
        return {}
    samples = state.get("samples") if isinstance(state, dict) else None
    return samples if isinstance(samples, dict) else {}


@implements(
    "COM-1744.materialize_kpi_values",
    "COM-1744",
    "COM-1745",
    note="the KPI card text of a KPI with no samples.",
)
def materialize_kpi_values(
    project_path: Any,
    now: datetime | None = None,
    samples_of: Callable[[str, str], list[float]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Ops tick: evaluate every `kpi` element over its own window from the
    materialized ``kpi_samples`` projection (without scanning the journal on
    read), transition draft KPI elements out of draft status, journal
    ``kpi/value`` under the element's own id, and write the
    ``runtime/kpi_values.json`` projection.

    A KPI whose window holds no samples has value None (no data), never 0,
    and is not in breach. The value is the median of the window's samples.
    A targetless KPI with direction max/min is watched against its trailing
    baseline, which moves only in the good direction.

    """
    from src.storage.atomic_write import atomic_write_text
    from src.storage.filesystem import shared_storage
    from src.tracing import emit_op_event

    now = now or datetime.now(UTC)
    storage = shared_storage(project_path)
    prev_store = _read_previous_store(project_path)
    previous = prev_store.get("kpis")
    previous = previous if isinstance(previous, dict) else {}
    kpi_summaries = [s for s in storage.list_all() if s.element_type == "kpi"]
    by_kpi = (
        _projection_samples(project_path)
        if samples_of is None and kpi_summaries
        else {}
    )
    if samples_of is None and not by_kpi and previous:
        return previous
    element_ids = {s.id for s in kpi_summaries}
    kpis: dict[str, dict[str, Any]] = (
        {k: v for k, v in previous.items() if k not in element_ids}
        if samples_of is None
        else {}
    )
    evaluated_any = False
    for summary in kpi_summaries:
        element = storage.read_element(summary.id)
        attrs = element.attributes
        since = (now - timedelta(hours=window_hours(attrs.get("window", "")))).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        if samples_of is not None:
            samples = samples_of(element.id, since)
        else:
            samples = [
                float(s["value"])
                for s in by_kpi.get(element.id, ())
                if str(s.get("ts") or "") >= since
            ]
            if not samples and element.id in previous:
                kpis[element.id] = previous[element.id]
                continue
        evaluated_any = True
        if element.status == ElementStatus.DRAFT:
            element.status = ElementStatus.CONFIRMED
            storage.write_element(
                element,
                dedupe_by_title=False,
                intent="update",
                actor="ops:materialize_kpi_values",
            )
        value = median(samples) if samples else None
        raw_target = attrs.get("target")
        prev_entry = previous.get(element.id, {})
        prev_raw = prev_entry.get("trailing_baseline")
        prev_baseline = (
            float(prev_raw)
            if isinstance(prev_raw, (int, float)) and not isinstance(prev_raw, bool)
            else None
        )
        if raw_target is not None and raw_target != "":
            target: float | None = float(raw_target)
            trailing_baseline: float | None = None
            deviation = kpi_breach(attrs, value, len(samples))
        else:
            target = None
            active = value is not None and len(samples) >= min_samples(attrs)
            if active:
                dev, trailing_baseline = trailing_baseline_update(
                    prev_baseline,
                    value,
                    attrs.get("direction"),
                    float(attrs.get("tolerance") or 0),
                )
                deviation = dev
            else:
                trailing_baseline = prev_baseline
                deviation = False
        breach_open = bool(deviation and prev_entry.get("breach_open"))
        entry = {
            "title": element.title,
            "value": value,
            "display": "no data yet" if value is None else str(value),
            "samples": len(samples),
            "target": target,
            "trailing_baseline": trailing_baseline,
            "direction": attrs.get("direction"),
            "tolerance": attrs.get("tolerance"),
            "unit": attrs.get("unit"),
            "window": attrs.get("window"),
            "formula": attrs.get("formula"),
            "owner_role": attrs.get("owner_role"),
            "deviation": deviation,
            "breach_open": breach_open,
            "computed_at": now.isoformat(),
        }
        kpis[element.id] = entry
        payload: dict[str, Any] = {
            "kpi": element.id,
            "value": value,
            "samples": len(samples),
            "breach": bool(entry["deviation"]),
        }
        if trailing_baseline is not None:
            payload["trailing_baseline"] = trailing_baseline
        emit_op_event(
            "kpi/value",
            "info",
            "kpi/value",
            payload,
            project_path=project_path,
            element_id="COM-1744",
            operation="materialize_kpi_values",
            delivery=True,
            outcome="ok",
        )
    if samples_of is None and not evaluated_any and previous:
        return previous
    out = Path(project_path) / "runtime" / "kpi_values.json"
    stored = {**{k: v for k, v in prev_store.items() if k != "kpis"}, "kpis": kpis}
    atomic_write_text(out, json.dumps(stored, indent=2))
    return kpis


LOSS_LEDGER_FILE = "loss_ledger.jsonl"

#: Non-done outcome classes of the flow projection (COM-2883).
LOSS_OUTCOME_CLASSES: tuple[str, ...] = (
    "no_file_edits",
    "concurrent_change_refused",
    "plan_superseded",
    "gate_refusal",
    "provider_failure",
    "time_limit",
    "failed_criterion",
    "unverifiable",
)
_LOSS_OUTCOME_SET = frozenset(LOSS_OUTCOME_CLASSES)


@implements("COM-1745")
def loss_ledger_path(project_path: Any) -> Path:
    """Path to the project's KPI loss ledger (``runtime/loss_ledger.jsonl``)."""
    return Path(project_path) / "runtime" / LOSS_LEDGER_FILE


@implements("COM-1745")
def read_loss_ledger(project_path: Any) -> list[dict[str, Any]]:
    """Read all recorded loss ledger entries for ``project_path``."""
    path = loss_ledger_path(project_path)
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except ValueError:
            continue
        if isinstance(row, dict):
            entries.append(row)
    return entries


@implements("COM-1745")
def append_loss_ledger_entry(
    project_path: Any, entry: dict[str, Any]
) -> dict[str, Any]:
    """Append one JSONL entry to ``runtime/loss_ledger.jsonl``."""
    path = loss_ledger_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


def _load_flow_projection(project_path: Any) -> dict[str, Any]:
    """Read the materialized flow projection without scanning the journal."""
    path = Path(project_path) / "runtime" / "flow_projection.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
    try:
        from src.journal import projections
        from src.journal.projections.cache import ProjectionCache

        merged = projections.get_merged_projections()
        for key in ("flow", "flow_projection"):
            proj = merged.get(key)
            if proj is not None:
                state = ProjectionCache(project_path).committed(proj)
                return state if isinstance(state, dict) else {}
    except Exception:
        return {}
    return {}


@implements("COM-1745")
def candidate_cause_from_flow_projection(
    projection: dict[str, Any] | None,
) -> tuple[str, dict[str, int]]:
    """Select the dominant non-done outcome class from the flow projection (COM-2883).

    Reads only the supplied materialized projection dict (never scans the journal).
    Returns ``(candidate_cause, outcome_counts)``.
    """
    counts: dict[str, int] = {}
    if isinstance(projection, dict):
        for key in ("attempts", "coder_attempts", "verifications"):
            records = projection.get(key)
            if isinstance(records, dict):
                iter_recs: Any = records.values()
            elif isinstance(records, list):
                iter_recs = records
            else:
                iter_recs = ()
            for rec in iter_recs:
                if not isinstance(rec, dict):
                    continue
                raw = (
                    rec.get("outcome")
                    or rec.get("outcome_class")
                    or rec.get("verdict")
                    or rec.get("status")
                )
                norm = str(raw or "").strip().lower().replace(" ", "_")
                if norm in _LOSS_OUTCOME_SET:
                    counts[norm] = counts.get(norm, 0) + 1
        if not counts:
            oc = projection.get("outcome_counts")
            if isinstance(oc, dict):
                buckets = (
                    list(oc.values())
                    if any(isinstance(v, dict) for v in oc.values())
                    else [oc]
                )
                for bucket in buckets:
                    if not isinstance(bucket, dict):
                        continue
                    for raw_cls, raw_cnt in bucket.items():
                        norm = str(raw_cls or "").strip().lower().replace(" ", "_")
                        if (
                            norm in _LOSS_OUTCOME_SET
                            and isinstance(raw_cnt, (int, float))
                            and not isinstance(raw_cnt, bool)
                            and raw_cnt > 0
                        ):
                            counts[norm] = counts.get(norm, 0) + int(raw_cnt)
    if not counts:
        return "unknown", {}
    order = {name: idx for idx, name in enumerate(LOSS_OUTCOME_CLASSES)}
    best = max(
        counts,
        key=lambda cls: (counts[cls], -order.get(cls, len(LOSS_OUTCOME_CLASSES))),
    )
    return best, counts


@implements("COM-1745")
def close_open_kpi_breach_questions(project_path: Any) -> list[str]:
    """Close any existing open ``kpi_breach`` questions as obsolete (COM-1745, E5, A3)."""
    from src.agents.questions import QuestionList

    questions = QuestionList(Path(project_path))
    closed: list[str] = []
    for q in questions.list_open():
        ctx = q.context or {}
        if (
            ctx.get("kind") == "kpi_breach"
            or (q.source or "").startswith("kpi-breach:")
            or q.rule == "COM-1745"
        ):
            updated = questions.close_obsolete(
                q.id,
                "KPI breaches are recorded in the loss ledger (COM-1745)",
            )
            if updated is not None:
                closed.append(q.id)
    return closed


@implements("COM-1745")
def raise_kpi_breach(
    project_path: Any,
    kpis: dict[str, dict[str, Any]],
    *,
    flow_projection: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Ops tick, after materialization: a KPI in breach writes one entry to
    the loss ledger with a candidate cause from the flow projection outcome
    classes, asks no breach question, and closes any open KPI breach
    questions. A persisting breach (``breach_open`` already true) writes no
    duplicate entry. Breaching KPIs of one cause (the same formula over the
    same window with the same value) share one loss ledger entry naming all
    of them. Returns the ids of the KPIs recorded in the loss ledger.

    """
    from src.storage.atomic_write import atomic_write_text

    close_open_kpi_breach_questions(project_path)
    causes: dict[tuple[str, str, float], list[str]] = {}
    for kpi_id, entry in kpis.items():
        if not entry.get("deviation") or entry.get("value") is None:
            continue
        if entry.get("breach_open"):
            continue
        cause = (
            " ".join(str(entry.get("formula") or kpi_id).split()),
            str(entry.get("window") or ""),
            entry["value"],
        )
        causes.setdefault(cause, []).append(kpi_id)
    if not causes:
        return []
    proj = (
        flow_projection
        if flow_projection is not None
        else _load_flow_projection(project_path)
    )
    candidate_cause, outcome_counts = candidate_cause_from_flow_projection(proj)
    ts = (now or datetime.now(UTC)).isoformat()
    raised: list[str] = []
    for (formula, window, value), ids in causes.items():
        first = kpis[ids[0]]
        role = str(first.get("owner_role") or "owner")
        loss_entry: dict[str, Any] = {
            "ts": ts,
            "kpi": ids[0],
            "kpis": ids,
            "owner_role": role,
            "value": value,
            "target": first.get("target"),
            "direction": first.get("direction"),
            "window": window,
            "formula": formula,
            "candidate_cause": candidate_cause,
            "outcome_counts": outcome_counts,
        }
        if first.get("trailing_baseline") is not None:
            loss_entry["trailing_baseline"] = first.get("trailing_baseline")
        append_loss_ledger_entry(project_path, loss_entry)
        for i in ids:
            kpis[i]["breach_open"] = True
        raised.extend(ids)
    if raised:
        out = Path(project_path) / "runtime" / "kpi_values.json"
        if out.exists():
            prev_store = _read_previous_store(project_path)
            prev_kpis = prev_store.get("kpis")
            if isinstance(prev_kpis, dict):
                for i in raised:
                    if isinstance(prev_kpis.get(i), dict):
                        prev_kpis[i]["breach_open"] = True
                atomic_write_text(out, json.dumps(prev_store, indent=2))
    return raised


@implements("COM-1393")
def provider_transport_failure_rate(
    project_path: Any, window_hours: float = 1.0
) -> dict[str, float]:
    """Provider transport failures per hour per role; the norm is 0.

    Counts ``llm/call-failed`` events flagged ``transport`` (errors classified
    as transport failures by COM-1391) inside the window.


    """
    from datetime import datetime, timedelta

    from src.journal.reader import JournalReader

    since = (datetime.now(UTC) - timedelta(hours=window_hours)).isoformat()
    counts: dict[str, int] = {}
    for ev in JournalReader(project_path).iter_events(
        kinds=["llm/call-failed"], since_ts=since
    ):
        data = getattr(ev, "data", None) or getattr(ev, "payload", None) or {}
        if data.get("transport"):
            role = str(data.get("role") or "unknown")
            counts[role] = counts.get(role, 0) + 1
    return {role: n / window_hours for role, n in counts.items()}


@implements("COM-2341.read_operator_kpis")
def read_operator_kpis(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Operator KPIs from recorded per-source data (read-only).

    Each record: ``source_id``, ``confirmed`` (bool), ``cost_usd`` and/or
    ``equivalent_cost_usd`` (the equivalent cost wins when recorded), and
    ``stage_minutes`` ({stage: minutes}). Cost per confirmed source is the
    total cost of all records divided by the number of confirmed sources
    (None when none is confirmed); the lead time per stage is the median of
    the recorded minutes of that stage.


    """
    total = 0.0
    confirmed: set[str] = set()
    by_stage: dict[str, list[float]] = {}
    for rec in records:
        cost = rec.get("equivalent_cost_usd")
        if cost is None:
            cost = rec.get("cost_usd")
        total += float(cost or 0.0)
        if rec.get("confirmed"):
            confirmed.add(str(rec.get("source_id")))
        for stage, minutes in (rec.get("stage_minutes") or {}).items():
            by_stage.setdefault(str(stage), []).append(float(minutes))
    return {
        "cost_per_confirmed_source": (
            round(total / len(confirmed), 6) if confirmed else None
        ),
        "confirmed_sources": len(confirmed),
        "median_lead_time_minutes": {
            stage: median(vals) for stage, vals in sorted(by_stage.items())
        },
    }
