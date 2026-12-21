"""MCP module: connectivity metrics calculation and snapshots."""

import sqlite3
import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from src.config import get_logger
from src.config.methodology import (
    Methodology,
    get_aspect,
    get_element_type,
    get_relationship_type,
)
from src.storage.adapter import StorageAdapter
from src.storage.models import ElementStatus, ElementSummary
from src.storage.queries import load_all_elements
from src.storage.relationships import compute_suspect_state
from src.tracing import implements

logger = get_logger(__name__)


# ------------------------------------------------------------------
# Metrics
# ------------------------------------------------------------------


@implements(
    "WID-060",
    "CON-059",
    "WID-086",
    "CON-058",
    "CON-032",
    note="completeness is its own figure, never coverage:; code coverage counts elements with an @implements; links per (non-deprecated) element of the aspect.; the aspect dashboard's columns.",
)
class AspectCoverage(BaseModel):
    """Coverage of a single specification aspect."""

    aspect_id: str
    aspect_name: str
    total_elements: int = 0
    covered_elements: int = 0
    uncovered_count: int = 0
    coverage_ratio: float | None = None

    # elements with >= 1 acceptance criterion, all passed at the last verify.
    completeness_elements: int = 0
    completeness_ratio: float | None = None
    # True when no element of the aspect has a verify record (CON-060).
    no_verify_records: bool = True

    # marker; test coverage (completeness_elements) counts elements whose
    # acceptance criteria passed. ``code_ratio`` is None when the aspect has
    # no marker at all ("no data", never a hole).
    code_elements: int = 0
    code_ratio: float | None = None

    avg_inner_links: float = 0.0
    avg_outer_links: float = 0.0

    requirements: int = 0
    reviewed_ratio: float | None = None
    verified_design_ratio: float | None = None
    verified_run_ratio: float | None = None
    # True when no element of the aspect has an @implements operation.
    verified_run_na: bool = True
    verified_run_unverified_since: "UnverifiedSince | None" = None


@implements("CON-032")
class UnverifiedSince(BaseModel):
    """Elements with no ok event on the host since their last change."""

    # Short deployed commit of the latest change; "unknown" when no snapshot maps.
    revision: str
    element_ids: list[str] = Field(default_factory=list)


AspectCoverage.model_rebuild()


@implements(
    "CON-058",
    "CON-032",
    "CON-059",
    "CON-060",
    "FIE-027",
    "COM-2009",
    "GAU-002",
    "COM-573",
    note="whole-model figures, same rules as per aspect.; whole-model values of the same figures (all aspects).; element id -> every acceptance criterion passed its; elements with criteria but no verify record at all.; the elements behind the two counts above, from the same pass.; spec_relationships_total counter, label rel_type:; metric element id -> event count over the window;; alert id -> computed value is above its `threshold`.; metric ids whose value is unavailable (storage down).",
)
class MetricsReport(BaseModel):
    """Report with specification metrics."""

    total_elements: int = 0
    total_relationships: int = 0
    cross_aspect_relationships: int = 0
    connectivity_index: float = 0.0

    avg_inner_links: float = 0.0
    avg_outer_links: float = 0.0
    orphan_elements: int = 0
    unparented_elements: int = 0
    unparented_by_aspect: dict[str, int] = Field(default_factory=dict)
    coverage_ratio: float = 0.0
    coverage_by_aspect: list[AspectCoverage] = Field(default_factory=list)

    all_aspects: AspectCoverage | None = None
    host: str | None = None
    aspects: dict[str, int] = Field(default_factory=dict)
    by_status: dict[str, int] = Field(default_factory=dict)

    # last verify; only elements that carry acceptance criteria are listed.
    acceptance_passed: dict[str, bool] = Field(default_factory=dict)

    acceptance_unverified: list[str] = Field(default_factory=list)

    # Cycle metrics.
    bugs_total: int = 0
    bugs_open: int = 0
    bugs_reviewed: int = 0
    bugs_confirmed: int = 0
    bugs_resolved: int = 0
    bugs_critical: int = 0
    bugs_high: int = 0
    bugs_medium: int = 0
    bugs_low: int = 0
    cycles_completed: int = 0
    cycles_failed: int = 0
    last_loop_duration_seconds: float = 0.0
    last_loop_ts: str = ""
    requirements_with_bugs: int = 0
    modules_with_errors: int = 0

    suspect_relationships: int = 0

    suspect_element_ids: list[str] = Field(default_factory=list)
    orphan_element_ids: list[str] = Field(default_factory=list)

    # rel_type -> number of relationship entries of that type.
    relationships_by_type: dict[str, int] = Field(default_factory=dict)

    # None when no operation event of a measured element falls in it.
    runtime_values: dict[str, int | None] = Field(default_factory=dict)

    alerts_firing: dict[str, bool] = Field(default_factory=dict)

    runtime_unavailable: list[str] = Field(default_factory=list)


_DEFAULT_WINDOW_MS = 3_600_000


@implements("COM-573", "COM-2423.stamp_event_origin", silent=True)
def _runtime_values(
    storage: StorageAdapter, elements, window_ms: int, now_ms: int | None
) -> tuple[dict[str, int | None], dict[str, bool], list[str]]:
    """Aggregate operation events per metric over its ``measures`` targets.


    An event counts for a target when its address is the target itself or one
    of its operations (``<target>.<operation>``). The value never comes from
    the metric element's own text.



    """
    from src.mcp.runtime_tools import query_runtime

    measuring_elements = [e for e in elements if e.relationships.get("measures")]
    measuring = {
        e.id: [r.target for r in e.relationships["measures"]]
        for e in measuring_elements
    }
    if not measuring:
        return {}, {}, []
    windows = {
        e.id: int(e.attributes.get("window_ms") or window_ms)
        for e in measuring_elements
    }
    aspects_dir = getattr(storage, "_aspects_path", Path.cwd() / "aspects")
    project_path = Path(aspects_dir).parent
    aggregates = {
        e.id: e.attributes.get("aggregate", "count") for e in measuring_elements
    }
    if now_ms is None:
        now_ms = int(datetime.now(UTC).timestamp() * 1000)

    def _iso(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000, UTC).isoformat()

    def _ms(ts: str) -> int:
        try:
            return int(datetime.fromisoformat(ts).timestamp() * 1000)
        except (TypeError, ValueError):
            return 0

    try:
        # query_runtime (COM-843) bounds ``ts`` by ISO ``since``/``until`` and
        # returns op_events rows (``ts``, ``element_id``, ``outcome`` …).
        # Every page of the window is read: a single page would drop live events
        # behind newer ones and understate the value (COM-573).
        events: list[dict] = []
        since_ts = _iso(now_ms - max(windows.values()))
        until_ts = _iso(now_ms)
        cursor: int | None = None
        while True:
            page = query_runtime(
                project_path,
                since=since_ts,
                until=until_ts,
                limit=2000,
                cursor=cursor,
            )
            events.extend(
                ev for ev in page.get("events", []) if ev.get("origin") == "live"
            )
            cursor = page.get("next_cursor")
            if cursor is None:
                break
    except (sqlite3.Error, OSError):
        # Storage unavailable: no value, no alert, never a previous value.
        return {}, {}, sorted(measuring)
    # Per event, once: its time and every address it counts for (the address
    # itself and each prefix before a ".").
    timed = []
    for ev in events:
        raw_eid = ev.get("element_id")
        address = str(raw_eid or "")
        counts_for = {address[:i] for i, c in enumerate(address) if c == "."}
        if raw_eid is not None:
            counts_for.add(str(raw_eid))
        timed.append((ev, _ms(ev.get("ts") or ""), counts_for))
    values: dict[str, int | None] = {}
    for metric_id, targets in measuring.items():
        since = now_ms - windows[metric_id]
        target_set = set(targets)
        matched = [
            ev
            for ev, ms, counts_for in timed
            if ms >= since and not counts_for.isdisjoint(target_set)
        ]
        if aggregates[metric_id] == "errors":
            matched = [ev for ev in matched if ev.get("outcome") != "ok"]
        values[metric_id] = len(matched) or None
    alerts = {}
    for e in measuring_elements:
        threshold = e.attributes.get("threshold")
        if threshold is not None:
            value = values[e.id]
            alerts[e.id] = value is not None and value > float(threshold)
    return values, alerts, []


#: (resolved project, kinds) -> (last seq read, every event of those kinds up to it).
_HELD_EVENTS: dict[tuple[str, tuple[str, ...]], tuple[int, list]] = {}
_HELD_EVENTS_LOCK = threading.Lock()


@implements("COM-2237", "MOD-005.update_metrics_incrementally")
def _held_events(project_path: Path, kinds: tuple[str, ...]) -> list:
    """Every journal event of ``kinds`` in seq order, archive included.

    The events are held between calls; only those past the held seq are read
    and decoded, so a recompute does not re-read the whole journal history.



    """
    from src.journal import store
    from src.journal.reader import read_events

    key = (str(Path(project_path).resolve()), tuple(sorted(kinds)))
    with _HELD_EVENTS_LOCK:
        last, events = _HELD_EVENTS.get(key, (0, []))
        if store.last_seq(project_path) < last:
            last, events = 0, []  # the journal was replaced: read it whole
        new = read_events(project_path, kinds=key[1], min_seq=last + 1)
        if new:
            events = [*events, *new]
            last = new[-1].seq
        _HELD_EVENTS[key] = (last, events)
    return events


@implements("CON-059", "CON-060", "REQ-099")
def _acceptance_completeness(
    storage: StorageAdapter, elements
) -> tuple[dict[str, bool], list[str]]:
    """Per element: did every acceptance criterion pass its last verify.

    One journal read of the verify kinds for the whole project, folded oldest
    first with the same rule as the element's own run-time text
    (``element_runtime_text``): a verify event settles every criterion of each
    element it touches, ``failed_ac`` marking the failed ones.




    """
    from src.mcp.journal_tools import _VERIFY_KINDS

    criteria = {
        e.id: [
            ac["id"]
            for ac in (e.attributes or {}).get("acceptance") or []
            if isinstance(ac, dict) and ac.get("id")
        ]
        for e in elements
    }
    criteria = {eid: acs for eid, acs in criteria.items() if acs}
    if not criteria:
        return {}, []
    aspects_dir = getattr(storage, "_aspects_path", Path.cwd() / "aspects")
    project_path = Path(aspects_dir).parent
    last: dict[str, dict[str, bool]] = {}
    if (project_path / "journal").is_dir():
        for event in _held_events(project_path, _VERIFY_KINDS):
            failed = {str(a) for a in (event.payload or {}).get("failed_ac") or []}
            for eid in event.elements:
                if eid in criteria:
                    last[eid] = {ac: ac not in failed for ac in criteria[eid]}
    passed = {eid: eid in last and all(last[eid].values()) for eid in criteria}
    return passed, sorted(eid for eid in criteria if eid not in last)


_ALL_ASPECTS = "*"


#: Journal kind of one run's code-change snapshot: ``payload.commit`` and the
#: changed ``payload.files``, the host's deployed commit;
#: ``elements`` may name the changed elements directly.
CODE_CHANGED_KIND = "code/changed"
#: Journal kind of one deploy record: ``payload`` {host, commit, deployed_at}.
HOST_DEPLOYED_KIND = "host/deployed"


def _when(ts: object) -> datetime | None:
    """ISO timestamp (``Z`` or offset, naive read as UTC) -> aware datetime."""
    try:
        moment = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


#: resolved project -> file -> (mtime_ns, size, markers); a marker is
#: (element id, form, bound to a symbol). Only changed files are read again.
_HELD_MARKERS: dict[str, dict[str, tuple[int, int, tuple]]] = {}
#: Inside one ``compute_metrics`` call: resolved project -> its scan rows, so
#: the marker readers of that call share a single walk of the code tree.
_SCAN_IN_CALL: ContextVar[dict[str, list] | None] = ContextVar(
    "metrics_marker_scan", default=None
)


@implements("COM-2237", "MOD-005.update_metrics_incrementally", "COM-647")
def _held_marker_scan(project_path: Path) -> list[tuple[str, tuple]]:
    """(path relative to its base, markers) per code file, off the held per-file scan.

    One walk with a stat per file; a file is read and parsed only when its mtime
    or size changed, so the three marker readers below share one cheap pass
    instead of each re-reading the whole code tree.

    """
    from src.code_index.markers import (
        code_file_types,
        resolve_code_roots,
        resolve_marker_symbol,
        scan_comment_markers,
        scan_markers,
    )
    from src.link_drift import _walk_pruned

    root = Path(project_path).resolve()
    in_call = _SCAN_IN_CALL.get()
    if in_call is not None and str(root) in in_call:
        return in_call[str(root)]
    types = code_file_types(root)
    held = _HELD_MARKERS.setdefault(str(root), {})
    fresh: dict[str, tuple[int, int, tuple]] = {}
    rows: list[tuple[str, tuple]] = []
    for code_root in resolve_code_roots(root):
        base = root if code_root.is_relative_to(root) else code_root
        for path in _walk_pruned(code_root):
            if path.suffix not in types:
                continue
            try:
                stat = path.stat()
                key = str(path)
                hit = held.get(key)
                if hit is not None and hit[:2] == (stat.st_mtime_ns, stat.st_size):
                    entry = hit
                else:
                    text = path.read_text(encoding="utf-8", errors="ignore")
                    entry = (
                        stat.st_mtime_ns,
                        stat.st_size,
                        tuple(
                            (
                                m.element_id,
                                m.form,
                                bool(resolve_marker_symbol(text, m.line))
                                if m.form != "jsx"
                                else False,
                            )
                            for m in (
                                *scan_comment_markers(text),
                                *scan_markers(text, key),
                            )
                        ),
                    )
            except OSError:
                continue  # removed during the walk
            fresh[key] = entry
            rows.append((path.relative_to(base).as_posix(), entry[2]))
    held.clear()  # drops deleted files
    held.update(fresh)
    if in_call is not None:
        in_call[str(root)] = rows
    return rows


@implements("COM-1055")
def _implements_by_file(project_path: Path) -> dict[str, set[str]]:
    """Source file (relative to the project) -> element ids it ``@implements``.

    Reads the project's code roots (``resolve_code_roots``), never a fixed ``src``.


    """
    by_file: dict[str, set[str]] = {}
    for rel, markers in _held_marker_scan(project_path):
        for element_id, form, _ in markers:
            if form in ("comment", "decorator"):
                by_file.setdefault(rel, set()).add(element_id.partition(".")[0])
    return by_file


def _bound_addresses(project_path: Path) -> set[str]:
    """Every ``@implements`` address bound to a symbol (as ``scan_implements_markers``)."""
    return {
        element_id
        for _, markers in _held_marker_scan(project_path)
        for element_id, form, bound in markers
        if form != "jsx" and bound
    }


@implements("WID-086")
def _marked_element_ids(storage: StorageAdapter, elements) -> set[str]:
    """Ids of the elements carrying an ``@implements`` marker in the code."""
    aspects_dir = getattr(storage, "_aspects_path", Path.cwd() / "aspects")
    project_path = Path(aspects_dir).parent
    known = {e.id for e in elements}
    return {a.partition(".")[0] for a in _bound_addresses(project_path)} & known


@implements(
    "REQ-105",
    "REQ-106",
    "CON-032",
    "CON-059",
    "COM-2423.stamp_event_origin",
    silent=True,
)
def _run_verification(
    storage: StorageAdapter, elements, host: str | None
) -> tuple[dict[str, bool], dict[str, str | None], str]:
    """Per element with an ``@implements`` operation: ok event on ``host`` since its change.


    Returns (element id -> verified, element id -> deployed commit in which
    its implementation last changed (None = unknown), host used). The operation map
    comes from the code's ``@implements("<ID>.<op>")`` markers, the logged
    ``<ID>.<op>`` addresses and the elements' declared ``operations``; the change
    revision from the journal's ``code/changed`` snapshots (their files mapped
    to elements through the same markers); the moment a revision reached the
    host from its deploy records (``host/deployed`` events and the host's own
    ``revision``/``deployed_at`` as list_hosts returns them); the events from
    the host's ``op_events``. A new revision invalidates only the elements
    whose implementation changed in it.





    """
    from src.journal import store
    from src.journal.store import default_host
    from src.mcp.runtime_tools import query_runtime

    aspects_dir = getattr(storage, "_aspects_path", Path.cwd() / "aspects")
    project_path = Path(aspects_dir).parent
    host = host or default_host(project_path)
    known = {e.id for e in elements}
    ops: dict[str, set[str]] = {}
    for address in _bound_addresses(project_path):
        element_id, _, operation = address.partition(".")
        if operation and element_id in known:
            ops.setdefault(element_id, set()).add(operation)
    for e in elements:
        for op in (e.attributes or {}).get("operations") or []:
            name = str(op.get("name") or "").strip() if isinstance(op, dict) else ""
            if name:
                ops.setdefault(e.id, set()).add(name)
    try:
        logged = query_runtime(project_path, limit=2000).get("events", [])
    except (sqlite3.Error, OSError):
        logged = []
    logged = [event for event in logged if event.get("origin") == "live"]
    # Elements reachable from the operation addresses logged on the host.
    for ev in logged:
        eid, _, dotted = str(ev.get("element_id") or "").partition(".")
        operation = ev.get("operation") or dotted
        if ev.get("host") == host and eid in known and operation:
            ops.setdefault(eid, set()).add(operation)
    if not ops:
        return {}, {}, host

    changed_rev: dict[str, str] = {}
    deployed: dict[str, datetime] = {}
    for e in elements:
        attrs = e.attributes or {}
        if e.id == host and attrs.get("commit"):
            moment = _when(attrs.get("deployed_at"))
            if moment is not None:
                deployed[str(attrs["commit"])] = moment
    if store.db_path(project_path).is_file():
        by_file = _implements_by_file(project_path)
        for event in _held_events(
            project_path, (CODE_CHANGED_KIND, HOST_DEPLOYED_KIND)
        ):
            payload = event.payload or {}
            if not payload.get("commit"):
                continue
            revision = str(payload["commit"])
            if event.kind == HOST_DEPLOYED_KIND:
                moment = _when(payload.get("deployed_at") or event.ts)
                if payload.get("host") == host and moment is not None:
                    # The first deploy of a revision is when it reached the host.
                    deployed[revision] = min(deployed.get(revision, moment), moment)
                continue
            touched = set(event.elements)
            for file in payload.get("files") or []:
                touched |= by_file.get(str(file), set())
            for eid in touched & set(ops):
                changed_rev[eid] = revision

    events = [ev for ev in logged if ev.get("outcome") == "ok"]
    ok_ts: dict[tuple[str, str], list[datetime]] = {}
    for ev in events:
        moment = _when(ev.get("ts"))
        if ev.get("host") == host and ev.get("outcome") == "ok" and moment is not None:
            eid, _, dotted = str(ev.get("element_id") or "").partition(".")
            operation = ev.get("operation") or dotted
            ok_ts.setdefault((eid, operation), []).append(moment)

    def _verified(eid: str) -> bool:
        since: datetime | None = None
        if eid in changed_rev:
            since = deployed.get(changed_rev[eid])
            if since is None:
                return False  # the changed implementation is not on the host yet
        return any(
            since is None or ts >= since
            for op in ops[eid]
            for ts in ok_ts.get((eid, op), [])
        )

    verified = {eid: _verified(eid) for eid in ops}
    return verified, {eid: changed_rev.get(eid) for eid in ops}, host


@implements("REQ-106")
def _unverified_since_label(commits: list[str | None]) -> str:
    """Short commit of the last mapped change; "unknown" when none maps (never 0)."""
    known = [c for c in commits if c]
    return known[-1][:7] if known else "unknown"


@implements("CON-058")
def _average_links(elements) -> tuple[dict[str, float], dict[str, float]]:
    """Average inner/outer links per element, per aspect and for all (``*``).

    Counted once at the stored source; parent/children and deprecated
    elements (as source or target) are excluded, also from the denominator.


    """
    live = {e.id: e.aspect for e in elements if e.status != ElementStatus.DEPRECATED}
    size: dict[str, int] = {_ALL_ASPECTS: len(live)}
    inner: dict[str, int] = {}
    outer: dict[str, int] = {}
    for aspect in live.values():
        size[aspect] = size.get(aspect, 0) + 1
    for e in elements:
        if e.id not in live:
            continue
        for entries in e.relationships.values():
            for entry in entries:
                target_aspect = live.get(entry.target)
                if target_aspect is None:
                    continue
                bucket = inner if target_aspect == e.aspect else outer
                for key in (e.aspect, _ALL_ASPECTS):
                    bucket[key] = bucket.get(key, 0) + 1
    return (
        {k: round(inner.get(k, 0) / n, 4) for k, n in size.items()},
        {k: round(outer.get(k, 0) / n, 4) for k, n in size.items()},
    )


#: resolved project -> id -> (summary revision, parsed element). The summary
#: includes structural links, which are intentionally absent from content_hash.
_HELD_ELEMENTS: dict[str, dict[str, tuple[object, object]]] = {}


@implements("COM-2237", "REQ-409", silent=True)
def summary_revision(summary: ElementSummary) -> tuple:
    """Lightweight hashable fingerprint of ``summary`` without JSON serialization."""
    rels = (
        tuple(
            (
                rel_type,
                tuple(
                    (
                        r.role,
                        r.target,
                        r.record_id,
                        r.linked_at,
                        r.source_version,
                        r.target_version,
                        r.confirmed_by,
                        r.confirmed_at,
                        r.state,
                        r.resolved_at,
                        r.resolved_by,
                    )
                    for r in entries
                ),
            )
            for rel_type, entries in sorted(summary.relationships.items())
        )
        if summary.relationships
        else ()
    )
    content_key = (
        summary.content_hash
        if summary.content_hash is not None
        else (summary.title, repr(summary.attributes))
    )
    return (
        summary.id,
        summary.aspect,
        summary.element_type,
        summary.status,
        content_key,
        summary.parent,
        tuple(summary.children) if summary.children else (),
        rels,
        tuple(summary.tags) if summary.tags else (),
        tuple(summary.derived_from) if summary.derived_from else (),
        tuple(summary.covered_by) if summary.covered_by else (),
        repr(summary.implementation_architect)
        if summary.implementation_architect is not None
        else None,
    )


@dataclass
@implements("COM-2237", note="held counters and their element dependencies.")
class _ModelContributions:
    """"""

    versions: dict[str, object] = field(default_factory=dict)
    contributions: dict[str, Counter] = field(default_factory=dict)
    targets: dict[str, set[str]] = field(default_factory=dict)
    dependents: dict[str, set[str]] = field(default_factory=dict)
    totals: Counter = field(default_factory=Counter)


_HELD_MODEL_CONTRIBUTIONS: dict[str, _ModelContributions] = {}
_MODEL_CONTRIBUTIONS_LOCK = threading.Lock()


@implements("COM-2237", note="one element's additive model metrics.")
def _element_contribution(element, aspect_by_id: dict, version_map: dict) -> Counter:
    """"""
    counts = Counter(
        {("aspects", element.aspect): 1, ("by_status", element.status.value): 1}
    )
    counts["totals", "relationships"] = bool(element.parent) + len(element.children)
    if element.parent or element.children or element.relationships:
        counts["covered", element.aspect] = 1
    for rel_type, entries in element.relationships.items():
        counts["relationship_type_sources", rel_type] = 1
        counts["totals", "relationships"] += len(entries)
        counts["relationship_types", rel_type] += len(entries)
        for entry in entries:
            target_aspect = aspect_by_id.get(entry.target)
            if target_aspect is not None and target_aspect != element.aspect:
                counts["totals", "cross_aspect"] += 1
            if compute_suspect_state(
                entry,
                source_id=element.id,
                target_id=entry.target,
                version_map=version_map,
            )["suspect"]:
                counts["totals", "suspect"] += 1
                counts["suspect_elements", element.id] = 1
    return counts


@implements("COM-2237", "MOD-005.update_metrics_incrementally", "REQ-409", silent=True)
def _model_contributions(
    storage, elements, version_map: dict, revisions: dict
) -> Counter:
    """Update changed contributions, including links to changed targets."""
    from src.journal import seq_cache

    project_path = getattr(storage, "_project_path", None)
    with _MODEL_CONTRIBUTIONS_LOCK:
        held = (
            _HELD_MODEL_CONTRIBUTIONS.setdefault(
                seq_cache._resolved(project_path), _ModelContributions()
            )
            if project_path is not None
            else _ModelContributions()
        )
        versions = {e.id: revisions[e.id] for e in elements}
        changed = {
            eid
            for eid in held.versions.keys() | versions.keys()
            if held.versions.get(eid) != versions.get(eid)
        }
        affected = changed | {
            source for target in changed for source in held.dependents.get(target, ())
        }
        for eid in affected:
            held.totals.subtract(held.contributions.pop(eid, {}))
            for target in held.targets.pop(eid, ()):
                held.dependents[target].discard(eid)
                if not held.dependents[target]:
                    del held.dependents[target]
        by_id = {e.id: e for e in elements}
        aspect_by_id = {e.id: e.aspect for e in elements}
        for eid in affected & by_id.keys():
            element = by_id[eid]
            contribution = _element_contribution(element, aspect_by_id, version_map)
            held.contributions[eid] = contribution
            held.totals.update(contribution)
            held.targets[eid] = {
                entry.target
                for entries in element.relationships.values()
                for entry in entries
            }
            for target in held.targets[eid]:
                held.dependents.setdefault(target, set()).add(eid)
        held.versions = versions
        held.totals = +held.totals
        return held.totals.copy()


@implements("COM-2237", "MOD-005.update_metrics_incrementally", "REQ-409")
def _load_elements_incremental(
    storage: StorageAdapter, summaries, *, revisions: dict[str, tuple] | None = None
) -> list:
    """Elements for ``summaries``, re-reading only those changed since the last call.

    Same result as ``load_all_elements``; nothing is held without a project path.



    """
    from src.journal import seq_cache

    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return load_all_elements(storage)
    held = _HELD_ELEMENTS.setdefault(seq_cache._resolved(project_path), {})
    fresh: dict[str, tuple[object, object]] = {}
    for summary in summaries:
        revision = (
            revisions[summary.id]
            if revisions is not None and summary.id in revisions
            else summary_revision(summary)
        )
        hit = held.get(summary.id)
        if hit is not None and hit[0] == revision:
            fresh[summary.id] = hit
            continue
        try:
            fresh[summary.id] = (revision, storage.read_element(summary.id))
        except Exception:
            pass  # skip corrupted/unreadable elements
    held.clear()  # drops deleted elements
    held.update(fresh)
    return [el for _, el in fresh.values()]


@implements(
    "MOD-005.compute_metrics",
    "COM-573.compute_metrics",
    "GAU-001",
    "GAU-003",
    "GAU-004",
    "COM-2237",
)
def compute_metrics(
    storage: StorageAdapter,
    *,
    window_ms: int = _DEFAULT_WINDOW_MS,
    now_ms: int | None = None,
    host: str | None = None,
) -> MetricsReport:
    """Compute metrics for the current specification state.

    ``host`` selects the stand the run figures are computed for (default: the
    project's single stand); every aspect and ``all_aspects`` use it.







    """
    token = _SCAN_IN_CALL.set({})
    try:
        return _compute_metrics(storage, window_ms=window_ms, now_ms=now_ms, host=host)
    finally:
        _SCAN_IN_CALL.reset(token)


@implements(
    "REQ-037",
    "FIE-027",
    "GAU-002",
    "MOD-005",
    "COM-2237",
    note="id -> current content hash, already resident in; ): SRC sources and; replace only changed per-element contributions.",
)
def _compute_metrics(
    storage: StorageAdapter,
    *,
    window_ms: int,
    now_ms: int | None,
    host: str | None,
) -> MetricsReport:
    all_summaries = storage.list_all()
    total_elements = len(all_summaries)

    if total_elements == 0:
        return MetricsReport()

    # Collect full elements — the only per-project read: every other lookup
    # below (aspect, cross-aspect check, suspect state) is served from maps
    # built off this one pass, not from re-reading elements one at a time.
    #

    revisions = {s.id: summary_revision(s) for s in all_summaries}
    elements = _load_elements_incremental(storage, all_summaries, revisions=revisions)

    # the summary cache above; the join key for suspect-link detection below
    # costs no extra element content reads.
    version_map = {s.id: s.content_hash for s in all_summaries}
    contributions = _model_contributions(
        storage,
        elements,
        version_map,
        revisions,
    )

    def _counts(group: str) -> dict[str, int]:
        return {key: n for (bucket, key), n in contributions.items() if bucket == group}

    total_relationships = contributions["totals", "relationships"]
    cross_aspect_relationships = contributions["totals", "cross_aspect"]
    suspect_relationships = contributions["totals", "suspect"]
    suspect_element_ids = _counts("suspect_elements")
    relationships_by_type = _counts("relationship_types")
    for rel_type in _counts("relationship_type_sources"):
        relationships_by_type.setdefault(rel_type, 0)
    aspects_count = _counts("aspects")
    covered_by_aspect = _counts("covered")
    by_status = _counts("by_status")

    avg_inner, avg_outer = _average_links(elements)

    # Connectivity index
    connectivity_index = (
        cross_aspect_relationships / total_elements if total_elements > 0 else 0.0
    )

    # Orphans — live elements only (
    # deprecated elements need no structural relationships.
    orphan_element_ids = [
        e.id
        for e in elements
        if not e.id.startswith("SRC-")
        and e.status.value != "deprecated"
        and not e.parent
        and not e.children
        and not e.relationships
    ]
    orphan_elements = len(orphan_element_ids)

    # Unparented — elements without parent in hierarchical aspects.
    # Root types are derived from methodology: first element_type in each aspect.
    from src.config.methodology import get_root_types, load_methodology

    _ROOT_TYPES: set[str] = set()
    method = None
    try:
        # Derive methodology path from storage's project directory
        aspects_dir = getattr(storage, "_aspects_path", Path.cwd() / "aspects")
        method_path = Path(aspects_dir).parent / "methodology.yaml"
        if method_path.exists():
            method = load_methodology(method_path)
            _ROOT_TYPES = get_root_types(method)
    except Exception:
        pass
    if not _ROOT_TYPES:
        _ROOT_TYPES = {"source"}
    unparented = 0
    unparented_by_aspect: dict[str, int] = {}
    for e in elements:
        if e.id.startswith("SRC-"):
            continue
        if e.element_type in _ROOT_TYPES:
            continue
        if e.parent:
            continue
        unparented += 1
        unparented_by_aspect[e.aspect] = unparented_by_aspect.get(e.aspect, 0) + 1

    # Coverage — count reviewed, tested or confirmed as "covered"
    reviewed_count = by_status.get(ElementStatus.REVIEWED.value, 0)
    tested = by_status.get(ElementStatus.TESTED.value, 0)
    confirmed = by_status.get(ElementStatus.CONFIRMED.value, 0)
    coverage_ratio = (
        (reviewed_count + tested + confirmed) / total_elements
        if total_elements > 0
        else 0.0
    )

    # Coverage by aspect (WID-060): include every aspect the methodology
    # declares, even ones with no elements yet (rendered as the heat map's
    # empty-state cell), plus any aspect present only in the data.
    aspect_titles: dict[str, str] = {}
    if method is not None:
        aspect_titles = {a.name: a.title for a in method.aspects}
    aspect_ids = set(aspects_count) | set(aspect_titles)
    acceptance_passed, acceptance_unverified = _acceptance_completeness(
        storage, elements
    )
    complete_by_aspect: dict[str, int] = {}
    verified_aspects: set[str] = set()
    unverified = set(acceptance_unverified)
    for e in elements:
        if e.id in acceptance_passed:
            if acceptance_passed[e.id]:
                complete_by_aspect[e.aspect] = complete_by_aspect.get(e.aspect, 0) + 1
            if e.id not in unverified:
                verified_aspects.add(e.aspect)
    run_verified, run_changed, run_host = _run_verification(storage, elements, host)
    marked = _marked_element_ids(storage, elements)
    marked_by_aspect: dict[str, int] = {}
    for e in elements:
        if e.id in marked:
            marked_by_aspect[e.aspect] = marked_by_aspect.get(e.aspect, 0) + 1
    by_aspect_ids: dict[str, list[str]] = {}
    for e in elements:
        by_aspect_ids.setdefault(e.aspect, []).append(e.id)

    def _figures(
        scope: set[str] | None, count: int, reviewed: int, designed: int
    ) -> dict:
        ids = [i for i in run_verified if scope is None or i in scope]
        stale = sorted(i for i in ids if not run_verified[i])
        return {
            "requirements": count,
            "reviewed_ratio": round(reviewed / count, 4) if count else None,
            "verified_design_ratio": round(designed / count, 4) if count else None,
            "verified_run_ratio": (
                round((len(ids) - len(stale)) / len(ids), 4) if ids else None
            ),
            "verified_run_na": not ids,
            "verified_run_unverified_since": (
                UnverifiedSince(
                    revision=_unverified_since_label([run_changed[i] for i in stale]),
                    element_ids=stale,
                )
                if stale
                else None
            ),
        }

    reviewed_statuses = {
        ElementStatus.REVIEWED,
        ElementStatus.TESTED,
        ElementStatus.CONFIRMED,
    }
    reviewed_by_aspect: dict[str, int] = {}
    for e in elements:
        if e.status in reviewed_statuses:
            reviewed_by_aspect[e.aspect] = reviewed_by_aspect.get(e.aspect, 0) + 1
    coverage_by_aspect = [
        AspectCoverage(
            **_figures(
                set(by_aspect_ids.get(aspect_id, [])),
                aspects_count.get(aspect_id, 0),
                reviewed_by_aspect.get(aspect_id, 0),
                complete_by_aspect.get(aspect_id, 0),
            ),
            completeness_elements=complete_by_aspect.get(aspect_id, 0),
            completeness_ratio=(
                round(complete_by_aspect.get(aspect_id, 0) / n, 4)
                if (n := aspects_count.get(aspect_id, 0)) > 0
                else None
            ),
            no_verify_records=aspect_id not in verified_aspects,
            code_elements=marked_by_aspect.get(aspect_id, 0),
            code_ratio=(
                round(marked_by_aspect[aspect_id] / n, 4)
                if marked_by_aspect.get(aspect_id)
                and (n := aspects_count.get(aspect_id, 0))
                else None
            ),
            aspect_id=aspect_id,
            aspect_name=aspect_titles.get(aspect_id, aspect_id),
            total_elements=(total := aspects_count.get(aspect_id, 0)),
            covered_elements=(covered := covered_by_aspect.get(aspect_id, 0)),
            uncovered_count=total - covered,
            coverage_ratio=round(covered / total, 4) if total > 0 else None,
            avg_inner_links=avg_inner.get(aspect_id, 0.0),
            avg_outer_links=avg_outer.get(aspect_id, 0.0),
        )
        for aspect_id in sorted(aspect_ids)
    ]

    all_aspects = AspectCoverage(
        aspect_id=_ALL_ASPECTS,
        aspect_name=_ALL_ASPECTS,
        total_elements=total_elements,
        coverage_ratio=round(coverage_ratio, 4),
        **_figures(
            None,
            total_elements,
            sum(reviewed_by_aspect.values()),
            sum(complete_by_aspect.values()),
        ),
    )

    # Cycle metrics.
    cycle = _compute_cycle_metrics(storage, elements)

    runtime_values, alerts_firing, runtime_unavailable = _runtime_values(
        storage, elements, window_ms, now_ms
    )
    return MetricsReport(
        total_elements=total_elements,
        total_relationships=total_relationships,
        cross_aspect_relationships=cross_aspect_relationships,
        suspect_relationships=suspect_relationships,
        suspect_element_ids=sorted(suspect_element_ids),
        orphan_element_ids=orphan_element_ids,
        relationships_by_type=relationships_by_type,
        connectivity_index=round(connectivity_index, 4),
        avg_inner_links=avg_inner.get(_ALL_ASPECTS, 0.0),
        avg_outer_links=avg_outer.get(_ALL_ASPECTS, 0.0),
        orphan_elements=orphan_elements,
        unparented_elements=unparented,
        coverage_by_aspect=coverage_by_aspect,
        all_aspects=all_aspects,
        host=run_host,
        unparented_by_aspect=unparented_by_aspect,
        coverage_ratio=round(coverage_ratio, 4),
        aspects=aspects_count,
        by_status=by_status,
        acceptance_passed=acceptance_passed,
        acceptance_unverified=acceptance_unverified,
        runtime_values=runtime_values,
        alerts_firing=alerts_firing,
        runtime_unavailable=runtime_unavailable,
        **cycle,
    )


def compute_delta(before: MetricsReport, after: MetricsReport) -> dict:
    """Compute the delta between two metrics reports."""
    return {
        "total_elements": after.total_elements - before.total_elements,
        "total_relationships": after.total_relationships - before.total_relationships,
        "cross_aspect_relationships": after.cross_aspect_relationships
        - before.cross_aspect_relationships,
        "connectivity_index": round(
            after.connectivity_index - before.connectivity_index, 4
        ),
        "orphan_elements": after.orphan_elements - before.orphan_elements,
        "unparented_elements": after.unparented_elements - before.unparented_elements,
        "coverage_ratio": round(after.coverage_ratio - before.coverage_ratio, 4),
        "bugs_total": after.bugs_total - before.bugs_total,
        "bugs_resolved": after.bugs_resolved - before.bugs_resolved,
    }


def _compute_cycle_metrics(storage, elements) -> dict:
    """Compute cycle-specific metrics from specification elements."""
    bug_elements = [e for e in elements if e.id.startswith("SRC-BUG-")]

    bugs_by_status: dict[str, int] = {}
    bugs_by_severity: dict[str, int] = {}

    for bug in bug_elements:
        bugs_by_status[bug.status.value] = bugs_by_status.get(bug.status.value, 0) + 1
        for tag in bug.tags:
            if tag in ("critical", "high", "medium", "low"):
                bugs_by_severity[tag] = bugs_by_severity.get(tag, 0) + 1
                break

    # Count non-source elements that derive from any SRC-BUG-*.
    bug_ids = {b.id for b in bug_elements}
    requirements_with_bugs = sum(
        1
        for e in elements
        if not e.id.startswith("SRC-") and any(ref in bug_ids for ref in e.derived_from)
    )

    # Modules with active (draft/reviewed) bugs.
    modules_with_errors: set[str] = set()
    for bug in bug_elements:
        if bug.status.value in ("draft", "reviewed"):
            for ref in bug.derived_from:
                if ref.startswith("MOD-"):
                    modules_with_errors.add(ref)

    return {
        "bugs_total": len(bug_elements),
        "bugs_open": bugs_by_status.get("draft", 0),
        "bugs_reviewed": bugs_by_status.get("reviewed", 0),
        "bugs_confirmed": bugs_by_status.get("confirmed", 0),
        "bugs_resolved": bugs_by_status.get("deprecated", 0),
        "bugs_critical": bugs_by_severity.get("critical", 0),
        "bugs_high": bugs_by_severity.get("high", 0),
        "bugs_medium": bugs_by_severity.get("medium", 0),
        "bugs_low": bugs_by_severity.get("low", 0),
        "cycles_completed": 0,
        "cycles_failed": 0,
        "last_loop_duration_seconds": 0.0,
        "last_loop_ts": "",
        "requirements_with_bugs": requirements_with_bugs,
        "modules_with_errors": len(modules_with_errors),
    }


# ------------------------------------------------------------------
# Snapshot
# ------------------------------------------------------------------


class Snapshot(BaseModel):
    """Immutable snapshot of specification state."""

    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Snapshot timestamp",
    )
    elements: dict[str, ElementSummary] = Field(
        default_factory=dict,
        description="All elements at snapshot time",
    )
    metrics: MetricsReport | None = Field(
        default=None,
        description="Metrics at snapshot time",
    )


def take_snapshot(
    storage: StorageAdapter,
    compute_metrics_flag: bool = True,
) -> Snapshot:
    """Take a snapshot of the current specification state."""

    elements_dict: dict[str, ElementSummary] = {}
    for summary in storage.list_all():
        elements_dict[summary.id] = summary

    metrics = compute_metrics(storage) if compute_metrics_flag else None

    return Snapshot(
        elements=elements_dict,
        metrics=metrics,
    )


# ------------------------------------------------------------------
# Methodology fit & ontology mismatch signals
# ------------------------------------------------------------------

DEFAULT_METHODOLOGY_FIT_THRESHOLD = 0.8
DEFAULT_METHODOLOGY_FIT_WEIGHTS: dict[str, float] = {
    "foreign_type_placements": 0.12,
    "unknown_relations": 0.10,
    "validation_bounces": 0.10,
    "empty_topics": 0.08,
    "missing_type_stalls": 0.15,
}
_VALIDATION_BOUNCE_VERDICTS = frozenset({"revise", "reject", "bounce", "fail"})
_VALIDATION_BOUNCE_KINDS = frozenset(
    {"validation/bounce", "validation/failed", "validation/rejected"}
)
_STALL_EVENT_KINDS = frozenset(
    {
        "analysis/stalled",
        "analysis/stall",
        "analysis/missing-type",
        "analysis/blocked",
        "analysis/failed",
    }
)
_MISSING_TYPE_MARKERS = (
    "missing_type",
    "missing type",
    "unknown type",
    "no matching type",
    "unsupported type",
)


@implements("COM-3089")
class MismatchSignals(BaseModel):
    """Evidence accumulated when a project's ontology does not fit its methodology."""

    foreign_type_placements: list[dict[str, Any]] = Field(default_factory=list)
    unknown_relations: list[dict[str, Any]] = Field(default_factory=list)
    validation_bounces: list[dict[str, Any]] = Field(default_factory=list)
    empty_topics: list[str] = Field(default_factory=list)
    missing_type_stalls: list[dict[str, Any]] = Field(default_factory=list)
    total_elements: int = 0
    total_topics: int = 0

    @property
    def signal_counts(self) -> dict[str, int]:
        return {
            "foreign_type_placements": len(self.foreign_type_placements),
            "unknown_relations": len(self.unknown_relations),
            "validation_bounces": len(self.validation_bounces),
            "empty_topics": len(self.empty_topics),
            "missing_type_stalls": len(self.missing_type_stalls),
        }

    @property
    def total_signals(self) -> int:
        return sum(self.signal_counts.values())


@implements("COM-3089")
class MethodologyFitReport(BaseModel):
    """Aggregated methodology fit metric computed from mismatch signals."""

    score: float = Field(ge=0.0, le=1.0)
    threshold: float = DEFAULT_METHODOLOGY_FIT_THRESHOLD
    deviates: bool = False
    signals: MismatchSignals = Field(default_factory=MismatchSignals)
    signal_counts: dict[str, int] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)


def _is_missing_type_reason(value: Any) -> bool:
    if not value:
        return False
    text = str(value).lower()
    return any(marker in text for marker in _MISSING_TYPE_MARKERS)


def _normalize_event(ev: Any) -> tuple[str, Mapping[str, Any], list[str]]:
    if isinstance(ev, Mapping):
        kind = str(ev.get("kind") or "")
        payload = ev.get("payload")
        if not isinstance(payload, Mapping):
            payload = ev
        raw_elements = ev.get("elements")
        elements = (
            [str(e) for e in raw_elements] if isinstance(raw_elements, list) else []
        )
        if ev.get("element") and str(ev["element"]) not in elements:
            elements.insert(0, str(ev["element"]))
        return kind, payload, elements
    kind = str(getattr(ev, "kind", "") or "")
    payload = getattr(ev, "payload", None)
    if not isinstance(payload, Mapping):
        payload = {}
    raw_elements = getattr(ev, "elements", None) or []
    elements = [str(e) for e in raw_elements]
    return kind, payload, elements


def _load_journal_events(storage: StorageAdapter) -> list[Any]:
    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return []
    try:
        from src.journal.reader import JournalReader

        reader = JournalReader(Path(project_path))
        return list(
            reader.iter_events(
                kinds=[
                    "analysis/validation",
                    *_VALIDATION_BOUNCE_KINDS,
                    *_STALL_EVENT_KINDS,
                ]
            )
        )
    except Exception:
        return []


@implements("COM-3089", "COM-3089.collect_mismatch_signals")
def collect_mismatch_signals(
    storage: StorageAdapter,
    methodology: Methodology,
    *,
    events: Sequence[Mapping[str, Any]] | None = None,
    bounce_threshold: int = 2,
) -> MismatchSignals:
    """Collect ontology mismatch signals from specification elements and journal events."""
    elements = [
        el for el in load_all_elements(storage) if el.status != ElementStatus.DEPRECATED
    ]

    type_to_aspects: dict[str, list[str]] = {}
    for aspect_def in methodology.aspects:
        for et in aspect_def.element_types:
            type_to_aspects.setdefault(et.name, []).append(aspect_def.name)

    aspect_counts: Counter[str] = Counter()
    foreign_type_placements: list[dict[str, Any]] = []
    unknown_relations: list[dict[str, Any]] = []
    missing_type_stalls: list[dict[str, Any]] = []
    seen_stalls: set[tuple[str, str]] = set()

    for element in elements:
        aspect_counts[element.aspect] += 1
        elem_aspect_def = get_aspect(methodology, element.aspect)
        if elem_aspect_def is None:
            foreign_type_placements.append(
                {
                    "element_id": element.id,
                    "aspect": element.aspect,
                    "element_type": element.element_type,
                    "foreign_aspects": type_to_aspects.get(element.element_type, []),
                    "reason": "unknown_aspect",
                }
            )
        elif (
            get_element_type(methodology, element.aspect, element.element_type) is None
        ):
            foreign_aspects = [
                a
                for a in type_to_aspects.get(element.element_type, [])
                if a != element.aspect
            ]
            foreign_type_placements.append(
                {
                    "element_id": element.id,
                    "aspect": element.aspect,
                    "element_type": element.element_type,
                    "foreign_aspects": foreign_aspects,
                    "reason": "foreign_type" if foreign_aspects else "unknown_type",
                }
            )

        valid_rels = (
            {rt.name for rt in elem_aspect_def.relationship_types}
            if elem_aspect_def is not None
            else set()
        )
        for rel_type, entries in element.relationships.items():
            if rel_type == "derived_from":
                continue
            if (
                rel_type not in valid_rels
                and get_relationship_type(methodology, rel_type) is None
            ):
                unknown_relations.append(
                    {
                        "element_id": element.id,
                        "aspect": element.aspect,
                        "relationship_type": rel_type,
                        "targets": [entry.target for entry in entries],
                    }
                )

        if element.aspect == "sources" or element.id.startswith("SRC-"):
            attrs = element.attributes or {}
            raw_analysis = attrs.get("analysis")
            analysis = raw_analysis if isinstance(raw_analysis, Mapping) else {}
            missing_type = str(
                attrs.get("missing_type") or analysis.get("missing_type") or ""
            ).strip()
            stall_reason = (
                attrs.get("stall_reason")
                or analysis.get("stall_reason")
                or analysis.get("error")
                or ""
            )
            if missing_type or _is_missing_type_reason(stall_reason):
                key = (element.id, missing_type)
                if key not in seen_stalls:
                    seen_stalls.add(key)
                    missing_type_stalls.append(
                        {
                            "source_id": element.id,
                            "missing_type": missing_type,
                            "reason": str(stall_reason or "missing_type"),
                        }
                    )

    empty_topics = (
        [
            aspect_def.name
            for aspect_def in methodology.aspects
            if aspect_counts.get(aspect_def.name, 0) == 0
        ]
        if elements
        else []
    )

    raw_events = list(events) if events is not None else _load_journal_events(storage)
    bounce_counts: Counter[str] = Counter()
    for ev in raw_events:
        kind, payload, ev_elements = _normalize_event(ev)
        target_id = str(
            payload.get("source_id")
            or payload.get("element_id")
            or (ev_elements[0] if ev_elements else "")
        ).strip()

        is_bounce = (
            kind == "analysis/validation"
            and str(payload.get("verdict") or "").lower() in _VALIDATION_BOUNCE_VERDICTS
        ) or kind in _VALIDATION_BOUNCE_KINDS
        if is_bounce and target_id:
            bounce_counts[target_id] += 1

        missing_type = str(payload.get("missing_type") or "").strip()
        stall_reason = (
            payload.get("reason")
            or payload.get("stall_reason")
            or payload.get("detail")
            or payload.get("message")
            or payload.get("error")
            or ""
        )
        is_stall = (
            kind == "analysis/missing-type"
            or (
                kind in _STALL_EVENT_KINDS
                and (bool(missing_type) or _is_missing_type_reason(stall_reason))
            )
            or (
                kind.startswith("analysis/")
                and (bool(missing_type) or _is_missing_type_reason(stall_reason))
            )
        )
        if is_stall and target_id:
            key = (target_id, missing_type)
            if key not in seen_stalls:
                seen_stalls.add(key)
                missing_type_stalls.append(
                    {
                        "source_id": target_id,
                        "missing_type": missing_type,
                        "reason": str(stall_reason or "missing_type"),
                    }
                )

    validation_bounces = [
        {"element_id": eid, "bounces": count}
        for eid, count in sorted(bounce_counts.items())
        if count >= bounce_threshold
    ]

    return MismatchSignals(
        foreign_type_placements=foreign_type_placements,
        unknown_relations=unknown_relations,
        validation_bounces=validation_bounces,
        empty_topics=empty_topics,
        missing_type_stalls=missing_type_stalls,
        total_elements=len(elements),
        total_topics=len(methodology.aspects),
    )


@implements("COM-3089", "COM-3089.compute_methodology_fit")
def compute_methodology_fit(
    signals: MismatchSignals,
    *,
    threshold: float = DEFAULT_METHODOLOGY_FIT_THRESHOLD,
    weights: Mapping[str, float] | None = None,
) -> MethodologyFitReport:
    """Aggregate ontology mismatch signals into a methodology fit metric in [0.0, 1.0]."""
    counts = signals.signal_counts
    effective_weights = {**DEFAULT_METHODOLOGY_FIT_WEIGHTS, **(weights or {})}
    penalty = sum(
        count * float(effective_weights.get(key, 0.1)) for key, count in counts.items()
    )
    score = round(1.0 / (1.0 + max(0.0, penalty)), 4)

    reasons: list[str] = []
    if counts["foreign_type_placements"]:
        reasons.append(f"{counts['foreign_type_placements']} foreign-type placement(s)")
    if counts["unknown_relations"]:
        reasons.append(f"{counts['unknown_relations']} unknown relation(s)")
    if counts["validation_bounces"]:
        reasons.append(f"{counts['validation_bounces']} repeated validation bounce(s)")
    if counts["empty_topics"]:
        reasons.append(f"{counts['empty_topics']} empty topic(s)")
    if counts["missing_type_stalls"]:
        reasons.append(
            f"{counts['missing_type_stalls']} missing-type analysis stall(s)"
        )

    return MethodologyFitReport(
        score=score,
        threshold=threshold,
        deviates=score < threshold,
        signals=signals,
        signal_counts=counts,
        reasons=reasons,
    )
