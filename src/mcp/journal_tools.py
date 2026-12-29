"""Read-only MCP tools for the journal event stream and its projections.

Adds three tools to the MCP server (wired up in ``src/mcp/server.py``):

  - ``journal_query``     — filtered read over :meth:`JournalReader.iter_events`
  - ``projection_get``    — cached, incrementally-folded projection state
  - ``list_hosts`` — implementation hosts grouped by kind
                             (grouped via the ``deployed_to`` relationship),
                             plus an open-bug count per host

All three are pure reads: they never write to storage or to the journal.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from src.journal.models import JournalEvent
from src.journal.native_streams import events as _native_journal_events
from src.journal.native_streams import source_policy as _native_source_policy
from src.journal.projections import (
    ProjectionGetError,
    get_merged_projections,
    get_projection,
)
from src.journal.reader import JournalReader, _ts_lt, hot_window_since
from src.journal.seq_cache import cached_by_seq, cached_events
from src.storage.models import ElementStatus
from src.tracing import implements

# Mirrors the pattern enforced by JournalEvent.kind's own field_validator
# (src/journal/models.py: _KIND_PATTERN). Duplicated here rather than
# importing that private name, so this module only depends on the public
# JournalEvent/JournalReader/projections surface.
_KIND_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*$")

_DEFAULT_LIMIT = 200
_MAX_LIMIT = 2000
_ELEMENT_QUERY_MAX_CHUNK = 512

_PROJECT_PATH_PROPERTY = {
    "type": "string",
    "description": "Path to spec-editor project (directory with methodology.yaml)",
}


# ======================================================================
# journal_query
# ======================================================================


@implements("COM-463", "COM-464", "REQ-010")
def _query_by_elements(
    reader: JournalReader,
    project_dir: Path,
    target_elements: set[str],
    *,
    kinds: list[str] | None,
    run_id: str | None,
    agent: str | None,
    since_ts: str | None,
    until_ts: str | None,
    min_seq: int | None,
    limit: int | None = None,
    order: str = "desc",
) -> list[JournalEvent]:
    """Resolve an ``element``/``elements`` filter via the element->seq index.

    Looks up the matching ``seq`` numbers for ``target_elements`` in one
    call (COM-464's batch form) via the journal's own subject index,
    discards sequences below ``min_seq``, and fetches bounded sequence
    chunks in the requested order (:meth:`JournalReader.events_by_seqs`)
    instead of scanning the whole journal or materialising every event of
    the requested elements (COM-463). Stops once ``limit + 1`` matching
    rows have been collected so the caller can determine ``truncated``
    without reading further chunks. Returns matching events in ascending
    ``seq`` order. There is no full-scan fallback (REQ-010): an index
    failure propagates to the caller.
    """
    from src.journal.store import seqs_for_elements

    kinds_set = set(kinds) if kinds else None

    seqs = seqs_for_elements(project_dir, target_elements)
    if min_seq is not None:
        seqs = {seq for seq in seqs if seq >= min_seq}
    if not seqs:
        return []

    descending = order != "asc"
    ordered_seqs = sorted(seqs, reverse=descending)
    target_count = (max(0, limit) + 1) if limit is not None else None
    chunk_size = (
        min(max(target_count, 1), _ELEMENT_QUERY_MAX_CHUNK)
        if target_count is not None
        else _ELEMENT_QUERY_MAX_CHUNK
    )

    matched: list[JournalEvent] = []
    offset = 0
    total_seqs = len(ordered_seqs)
    while offset < total_seqs:
        chunk_seqs = ordered_seqs[offset : offset + chunk_size]
        offset += len(chunk_seqs)
        events = reader.events_by_seqs(chunk_seqs)
        ordered_events = reversed(events) if descending else events
        for event in ordered_events:
            if (
                target_elements.intersection(event.elements)
                and (kinds_set is None or event.kind in kinds_set)
                and (run_id is None or event.run_id == run_id)
                and (agent is None or event.agent == agent)
                and (since_ts is None or event.ts >= since_ts)
                and (until_ts is None or event.ts <= until_ts)
                and (min_seq is None or event.seq >= min_seq)
            ):
                matched.append(event)
                if target_count is not None and len(matched) >= target_count:
                    break
        if target_count is not None and len(matched) >= target_count:
            break
        chunk_size = min(chunk_size * 2, _ELEMENT_QUERY_MAX_CHUNK)

    if descending:
        matched.reverse()
    return matched


@implements(
    "COM-463",
    "COM-464",
    "REQ-214",
    "REQ-392",
    "WID-037",
    note="summary reads omit bulk payloads and cap the wire size.; limit bounds records; compact reads retain verification facts.",
)
def journal_query(
    project_path: str | Path,
    *,
    kinds: list[str] | None = None,
    run_id: str | None = None,
    agent: str | None = None,
    element: str | None = None,
    elements: list[str] | None = None,
    since_ts: str | None = None,
    until_ts: str | None = None,
    min_seq: int | None = None,
    limit: int = _DEFAULT_LIMIT,
    order: str = "desc",
    fields: str = "full",
) -> dict[str, Any]:
    """Query the journal event stream with filters.

    Returns ``{"events": [...], "count", "last_seq", "truncated"}``.

    - If the project has no ``journal/`` directory yet, returns an empty
      (not error) result: ``{"events": [], "count": 0, "last_seq": 0,
      "truncated": False}``.
    - ``kinds`` is a pass-through filter — unknown-but-well-formed kinds are
      allowed — but every entry must match ``<namespace>/<name>``
      (``^[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*$``); an invalid entry returns
      ``{"error": ...}`` instead of raising.
    - ``element``/``elements`` filter to events touching any of the given
      element id(s) — ``elements`` is a batch form of ``element`` so a
      caller needing several elements' events (e.g. every source on a
      board) makes one call instead of one per element (COM-464). Both are
      served from the journal's subject index
      (:func:`~src.journal.store.seqs_for_elements`) (COM-463).
    - ``last_seq`` is the journal's current high-water mark
      (:meth:`JournalReader.last_seq`), independent of filters/limit, so
      callers can resume polling with ``min_seq=last_seq + 1``.
    - ``limit`` (default 200, clamped to at most 2000) caps how many of the
      matched events are returned; ``truncated`` is True when more events
      matched than fit in ``limit``. With ``order="desc"`` the *most recent*
      ``limit`` matches are returned, newest first; with ``order="asc"`` the
      *oldest* ``limit`` matches are returned, oldest first (the natural
      shape for forward polling via ``min_seq``).





    """
    if fields not in ("full", "summary"):
        return {"error": "fields must be full or summary"}
    if kinds:
        for kind in kinds:
            if not _KIND_PATTERN.match(str(kind)):
                return {
                    "error": (
                        f"Invalid kind {kind!r}: must match '<namespace>/<name>' "
                        f"(pattern {_KIND_PATTERN.pattern!r})"
                    )
                }

    project_dir = Path(project_path)
    if order not in ("asc", "desc"):
        order = "desc"
    try:
        limit_n = int(limit) if limit else _DEFAULT_LIMIT
    except (TypeError, ValueError):
        limit_n = _DEFAULT_LIMIT
    limit_n = max(1, min(limit_n, _MAX_LIMIT))

    reader = JournalReader(project_dir)
    target_elements = set(elements or [])
    if element:
        target_elements.add(element)

    if target_elements:
        matched = _query_by_elements(
            reader,
            project_dir,
            target_elements,
            kinds=kinds,
            run_id=run_id,
            agent=agent,
            since_ts=since_ts,
            until_ts=until_ts,
            min_seq=min_seq,
            limit=limit_n,
            order=order,
        )
    else:
        # One extra row tells ``truncated``; the limit is applied in SQL.
        matched = reader.window(
            kinds=kinds,
            run_id=run_id,
            agent=agent,
            since_ts=since_ts,
            until_ts=until_ts,
            min_seq=min_seq,
            head=limit_n + 1 if order == "asc" else None,
            tail=limit_n + 1 if order == "desc" else None,
        )
    last_seq = reader.last_seq()
    total = len(matched)
    truncated = total > limit_n

    if order == "desc":
        window = matched[-limit_n:] if truncated else matched
        selected = list(reversed(window))
    else:
        selected = matched[:limit_n] if truncated else matched

    events = [event.model_dump() for event in selected]
    if fields == "summary":
        from src.mcp.loop_down import _pid_alive

        # Only fields used by capsules and the run summary/log. In particular,
        # never ship prompts, responses, tool arguments or result bodies here.
        payload_keys = {
            "label",
            "task_id",
            "session_id",
            "model",
            "cost_usd",
            "outcome",
            "status",
            "reason",
            "loop_pid",
            "pid",
            "loop_alive",
            "message",
            "text",
            "tool",
            "verdict",
            "result",
            "decision",
            "failed_ac",
        }
        pid_alive_cache: dict[int, bool] = {}

        def _summary_payload(event: dict[str, Any]) -> dict[str, Any]:
            summary = {
                k: v[:300] if isinstance(v, str) else v
                for k, v in event["payload"].items()
                if k in payload_keys
                and (
                    isinstance(v, (str, int, float, bool))
                    or (k == "failed_ac" and isinstance(v, list))
                )
            }
            if event.get("kind") == "run/start" and "loop_alive" not in summary:
                loop_pid = summary.get("loop_pid")
                if isinstance(loop_pid, int) and not isinstance(loop_pid, bool):
                    if loop_pid not in pid_alive_cache:
                        pid_alive_cache[loop_pid] = _pid_alive(loop_pid)
                    summary["loop_alive"] = pid_alive_cache[loop_pid]
            return summary

        events = [
            {
                **{k: v for k, v in event.items() if k != "payload" and v is not None},
                "payload": _summary_payload(event),
            }
            for event in events
        ]
        # JSON is embedded as a string in MCP content. At most twice this
        # ASCII JSON size plus the envelope is sent, including Unicode escapes.
        used = 0
        bounded = []
        for event in events:
            size = len(json.dumps(event, ensure_ascii=True)) + 2
            if used + size > 400_000:
                truncated = True
                break
            bounded.append(event)
            used += size
        events = bounded

    return {
        "events": events,
        "count": len(events),
        "last_seq": last_seq,
        "truncated": truncated,
    }


def journal_query_schema() -> dict[str, Any]:
    return {
        "name": "journal_query",
        "description": (
            "[Journal] Query the append-only run/agent/tool journal. Filter by "
            "kinds, run_id, agent, element, ts range, or min_seq (for polling). "
            "Returns matching events plus the journal's current last_seq "
            "watermark. Read-only; returns an empty result if no journal exists."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "kinds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Event kinds to include, e.g. ['run/start','tool/call']. "
                        "Omit for all kinds. Each entry must match "
                        "'<namespace>/<name>'."
                    ),
                },
                "run_id": {"type": "string", "description": "Filter to one run id."},
                "agent": {"type": "string", "description": "Filter to one agent key."},
                "element": {
                    "type": "string",
                    "description": "Filter to events touching this element id.",
                },
                "elements": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Batch form of element: filter to events touching any of "
                        "these element ids, in one call instead of one per id."
                    ),
                },
                "since_ts": {
                    "type": "string",
                    "description": "ISO-8601 lower bound (inclusive) on event ts.",
                },
                "until_ts": {
                    "type": "string",
                    "description": "ISO-8601 upper bound (inclusive) on event ts.",
                },
                "min_seq": {
                    "type": "integer",
                    "description": (
                        "Only events with seq >= min_seq (for incremental polling)."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Max events to return (default 200, max 2000).",
                },
                "order": {
                    "type": "string",
                    "description": "'asc' or 'desc' (default 'desc').",
                },
                "fields": {
                    "type": "string",
                    "enum": ["full", "summary"],
                    "description": "summary omits bulk payloads and bounds the MCP response below 1 MB.",
                },
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# duty_summary_get
# ======================================================================


@implements("COM-356")
def duty_summary_get(
    project_path: str | Path, *, since: str, until: str
) -> dict[str, Any]:
    """The duty summary of ``[since, until)`` — the owner's ad-hoc request.

    Returns exactly what the Inbox/Ops UI renders
    (:func:`src.journal.duty_query.query_duty_summary`): ordered sections, rows
    with journal references and the explicit no-events marker. An unparsable
    interval returns ``{"error": ...}`` instead of raising.


    """
    from src.journal.duty_query import query_duty_summary

    try:
        return query_duty_summary(project_path, since=since, until=until)
    except ValueError as exc:
        return {"error": f"Invalid interval: {exc}"}


def duty_summary_get_schema() -> dict[str, Any]:
    return {
        "name": "duty_summary_get",
        "description": (
            "[Duty] The duty summary of an arbitrary interval [since, until), "
            "assembled from the journal alone (COM-353): incidents, "
            "done/verified/released, account limits and interventions, each row "
            "with a reference back to its journal record. Deterministic; an "
            "interval with no records still returns a summary with an explicit "
            "no-events marker. The SAME assembly the Inbox and Ops sections of "
            "the web UI render (COM-356). Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "since": {
                    "type": "string",
                    "description": "Interval start, ISO-8601 timestamp (inclusive)",
                },
                "until": {
                    "type": "string",
                    "description": "Interval end, ISO-8601 timestamp (exclusive)",
                },
            },
            "required": ["project_path", "since", "until"],
        },
    }


# ======================================================================
# tool_usage
# ======================================================================


@implements("COM-1048")
def tool_usage(
    project_path: str | Path, *, since: str, until: str | None = None
) -> dict[str, Any]:
    """Calls per role x tool next to tokens and $ (read-only)."""
    from src.journal.tool_usage import tool_usage as _tool_usage

    return _tool_usage(project_path, since=since, until=until)


def tool_usage_schema() -> dict[str, Any]:
    return {
        "name": "tool_usage",
        "description": (
            "[Stats] Calls per role x tool from mcp/tool_called events and "
            "coder/tester tool_use records, with p50/p95 latency, read-vs-write "
            "share, top elements read, and tokens/$ per role (window) and per "
            "task. Unavailable figures are null. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "since": {"type": "string", "description": "Window start, ISO-8601"},
                "until": {
                    "type": "string",
                    "description": "Window end, ISO-8601 (exclusive)",
                },
            },
            "required": ["project_path", "since"],
        },
    }


# ======================================================================
# usage_sums_get
# ======================================================================


@implements("COM-2338")
def usage_sums_get(
    project_path: str | Path,
    *,
    source: str | None = None,
    element: str | None = None,
) -> dict[str, Any]:
    """Tokens and equivalent cost of a source or an element (read-only)."""
    from src.journal.llm_calls import usage_sums

    return usage_sums(project_path, source=source, element=element)


def usage_sums_get_schema() -> dict[str, Any]:
    return {
        "name": "usage_sums_get",
        "description": (
            "[Stats] Tokens and equivalent (list-price) cost of a source or an "
            "element, summed per task, plan, element and source from the "
            "llm/call-finished events, analysis, verify and failed attempts "
            "included. Pass exactly one of source or element. Unreported "
            "figures are null. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "source": {"type": "string", "description": "Source id"},
                "element": {"type": "string", "description": "Element id"},
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# projection_get
# ======================================================================


@implements(
    "REQ-049",
    "REQ-399",
    "COM-378",
    note="card reads use committed state without folding or waiting.; delivery_status and list_tasks read through this",
)
def projection_get(
    project_path: str | Path, *, key: str, committed: bool = False
) -> dict[str, Any]:
    """Return a registered projection's cached, incrementally-folded state.

    Uses :func:`src.journal.projections.get_projection`, which persists the
    fold result under ``runtime/events.db:journal_projections`` and only folds in
    events newer than the cache on each call. Returns
    ``{"key", "state": <projection state>, "last_seq"}``.

    On top of that on-disk cache sits a process-local memo keyed by the
    journal's ``last_seq`` (:func:`src.journal.seq_cache.cached_by_seq`):
    while no new event has landed the same result is handed straight back,
    so a repeatedly-polled projection (the Delivery Board asks for
    ``delivery_state`` on every refresh) costs one ``last_seq()`` tail read
    instead of re-reading a multi-hundred-KiB state file and re-folding.
    The returned dict is shared between callers — treat it as read-only.




    path (``task_records`` for list_tasks), never the whole journal per call.

    ``key`` may be a core key (:data:`PROJECTIONS`) or one a plugin
    registered via ``SpecEditorPlugin.register_projections``. On failure —
    an unknown ``key``, or :func:`~src.journal.projections.get_projection`
    raising :class:`~src.journal.projections.ProjectionGetError` because the
    cache/fold itself failed — returns ``{"error": ..., "key": key}``
    instead of raising, so a caller can distinguish "no state yet" from
    "state failed to load" without having to catch an exception (a reader
    like the Delivery Board UI renders its error banner on this rather than
    drawing a board from an empty/absent state).
    """
    valid_projections = get_merged_projections()
    if key not in valid_projections:
        valid = sorted(valid_projections.keys())
        return {
            "error": f"Unknown projection key {key!r}. Valid keys: {valid}",
            "key": key,
        }

    def _build() -> dict[str, Any]:
        try:
            if committed:
                state = get_projection(project_path, key, committed=True)
            elif key == "element_versions":
                from src.journal.projections.element_versions import (
                    read_element_versions,
                )

                state = read_element_versions(project_path)
            else:
                state = get_projection(project_path, key)
        except ProjectionGetError as exc:
            # Memoized like a success: the fold is deterministic, so
            # re-running it at the same seq would fail the same way.
            return {"error": str(exc), "key": key}

        last_seq = state.get("last_seq", 0)
        if not isinstance(last_seq, int):
            last_seq = 0
        return {"key": key, "state": state, "last_seq": last_seq}

    # A writer can commit a projection without advancing the journal sequence.
    # Display reads also must not initialize the seq reader's writable connection.
    if committed:
        return _build()
    return cached_by_seq(project_path, f"projection_get:{key}", _build)


def projection_get_schema() -> dict[str, Any]:
    valid_keys = sorted(get_merged_projections().keys())
    return {
        "name": "projection_get",
        "description": (
            "[Journal] Get a read-model projection folded from the journal "
            f"event stream. Valid keys: {valid_keys}. Cached and "
            "incrementally updated — cheap to call repeatedly."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "key": {
                    "type": "string",
                    "description": f"Projection key. One of: {valid_keys}.",
                },
            },
            "required": ["project_path", "key"],
        },
    }


# ======================================================================
# list_hosts
# ======================================================================

HOST_KINDS = ("dev", "test", "prod")


@implements(
    "REQ-086",
    "REQ-105",
    "REQ-471",
    note="the deployed revision run verification keys on.",
)
def list_hosts(storage: Any) -> dict[str, Any]:
    """List implementation hosts grouped by ``kind`` (dev / test / prod).



    Data source: ``storage.list_aspect("implementation")`` summaries with
    ``element_type == "host"``. A host carries its own state as attributes:
    ``kind``, ``log_channel``, ``base_url``, ``commit``, ``deployed_at`` and
    ``plan_id``.

    ``bugs_open`` per host counts ``storage.list_aspect("sources")``
    summaries whose id starts with ``SRC-BUG-``, whose status is not
    ``deprecated``, and whose ``attributes["host"]`` equals the host's id.
    """
    from src.extensions.registry import get_extension

    impl_summaries = storage.list_aspect("implementation")
    source_summaries = storage.list_aspect("sources")

    hosts: dict[str, list[dict[str, Any]]] = {kind: [] for kind in HOST_KINDS}
    for summary in impl_summaries:
        if summary.element_type != "host":
            continue
        attrs = summary.attributes or {}
        bugs_open = sum(
            1
            for src in source_summaries
            if src.id.startswith("SRC-BUG-")
            and src.status != ElementStatus.DEPRECATED
            and (src.attributes or {}).get("host") == summary.id
        )
        host = {
            "id": summary.id,
            "title": summary.title,
            "status": summary.status.value,
            "kind": attrs.get("kind"),
            "log_channel": attrs.get("log_channel"),
            "base_url": attrs.get("base_url"),
            "commit": attrs.get("commit"),
            "deployed_at": attrs.get("deployed_at"),
            "revision": attrs.get("commit"),
            "plan_id": attrs.get("plan_id"),
            "bugs_open": bugs_open,
        }
        # REQ-471: a CI runner host shows its runner snapshot age and last refresh error.
        runner = get_extension("delivery").runner_snapshot_status(dict(attrs))
        if runner:
            host.update(runner)
        hosts.setdefault(cast(str, attrs.get("kind")), []).append(host)

    return {"hosts": hosts}


def list_hosts_schema() -> dict[str, Any]:
    return {
        "name": "list_hosts",
        "description": (
            "[Journal] List implementation hosts grouped by kind (dev / test / "
            "prod), each with its current commit, last deploy time, plan and "
            "an open-bug count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# tree — one-call element tree with per-node counts (COM-509)
# ======================================================================


@implements("COM-509", "COM-212")
def tree(
    storage: Any,
    *,
    aspect: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Return the whole (or one-aspect) element tree with counts, in one call.

    Backs the permanent left-hand navigation tree (COM-509 AC-2): the UI
    must be able to render aspects, their parent/child hierarchy and
    per-node counts from a single round trip instead of one request per
    node. Optionally filtered by ``aspect`` (aspect name) and/or ``status``
    (an :class:`~src.storage.models.ElementStatus` value) — both act as
    node-level filters: a node survives if it (or any of its descendants,
    recursively) matches, and each surviving node's ``count`` is the number
    of elements shown under it (its surviving descendants, self excluded), so
    the badge always equals what expanding the node reveals (COM-212). An
    aspect's ``count`` is likewise the number of nodes shown in it. Counters
    over any other set (e.g. a role's task queue) are never folded into
    these.




    Returns ``{"aspects": [{"aspect", "count", "nodes": [...]}, ...]}``
    where each node is ``{"id", "title", "element_type", "status", "count",
    "children": [...]}``. An unknown ``status`` value returns
    ``{"error": ...}`` instead of raising.
    """
    if status is not None:
        try:
            status_filter = ElementStatus(status)
        except ValueError:
            valid = sorted(s.value for s in ElementStatus)
            return {"error": f"Unknown status {status!r}. Valid values: {valid}"}
    else:
        status_filter = None

    if aspect:
        summaries = storage.list_aspect(aspect)
    else:
        summaries = storage.list_all()

    by_id = {s.id: s for s in summaries}
    matches = {
        s.id: (status_filter is None or s.status == status_filter) for s in summaries
    }

    def build_node(summary_id: str) -> tuple[dict[str, Any] | None, int]:
        summary = by_id[summary_id]
        child_nodes = []
        shown_below = 0
        for child_id in summary.children:
            if child_id not in by_id:
                continue
            child_node, _ = build_node(child_id)
            if child_node is not None:
                child_nodes.append(child_node)
                shown_below += 1 + child_node["count"]
        if not matches[summary_id] and not child_nodes:
            return None, 0
        total = shown_below
        node = {
            "id": summary.id,
            "title": summary.title,
            "element_type": summary.element_type,
            "status": summary.status.value,
            "count": total,
            "children": child_nodes,
        }
        return node, total + 1

    aspects: dict[str, dict[str, Any]] = {}
    for summary in summaries:
        aspects.setdefault(
            summary.aspect, {"aspect": summary.aspect, "count": 0, "nodes": []}
        )

    roots_by_aspect: dict[str, list[str]] = {}
    for summary in summaries:
        if summary.parent is None or summary.parent not in by_id:
            roots_by_aspect.setdefault(summary.aspect, []).append(summary.id)

    for aspect_name, root_ids in roots_by_aspect.items():
        bucket = aspects[aspect_name]
        for root_id in root_ids:
            node, count = build_node(root_id)
            if node is not None:
                bucket["nodes"].append(node)
                bucket["count"] += count

    impl = aspects.get("implementation")
    if impl is not None:
        _group_hosts(impl, by_id)

    return {"aspects": [aspects[name] for name in sorted(aspects)]}


@implements("REQ-086")
def _group_hosts(bucket: dict[str, Any], by_id: dict[str, Any]) -> None:
    """Nest host nodes as implementation -> hosts -> dev / test / prod."""
    hosts = [n for n in bucket["nodes"] if n["element_type"] == "host"]
    if not hosts:
        return
    groups: list[dict[str, Any]] = []
    for kind in HOST_KINDS:
        members = [
            n for n in hosts if (by_id[n["id"]].attributes or {}).get("kind") == kind
        ]
        if members:
            groups.append(
                {
                    "id": f"hosts:{kind}",
                    "title": kind,
                    "element_type": "host-kind",
                    "status": None,
                    "count": sum(1 + m["count"] for m in members),
                    "children": members,
                }
            )
    hosts_node = {
        "id": "hosts",
        "title": "hosts",
        "element_type": "host-group",
        "status": None,
        "count": sum(int(g["count"]) + 1 for g in groups),
        "children": groups,
    }
    grouped = {n["id"] for n in hosts}
    bucket["nodes"] = [n for n in bucket["nodes"] if n["id"] not in grouped]
    bucket["nodes"].append(hosts_node)


def tree_schema() -> dict[str, Any]:
    valid_statuses = sorted(s.value for s in ElementStatus)
    return {
        "name": "tree",
        "description": (
            "[Spec] Permanent left-hand element tree, one call: every aspect's "
            "parent/child hierarchy with a per-node element count. Optionally "
            "filter to one aspect and/or one delivery status "
            f"(one of: {valid_statuses}); a filtered-out subtree is pruned "
            "entirely rather than shown empty."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "aspect": {
                    "type": "string",
                    "description": "Restrict to one aspect's tree. Omit for all aspects.",
                },
                "status": {
                    "type": "string",
                    "description": f"Restrict to elements with this status. One of: {valid_statuses}.",
                },
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# element_view — one element's view along the time x media axes (COM-510)
# ======================================================================

_VALID_TIME = ("design-time", "run-time")
_VALID_MEDIA = ("text", "image", "dynamic")
_DEFAULT_WINDOW = "24h"
_SUMMARY_LAST_EVENTS = 50
_EVENTS_PAGE_MAX = 200
_WINDOW_PATTERN = re.compile(r"^(\d+)([hdw])$")
_PASSED_LABEL: dict[Any, str] = {True: "passed", False: "failed"}
_WINDOW_UNITS = {"h": "hours", "d": "days", "w": "weeks"}
_VIEW_MAX_BYTES = 64 * 1024


def _resolve_window(window: str) -> tuple[str, str]:
    """Turn a relative window like ``"24h"``/``"7d"``/``"4w"`` into a since_ts.

    Falls back to :data:`_DEFAULT_WINDOW` for an empty/unrecognized value.
    Returns ``(since_ts, window_used)``.
    """
    match = _WINDOW_PATTERN.match(window or "")
    if not match:
        window = _DEFAULT_WINDOW
        match = _WINDOW_PATTERN.match(window)
    assert match is not None  # the default window always matches
    amount, unit = match.groups()
    delta = timedelta(**{_WINDOW_UNITS[unit]: int(amount)})
    since = datetime.now(UTC) - delta
    return since.isoformat(), window


def _combinations_with_data(
    project_path: str | Path, element_id: str, window: str
) -> list[dict[str, str]]:
    """List this element's time x media combinations that have data (COM-516)."""
    combos = [{"time": "design-time", "media": "text"}]
    since_ts, _ = _resolve_window(window)
    probe = journal_query(project_path, element=element_id, since_ts=since_ts, limit=1)
    if probe.get("events"):
        combos += [
            {"time": "run-time", "media": "text"},
            {"time": "run-time", "media": "dynamic"},
        ]
    return combos


#: Event kinds that settle a task's status in the element's own run-time text.
_TASK_STATUS_BY_KIND = {
    "run/start": "running",
    "run/end": "finished",
    "run/aborted": "aborted",  # COM-941
    "task/done": "done",
    "task/merge": "merged",
    "task/failed": "failed",
    "task/verify": "verified",
    "task/redispatched": "redispatched",
    "delivery/task-not-implemented": "not_implemented",
    "delivery/task-preflight-refused": "refused",
}
_VERIFY_KINDS = ("task/verify", "evaluation/run", "gate/decision")


@implements("CON-096")
def _plan_task_facts(
    project_path: str | Path, element_id: str, plan_id: str
) -> dict[str, dict[str, Any]]:
    """Goal line and FIX round count per task of the element's plan, read
    from the plan's last ``plan/applied`` event whatever the window.

    A ``FIX-n`` task is one FIX round of every task whose acceptance
    criteria include the criterion it fixes (its ``ac_ref``).


    """
    applied = journal_query(
        project_path, kinds=["plan/applied"], element=element_id, limit=20
    ).get("events", [])
    planned = next(
        (
            (e.get("payload") or {}).get("tasks") or []
            for e in applied
            if (e.get("payload") or {}).get("plan_id") == plan_id
        ),
        [],
    )
    planned = [t for t in planned if isinstance(t, dict) and t.get("id")]
    fixed = [
        str(t.get("ac_ref") or "") for t in planned if str(t["id"]).startswith("FIX-")
    ]
    facts: dict[str, dict[str, Any]] = {}
    for task in planned:
        number = str(task["id"])
        own = {str(a) for a in task.get("acceptance") or []}
        own.add(str(task.get("ac_ref") or ""))
        facts[number] = {
            "goal": (str(task.get("goal") or "").strip().splitlines() or [""])[0],
            "fix_rounds": (
                0
                if number.startswith("FIX-")
                else sum(1 for ref in fixed if ref and ref in own)
            ),
        }
    return facts


@implements("COM-510", "CON-096")
def element_runtime_text(
    project_path: str | Path,
    element: Any,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """The selected element's own run-time text for one window (COM-510).

    Only this element's facts, never the global Inbox: its ``plan`` and
    ``tasks`` with status, the ``last verify`` result per acceptance
    criterion and the ``deploy`` its plan waits for (open questions are in
    the Inbox, not here).
    ``events`` are the element's journal events in the window, oldest first;
    the plan and its deploy come from the ``delivery_state`` projection when
    the delivery plugin publishes it.

    Each task carries its plan task ``number``, the first line of its
    ``goal``, the ``run_id`` of its run and its ``fix_rounds``; each verify
    result the ``run_id`` that produced it; the deploy its ``host`` and
    ``revision``.



    """
    element_id = element.id
    plan_id: str | None = None
    deploy: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    projected = projection_get(project_path, key="delivery_state")
    if "error" not in projected:
        state = projected.get("state") or {}
        el = (state.get("elements") or {}).get(element_id) or {}
        plan_id = el.get("plan_id")
        plan = (state.get("plans") or {}).get(plan_id) if plan_id else None
        if plan:
            deploy = plan.get("deploy") or None

    plan_for_tasks = {**plan, "plan_id": plan_id} if plan_id and plan else None
    from src.extensions.registry import get_extension

    delivery = get_extension("delivery")
    tasks: dict[str, dict[str, Any]] = {}
    verify: dict[str, dict[str, Any]] = {}
    criteria = [
        ac.get("id")
        for ac in (element.attributes or {}).get("acceptance") or []
        if isinstance(ac, dict) and ac.get("id")
    ]
    deploy_target: dict[str, Any] = {}
    for event in events:
        payload = event.get("payload") or {}
        task_id = payload.get("task_id")
        role = delivery.delivery_role(event) if plan_for_tasks else None
        if (
            task_id
            and event["kind"] in _TASK_STATUS_BY_KIND
            and role
            and delivery.is_plan_task_id(task_id, plan_for_tasks)
        ):
            # A task identifier can belong to analysis work too. Plan identity
            # comes exclusively from delivery_state; task prefixes are not a
            # reliable source of a delivery plan.
            tasks[str(task_id)] = {
                "task_id": str(task_id),
                "status": _TASK_STATUS_BY_KIND[event["kind"]],
                "ts": event["ts"],
                "role": role,
                # A task's run carries the task's own id.
                "run_id": str(task_id),
            }
        if event["kind"] in _VERIFY_KINDS:
            verdict = (
                payload.get("verdict")
                or payload.get("result")
                or payload.get("decision")
            )
            failed = {str(a) for a in payload.get("failed_ac") or []}
            judged = {
                str(r.get("ref")): r.get("passed")
                for r in payload.get("acceptance_results") or []
                if isinstance(r, dict)
            }
            for ac_id in criteria:
                ref = f"{element_id}#{ac_id}"
                if ref in judged:
                    result = _PASSED_LABEL.get(judged[ref], "unverifiable")
                elif ac_id in failed or ref in failed:
                    result = "unverifiable" if verdict == "unable" else "failed"
                else:
                    result = "passed"
                verify[cast(str, ac_id)] = {
                    "criterion": ac_id,
                    "result": result,
                    "verdict": verdict,
                    "ts": event["ts"],
                    "run_id": event.get("run_id"),
                }
        if event["kind"].startswith("delivery/deploy-"):
            if deploy is None:
                deploy = {"state": event["kind"].removeprefix("delivery/deploy-")}
            deploy_target = {
                "host": payload.get("host")
                or payload.get("environment")
                or event.get("env"),
                "revision": payload.get("revision"),
            }
    if deploy is not None:
        deploy = {**deploy_target, **deploy}

    facts = _plan_task_facts(project_path, element_id, plan_id) if plan_id else {}
    for task in tasks.values():
        number = task["task_id"].partition("::")[2]
        task["number"] = number or None
        task.update(facts.get(number, {}))

    # Only the count: the questions themselves are listed in the Inbox.
    from src.agents.questions import QuestionList

    open_questions = sum(
        1
        for q in QuestionList(Path(project_path)).query(status="open")
        if q.source == element_id
    )

    return {
        "plan": _card_plan(plan_id, plan),
        "tasks": list(tasks.values()),
        "verify": [verify[ac_id] for ac_id in criteria if ac_id in verify],
        "deploy": deploy,
        "open_questions": open_questions,
    }


@implements("COM-2850")
def _card_plan(
    plan_id: str | None, plan: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The plan as the element card reads return it; ``unread`` is present
    only when the plan record carries that mark."""
    if not plan_id:
        return None
    plan = plan or {}
    shown = {"plan_id": plan_id, "status": plan.get("status")}
    if plan.get("unread"):
        shown["unread"] = plan["unread"]
    return shown


_CARD_METHODOLOGY: dict[str, tuple[tuple[int, int], Any]] = {}


def _card_methodology(path: Path, loader: Any) -> Any:
    """The project methodology, parsed once per file revision (COM-515).

    Parsing the YAML on every card load costs ~100 ms and the card only reads
    the result, so the parsed object is reused until the file changes.
    """
    stat = path.stat()
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _CARD_METHODOLOGY.get(str(path))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    methodology = loader(path)
    _CARD_METHODOLOGY[str(path)] = (stamp, methodology)
    return methodology


@implements("WID-080", note="the first load_card call fits the REQ-048 budget.")
def warm_card_methodology(project_path: str | Path) -> None:
    """Parse the project methodology, fold the card's projections and hold the
    trace-level index of the card's span ahead of the first card load, so the
    first call does not pay for any of them (COM-515).


    """
    from src.config.methodology import load_methodology
    from src.tracing import warm_trace_levels

    try:
        # COM-1047: the element of the `mcp/tool_called` event every call emits.
        warm_trace_levels("COM-1047")
    except Exception:
        pass  # the first traced call builds the index the same way

    for key in ("element_versions", "card_details", "task_records", "delivery_state"):
        try:
            projection_get(project_path, key=key)
        except Exception:
            pass

    path = Path(project_path) / "methodology.yaml"
    try:
        if path.exists():
            _card_methodology(path, load_methodology)
    except Exception:
        pass  # load_card falls back to the kernel the same way


_CONFIRMED_SOURCE_OPEN_MARKER_KIND = "delivery/confirmed-source-open-marker"
_CONFIRMED_SOURCE_OPEN_MARKER_NAME = "confirmed_source_open_elements"
_CLOSED_ELEMENT_STATUSES = frozenset(
    {ElementStatus.CONFIRMED, ElementStatus.DEPRECATED}
)


@implements("COM-3047")
def _confirmed_source_open_markers(
    project_path: str | Path,
    storage: Any,
    element: Any,
    related: dict[str, Any],
    titles: dict[str, str],
) -> list[dict[str, str]]:
    """Deduplicated marker state per (element, confirmed source) pair without
    filing new sources or scanning all elements.
    """
    pairs: dict[tuple[str, str], str] = {}
    if element.aspect != "sources":
        if element.status not in _CLOSED_ELEMENT_STATUSES:
            status_val = (
                element.status.value
                if isinstance(element.status, ElementStatus)
                else str(element.status)
            )
            for sid in element.derived_from or []:
                src = related.get(sid)
                if (
                    src is not None
                    and src.aspect == "sources"
                    and src.status == ElementStatus.CONFIRMED
                ):
                    pairs[(element.id, sid)] = status_val
    elif element.status == ElementStatus.CONFIRMED:
        marker_events = journal_query(
            project_path,
            element=element.id,
            kinds=[_CONFIRMED_SOURCE_OPEN_MARKER_KIND],
            order="desc",
            limit=_MAX_LIMIT,
        ).get("events", [])
        candidate_eids: set[str] = set()
        for event in marker_events:
            payload = event.get("payload") or {}
            eid = payload.get("element_id")
            sid = payload.get("source_id")
            if isinstance(eid, str) and eid and sid == element.id:
                candidate_eids.add(eid)
        if candidate_eids:
            missing = candidate_eids - related.keys()
            looked_up = dict(related)
            if missing:
                if hasattr(storage, "get_summaries"):
                    looked_up.update(storage.get_summaries(missing))
                else:
                    for eid in missing:
                        try:
                            looked_up[eid] = storage.read_element(eid)
                        except Exception:
                            continue
            for eid in candidate_eids:
                item = looked_up.get(eid)
                if (
                    item is None
                    or item.aspect == "sources"
                    or item.status in _CLOSED_ELEMENT_STATUSES
                    or element.id not in (item.derived_from or [])
                ):
                    continue
                status_val = (
                    item.status.value
                    if isinstance(item.status, ElementStatus)
                    else str(item.status)
                )
                pairs[(eid, element.id)] = status_val
                if eid not in titles and getattr(item, "title", None):
                    titles[eid] = item.title

    return [
        {
            "marker": _CONFIRMED_SOURCE_OPEN_MARKER_NAME,
            "element_id": eid,
            "source_id": sid,
            "element_status": status_val,
        }
        for (eid, sid), status_val in sorted(pairs.items())
    ]


@implements("CON-094", "CON-095", "CON-145", "COM-3047")
def _card_header_fields(
    project_path: str | Path,
    storage: Any,
    element: Any,
    *,
    versions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """What the element card header and its Attributes/Links sections show
    beyond the element's own fields: aspect, sources, the last change (who
    and when), the element's file, titles of the elements its chips name and
    the kernel attribute names (listed first in the Attributes table), the
    attributes the methodology declares for the element's type, the tags,
    the links with their suspect state, the analysis that wrote the element
    and its last 3 changes.




    """
    from src.config.methodology import (
        get_element_type,
        get_relationship_type,
        load_kernel,
        load_methodology,
    )
    from src.storage.relationships import annotate_relationships

    referenced = {element.parent, *element.derived_from} | {
        entry.target
        for entries in (element.relationships or {}).values()
        for entry in entries
    }
    referenced.discard(None)
    named = referenced | set(element.children)
    # COM-515: a wide lineage must not parse one Markdown file per child
    # inside the aggregate either. Titles, source metadata and link hashes
    # all share the storage adapter's resident summary batch.
    # COM-2127: looked up by id, never by listing every element.
    if not named:
        summaries = {}
    elif hasattr(storage, "get_summaries"):
        summaries = storage.get_summaries(named)
    else:
        summaries = {summary.id: summary for summary in storage.list_all()}
    related = {eid: summaries[eid] for eid in named if eid in summaries}
    # Archived sources are outside the active summary batch. Resolve only
    # explicitly referenced sources/links there; lineage uses active rows.
    for eid in referenced - related.keys():
        try:
            related[eid] = storage.read_element(eid)
        except Exception:
            continue
    titles = {eid: item.title for eid, item in related.items()}
    changes = (
        list(reversed(versions[-3:]))
        if versions is not None
        else journal_query(
            project_path,
            element=element.id,
            kinds=["element/changed"],
            order="desc",
            limit=3,
        ).get("events", [])
    )
    # CON-145: only a write changes the element; a Discuss turn or an LLM call
    # journaled on it is not its last change.
    last = changes[:1]
    kernel = load_kernel()
    # The attributes the methodology declares for the element's type: the
    # project's own methodology, else the kernel's.
    method_path = Path(project_path) / "methodology.yaml"
    try:
        methodology = (
            _card_methodology(method_path, load_methodology)
            if method_path.exists()
            else kernel
        )
    except Exception:
        methodology = kernel
    type_def = (
        get_element_type(methodology, element.aspect, element.element_type)
        if methodology
        else None
    )
    # The analysis that wrote the element: the latest one among its sources.
    analysis: dict[str, Any] | None = None
    for sid in element.derived_from:
        if sid not in related:
            continue
        found = (related[sid].attributes or {}).get("analysis")
        if isinstance(found, dict) and (
            analysis is None or str(found.get("ts") or "") > str(analysis["ts"] or "")
        ):
            analysis = {
                "source": sid,
                "analyst": found.get("analyst"),
                "ts": found.get("ts"),
            }
    confirmed_source_open_markers = _confirmed_source_open_markers(
        project_path, storage, element, related, titles
    )
    return {
        "aspect": element.aspect,
        "tags": list(element.tags),
        "derived_from": list(element.derived_from),
        "last_change": (
            {"ts": last[0].get("ts"), "agent": last[0].get("agent")} if last else None
        ),
        "changes": [{"ts": e.get("ts"), "agent": e.get("agent")} for e in changes],
        "analysis": analysis,
        "path": storage.get_element_path(element.id),
        "titles": titles,
        "kernel_attributes": (
            [a.name for a in kernel.common_attributes] if kernel else []
        ),
        "attribute_fields": [
            {"name": a.name, "label": a.title, "type": a.type}
            for a in ((type_def.attributes or []) if type_def else [])
        ],
        # Each relationship type's own label, for its group title.
        "relationship_labels": {
            name: rt.title
            for name in (element.relationships or {})
            if methodology and (rt := get_relationship_type(methodology, name))
        },
        # Suspect state per link (FIE-027), for the chip marker.
        "relationships": (
            annotate_relationships(
                element,
                version_map={
                    eid: summary.content_hash for eid, summary in summaries.items()
                },
            )
            if element.relationships
            else {}
        ),
        "confirmed_source_open_markers": confirmed_source_open_markers,
    }


@implements("COM-2127", "REQ-399", "REQ-400")
def _read_card_slice_rows(
    project_path: str | Path, element_id: str, since: str
) -> dict[str, Any] | None:
    """The card slice from the indexed projection tables, or ``None`` when they lag.

    Every read is a query by element, plan or task key; no projection JSON
    file is parsed.




    """
    from src.journal import store
    from src.journal.projections import card_rows

    if store.is_unified_store(project_path):
        return None

    part_errors = {}
    with store.read_snapshot(project_path) as conn:
        if conn is None:
            return None
        (head,) = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
        ).fetchone()
        if not head or card_rows.applied_seq(conn) != head:
            return None
        delivery = {}
        if "delivery_state" in get_merged_projections():
            try:
                result = projection_get(
                    project_path, key="delivery_state", committed=True
                )
                if "error" in result:
                    raise RuntimeError(result["error"])
                delivery = result["state"]
            except Exception as exc:
                part_errors["delivery_state"] = str(exc)
        plan_id = delivery.get("elements", {}).get(element_id, {}).get("plan_id")
        rows = card_rows.read_slice(conn, element_id, plan_id)
    latest: dict[str, Any] = {}
    costs: list[Any] = []
    tokens: list[Any] = []
    for task_id, _attempt, last_ts, attempt_ts, record in rows["tasks"]:
        if last_ts < since:
            continue
        key = task_id.partition("::")[2]
        if key not in latest or record["attempt"] > latest[key]["attempt"]:
            latest[key] = record
        if attempt_ts < since:
            continue
        if record.get("element_ids") and element_id not in record["element_ids"]:
            continue
        if record.get("cost_usd") is not None:
            costs.append(record["cost_usd"])
        if record.get("tokens") is not None:
            tokens.append(record["tokens"])
    return {
        "versions": rows["versions"],
        "element_details": rows["element_details"],
        "plan_id": plan_id,
        "plan": delivery.get("plans", {}).get(plan_id) or {},
        "facts": rows["facts"],
        "latest": latest,
        "costs": costs,
        "tokens": tokens,
        "part_errors": part_errors,
    }


def _stored_rows_usable(project_path: str | Path, key: str) -> bool:
    """Whether the stored rows of large projection ``key`` exist and carry this
    build's state version, so its rows may be read by key."""
    from src.journal.projections.cache import LARGE_PROJECTION_KEYS, ProjectionCache

    projection = get_merged_projections().get(key)
    if projection is None or key not in LARGE_PROJECTION_KEYS:
        return False
    try:
        last_seq, version = ProjectionCache(project_path).stored_meta(key)
    except Exception:
        return False
    return bool(last_seq) and version == projection.initial().get("version")


@implements("COM-2722")
def read_card_slice_by_key(
    project_path: str | Path,
    *,
    element_id: str,
    since: str,
    part_errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read one element's card slice by key from stored projection rows when card rows lag."""
    errors = dict(part_errors) if part_errors is not None else {}

    def state(key: str) -> dict[str, Any]:
        try:
            result = projection_get(project_path, key=key, committed=True)
            if "error" in result:
                raise RuntimeError(result["error"])
            return result["state"]
        except Exception as exc:
            errors[key] = str(exc)
            return {}

    by_key = {
        key: _stored_rows_usable(project_path, key)
        for key in (
            "element_versions",
            "task_records",
            "card_details",
            "delivery_state",
        )
    }
    # Independent committed snapshots retain the other parts if one read fails.
    keys = [key for key, usable in by_key.items() if not usable]
    if by_key["delivery_state"] or "delivery_state" not in get_merged_projections():
        keys = [key for key in keys if key != "delivery_state"]
    loaded: dict[str, Any] = {}
    if keys:
        with ThreadPoolExecutor(len(keys)) as pool:
            futures = [pool.submit(copy_context().run, state, key) for key in keys]
            loaded = dict(zip(keys, (future.result() for future in futures)))

    def rows(key: str, section: str, row_keys: list[str]) -> dict[str, Any]:
        from src.journal.projections.cache import read_projection_rows

        try:
            return read_projection_rows(project_path, key, section, row_keys)
        except Exception as exc:
            errors[key] = str(exc)
            return {}

    if by_key["delivery_state"]:
        own = rows("delivery_state", "elements", [element_id]).get(element_id, {})
        plan_id = own.get("plan_id")
        delivery = {
            "elements": {element_id: own},
            "plans": rows("delivery_state", "plans", [plan_id]) if plan_id else {},
        }
    else:
        delivery = loaded.get("delivery_state", {})
        plan_id = delivery.get("elements", {}).get(element_id, {}).get("plan_id")
    if by_key["card_details"]:
        details = {
            "elements": rows("card_details", "elements", [element_id]),
            "plans": rows("card_details", "plans", [plan_id]) if plan_id else {},
        }
    else:
        details = loaded["card_details"]

    if by_key["task_records"]:
        task_ids = (
            rows("task_records", "plan_index", [plan_id]).get(plan_id, [])
            if plan_id
            else []
        )
        records = {
            "plan_index": {plan_id: task_ids},
            "task_records": (
                rows("task_records", "task_records", task_ids) if task_ids else {}
            ),
            "task_last_ts": (
                rows("task_records", "task_last_ts", task_ids) if task_ids else {}
            ),
        }
        if by_key["card_details"]:
            details["attempt_ts"] = (
                rows("card_details", "attempt_ts", task_ids) if task_ids else {}
            )
    else:
        records = loaded["task_records"]
        if by_key["card_details"]:
            task_ids = list(records.get("plan_index", {}).get(plan_id, []))
            details["attempt_ts"] = (
                rows("card_details", "attempt_ts", task_ids) if task_ids else {}
            )
    if by_key["element_versions"]:
        loaded["element_versions"] = {
            "elements": rows("element_versions", "elements", [element_id])
        }
    task_records = records.get("task_records", {})
    last_ts = records.get("task_last_ts", {})
    attempt_ts = details.get("attempt_ts", {})
    latest = {}
    costs = []
    tokens = []
    for task_id in records.get("plan_index", {}).get(plan_id, []):
        if last_ts.get(task_id, "") < since:
            continue
        attempts = task_records.get(task_id, {}).get("attempts", {})
        if attempts:
            latest[task_id.partition("::")[2]] = max(
                attempts.values(), key=lambda r: r["attempt"]
            )
        for attempt, record in attempts.items():
            if attempt_ts.get(task_id, {}).get(attempt, "") < since:
                continue
            if record.get("element_ids") and element_id not in record["element_ids"]:
                continue
            if record.get("cost_usd") is not None:
                costs.append(record["cost_usd"])
            if record.get("tokens") is not None:
                tokens.append(record["tokens"])
    return {
        "versions": loaded["element_versions"]
        .get("elements", {})
        .get(element_id, {})
        .get("versions", []),
        "element_details": details.get("elements", {}).get(element_id, {}),
        "plan_id": plan_id,
        "plan": delivery.get("plans", {}).get(plan_id) or {},
        "facts": details.get("plans", {}).get(plan_id, {}),
        "latest": latest,
        "costs": costs,
        "tokens": tokens,
        "part_errors": errors,
    }


@implements("COM-2127", "REQ-399", "REQ-400")
def read_card_slice(
    project_path: str | Path, *, element_id: str, since: str
) -> dict[str, Any]:
    """One element's slice of the projections, read by key.

    The projections live folded in memory (the checkpoint file is not parsed
    here); the slice is taken by element id and by its plan id, never by
    walking the whole-project state.
    """
    part_errors: dict[str, str] = {}
    try:
        from_rows = _read_card_slice_rows(project_path, element_id, since)
    except Exception as exc:
        part_errors["card_rows"] = str(exc)
        from_rows = None
    if from_rows is not None:
        return from_rows
    return read_card_slice_by_key(
        project_path, element_id=element_id, since=since, part_errors=part_errors
    )


_LIVE_COVERAGE_STATES = ("ok", "empty", "refused")


def _parse_iso_ts(value: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp


def _latest_shipping_promotion(
    project_path: str | Path, element_id: str
) -> dict[str, Any] | None:
    """Return the newest promotion/release event that shipped ``element_id``, or None."""
    from src.journal.seq_cache import cached_events

    def _build() -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for event in cached_events(
            project_path,
            (
                "delivery/blue-promoted",
                "delivery/blue-revision-promoted",
                "deployment/recorded",
            ),
        ):
            payload = event.payload or {}
            if event.kind == "deployment/recorded":
                if (
                    str(payload.get("purpose") or "").strip().lower() != "release"
                    or str(payload.get("status") or "").strip().lower() != "live"
                ):
                    continue
            ids = [
                str(x)
                for x in (
                    payload.get("element_ids")
                    or payload.get("confirmed_elements")
                    or event.elements
                    or []
                )
                if x
            ]
            revision = (
                payload.get("revision")
                or payload.get("to_revision")
                or payload.get("commit")
            )
            if not ids or not revision:
                continue
            normalized = {
                "seq": event.seq,
                "ts": event.ts,
                "kind": event.kind,
                "run_id": event.run_id,
                "payload": {
                    **payload,
                    "element_ids": ids,
                    "revision": revision,
                },
            }
            for target_id in ids:
                prev = latest.get(target_id)
                if prev is None or str(event.ts) >= str(prev["ts"]):
                    latest[target_id] = normalized
        return latest

    return cached_by_seq(project_path, "card:latest_promotions", _build).get(element_id)


@implements("COM-2893.summarize_card_live_evidence", "COM-2893")
def summarize_card_live_evidence(
    project_path: str | Path,
    element: Any,
    *,
    promotion: Any = None,
    observations: list[Any] | None = None,
    marks: list[dict[str, Any]] | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """Build the element card's live evidence summary from COM-2553 and live marks."""
    from src.config.live_signals import read_operation_history
    from src.services.observation_marks import read_observation_marks
    from src.tracing import (
        check_observable,
        current_code_fingerprint,
        derive_live_evidence,
    )

    if promotion is None:
        promotion = _latest_shipping_promotion(project_path, element.id)
    if marks is None:
        marks = read_observation_marks(project_path, "live")
    observable = check_observable(element, project_path=project_path)
    if observations is None:
        if (
            promotion is not None
            and observable["runtime"]
            and observable["verdict"] != "unobservable"
        ):
            observations = read_operation_history(project_path, element.id)
        else:
            observations = []

    evidence = derive_live_evidence(
        element,
        promotion,
        observations,
        project_path=project_path,
        now=now,
        marks=marks,
    )

    def _as_dict(value: Any) -> dict[str, Any]:
        return value.model_dump() if hasattr(value, "model_dump") else dict(value)

    shipped = _as_dict(promotion) if promotion is not None else None
    shipped_payload = (shipped.get("payload") or {}) if shipped else {}
    shipped_revision = (
        shipped_payload.get("revision") or shipped_payload.get("to_revision")
        if shipped
        else None
    )
    shipped_host = shipped_payload.get("host") if shipped else None
    operations: list[str] = list(evidence.get("operations") or [])
    live_marks = [
        m
        for m in marks
        if m.get("level") == "live" and m.get("element_id") == element.id
    ]

    state_coverage: list[dict[str, Any]] = []
    matched_live_marks: list[dict[str, Any]] = []
    for address in operations:
        op_name = address.removeprefix(f"{element.id}.")
        fingerprint = current_code_fingerprint(address)
        op_marks = [
            m
            for m in live_marks
            if m.get("operation") in {op_name, address}
            and (fingerprint is None or m.get("code_fingerprint") == fingerprint)
        ]
        matched_live_marks.extend(op_marks)
        states: dict[str, dict[str, Any]] = {}
        for state in _LIVE_COVERAGE_STATES:
            state_marks = [m for m in op_marks if m.get("outcome") == state]
            if state_marks:
                newest = max(state_marks, key=lambda m: str(m.get("first_seen") or ""))
                states[state] = {
                    "observed": True,
                    "first_seen": newest.get("first_seen"),
                    "trace_id": newest.get("trace_id"),
                }
            else:
                states[state] = {
                    "observed": False,
                    "first_seen": None,
                    "trace_id": None,
                }
        state_coverage.append(
            {
                "operation": address,
                "name": op_name,
                "states": states,
            }
        )

    # Extract the newest post-promotion live observation (with revision and run/event ref).
    last_observation: dict[str, Any] | None = None
    if shipped is not None and shipped_revision:
        shipped_ts = _parse_iso_ts(shipped["ts"])
        candidates: list[tuple[dict[str, Any], dict[str, Any], str]] = []
        for obs in observations:
            event = _as_dict(obs)
            details = event.get("payload") or {}
            op_raw = (
                details.get("address")
                or event.get("address")
                or details.get("operation")
                or event.get("operation")
            )
            address = op_raw if op_raw and "." in op_raw else f"{element.id}.{op_raw}"
            ev_element = event.get("element_id")
            ev_elements = event.get("elements") or ([ev_element] if ev_element else [])
            if (
                element.id not in ev_elements
                or (operations and address not in operations)
                or event.get("kind", event.get("event"))
                not in {"op/finished", "op/failed"}
                or event.get("env") not in {"live", "prod"}
                or details.get("fixture")
                or event.get("origin", details.get("origin")) != "live"
                or (
                    shipped_host
                    and details.get("host", event.get("host")) != shipped_host
                )
            ):
                continue
            ev_rev = details.get("build_revision") or details.get("revision")
            if _parse_iso_ts(event["ts"]) > shipped_ts and ev_rev == shipped_revision:
                candidates.append((event, details, address))
        if candidates:
            event, details, address = max(
                candidates, key=lambda item: _parse_iso_ts(item[0]["ts"])
            )
            last_observation = {
                "ts": event["ts"],
                "revision": details.get("build_revision")
                or details.get("revision")
                or shipped_revision,
                "run_id": event.get("run_id")
                or details.get("run_id")
                or details.get("trace_id"),
                "event_seq": event.get("seq"),
                "event_kind": event.get("kind") or event.get("event"),
                "operation": address,
                "outcome": details.get("outcome") or event.get("outcome"),
                "host": details.get("host") or event.get("host") or shipped_host,
            }
        elif evidence["verdict"] == "confirmed" and matched_live_marks:
            newest_mark = max(
                matched_live_marks, key=lambda m: str(m.get("first_seen") or "")
            )
            last_observation = {
                "ts": newest_mark.get("first_seen"),
                "revision": shipped_revision,
                "run_id": newest_mark.get("trace_id"),
                "event_seq": None,
                "event_kind": "op/finished",
                "operation": f"{element.id}.{newest_mark['operation']}",
                "outcome": newest_mark.get("outcome"),
                "host": shipped_host,
            }

    host = shipped_host or (last_observation.get("host") if last_observation else None)
    signal: dict[str, Any] | None
    if operations:
        primary = operations[0]
        signal = {
            "kind": "operation",
            "name": primary.removeprefix(f"{element.id}."),
            "operation": primary,
            "operations": operations,
            "host": host,
        }
    elif not evidence.get("runtime", True):
        signal = {
            "kind": "promotion",
            "name": element.id,
            "operation": None,
            "operations": [],
            "host": host,
        }
    else:
        signal = None

    verdict = evidence["verdict"]
    expected_at = evidence.get("expected_at")
    if now is None:
        now_dt = datetime.now(UTC)
    elif isinstance(now, str):
        now_dt = _parse_iso_ts(now)
    else:
        now_dt = now.replace(tzinfo=UTC) if now.tzinfo is None else now
    status_str = str(getattr(element.status, "value", element.status))
    overdue = (
        status_str == "tested"
        and verdict == "waiting"
        and expected_at is not None
        and _parse_iso_ts(expected_at) <= now_dt
    )

    return {
        "verdict": verdict,
        "reason": evidence.get("reason"),
        "signal": signal,
        "observed": verdict == "confirmed",
        "waiting": verdict == "waiting",
        "overdue": overdue,
        "expected_at": expected_at,
        "promotion": (
            {
                "ts": shipped["ts"],
                "revision": shipped_revision,
                "host": shipped_host,
            }
            if shipped is not None
            else None
        ),
        "last_observation": last_observation,
        "state_coverage": state_coverage,
    }


@implements("COM-3040", "COM-3041")
def _milestone_included_ids(element: Any) -> list[str]:
    """Return unique target IDs of ``element``'s ``includes`` relationships in order."""
    rels = getattr(element, "relationships", None) or {}
    entries = rels.get("includes") or []
    seen: set[str] = set()
    ordered: list[str] = []
    for entry in entries:
        target: Any
        if isinstance(entry, str):
            target = entry
        elif isinstance(entry, dict):
            target = entry.get("target")
        else:
            target = getattr(entry, "target", None)
        if target and str(target) not in seen:
            seen.add(str(target))
            ordered.append(str(target))
    return ordered


def _element_status_value(obj: Any) -> str | None:
    status = getattr(obj, "status", None)
    if status is None:
        return None
    return status.value if hasattr(status, "value") else str(status)


def _row_blocker(
    row: dict[str, Any],
    el: dict[str, Any] | None,
    plan: dict[str, Any] | None,
) -> str | None:
    where = row.get("where_now") or {}
    state = where.get("state")
    if state == "question":
        qid = where.get("question_id") or row.get("question_id")
        return f"open question {qid}" if qid else "open question"
    if state == "gate":
        gate = where.get("gate")
        return f"pending gate {gate}" if gate else "pending gate"
    if state == "held":
        return str(where.get("marker") or where.get("reason") or "held")
    if where.get("reason"):
        return str(where["reason"])
    if row.get("reason"):
        return str(row["reason"])
    waiting = row.get("waiting")
    if isinstance(waiting, dict) and waiting.get("reason"):
        w_reason = str(waiting["reason"])
        w_blocker = str(waiting.get("blocker") or "")
        if w_blocker and w_blocker != row.get("element"):
            return f"{w_reason}: {w_blocker}"
        return w_reason
    if el and el.get("blocked_reason"):
        return str(el["blocked_reason"])
    if plan and plan.get("stall_reason"):
        return str(plan["stall_reason"])
    if plan and plan.get("status") in ("failed", "broken"):
        return f"plan {plan['status']}"
    return None


@implements("COM-3040", "COM-3041")
def _pick_main_blocker(
    readiness_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    blocked = [r for r in readiness_rows if not r["ready"] and r.get("blocker")]
    if not blocked:
        return None
    owner_states = {"question", "gate"}
    chosen = next(
        (r for r in blocked if (r.get("where_now") or {}).get("state") in owner_states),
        blocked[0],
    )
    return {
        "element": chosen["element"],
        "title": chosen.get("title"),
        "reason": chosen["blocker"],
    }


@implements("COM-3040", "COM-3041")
def _compute_milestone_readiness(
    project_path: str | Path,
    storage: Any,
    milestone_element: Any,
    *,
    elements: dict[str, dict[str, Any]] | None = None,
    plans: dict[str, dict[str, Any]] | None = None,
    question_by_element: dict[str, Any] | None = None,
    board_rows: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute a milestone's readiness table and «N of M ready» summary on the fly."""
    included_ids = _milestone_included_ids(milestone_element)
    if elements is None or plans is None:
        projected = projection_get(project_path, key="delivery_state")
        state = (projected.get("state") or {}) if "error" not in projected else {}
        elements = state.get("elements") or {}
        plans = state.get("plans") or {}
    if question_by_element is None:
        from src.agents.questions import QuestionList

        try:
            open_questions = QuestionList(Path(project_path)).open_questions()
        except Exception:
            open_questions = []
        question_by_element = {q.source: q for q in open_questions if q.source}

    summaries: dict[str, Any] = {}
    if included_ids and storage is not None:
        if hasattr(storage, "get_summaries"):
            try:
                summaries = storage.get_summaries(set(included_ids)) or {}
            except Exception:
                summaries = {}
        for eid in included_ids:
            if eid in summaries:
                continue
            try:
                summaries[eid] = storage.read_element(eid)
            except Exception:
                continue

    readiness_rows: list[dict[str, Any]] = []
    ready_count = 0
    for eid in included_ids:
        model_el = summaries.get(eid)
        el = elements.get(eid) or {}
        el_plan_id = el.get("plan_id")
        plan = plans.get(el_plan_id) if el_plan_id else None
        board_row = (board_rows or {}).get(eid)

        title = (
            getattr(model_el, "title", None)
            or (board_row.get("title") if board_row else None)
            or el.get("title")
        )
        status = (
            _element_status_value(model_el)
            or el.get("status")
            or (board_row.get("status") if board_row else None)
            or "draft"
        )
        is_ready = status == "confirmed"
        if is_ready:
            ready_count += 1
            where_now: dict[str, Any] = {"state": "confirmed"}
            blocker: str | None = None
            next_step: str | None = None
        elif board_row is not None:
            where_now = dict(board_row.get("where_now") or {"state": "unknown"})
            blocker = _row_blocker(board_row, el, plan)
            next_step = board_row.get("next_step")
        else:
            question = question_by_element.get(eid)
            pending_gate = next(
                (
                    name
                    for name, gate in (el.get("gates") or {}).items()
                    if gate.get("state") == "pending"
                    and gate.get("expected_subject") == "owner"
                ),
                None,
            )
            if question is not None:
                where_now = {"state": "question", "question_id": question.id}
                blocker = f"open question {question.id}"
                next_step = "answer_question"
            elif pending_gate:
                where_now = {"state": "gate", "gate": pending_gate}
                blocker = f"pending gate {pending_gate}"
                next_step = "decide_gate"
            elif plan is not None and plan.get("stall_reason"):
                where_now = {"state": "parked", "reason": plan["stall_reason"]}
                blocker = str(plan["stall_reason"])
                next_step = (
                    "replan"
                    if plan.get("status") in ("failed", "broken")
                    else "unblock"
                )
            elif (
                el.get("escalation") == "manager"
                or el.get("phase") == "blocked"
                or (plan is not None and plan.get("status") in ("failed", "broken"))
            ):
                reason = el.get("blocked_reason") or (
                    f"plan {plan.get('status')}"
                    if plan and plan.get("status") in ("failed", "broken")
                    else "blocked"
                )
                where_now = {"state": "parked", "reason": reason}
                blocker = str(reason)
                next_step = "replan"
            elif plan is not None and (
                plan.get("status") in ("done", "superseded")
                or plan.get("terminal")
                or plan.get("superseded_by")
            ):
                where_now = {"state": "plan_closed", "plan_status": plan.get("status")}
                blocker = None
                next_step = "confirm"
            elif plan is not None and plan.get("deploy"):
                where_now = {
                    "state": "deploy",
                    "deploy_state": plan["deploy"].get("state"),
                }
                blocker = None
                next_step = "deploy"
            elif plan is not None:
                where_now = {"state": "in_progress", "plan_id": el_plan_id}
                blocker = None
                next_step = "dispatch_next_task"
            elif el.get("phase"):
                where_now = {"state": "phase", "phase": el.get("phase")}
                blocker = el.get("blocked_reason") or None
                next_step = "plan" if el.get("phase") == "reviewed" else "analyse"
            else:
                where_now = {"state": "unstarted"}
                blocker = None
                next_step = "plan" if status == "reviewed" else "analyse"

        readiness_rows.append(
            {
                "element": eid,
                "title": title,
                "status": status,
                "ready": is_ready,
                "where_now": where_now,
                "blocker": blocker,
                "next_step": next_step,
            }
        )

    total_count = len(included_ids)
    return {
        "ready": ready_count,
        "total": total_count,
        "summary": f"{ready_count} of {total_count} ready",
        "main_blocker": _pick_main_blocker(readiness_rows),
        "rows": readiness_rows,
    }


@implements(
    "STE-060",
    "REQ-399",
    "REQ-400",
    "COM-3040",
    note="distinguish a missing element from a failed source.",
)
def load_card(
    project_path: str | Path,
    storage: Any,
    *,
    element_id: str,
    window: str = _DEFAULT_WINDOW,
    time: str = "design-time",
    media: str = "text",
) -> dict[str, Any]:
    """Ready card aggregate; design facts use indexed projections (COM-515).

    No journal_query, plan replay or per-child view requests on this path.
    A missing delivery plugin means the installation has no delivery facts;
    a registered projection which fails is an error naming that source.




    """
    if time != "design-time" or media != "text":
        return element_view(
            project_path,
            storage,
            element_id=element_id,
            window=window,
            time=time,
            media=media,
        )
    try:
        element = storage.read_element(element_id)
    except KeyError:
        return {
            "error": f"Element {element_id!r} not found",
            "error_code": "element_not_found",
        }
    except Exception as exc:
        return {"error": f"model({element_id}): {exc}"}

    since, window_used = _resolve_window(window)
    try:
        slice_ = read_card_slice(project_path, element_id=element_id, since=since)
    except Exception as exc:
        slice_ = {"part_errors": {"projections": str(exc)}}
    part_errors = slice_.get("part_errors", {})
    versions = slice_.get("versions", [])
    plan_id = slice_.get("plan_id")
    plan = slice_.get("plan", {})
    facts = slice_.get("facts", {})
    latest = slice_.get("latest", {})
    costs = slice_.get("costs", [])
    tokens = slice_.get("tokens", [])
    tasks = []
    for number in plan.get("wbs", {}):
        record = latest.get(number, {})
        task_id = f"{plan_id}::{number}"
        tasks.append(
            {
                "task_id": task_id,
                "number": number,
                "status": plan.get("task_status", {}).get(number, "pending"),
                "role": record.get("role"),
                "run_id": record.get("run_id"),
                **facts.get(number, {}),
            }
        )
    verification = slice_.get("element_details", {}).get("verify") or {}
    verify = []
    if verification.get("ts", "") >= since:
        judged = {
            r.get("ref"): r.get("passed")
            for r in verification.get("acceptance_results", [])
            if isinstance(r, dict)
        }
        failed = verification.get("failed_ac", [])
        for ac in (element.attributes or {}).get("acceptance", []):
            if not isinstance(ac, dict) or not ac.get("id"):
                continue
            ac_id = ac["id"]
            ref = f"{element_id}#{ac_id}"
            result = (
                _PASSED_LABEL.get(judged[ref], "unverifiable")
                if ref in judged
                else (
                    "unverifiable"
                    if verification.get("verdict") == "unable"
                    else "failed"
                )
                if ac_id in failed or ref in failed
                else "passed"
            )
            verify.append(
                {
                    "criterion": ac_id,
                    "result": result,
                    "ts": verification["ts"],
                    "run_id": verification.get("run_id"),
                }
            )
    from src.agents.questions import QuestionList

    try:
        header = _card_header_fields(project_path, storage, element, versions=versions)
    except Exception as exc:
        part_errors["header"] = str(exc)
        header = {}

    try:
        open_questions = sum(
            q.source == element_id
            for q in QuestionList(Path(project_path)).open_questions()
        )
    except Exception as exc:
        part_errors["open_questions"] = str(exc)
        open_questions = None

    try:
        live_evidence = summarize_card_live_evidence(project_path, element)
    except Exception as exc:
        part_errors["live_evidence"] = str(exc)
        live_evidence = None

    milestone_readiness = None
    if element.element_type == "milestone":
        try:
            milestone_readiness = _compute_milestone_readiness(
                project_path, storage, element
            )
        except Exception as exc:
            part_errors["milestone_readiness"] = str(exc)

    card = {
        "element_id": element_id,
        "available": True,
        "window": window_used,
        "title": element.title,
        "status": element.status.value,
        "element_type": element.element_type,
        "content": element.content,
        "attributes": element.attributes,
        "acceptance": (element.attributes or {}).get("acceptance", []),
        "parent": element.parent,
        "children": element.children,
        "part_errors": part_errors,
        **header,
        "live_evidence": live_evidence,
        "own": {
            "plan": _card_plan(plan_id, plan),
            "tasks": tasks,
            "verify": verify,
            "deploy": plan.get("deploy"),
            "open_questions": open_questions,
        },
        "economics": {
            "cost_usd": sum(costs) if costs else None,
            "tokens": sum(tokens) if tokens else None,
        },
    }
    if milestone_readiness is not None:
        card["milestone_readiness"] = milestone_readiness
    return card


def load_card_schema() -> dict[str, Any]:
    return {
        "name": "load_card",
        "description": "[Spec] Ready element card aggregate from journal projections, with no event replay.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element_id": {"type": "string"},
                "window": {
                    "type": "string",
                    "description": "Relative window, e.g. 24h or 7d.",
                },
                "time": {"type": "string", "enum": list(_VALID_TIME)},
                "media": {"type": "string", "enum": list(_VALID_MEDIA)},
            },
            "required": ["project_path", "element_id"],
        },
    }


@implements(
    "COM-510",
    "COM-516",
    "COM-209",
    "FIE-032",
    "COM-3040",
    note="), and tasks without an entry follow, marked ``queued: False``.",
)
def element_view(
    project_path: str | Path,
    storage: Any,
    *,
    element_id: str,
    time: str = "design-time",
    media: str = "text",
    window: str = _DEFAULT_WINDOW,
    queue_entries: list[dict[str, Any]] | None = None,
    task_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Return one element's view along the time x media axes (COM-510).

    ``time`` is ``"design-time"`` (the element as it currently reads: text,
    attributes, acceptance criteria, relationships) or ``"run-time"``
    (what happened: journal events touching this element, within
    ``window``). ``media`` is ``"text"``, ``"image"`` or ``"dynamic"`` —
    only ``design-time`` x ``text`` and ``run-time`` x ``text``/``"dynamic"``
    currently have data; every other combination returns
    ``{"available": False, "reason": ...}`` instead of an error, so a
    caller renders the reason rather than an infinite spinner (COM-510
    AC-2).





    For a role element (``element_type == "role"``) the run-time text view
    also carries ``queue``: the role's tasks in the order of the role queue
    ordering function; ``queue_entries`` (dicts with ``task_id``,
    ``role`` (default: this element), ``priority``, ``enqueued_at``, ``claimed``) and ``task_ids`` come from the
    caller (``priority`` is the stored value, passed through unchanged: ``None`` stays
    ``None``, distinct from ``0``;

    ``window`` is a relative span (``"<n>h"``/``"<n>d"``/``"<n>w"``,
    default ``"24h"``) applied only on the run-time axis. The run-time
    view is a bounded summary (counts per kind, per-hour bins, last 50
    events without payloads); raw events come from :func:`element_events`.
    """
    if time not in _VALID_TIME:
        return {
            "error": f"Unknown time axis {time!r}. Valid values: {list(_VALID_TIME)}"
        }
    if media not in _VALID_MEDIA:
        return {
            "error": f"Unknown media axis {media!r}. Valid values: {list(_VALID_MEDIA)}"
        }

    try:
        element = storage.read_element(element_id)
    except Exception:
        return {"error": f"Element {element_id!r} not found"}

    base = {"element_id": element_id, "time": time, "media": media}

    if time == "design-time":
        if media != "text":
            return {
                **base,
                "available": False,
                "reason": f"design-time has no {media} view for this element yet",
                "available_combinations": _combinations_with_data(
                    project_path, element_id, window
                ),
            }
        since_ts, window_used = _resolve_window(window)
        own_events = list(
            reversed(
                journal_query(
                    project_path,
                    element=element_id,
                    since_ts=since_ts,
                    order="desc",
                    limit=_MAX_LIMIT,
                ).get("events", [])
            )
        )
        view = {
            **base,
            "available": True,
            "window": window_used,
            "own": element_runtime_text(project_path, element, own_events),
            **_card_header_fields(project_path, storage, element),
            "title": element.title,
            "status": element.status.value,
            "element_type": element.element_type,
            "content": element.content,
            "attributes": element.attributes,
            "acceptance": (element.attributes or {}).get("acceptance", []),
            "parent": element.parent,
            "children": element.children,
        }
        if element.element_type == "milestone":
            view["milestone_readiness"] = _compute_milestone_readiness(
                project_path, storage, element
            )
        return view

    # run-time
    since_ts, window_used = _resolve_window(window)
    query_result = journal_query(
        project_path,
        element=element_id,
        since_ts=since_ts,
        order="desc",
        limit=_MAX_LIMIT,
    )
    events = list(reversed(query_result.get("events", [])))
    result = {**base, "window": window_used}
    if (
        media == "text"
        and element.element_type == "role"
        and (queue_entries or task_ids)
    ):
        from src.extensions.registry import get_extension

        entries = [
            {
                "task_id": e["task_id"],
                "priority": e.get("priority"),
                "enqueued_at": float(e.get("enqueued_at", 0)),
                "claimed": bool(e.get("claimed", False)),
                "role": e.get("role", element_id),
            }
            for e in queue_entries or []
        ]
        ids = task_ids if task_ids is not None else [e["task_id"] for e in entries]
        # The queue order is the delivery plugin's; without it there is no
        # "queue" view (the observations-only reply below applies).
        queue = get_extension("delivery").role_queue_view(
            entries, [(element_id, t) for t in ids]
        )
        if queue is not None:
            result["queue"] = queue
    if not events and "queue" not in result:
        return {
            **result,
            "available": False,
            "reason": f"no observations for element {element_id} in window {window_used}",
            "available_combinations": _combinations_with_data(
                project_path, element_id, window_used
            ),
        }
    if media in ("text", "dynamic"):
        counts: dict[str, int] = {}
        bins: dict[str, int] = {}
        for event in events:
            counts[event["kind"]] = counts.get(event["kind"], 0) + 1
            hour = str(event["ts"])[:13] + ":00"
            bins[hour] = bins.get(hour, 0) + 1
        last_events = [
            {k: v for k, v in event.items() if k != "payload"}
            for event in events[-_SUMMARY_LAST_EVENTS:]
        ]
        summary = {
            **result,
            "available": True,
            "event_count": len(events),
            "truncated": bool(query_result.get("truncated")),
            "kind_counts": counts,
            "hour_bins": [{"hour": h, "count": bins[h]} for h in sorted(bins)],
            "last_events": last_events,
            "last_seq": query_result.get("last_seq", 0),
        }
        while last_events and len(json.dumps(summary, default=str)) > _VIEW_MAX_BYTES:
            del last_events[: max(1, len(last_events) // 2)]
        return summary
    return {
        **result,
        "available": False,
        "reason": "run-time has no image view yet",
        "available_combinations": _combinations_with_data(
            project_path, element_id, window_used
        ),
    }


@implements("COM-516", "COM-1462")
def element_events(
    project_path: str | Path,
    storage: Any,
    *,
    element_id: str,
    window: str = _DEFAULT_WINDOW,
    kind: str | None = None,
    cursor: int = 0,
    limit: int = _EVENTS_PAGE_MAX,
) -> dict[str, Any]:
    """Return one page of raw events (with payloads) touching ``element_id``.

    Pages are oldest-first; ``cursor`` is the last seq already seen (0 for
    the first page) and ``next_cursor`` is ``None`` on the last page.
    ``limit`` is clamped to 200. Every event carries the delivery ``role``
    and lifecycle ``stage`` the delivery plugin classified (``None`` when it
    is not delivery evidence or no plugin is registered).



    """
    try:
        storage.read_element(element_id)
    except Exception:
        return {"error": f"Element {element_id!r} not found"}
    try:
        limit_n = int(limit) if limit else _EVENTS_PAGE_MAX
    except (TypeError, ValueError):
        limit_n = _EVENTS_PAGE_MAX
    limit_n = max(1, min(limit_n, _EVENTS_PAGE_MAX))
    since_ts, window_used = _resolve_window(window)
    result = journal_query(
        project_path,
        element=element_id,
        kinds=[kind] if kind else None,
        since_ts=since_ts,
        min_seq=int(cursor or 0) + 1,
        order="asc",
        limit=limit_n,
    )
    if "error" in result:
        return result
    from src.extensions.registry import get_extension

    # The lifecycle strip reads these two fields and derives neither.
    delivery = get_extension("delivery")
    events = [
        {
            **event,
            "role": delivery.delivery_role(event),
            "stage": delivery.delivery_stage(event),
        }
        for event in result["events"]
    ]
    return {
        "element_id": element_id,
        "window": window_used,
        "events": events,
        "count": len(events),
        "next_cursor": events[-1]["seq"] if events and result["truncated"] else None,
    }


def element_events_schema() -> dict[str, Any]:
    return {
        "name": "element_events",
        "description": (
            "[Journal] Raw events with payloads for one element, oldest first, "
            "paginated by seq cursor (limit <= 200)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element_id": {"type": "string", "description": "Element ID."},
                "window": {
                    "type": "string",
                    "description": "Relative span, e.g. '24h', '7d'. Default '24h'.",
                },
                "kind": {"type": "string", "description": "Event kind filter."},
                "cursor": {
                    "type": "integer",
                    "description": "Last seq already seen; 0 for the first page.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Page size, at most 200. Default 200.",
                },
            },
            "required": ["project_path", "element_id"],
        },
    }


def _subtree_ids(storage: Any, root_id: str) -> set[str]:
    """Collect ``root_id`` and every descendant id via the element tree (no journal reads)."""
    ids: set[str] = set()
    stack = [root_id]
    while stack:
        current = stack.pop()
        if current in ids:
            continue
        ids.add(current)
        try:
            element = storage.read_element(current)
        except Exception:
            continue
        stack.extend(element.children or [])
    return ids


@implements("COM-516")
def runtime_summary(
    project_path: str | Path,
    storage: Any,
    *,
    element_id: str,
    window: str = _DEFAULT_WINDOW,
) -> dict[str, Any]:
    """Return an aggregate of journal events over ``element_id``'s subtree (COM-516).

    ``window`` is a relative span (``"<n>h"``/``"<n>d"``/``"<n>w"``, default
    ``"24h"``), same syntax as :func:`element_view`. The subtree (the element
    plus every descendant) is resolved from storage, not the journal; the
    subtree's events come from one batched :func:`journal_query` over the
    ``element -> seq`` index, bounded to ``window`` — never a full journal
    pass.



    Summary first: ``{"element_id", "window", "event_count", "run_count",
    "check_count", "failure_count", "kind_counts", "last_events"}`` where
    ``last_events`` is the 10 most recent matching events (newest first)
    without payloads — raw payloads come from :func:`element_events`.
    Unknown ``element_id`` returns ``{"error": ...}``.
    """
    try:
        storage.read_element(element_id)
    except Exception:
        return {"error": f"Element {element_id!r} not found"}

    subtree = _subtree_ids(storage, element_id)
    since_ts, window_used = _resolve_window(window)
    query_result = journal_query(
        project_path,
        elements=sorted(subtree),
        since_ts=since_ts,
        order="desc",
        limit=_MAX_LIMIT,
    )
    matched = query_result.get("events", [])

    run_count = 0
    check_count = 0
    failure_count = 0
    kind_counts: dict[str, int] = {}
    for event in matched:
        kind = event.get("kind", "")
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
        if "fail" in kind or "blocked" in kind or "error" in kind:
            failure_count += 1
        elif kind.startswith("run/"):
            run_count += 1
        elif "check" in kind or "gate" in kind:
            check_count += 1

    return {
        "element_id": element_id,
        "window": window_used,
        "event_count": len(matched),
        "truncated": bool(query_result.get("truncated")),
        "run_count": run_count,
        "check_count": check_count,
        "failure_count": failure_count,
        "kind_counts": kind_counts,
        "last_events": [
            {k: v for k, v in event.items() if k != "payload"} for event in matched[:10]
        ],
    }


def runtime_summary_schema() -> dict[str, Any]:
    return {
        "name": "runtime_summary",
        "description": (
            "[Journal] Aggregate of journal events over an element's subtree: "
            "summary first (run/check/failure and per-kind counts), then the "
            "10 most recent events without payloads, from one windowed "
            "element-index lookup rather than a full journal pass."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element_id": {
                    "type": "string",
                    "description": "Element ID (subtree root).",
                },
                "window": {
                    "type": "string",
                    "description": "Relative span, e.g. '24h', '7d', '4w'. Default '24h'.",
                },
            },
            "required": ["project_path", "element_id"],
        },
    }


# ======================================================================
# inbox — what is waiting for an addressee (COM-516)
# ======================================================================


_ID_PREFIX = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)*?\[([A-Z][A-Z0-9]*(?:-[A-Z]+)*-\d+(?:\.\w+)?)\]"
)


@implements("COM-1828")
def _question_element_id(q: Any) -> str:
    """The element a question is about: ``context.element_id`` /
    ``context.source_id``, else the ``[..][ID]`` prefix of its text. The
    ``source`` field (the asking agent) is never used.


    """
    ctx = q.context or {}
    for key in ("element_id", "source_id"):
        if isinstance(ctx.get(key), str) and ctx[key]:
            return ctx[key]
    m = _ID_PREFIX.match(q.question or "")
    return m.group(1) if m else ""


@implements("COM-1828", "COM-1862")
def _handled_by_agent(q: Any, settled: set[str]) -> bool:
    """True for an open question no live person has to decide.

    A report (at most one option, nothing to choose), a question an agent
    already took (``context.handled_by`` / ``context.superseded``), or one
    about an element that is settled (:func:`_settled_sources`).




    """
    if q.status != "open":
        return False
    ctx = q.context or {}
    return (
        len(q.options) <= 1
        or bool(ctx.get("handled_by") or ctx.get("superseded"))
        or _question_element_id(q) in settled
    )


@implements("COM-1828")
def _settled_sources(project_path: str | Path, ids: set[str]) -> set[str]:
    """Those of ``ids`` naming a settled element: confirmed or deprecated,
    or a backlog source (``owner_approved`` false, or tagged ``backlog``).


    """
    from src.storage.filesystem import shared_storage

    storage = shared_storage(Path(project_path))
    out: set[str] = set()
    for element_id in ids:
        try:
            element = storage.read_element(element_id)
        except Exception:  # not an element id
            continue
        status = getattr(element.status, "value", "")
        attrs = getattr(element, "attributes", None) or {}
        if (
            status in ("confirmed", "deprecated")
            or attrs.get("owner_approved") is False
            or "backlog" in (getattr(element, "tags", None) or [])
        ):
            out.add(element_id)
    return out


@implements(
    "COM-516",
    "COM-915",
    "COM-1012",
    "COM-3094",
    note="the Inbox lists only owner-addressed questions;; the badge counts only what the Inbox lists;; exposes Incoming stream from the pre-analysis source queue.",
)
def inbox(
    project_path: str | Path,
    *,
    for_role: str = "",
    answered_since: str = "",
    include_handled: bool = False,
    include_team: bool = False,
) -> dict[str, Any]:
    """Return what is waiting for ``for_role``: this project's open questions.

    Data source is ``questions.jsonl`` (:mod:`src.agents.questions`), not the
    journal — reading it is already an O(open questions) index lookup, not a
    journal pass. ``for_role`` matching a question's ``agent`` field selects
    only that agent's open questions; ``for_role`` of ``""``, ``"operator"``
    or ``"human"`` returns every open question, since all of them await a
    human answer.

    With ``answered_since`` (an ISO timestamp) this is the owner's feed —
    the web UI's Inbox list and App bar badge in one small answer:
    ``open_count`` (the badge), and ``questions`` = the open questions plus
    those answered or closed since then, each a short row
    (:func:`~src.agents.questions.question_to_short_dict`: first line of
    the text, no answer, no stored context). ``get_question`` reads one in
    full when the owner opens it. Without it only the open questions are listed, in the same short form.





    Questions an agent handles (:func:`_handled_by_agent`) are never counted
    in ``open_count`` and are left out of ``questions``; with
    ``include_handled`` they are returned with ``handled: true`` so the page
    can show them behind its explicit control.
    """
    from src.agents.questions import QuestionList, question_to_short_dict

    ql = QuestionList(Path(project_path))
    by_role = bool(for_role) and for_role not in ("operator", "human")
    handled_ids: set[str] = set()
    counts, items = ql.feed(answered_since)
    if not answered_since:
        items = [q for q in items if q.status == "open"]
    if by_role:
        items = [q for q in items if q.agent == for_role]
        counts = {
            a: sum(1 for q in items if q.status == "open" and q.audience == a)
            for a in ("owner", "team")
        }
    else:
        # team escalations stay with the duty agent and the operator unless
        # the caller explicitly asks for team items alongside owner items.
        owner_items = [q for q in items if q.audience == "owner"]
        open_ids = {
            _question_element_id(q) for q in owner_items if q.status == "open"
        } - {""}
        settled = _settled_sources(project_path, open_ids) if open_ids else set()
        handled_ids = {q.id for q in owner_items if _handled_by_agent(q, settled)}
        counts = {
            **counts,
            "owner": sum(
                1 for q in owner_items if q.status == "open" and q.id not in handled_ids
            ),
        }
        items = (
            [q for q in items if q.audience in ("owner", "team")]
            if include_team
            else owner_items
        )
    if not include_handled:
        items = [q for q in items if q.id not in handled_ids]
    result: dict[str, Any] = {
        "for_role": for_role,
        "open_count": counts.get("owner", 0)
        if not by_role
        else counts.get("owner", 0) + counts.get("team", 0),
        "open_count_owner": counts.get("owner", 0),
        "open_count_team": counts.get("team", 0),
        "count": len(items),
        "questions": [
            {
                **question_to_short_dict(q),
                **({"handled": True} if q.id in handled_ids else {}),
            }
            for q in items
        ],
    }
    if not by_role:
        result["waiting"] = _waiting_items(project_path)
        result["notices"] = _apply_refused_notices(project_path, answered_since)
        incoming_stream = inbox_incoming_stream(project_path)
        result["incoming"] = incoming_stream["incoming"]
        result["incoming_count"] = incoming_stream["incoming_count"]
    if answered_since:
        result["answered_since"] = answered_since
    return result


# ======================================================================
# Inbox Incoming stream, triage actions & model-relation hints (COM-3094, COM-3095)
# ======================================================================

_INCOMING_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "into",
        "when",
        "have",
        "not",
        "are",
        "was",
        "were",
        "but",
        "all",
        "any",
        "can",
        "has",
        "had",
    }
)

_INCOMING_VALID_STATES = frozenset(
    {"new", "in_analysis", "turned_into_changes", "merged", "declined"}
)

_INCOMING_CHANGE_REL_TYPES = frozenset(
    {"violates", "implements", "produces", "updates", "changes", "refines", "derives"}
)

_INCOMING_META_KEYS = frozenset(
    {
        "channel",
        "source_channel",
        "incoming_channel",
        "origin_channel",
        "sender",
        "author",
        "from",
        "reporter",
        "time",
        "received_at",
        "timestamp",
        "created_at",
        "short_text",
        "attachments",
        "files",
        "incoming_state",
        "merged_into",
        "merged_signals",
        "decline_reason",
        "subject",
        "in_reply_to",
        "message_id",
        "chat_id",
        "thread_id",
    }
)


def _signal_meta_str(summary: Any, *keys: str) -> str:
    """Read a string metadata field from ``attributes``, nested
    ``incoming_signal``, or undeclared-schema shorthand ``relationships``."""
    attrs = summary.attributes or {}
    raw_sig = attrs.get("incoming_signal")
    sig_meta = raw_sig if isinstance(raw_sig, dict) else {}
    rels = summary.relationships or {}
    for key in keys:
        val = attrs.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        val = sig_meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        entries = rels.get(key) or []
        if entries:
            target = str(getattr(entries[0], "target", "") or "").strip()
            if target:
                return target
    return ""


def _tokenize_signal_text(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9_]+", (text or "").lower())
        if len(tok) >= 3 and tok not in _INCOMING_STOP_WORDS
    }


def _incoming_channel(summary: Any) -> str:
    val = _signal_meta_str(
        summary,
        "channel",
        "source_channel",
        "incoming_channel",
        "origin_channel",
    )
    if val:
        return val
    attrs = summary.attributes or {}
    if (
        attrs.get("log_signature")
        or attrs.get("host")
        or _signal_meta_str(summary, "log_signature")
    ):
        return "log_detector"
    if (
        attrs.get("screen")
        or attrs.get("widget")
        or _signal_meta_str(summary, "screen", "widget")
    ):
        return "screen"
    if attrs.get("files") or (summary.relationships or {}).get("files"):
        return "document"
    return ""


def _incoming_attachments(summary: Any) -> list[Any]:
    attrs = summary.attributes or {}
    raw_sig = attrs.get("incoming_signal")
    sig_meta = raw_sig if isinstance(raw_sig, dict) else {}
    raw = attrs.get("attachments")
    if not isinstance(raw, list):
        raw_sig_att = sig_meta.get("attachments")
        raw = raw_sig_att if isinstance(raw_sig_att, list) else None
    if not isinstance(raw, list):
        rel_att = (summary.relationships or {}).get("attachments") or []
        if rel_att:
            raw = [str(getattr(e, "target", "") or "").strip() for e in rel_att]
    if not isinstance(raw, list):
        raw_files = attrs.get("files")
        raw = raw_files if isinstance(raw_files, list) else []
    out: list[Any] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append({"name": item.strip()})
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("url") or "").strip()
            if not name:
                continue
            entry: dict[str, Any] = {"name": name}
            if item.get("url"):
                entry["url"] = str(item["url"])
            if item.get("content_type"):
                entry["content_type"] = str(item["content_type"])
            out.append(entry)
    return out


def _is_incoming_queue_source(summary: Any) -> bool:
    """True if a source element belongs in the Incoming view on the source queue."""
    if summary.status == ElementStatus.DRAFT:
        return True
    attrs = summary.attributes or {}
    if attrs.get("incoming_triage") or attrs.get("incoming_signal"):
        return True
    return bool(
        _signal_meta_str(
            summary,
            "incoming_state",
            "channel",
            "source_channel",
            "incoming_channel",
            "origin_channel",
            "sender",
            "merged_into",
            "decline_reason",
        )
    )


def _source_changed_elements(
    summary: Any,
    derived_children: dict[str, list[str]],
    source_ids: set[str],
) -> list[str]:
    attrs = summary.attributes or {}
    raw_triage = attrs.get("incoming_triage")
    triage = raw_triage if isinstance(raw_triage, dict) else {}
    found: list[str] = []
    seen: set[str] = set()

    def _add(eid: str) -> None:
        clean = str(eid or "").strip()
        if (
            clean
            and clean != summary.id
            and clean not in source_ids
            and clean not in seen
        ):
            seen.add(clean)
            found.append(clean)

    for raw_list in (triage.get("changed_elements"), attrs.get("changed_elements")):
        if isinstance(raw_list, list):
            for eid in raw_list:
                _add(str(eid))
    for rel_type, entries in (summary.relationships or {}).items():
        if rel_type in _INCOMING_CHANGE_REL_TYPES:
            for entry in entries:
                _add(entry.target)
    for eid in summary.covered_by or ():
        _add(eid)
    for eid in derived_children.get(summary.id, ()):
        _add(eid)
    return found


def _derive_incoming_state(
    summary: Any,
    changed_elements: list[str],
) -> tuple[str, str, str]:
    """Return ``(state, merged_into, decline_reason)`` for a source element."""
    attrs = summary.attributes or {}
    raw_triage = attrs.get("incoming_triage")
    triage = raw_triage if isinstance(raw_triage, dict) else {}
    explicit = str(
        triage.get("state") or _signal_meta_str(summary, "incoming_state") or ""
    ).strip()
    merged_into = str(
        triage.get("merged_into") or _signal_meta_str(summary, "merged_into") or ""
    ).strip()
    decline_reason = str(
        triage.get("reason") or _signal_meta_str(summary, "decline_reason") or ""
    ).strip()

    if (
        explicit == "declined"
        or triage.get("action") == "decline"
        or (summary.status == ElementStatus.DEPRECATED and not merged_into)
    ):
        return "declined", "", decline_reason
    if explicit == "merged" or triage.get("action") == "merge" or merged_into:
        return "merged", merged_into, ""
    if explicit == "turned_into_changes" or (
        changed_elements
        and summary.status
        in (ElementStatus.REVIEWED, ElementStatus.TESTED, ElementStatus.CONFIRMED)
    ):
        return "turned_into_changes", "", ""
    if (
        explicit == "in_analysis"
        or triage.get("action") == "accept"
        or bool(attrs.get("analysis"))
        or summary.status
        in (
            ElementStatus.REVIEWED,
            ElementStatus.TESTED,
            ElementStatus.CONFIRMED,
            ElementStatus.BLOCKED,
        )
    ):
        return "in_analysis", "", ""
    if explicit in _INCOMING_VALID_STATES:
        return explicit, merged_into, decline_reason
    return "new", "", ""


def _build_relation_graph(
    all_summaries: list[Any],
) -> tuple[dict[str, set[str]], dict[str, list[str]]]:
    """Build per-element undirected model-relation neighbor sets and ``source -> derived`` map."""
    neighbors: dict[str, set[str]] = {}
    derived_children: dict[str, list[str]] = {}

    def _link(a: str, b: str) -> None:
        if not a or not b or a == b:
            return
        neighbors.setdefault(a, set()).add(b)
        neighbors.setdefault(b, set()).add(a)

    for el in all_summaries:
        eid = el.id
        neighbors.setdefault(eid, set())
        for rel_type, entries in (el.relationships or {}).items():
            if rel_type in _INCOMING_META_KEYS:
                continue
            for entry in entries:
                _link(eid, entry.target)
        for src_id in el.derived_from or ():
            _link(eid, src_id)
            derived_children.setdefault(src_id, []).append(eid)
        for cov_id in el.covered_by or ():
            _link(eid, cov_id)
        attrs = el.attributes or {}
        for attr_key in ("host", "element_id", "target_element", "screen", "widget"):
            val = str(attrs.get(attr_key) or "").strip()
            if val:
                _link(eid, val)
        rel_els = attrs.get("related_elements")
        if isinstance(rel_els, list):
            for val in rel_els:
                clean = str(val or "").strip()
                if clean:
                    _link(eid, clean)
        log_sig = str(attrs.get("log_signature") or "").strip()
        if log_sig:
            _link(eid, f"sig:{log_sig}")

    return neighbors, derived_children


_INCOMING_STREAM_LOCK = threading.Lock()
_INCOMING_STREAM_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}


def _prepare_related_sources(
    sources: list[Any],
    neighbors: dict[str, set[str]],
) -> dict[str, Any]:
    """Precompute active candidate sets and inverted indices for O(N) relation scoring."""
    entries: list[dict[str, Any]] = []
    by_id: dict[str, int] = {}
    by_neighbor: dict[str, list[int]] = {}
    by_parent: dict[str, list[int]] = {}
    by_tag: dict[str, list[int]] = {}
    by_token: dict[str, list[int]] = {}

    for cand in sources:
        cand_attrs = cand.attributes or {}
        raw_cand_triage = cand_attrs.get("incoming_triage")
        cand_triage = raw_cand_triage if isinstance(raw_cand_triage, dict) else {}
        cand_state = str(
            cand_triage.get("state") or _signal_meta_str(cand, "incoming_state") or ""
        ).strip()
        if (
            cand_state in ("declined", "merged")
            or cand.status == ElementStatus.DEPRECATED
        ):
            continue

        idx = len(entries)
        cand_neighbors = set(neighbors.get(cand.id, ()))
        cand_tags = {t.lower() for t in (cand.tags or ())}
        cand_text = f"{cand.title or ''} {_signal_meta_str(cand, 'short_text')}"
        cand_tokens = _tokenize_signal_text(cand_text)

        entries.append(
            {
                "id": cand.id,
                "parent": cand.parent,
                "title": cand.title,
                "neighbors": cand_neighbors,
                "tags": cand_tags,
                "tokens": cand_tokens,
            }
        )
        by_id[cand.id] = idx
        for n in cand_neighbors:
            by_neighbor.setdefault(n, []).append(idx)
        if cand.parent:
            by_parent.setdefault(cand.parent, []).append(idx)
        for t in cand_tags:
            by_tag.setdefault(t, []).append(idx)
        for tok in cand_tokens:
            by_token.setdefault(tok, []).append(idx)

    return {
        "entries": entries,
        "by_id": by_id,
        "by_neighbor": by_neighbor,
        "by_parent": by_parent,
        "by_tag": by_tag,
        "by_token": by_token,
    }


def _score_related_sources(
    signal: Any,
    sources: list[Any],
    neighbors: dict[str, set[str]],
    *,
    limit: int = 5,
    prepared: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Rank candidate sources related to ``signal`` using model relations first, then text."""
    prep = (
        prepared
        if prepared is not None
        else _prepare_related_sources(sources, neighbors)
    )
    entries = prep["entries"]
    by_id = prep["by_id"]
    by_neighbor = prep["by_neighbor"]
    by_parent = prep["by_parent"]
    by_tag = prep["by_tag"]
    by_token = prep["by_token"]

    sig_neighbors = set(neighbors.get(signal.id, ()))
    sig_text = f"{signal.title or ''} {_signal_meta_str(signal, 'short_text')}"
    sig_tokens = _tokenize_signal_text(sig_text)
    sig_tags = {t.lower() for t in (signal.tags or ())}

    candidate_indices: set[int] = set()
    for n in sig_neighbors:
        if n in by_id:
            candidate_indices.add(by_id[n])
        if n in by_neighbor:
            candidate_indices.update(by_neighbor[n])
    if signal.id in by_neighbor:
        candidate_indices.update(by_neighbor[signal.id])
    if signal.id in by_parent:
        candidate_indices.update(by_parent[signal.id])
    if signal.parent:
        if signal.parent in by_id:
            candidate_indices.add(by_id[signal.parent])
        if signal.parent in by_parent:
            candidate_indices.update(by_parent[signal.parent])
    for t in sig_tags:
        if t in by_tag:
            candidate_indices.update(by_tag[t])

    if sig_tokens:
        sig_tok_len = len(sig_tokens)
        tok_hits: dict[int, int] = {}
        for tok in sig_tokens:
            for idx in by_token.get(tok, ()):
                tok_hits[idx] = tok_hits.get(idx, 0) + 1
        for idx, hits in tok_hits.items():
            if hits >= 2 or (sig_tok_len + len(entries[idx]["tokens"]) - 1) <= 4:
                candidate_indices.add(idx)

    self_idx = by_id.get(signal.id)
    if self_idx is not None:
        candidate_indices.discard(self_idx)

    ranked: list[dict[str, Any]] = []
    for idx in candidate_indices:
        cand = entries[idx]
        cand_id = cand["id"]
        cand_neighbors = cand["neighbors"]

        score = 0.0
        reasons: list[str] = []

        # 1. Direct model relation between the two sources.
        if (
            cand_id in sig_neighbors
            or signal.id in cand_neighbors
            or signal.parent == cand_id
            or cand["parent"] == signal.id
        ):
            score += 10.0
            reasons.append("direct_relation")

        # 2. Shared related model elements (2-hop model relations).
        shared_elements = sorted(
            (sig_neighbors & cand_neighbors) - {signal.id, cand_id}
        )
        if shared_elements:
            score += 5.0 * len(shared_elements)
            reasons.append("model_relations")

        # 3. Shared parent source in the hierarchy.
        if signal.parent and cand["parent"] and signal.parent == cand["parent"]:
            score += 2.0
            reasons.append("shared_parent")

        # 4. Shared tags.
        shared_tags = sig_tags & cand["tags"]
        if shared_tags:
            score += 1.5 * len(shared_tags)
            reasons.append("shared_tags")

        # 5. Secondary text similarity (Jaccard over normalized tokens).
        cand_tokens = cand["tokens"]
        if sig_tokens and cand_tokens:
            overlap = sig_tokens & cand_tokens
            union = sig_tokens | cand_tokens
            jaccard = len(overlap) / len(union)
            if jaccard >= 0.25 or len(overlap) >= 2:
                score += round(3.0 * jaccard, 3)
                reasons.append("text_similarity")

        if score > 0:
            ranked.append(
                {
                    "source_id": cand_id,
                    "title": cand["title"],
                    "score": round(score, 3),
                    "reasons": reasons,
                    "shared_elements": shared_elements,
                }
            )

    ranked.sort(key=lambda item: (-item["score"], item["source_id"]))
    return ranked[: max(1, limit)]


@implements("COM-3094")
def inbox_incoming_stream(project_path: str | Path) -> dict[str, Any]:
    """Project the Incoming stream from the pre-analysis queue of sources.

    One-door rule (E5): reads ``sources`` elements from project storage rather
    than maintaining a second queue. Returns ``{"incoming": [...],
    "incoming_count": N}`` where ``incoming_count`` counts signals in state
    ``"new"``.
    """
    pp = Path(project_path)
    if not (pp / "methodology.yaml").exists():
        return {"incoming": [], "incoming_count": 0}

    from src.storage.filesystem import shared_storage

    storage = shared_storage(pp)
    cache_key = str(pp.resolve())
    all_summaries = storage.list_all()
    rev = str(
        hash(
            tuple(
                (
                    s.id,
                    str(s.status),
                    s.title,
                    tuple(s.tags or ()),
                    tuple(s.derived_from or ()),
                    tuple(
                        (k, tuple(e.target for e in v))
                        for k, v in sorted((s.relationships or {}).items())
                    ),
                    json.dumps(s.attributes or {}, sort_keys=True, default=str)
                    if s.aspect == "sources"
                    else "",
                )
                for s in all_summaries
            )
        )
    )
    if rev:
        with _INCOMING_STREAM_LOCK:
            cached = _INCOMING_STREAM_CACHE.get(cache_key)
            if cached is not None and cached[0] == rev:
                return copy.deepcopy(cached[1])

    sources = [s for s in all_summaries if s.aspect == "sources"]
    if not sources:
        result = {"incoming": [], "incoming_count": 0}
        if rev:
            with _INCOMING_STREAM_LOCK:
                _INCOMING_STREAM_CACHE[cache_key] = (rev, copy.deepcopy(result))
        return result

    source_ids = {s.id for s in sources}
    neighbors, derived_children = _build_relation_graph(all_summaries)
    prepared = _prepare_related_sources(sources, neighbors)

    rows: list[dict[str, Any]] = []
    for summary in sources:
        if not _is_incoming_queue_source(summary):
            continue
        changed_elements = _source_changed_elements(
            summary, derived_children, source_ids
        )
        state, merged_into, decline_reason = _derive_incoming_state(
            summary, changed_elements
        )
        short_text = (
            _signal_meta_str(summary, "short_text") or summary.title or ""
        ).strip()
        if "\n" in short_text:
            short_text = short_text.splitlines()[0].strip()
        if len(short_text) > 240:
            short_text = short_text[:237].rstrip() + "..."

        row: dict[str, Any] = {
            "id": summary.id,
            "channel": _incoming_channel(summary),
            "sender": _signal_meta_str(summary, "sender", "author", "from", "reporter"),
            "time": _signal_meta_str(
                summary, "time", "received_at", "timestamp", "created_at"
            ),
            "short_text": short_text,
            "attachments": _incoming_attachments(summary),
            "state": state,
        }
        if changed_elements:
            row["changed_elements"] = changed_elements
        if merged_into:
            row["merged_into"] = merged_into
        if decline_reason:
            row["decline_reason"] = decline_reason

        suggestions = _score_related_sources(
            summary, sources, neighbors, limit=5, prepared=prepared
        )
        if suggestions:
            row["looks_like"] = suggestions[0]["source_id"]
            row["related_sources"] = [s["source_id"] for s in suggestions]

        rows.append(row)

    rows.sort(key=lambda r: (r.get("time") or "", r["id"]), reverse=True)
    incoming_count = sum(1 for r in rows if r["state"] == "new")
    result = {"incoming": rows, "incoming_count": incoming_count}
    if rev:
        with _INCOMING_STREAM_LOCK:
            _INCOMING_STREAM_CACHE[cache_key] = (rev, copy.deepcopy(result))
    return result


@implements("COM-3095")
def suggest_related_sources(
    project_path: str | Path,
    signal_id: str,
    *,
    limit: int = 5,
) -> dict[str, Any]:
    """Produce the ``looks like SRC-…`` duplicate/relation hint for a signal.

    Ranks open sources using model relations first (direct links, shared
    related elements, shared parent, shared tags) and text similarity second.
    """
    from src.storage.filesystem import shared_storage

    storage = shared_storage(Path(project_path))
    all_summaries = storage.list_all()
    sources = [s for s in all_summaries if s.aspect == "sources"]
    signal = next((s for s in sources if s.id == signal_id), None)
    if signal is None:
        raise ValueError(f"Source signal '{signal_id}' not found")

    neighbors, _ = _build_relation_graph(all_summaries)
    suggestions = _score_related_sources(signal, sources, neighbors, limit=limit)
    top_id = suggestions[0]["source_id"] if suggestions else None
    return {
        "signal_id": signal_id,
        "looks_like": top_id,
        "hint": f"looks like {top_id}" if top_id else "",
        "related_sources": [s["source_id"] for s in suggestions],
        "suggestions": suggestions,
    }


@implements("COM-3095")
def triage_incoming_signal(
    project_path: str | Path,
    signal_id: str,
    action: str,
    *,
    target_source_id: str = "",
    reason: str = "",
    question: str = "",
    channels_config: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Perform a triage action on an Incoming signal in the source queue.

    Supported actions:
    - ``accept``: move signal from ``new`` to ``in_analysis``.
    - ``merge``: merge signal into ``target_source_id`` (state ``merged``).
    - ``decline``: decline signal with ``reason`` (state ``declined``).
    - ``ask_sender``: route ``question`` back to the sender via the same channel.
    """
    from src.channels.router import ChannelRouter
    from src.journal.writer import JournalWriter
    from src.storage.filesystem import shared_storage

    pp = Path(project_path)
    storage = shared_storage(pp)
    element = storage.read_element(signal_id)
    if element is None or element.aspect != "sources":
        raise ValueError(f"Incoming signal '{signal_id}' not found in sources")

    now_iso = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    attrs = dict(element.attributes or {})
    writer = JournalWriter(pp)

    if action == "accept":
        attrs["incoming_state"] = "in_analysis"
        attrs["incoming_triage"] = {
            "action": "accept",
            "state": "in_analysis",
            "ts": now_iso,
        }
        element.attributes = attrs
        storage.write_element(element, actor="owner")
        writer.append(
            "inbox/incoming-triage",
            {"signal_id": signal_id, "action": "accept", "state": "in_analysis"},
            elements=[signal_id],
        )
        return {
            "status": "ok",
            "signal_id": signal_id,
            "action": "accept",
            "state": "in_analysis",
        }

    if action == "merge":
        target_id = target_source_id.strip()
        if not target_id:
            raise ValueError("merge requires a non-empty target_source_id")
        if target_id == signal_id:
            raise ValueError("cannot merge a signal into itself")
        target = storage.read_element(target_id)
        if target is None or target.aspect != "sources":
            raise ValueError(f"Merge target source '{target_id}' not found")

        attrs["incoming_state"] = "merged"
        attrs["merged_into"] = target_id
        attrs["incoming_triage"] = {
            "action": "merge",
            "state": "merged",
            "merged_into": target_id,
            "ts": now_iso,
        }
        element.status = ElementStatus.DEPRECATED
        element.attributes = attrs
        storage.write_element(element, actor="owner")

        target_attrs = dict(target.attributes or {})
        raw_target_triage = target_attrs.get("incoming_triage")
        target_triage = (
            dict(raw_target_triage) if isinstance(raw_target_triage, dict) else {}
        )
        merged_list = list(target_triage.get("merged_signals") or [])
        if signal_id not in merged_list:
            merged_list.append(signal_id)
        target_triage["merged_signals"] = merged_list
        target_attrs["incoming_triage"] = target_triage
        target.attributes = target_attrs
        storage.write_element(target, actor="owner")

        writer.append(
            "inbox/incoming-triage",
            {
                "signal_id": signal_id,
                "action": "merge",
                "state": "merged",
                "merged_into": target_id,
            },
            elements=[signal_id, target_id],
        )
        return {
            "status": "ok",
            "signal_id": signal_id,
            "action": "merge",
            "state": "merged",
            "merged_into": target_id,
        }

    if action == "decline":
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValueError("decline requires a non-empty reason")
        attrs["incoming_state"] = "declined"
        attrs["decline_reason"] = clean_reason
        attrs["incoming_triage"] = {
            "action": "decline",
            "state": "declined",
            "reason": clean_reason,
            "ts": now_iso,
        }
        element.status = ElementStatus.DEPRECATED
        element.attributes = attrs
        storage.write_element(element, actor="owner")
        writer.append(
            "inbox/incoming-triage",
            {
                "signal_id": signal_id,
                "action": "decline",
                "state": "declined",
                "reason": clean_reason,
            },
            elements=[signal_id],
        )
        return {
            "status": "ok",
            "signal_id": signal_id,
            "action": "decline",
            "state": "declined",
            "decline_reason": clean_reason,
        }

    if action == "ask_sender":
        clean_question = question.strip()
        if not clean_question:
            raise ValueError("ask_sender requires a non-empty question")
        channel = _incoming_channel(element)
        sender = _signal_meta_str(element, "sender", "author", "from", "reporter")
        route_meta: dict[str, Any] = {"title": element.title}
        for key in ("subject", "in_reply_to", "message_id", "chat_id", "thread_id"):
            val = _signal_meta_str(element, key)
            if val:
                route_meta[key] = val
        if "in_reply_to" not in route_meta and route_meta.get("message_id"):
            route_meta["in_reply_to"] = route_meta["message_id"]

        router = ChannelRouter(str(pp))
        routed = router.route_sender_question(
            signal_id=signal_id,
            channel=channel,
            sender=sender,
            question=clean_question,
            metadata=route_meta,
            channels_config=channels_config,
        )

        asked = list(attrs.get("sender_questions") or [])
        asked.append(
            {
                "question": clean_question,
                "channel": routed["channel"],
                "sender": sender,
                "sent": routed["sent"],
                "ts": now_iso,
            }
        )
        attrs["sender_questions"] = asked
        element.attributes = attrs
        storage.write_element(element, actor="owner")

        current_state, _, _ = _derive_incoming_state(element, [])
        writer.append(
            "inbox/incoming-triage",
            {
                "signal_id": signal_id,
                "action": "ask_sender",
                "state": current_state,
                "channel": routed["channel"],
                "sender": sender,
                "sent": routed["sent"],
            },
            elements=[signal_id],
        )
        return {
            "status": "ok",
            "signal_id": signal_id,
            "action": "ask_sender",
            "state": current_state,
            "channel": routed["channel"],
            "sender": sender,
            "sent": routed["sent"],
        }

    raise ValueError(
        f"Unsupported triage action '{action}'; expected one of "
        "'accept', 'merge', 'decline', 'ask_sender'"
    )


@implements("COM-1164", "COM-915")
def _apply_refused_notices(
    project_path: str | Path, since: str
) -> list[dict[str, Any]]:
    """Information items: one per ``analysis/apply-refused`` journal event
    (apply_analysis refused a human-accepted document), newest last. An item
    carries ``task_id`` only when a fix task was sent to the analyst.

    A ``since`` inside the hot window is answered from the shared event cache,
    so a repeat call decodes only new events; an older one reads the archive.
    """
    items: list[dict[str, Any]] = []
    kinds = ("analysis/apply-refused",)
    if since and _ts_lt(since, hot_window_since(project_path=project_path)):
        reader = JournalReader(project_path)
        events = list(reader.iter_events(kinds=kinds, since_ts=since))
    else:
        held = _native_journal_events(project_path, kinds)
        events = [e for e in held if not since or not _ts_lt(e.ts, since)]
    for e in events:
        payload = e.payload or {}
        item = {
            "source_id": payload.get("source"),
            "element_id": payload.get("element"),
            "ts": e.ts,
            "text": f"apply refused: {payload.get('reason', '')}",
            "severity": "info",
        }
        if payload.get("fix_task"):
            item["task_id"] = payload["fix_task"]
        items.append(item)
    return items


@implements("COM-849")
def _waiting_items(project_path: str | Path) -> list[dict[str, Any]]:
    """One ``waiting for SRC-X`` item per draft source held by ``depends_on``
    (COM-849), derived from the relationships and target statuses. ``[]``
    when the delivery plugin that knows source dependencies is not installed.


    """
    from src.extensions.symbols import plugin_symbol

    try:
        waiting_sources = plugin_symbol(
            "analysis.source_dependencies", "waiting_sources"
        )
    except ImportError:
        return []
    from src.storage.filesystem import shared_storage

    return [
        {
            "source_id": row["source_id"],
            "waits_for": row["waits_for"],
            "text": "waiting for " + ", ".join(row["waits_for"]),
        }
        for row in waiting_sources(shared_storage(Path(project_path)))
    ]


def _plan_waits(project_path: str | Path, element_id: str) -> list[dict[str, Any]]:
    """Sibling-plan and coder-canary waits of the open plans on ``element_id``;
    ``[]`` without the delivery plugin."""
    from src.extensions.symbols import plugin_symbol

    try:
        load_plans = plugin_symbol("delivery.plans", "load_plans")
        canary_skip_released = plugin_symbol(
            "delivery.coder_canary", "canary_skip_released"
        )
        delivery_config = plugin_symbol("pipeline.config", "DeliveryConfig")
    except ImportError:
        return []
    coding = delivery_config.load(project_path).coding
    waits: list[dict[str, Any]] = []
    for plan in load_plans(project_path).values():
        if plan.terminal or element_id not in plan.element_ids:
            continue
        if plan.waits_for:
            waits.append(
                {
                    "kind": "sibling_plan",
                    "plan_id": plan.plan_id,
                    "waits_for": plan.waits_for,
                }
            )
        skipped = any(
            (e.payload or {}).get("plan_id") == plan.plan_id
            and (e.payload or {}).get("reason") == "coder_canary"
            for e in _journal_events(project_path, ["dispatch/skipped"])
        )
        if skipped and not canary_skip_released(
            Path(project_path),
            plan.plan_id,
            coding.canary_tasks,
            coding.canary_max_age_s,
        ):
            waits.append({"kind": "coder_canary", "plan_id": plan.plan_id})
    return waits


def _journal_events(project_path: str | Path, kinds: list[str]) -> list[Any]:
    from src.journal.reader import JournalReader

    return list(JournalReader(str(project_path)).iter_events(kinds=kinds))


@implements("REQ-425")
def prerequisites_get(project_path: str | Path, element_id: str) -> dict[str, Any]:
    """For a source or element: its open ``depends_on`` prerequisites with their
    stage, and its runtime waits (sibling plan, coder canary, provider pause,
    open question).


    """
    from src.agents.questions import QuestionList
    from src.extensions.symbols import plugin_symbol
    from src.storage.filesystem import shared_storage

    storage = shared_storage(Path(project_path))
    try:
        open_prerequisites = plugin_symbol(
            "analysis.source_dependencies", "open_prerequisites"
        )
        prerequisites = open_prerequisites(storage, element_id)
    except ImportError:
        prerequisites = []
    waits = _plan_waits(project_path, element_id)
    try:
        outages = plugin_symbol("delivery.provider_outage", "open_outage_providers")(
            project_path
        )
    except ImportError:
        outages = []
    waits.extend({"kind": "provider_pause", "provider": p} for p in outages)
    waits.extend(
        {"kind": "open_question", "question_id": q.id}
        for q in QuestionList(Path(project_path)).list_open_about(element_id)
    )
    return {"element_id": element_id, "prerequisites": prerequisites, "waits": waits}


def prerequisites_get_schema() -> dict[str, Any]:
    return {
        "name": "prerequisites_get",
        "description": (
            "[Journal] For a source or element: its open depends_on prerequisites "
            "with their stage, and its runtime waits (kinds: sibling_plan, "
            "coder_canary, provider_pause, open_question)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element_id": {
                    "type": "string",
                    "description": "Source or element id.",
                },
            },
            "required": ["project_path", "element_id"],
        },
    }


def inbox_schema() -> dict[str, Any]:
    return {
        "name": "inbox",
        "description": (
            "[Journal] What is waiting for an addressee: open questions for "
            "for_role (or every open question for '', 'operator', 'human'), "
            "plus the Incoming stream of pre-analysis sources and its counter."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "for_role": {
                    "type": "string",
                    "description": "Agent name to filter to, or omit/'operator'/'human' for all.",
                },
                "answered_since": {
                    "type": "string",
                    "description": (
                        "ISO timestamp. When set: the owner's feed — open_count, "
                        "and open questions plus those answered since then as "
                        "short rows (first line, no context)."
                    ),
                },
                "include_handled": {
                    "type": "boolean",
                    "description": "Also return handled questions (handled: true); default false.",
                },
                "include_team": {
                    "type": "boolean",
                    "description": "Also return team-audience questions (audience: 'team'); default false.",
                },
            },
            "required": ["project_path"],
        },
    }


def triage_incoming_signal_schema() -> dict[str, Any]:
    return {
        "name": "triage_incoming_signal",
        "description": (
            "[Inbox] Perform a triage action on an Incoming signal in the source "
            "queue: accept (new -> in_analysis), merge into an open source, "
            "decline with a reason, or ask_sender via the same channel."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "signal_id": {
                    "type": "string",
                    "description": "Source element ID of the Incoming signal.",
                },
                "action": {
                    "type": "string",
                    "enum": ["accept", "merge", "decline", "ask_sender"],
                    "description": "Triage action to perform.",
                },
                "target_source_id": {
                    "type": "string",
                    "description": "Open source ID to merge into (required for action='merge').",
                },
                "reason": {
                    "type": "string",
                    "description": "Reason for declining the signal (required for action='decline').",
                },
                "question": {
                    "type": "string",
                    "description": "Clarifying question to send back through the same channel (required for action='ask_sender').",
                },
            },
            "required": ["project_path", "signal_id", "action"],
        },
    }


def suggest_related_sources_schema() -> dict[str, Any]:
    return {
        "name": "suggest_related_sources",
        "description": (
            "[Inbox] Suggest related open sources ('looks like SRC-…') for an "
            "Incoming signal using model relations first, then text similarity."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "signal_id": {
                    "type": "string",
                    "description": "Source element ID of the Incoming signal.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of related source suggestions (default 5).",
                },
            },
            "required": ["project_path", "signal_id"],
        },
    }


# ======================================================================
# delivery_board — run-time delivery lanes in one call (COM-516, WID-084)
# ======================================================================

#: Lane ids in board order; titles come from the UI presentation catalog.
DELIVERY_BOARD_LANES = (
    "analysis",
    "manager",
    "coding",
    "testing",
    "devops",
    "owner",
    "closed_unconfirmed",
    "legacy",
    "parked",
)
#: Lanes that exist only with the delivery plugin installed.
_PLUGIN_LANES = ("coding", "testing", "devops")
#: Queue role -> lane; also the roles whose queues the board reads.
DELIVERY_BOARD_ROLE_LANES = {
    "analysis-coordinator": "analysis",
    "delivery-coordinator": "manager",
    "coding": "coding",
    "tester": "testing",
    "devops": "devops",
}


def _minutes_since(ts: str | None, now: datetime) -> int | None:
    if not ts:
        return None
    try:
        then = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return max(0, int((now - then).total_seconds() // 60))


@implements("COM-2127")
def _plan_activity(project_path: str | Path) -> Any:
    """Every plan's activity, folded once for a whole board call; ``None``
    when the delivery plugin that folds it is not installed.


    """
    from src.extensions.symbols import plugin_symbol

    try:
        read_plan_activity = plugin_symbol(
            "delivery.plan_dispatch", "read_plan_activity"
        )
    except ImportError:
        return None
    return read_plan_activity(project_path)


def _plan_last_work_ts(
    project_path: str | Path, plan_id: str, activity: Any = None
) -> str | None:
    """A plan's last work time (COM-894), ``None`` when the delivery plugin
    that folds it is not installed -- the OSS core knows no plan work.
    ``activity`` is the board call's one fold (:func:`_plan_activity`), so no
    journal connection opens per plan."""
    if activity is not None:
        row = activity.get(plan_id)
        return row.last_work_ts if row else None
    from src.extensions.symbols import plugin_symbol

    try:
        plan_last_work_ts = plugin_symbol("delivery.plan_dispatch", "plan_last_work_ts")
    except ImportError:
        return None
    return plan_last_work_ts(project_path, plan_id)


def _in_window(ts: str | None, since: datetime) -> bool:
    if not ts:
        return False
    try:
        then = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return False
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return then >= since


_STAND_DEPLOY_FAILED_KINDS = (
    "delivery/deploy-retries-exhausted",
    "delivery/deploy-incident-opened",
    "delivery/deploy-fix-task-opened",
)


@implements("REQ-045", "COM-3263")
def _stand_state(project_path: str | Path) -> dict[str, str | None]:
    """Stand freshness for the board warning: the last successful deploy, the
    last closed plan and the first deploy failure after that deploy.

    Folded from the shared hot-window event store
    (:func:`~src.journal.seq_cache.cached_events`) and memoized per journal
    seq (:func:`~src.journal.seq_cache.cached_by_seq`) rather than a fresh
    journal scan (COM-3263).
    """

    def _fold() -> dict[str, str | None]:
        last_deploy: str | None = None
        last_closure: str | None = None
        broken_since: str | None = None
        kinds = (
            "delivery/green-stand-deployed",
            "delivery/plan-closed",
            *_STAND_DEPLOY_FAILED_KINDS,
        )
        for event in cached_events(project_path, kinds):
            if event.kind == "delivery/green-stand-deployed":
                last_deploy, broken_since = event.ts, None
            elif event.kind == "delivery/plan-closed":
                if (event.payload or {}).get("status") in (None, "done"):
                    last_closure = event.ts
            elif broken_since is None:
                broken_since = event.ts
        return {
            "last_deploy_at": last_deploy,
            "last_closure_at": last_closure,
            "deploy_broken_since": broken_since,
        }

    return cached_by_seq(project_path, "delivery_board:stand_state", _fold)


@implements("CON-073", "COM-3263")
def _deploy_failing(project_path: str | Path) -> dict[str, Any] | None:
    """The open deploy incident for the board's «deploy failing» row: its
    signature, when failures began and how many plans wait on the deploy;
    ``None`` once the incident is resolved.

    Folded from the shared hot-window event store
    (:func:`~src.journal.seq_cache.cached_events`) and memoized per journal
    seq (:func:`~src.journal.seq_cache.cached_by_seq`) rather than a fresh
    journal scan (COM-3263).
    """

    def _fold() -> dict[str, Any] | None:
        open_incidents: dict[str, dict[str, Any]] = {}
        resolved: set[str] = set()
        kinds = (
            "delivery/deploy-incident-opened",
            "delivery/deploy-incident-repeat",
            "delivery/deploy-incident-resolved",
        )
        for event in cached_events(project_path, kinds):
            payload = event.payload or {}
            incident_id = str(
                payload.get("incident_id") or payload.get("cause_key") or ""
            )
            if event.kind == "delivery/deploy-incident-resolved":
                open_incidents.pop(incident_id, None)
                resolved.add(incident_id)
                continue
            if incident_id in resolved:
                continue  # a resolved incident is never the banner again
            open_incidents.pop(incident_id, None)  # re-insert: newest last
            open_incidents[incident_id] = {
                "signature": payload.get("error"),
                "since": payload.get("first_failed_at") or event.ts,
                "plans_waiting": len(payload.get("plan_ids") or []),
                "last_failed_at": payload.get("last_failed_at") or event.ts,
            }
        return next(reversed(open_incidents.values()), None)

    return cached_by_seq(project_path, "delivery_board:deploy_failing", _fold)


@implements("CON-073")
def _deploy_failed_hosts(storage: Any) -> list[dict[str, Any]]:
    """One row per host element carrying the ``deploy_failed`` mark: host id
    and its ``deploy_failed_count``; the mark is cleared by the next
    successful deploy, so the row goes with it.


    """
    if storage is None:
        return []
    rows: list[dict[str, Any]] = []
    if hasattr(storage, "list_by_type"):
        hosts = storage.list_by_type("implementation", "host")  # COM-2127: by key
    else:
        hosts = [
            s for s in storage.list_aspect("implementation") if s.element_type == "host"
        ]
    for summary in hosts:
        attrs = summary.attributes or {}
        if not attrs.get("deploy_failed"):
            continue
        try:
            count = int(attrs.get("deploy_failed_count") or 0)
        except (TypeError, ValueError):
            count = 0
        rows.append({"host": summary.id, "consecutive_failed_deploys": count})
    return rows


@implements("WID-090")
def _source_work_delivered(
    el: dict[str, Any], elements: dict[str, dict[str, Any]]
) -> bool:
    """True for a source with an accepted analysis whose derived elements are
    all confirmed or deprecated: it has no ANALYSIS-lane step left.


    """
    derived = el.get("requirement_ids") or []
    return (
        el.get("kind") == "source"
        and el.get("phase") == "reviewed"
        and bool(derived)
        and all(
            (elements.get(d) or {}).get("status") in ("confirmed", "deprecated")
            for d in derived
        )
    )


@implements("COM-896")
def _core_board_elements(
    project_path: str | Path, storage: Any, since: datetime
) -> dict[str, dict[str, Any]] | None:
    """Board elements from core data when the delivery plugin is absent: the
    core ``element_versions`` projection names what changed inside the window
    and the model gives each one's aspect and status. A draft or reviewed
    element is analysis work, a blocked one is parked with the manager.

    ``None`` when the projection itself cannot be read.


    """
    projected = projection_get(project_path, key="element_versions")
    if "error" in projected:
        return None
    elements: dict[str, dict[str, Any]] = {}
    for element_id, entry in (
        (projected.get("state") or {}).get("elements") or {}
    ).items():
        versions = entry.get("versions") or []
        last_ts = versions[-1].get("ts") if versions else None
        if not _in_window(last_ts, since):
            continue
        try:
            el = storage.read_element(element_id)
        except Exception:
            continue  # deleted since
        status = getattr(el.status, "value", el.status)
        elements[element_id] = {
            "kind": "source" if el.aspect == "sources" else "requirement",
            "status": status,
            "phase": status,  # blocked -> manager lane, otherwise analysis
            "plan_id": None,
            "escalation": "none",
            "blocked_reason": None,
            "last_event_ts": last_ts,
            "gates": {},
        }
    return elements


@implements("COM-2890")
def _is_verified_plan_in_state(plan: dict[str, Any]) -> bool:
    """``True`` iff ``plan`` in ``delivery_state`` has its coder tasks done and
    verification for its current revision passed."""
    if (
        plan.get("status") == "superseded"
        or plan.get("superseded_by")
        or plan.get("terminal")
    ):
        return False
    wbs = plan.get("wbs") or {}
    task_status = plan.get("task_status") or {}
    if wbs and not all(task_status.get(tid) == "done" for tid in wbs):
        return False
    rev = int(plan.get("revision") or 0)
    expected_verify = "verify" if rev <= 0 else f"verify-{rev}"
    verify_done = task_status.get(expected_verify) == "done" or any(
        str(k).startswith(f"{expected_verify}-r") and v == "done"
        for k, v in task_status.items()
    )
    if verify_done:
        return True
    if task_status:
        return plan.get("status") == "done"
    return (
        plan.get("status") == "done"
        or bool(plan.get("verified"))
        or bool(plan.get("last_verify_ts"))
    )


@implements("COM-2890")
def _promoted_targets(project_path: str | Path) -> tuple[set[str], set[str], str]:
    """``(promoted_element_ids, promoted_plan_ids, last_unscoped_promotion_ts)``
    folded from promotion and release-deployment journal events."""
    from src.journal.seq_cache import cached_events

    def _build() -> tuple[set[str], set[str], str]:
        el_ids: set[str] = set()
        plan_ids: set[str] = set()
        unscoped_ts = ""
        for event in cached_events(
            project_path,
            (
                "delivery/blue-promoted",
                "delivery/blue-revision-promoted",
                "deployment/recorded",
            ),
        ):
            payload = event.payload or {}
            if event.kind == "deployment/recorded":
                if (
                    str(payload.get("purpose") or "").strip().lower() != "release"
                    or str(payload.get("status") or "").strip().lower() != "live"
                ):
                    continue
            ids = [
                str(x)
                for x in (
                    payload.get("element_ids")
                    or payload.get("confirmed_elements")
                    or []
                )
                if x
            ]
            if payload.get("change_id"):
                ids.append(str(payload["change_id"]))
            pids = [str(x) for x in (payload.get("plan_ids") or []) if x]
            pid = str(payload.get("plan_id") or "")
            if pid:
                pids.append(pid)
            if ids:
                el_ids.update(ids)
            if pids:
                plan_ids.update(pids)
            if not ids and not pids and event.kind == "delivery/blue-revision-promoted":
                unscoped_ts = max(unscoped_ts, str(event.ts))
        return el_ids, plan_ids, unscoped_ts

    return cached_by_seq(project_path, "delivery_board:promoted_targets", _build)


@implements("COM-2890")
def _verified_plan_wait_target(
    project_path: str | Path,
    element_id: str,
    el: dict[str, Any],
    plan_id: str | None,
    plan: dict[str, Any] | None,
    flow_projection: dict[str, Any] | None,
    promoted: tuple[set[str], set[str], str] | None,
) -> str | None:
    """Return ``"promotion"`` or ``"live_confirmation"`` when ``plan`` is a
    verified plan whose ``element_id`` is ``tested`` and waiting; else ``None``."""
    if (
        el.get("status") != "tested"
        or plan is None
        or not _is_verified_plan_in_state(plan)
    ):
        return None
    if el.get("phase") == "released" or el.get("promoted") or plan.get("promoted"):
        return "live_confirmation"
    if flow_projection:
        flow_el = (flow_projection.get("elements") or {}).get(element_id) or {}
        if flow_el.get("promoted"):
            return "live_confirmation"
    if promoted is not None:
        el_ids, plan_ids, unscoped_ts = promoted
        if element_id in el_ids or (plan_id and plan_id in plan_ids):
            return "live_confirmation"
        verify_ts = str(plan.get("last_verify_ts") or plan.get("last_event_ts") or "")
        if unscoped_ts and verify_ts and unscoped_ts >= verify_ts:
            return "live_confirmation"
    return "promotion"


_SOURCE_KINDS = frozenset({"feature", "bug", "technical", "check"})
_CONFIRMED_SOURCE_OPEN_RE = re.compile(
    r"^Confirmed source\b.+\bhas open elements?\b", re.IGNORECASE
)


@implements("CON-170")
def _classify_source_kind(
    source_id: str | None,
    *,
    title: str | None = None,
    tags: list[str] | tuple[str, ...] | None = None,
    attributes: dict[str, Any] | None = None,
) -> str | None:
    """Resolve the source kind (``feature``, ``bug``, ``technical``, ``check``)
    from source element metadata."""
    if not source_id:
        return None
    if isinstance(attributes, dict):
        raw_kind = attributes.get("kind")
        if isinstance(raw_kind, str):
            normalized = raw_kind.strip().lower()
            if normalized in _SOURCE_KINDS:
                return normalized
            if normalized == "breakpoint":
                return "bug"
    if title and _CONFIRMED_SOURCE_OPEN_RE.search(title.strip()):
        return "check"
    upper_id = source_id.upper()
    tag_set = {str(t).strip().lower() for t in (tags or ()) if t}
    if (
        upper_id.startswith(("SRC-BUG", "SRC-BP-", "BUG-"))
        or "-BUG-" in upper_id
        or "bug" in tag_set
    ):
        return "bug"
    if "check" in tag_set or "consistency" in tag_set:
        return "check"
    if "technical" in tag_set:
        return "technical"
    if isinstance(attributes, dict):
        detected_by = str(attributes.get("detected_by") or "").strip().lower()
        if detected_by in (
            "consistency",
            "consistency_check",
            "check",
            "health_check",
        ):
            return "check"
        if detected_by in ("loki", "file", "acceptance_test", "ops"):
            return "bug"
    return "feature"


_CONVERGENCE_UNITS = ("sources", "elements")
_CLOSED_STATUSES = frozenset({"confirmed", "deprecated"})


def _parse_event_utc_date(ts: str) -> date | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.date()


def _is_source_element(
    element_id: str,
    aspect: str | None,
    element_type: str | None,
    known_sources: set[str],
    known_non_sources: set[str],
) -> bool:
    if aspect == "sources" or element_type == "source":
        return True
    if aspect or element_type:
        return False
    if element_id in known_sources:
        return True
    if element_id in known_non_sources:
        return False
    return element_id.startswith("SRC-")


def _is_open_approved_non_backlog(
    *,
    status: str | None,
    tags: list[str] | tuple[str, ...] | None,
    owner_approved: Any,
    approved_by: Any,
    is_source: bool,
) -> bool:
    status_val = (status or "").strip().lower()
    if status_val in _CLOSED_STATUSES:
        return False
    if "backlog" in (tags or ()):
        return False
    if owner_approved is False:
        return False
    if is_source:
        return (
            owner_approved is True
            or bool(approved_by)
            or status_val not in ("", "draft")
        )
    return True


@implements("COM-3063")
def compute_convergence_burndown(
    project_path: str | Path,
    *,
    days: int = 14,
    unit: str = "sources",
) -> dict[str, Any]:
    """Compute the project KPI Convergence and 14-day release burndown from the journal.

    For each day in the last ``days`` UTC calendar days, counts items received
    (``element/changed`` with ``action == 'created'``) and closed (transitioned
    to ``confirmed`` or ``deprecated`` via ``status/transition`` or
    ``element/changed``), computes daily ``convergence = closed - received``,
    tracks open approved non-backlog scope and per-day remaining scope, computes
    the 3-7-day convergence trend and average convergence, and projects remaining
    scope from that average convergence.
    """
    if days < 1:
        raise ValueError("days must be >= 1")
    if unit not in _CONVERGENCE_UNITS:
        raise ValueError(
            f"unsupported unit: {unit!r}; expected one of {_CONVERGENCE_UNITS}"
        )

    project_dir = Path(project_path)
    now = datetime.now(UTC)
    end_date = now.date()
    day_list = [end_date - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    day_set = set(day_list)

    storage_summaries: list[Any] = []
    if (project_dir / "methodology.yaml").is_file():
        try:
            from src.storage.filesystem import shared_storage

            storage_summaries = list(shared_storage(project_dir).list_all())
        except Exception:
            storage_summaries = []

    known_sources: set[str] = set()
    known_non_sources: set[str] = set()
    for summary in storage_summaries:
        sid = str(getattr(summary, "id", "") or "")
        if not sid:
            continue
        s_aspect = getattr(summary, "aspect", None)
        s_type = getattr(summary, "element_type", None)
        if s_aspect == "sources" or s_type == "source" or sid.startswith("SRC-"):
            known_sources.add(sid)
        else:
            known_non_sources.add(sid)

    received_by_day: dict[date, set[str]] = {d: set() for d in day_list}
    closed_by_day: dict[date, dict[str, str]] = {d: {} for d in day_list}
    last_status: dict[str, str] = {}
    journal_meta: dict[str, dict[str, Any]] = {}

    fetch_until = (end_date + timedelta(days=2)).isoformat()
    reader = JournalReader(project_dir)
    if storage_summaries:
        fetch_since = f"{(day_list[0] - timedelta(days=1)).isoformat()}T00:00:00"
        events = reader.iter_events(
            kinds=("element/changed", "status/transition"),
            since_ts=fetch_since,
            until_ts=fetch_until,
        )
    else:
        events = reader.iter_events(
            kinds=("element/changed", "status/transition"),
            min_seq=0,
            until_ts=fetch_until,
        )

    for event in events:
        ev_date = _parse_event_utc_date(event.ts)
        if ev_date is None or ev_date > end_date:
            continue
        payload = event.payload or {}
        raw_eid = payload.get("element_id") or (
            event.elements[0] if event.elements else None
        )
        if not raw_eid:
            continue
        eid = str(raw_eid)
        meta = journal_meta.setdefault(
            eid,
            {
                "aspect": None,
                "element_type": None,
                "status": None,
                "owner_approved": None,
                "approved_by": None,
                "tags": [],
            },
        )

        if event.kind == "element/changed":
            if payload.get("aspect"):
                meta["aspect"] = str(payload["aspect"])
            if payload.get("element_type"):
                meta["element_type"] = str(payload["element_type"])
            raw_attrs = payload.get("attributes")
            attrs = raw_attrs if isinstance(raw_attrs, dict) else {}
            if "owner_approved" in payload:
                meta["owner_approved"] = payload["owner_approved"]
            elif "owner_approved" in attrs:
                meta["owner_approved"] = attrs["owner_approved"]
            if "approved_by" in payload:
                meta["approved_by"] = payload["approved_by"]
            elif "approved_by" in attrs:
                meta["approved_by"] = attrs["approved_by"]
            if "tags" in payload and isinstance(payload["tags"], list):
                meta["tags"] = list(payload["tags"])
            elif "tags" in attrs and isinstance(attrs["tags"], list):
                meta["tags"] = list(attrs["tags"])

        is_src = _is_source_element(
            eid,
            meta["aspect"],
            meta["element_type"],
            known_sources,
            known_non_sources,
        )
        matches_unit = True if unit == "elements" else is_src

        if event.kind == "status/transition":
            old_s = str(payload.get("old_status") or "").strip().lower()
            new_s = str(payload.get("new_status") or "").strip().lower()
            if (
                ev_date in day_set
                and matches_unit
                and new_s in _CLOSED_STATUSES
                and old_s not in _CLOSED_STATUSES
            ):
                closed_by_day[ev_date][eid] = new_s
            if new_s:
                last_status[eid] = new_s
                meta["status"] = new_s
        elif event.kind == "element/changed":
            action = str(payload.get("action") or "").strip().lower()
            new_s = str(payload.get("status") or "").strip().lower()
            prev_s = last_status.get(eid)
            if ev_date in day_set and matches_unit:
                if action == "created":
                    received_by_day[ev_date].add(eid)
                elif new_s in _CLOSED_STATUSES and prev_s not in _CLOSED_STATUSES:
                    closed_by_day[ev_date].setdefault(eid, new_s)
            if new_s:
                last_status[eid] = new_s
                meta["status"] = new_s

    open_scope = 0
    if storage_summaries:
        for summary in storage_summaries:
            sid = str(getattr(summary, "id", "") or "")
            if not sid:
                continue
            s_aspect = getattr(summary, "aspect", None)
            s_type = getattr(summary, "element_type", None)
            is_src = _is_source_element(
                sid, s_aspect, s_type, known_sources, known_non_sources
            )
            if unit == "sources" and not is_src:
                continue
            status_obj = getattr(summary, "status", None)
            status_str = getattr(status_obj, "value", None) or str(status_obj or "")
            attrs = getattr(summary, "attributes", None) or {}
            if _is_open_approved_non_backlog(
                status=status_str,
                tags=getattr(summary, "tags", None),
                owner_approved=attrs.get("owner_approved"),
                approved_by=attrs.get("approved_by"),
                is_source=is_src,
            ):
                open_scope += 1
    else:
        for eid, meta in journal_meta.items():
            is_src = _is_source_element(
                eid,
                meta["aspect"],
                meta["element_type"],
                known_sources,
                known_non_sources,
            )
            if unit == "sources" and not is_src:
                continue
            if _is_open_approved_non_backlog(
                status=meta["status"],
                tags=meta["tags"],
                owner_approved=meta["owner_approved"],
                approved_by=meta["approved_by"],
                is_source=is_src,
            ):
                open_scope += 1

    series: list[dict[str, Any]] = []
    for d in day_list:
        received = len(received_by_day[d])
        closed_map = closed_by_day[d]
        confirmed = sum(1 for st in closed_map.values() if st == "confirmed")
        deprecated = sum(1 for st in closed_map.values() if st == "deprecated")
        closed = confirmed + deprecated
        series.append(
            {
                "date": d.isoformat(),
                "received": received,
                "closed": closed,
                "confirmed": confirmed,
                "deprecated": deprecated,
                "convergence": closed - received,
                "remaining_scope": 0,
            }
        )

    series[-1]["remaining_scope"] = open_scope
    for idx in range(len(series) - 2, -1, -1):
        series[idx]["remaining_scope"] = max(
            0, series[idx + 1]["remaining_scope"] + series[idx + 1]["convergence"]
        )

    conv_values = [point["convergence"] for point in series]
    short_n = min(3, len(conv_values))
    long_n = min(7, len(conv_values))
    avg_3d = sum(conv_values[-short_n:]) / short_n
    avg_7d = sum(conv_values[-long_n:]) / long_n
    delta = avg_3d - avg_7d
    if delta > 0.25:
        direction = "improving"
    elif delta < -0.25:
        direction = "worsening"
    else:
        direction = "stable"

    if open_scope == 0:
        converging = True
        days_to_zero: int | None = 0
        projected_zero_date: str | None = end_date.isoformat()
        projection_points: list[dict[str, Any]] = []
    elif avg_7d > 0:
        converging = True
        days_to_zero = math.ceil(open_scope / avg_7d)
        projected_zero_date = (end_date + timedelta(days=days_to_zero)).isoformat()
        horizon = min(days_to_zero, days)
        projection_points = [
            {
                "date": (end_date + timedelta(days=step)).isoformat(),
                "remaining_scope": round(max(0.0, open_scope - avg_7d * step), 2),
            }
            for step in range(1, horizon + 1)
        ]
    else:
        converging = False
        days_to_zero = None
        projected_zero_date = None
        projection_points = []

    return {
        "unit": unit,
        "days": days,
        "as_of": end_date.isoformat(),
        "open_scope": open_scope,
        "today": dict(series[-1]),
        "avg_convergence": round(avg_7d, 2),
        "trend": {
            "window_days": long_n,
            "short_window_days": short_n,
            "avg_3d": round(avg_3d, 2),
            "avg_7d": round(avg_7d, 2),
            "delta": round(delta, 2),
            "direction": direction,
        },
        "projection": {
            "avg_convergence": round(avg_7d, 2),
            "converging": converging,
            "days_to_zero": days_to_zero,
            "projected_zero_date": projected_zero_date,
            "points": projection_points,
        },
        "series": series,
    }


@implements(
    "COM-516",
    "COM-896",
    "COM-1438",
    "COM-1469",
    "WID-084",
    "MOD-001",
    "WID-090",
    "CON-098",
    "CON-170",
    "COM-2193",
    "COM-742",
    "COM-1504",
    "COM-1845",
    "COM-2340",
    "COM-2890",
    "COM-2922",
    "COM-2923",
    "COM-3041",
    "COM-3063",
    "COM-3263",
    note="the analysis team's lanes come from core data.; pushes a role pause holds, by element and plan.; the Manager lane lists live plans only.; a held push is the role's work, not the; nothing left to plan for this source.; only sources get an Analysis card.; the board carries the journalled sweep reason.; legacy elements leave the planned lanes.; parked elements leave every other lane.; every row carries the element title.; fix_rounds_per_plan narrows to the returned rows' plans.; tokens, equivalent cost and time per row and per; lane rows carry source_kind from source element metadata.",
)
def delivery_board(
    project_path: str | Path,
    *,
    window: str = _DEFAULT_WINDOW,
    element_id: str | None = None,
    milestone_id: str | None = None,
    storage: Any = None,
    queue_entries: dict[str, list[dict[str, Any]]] | None = None,
    legacy_entries: list[dict[str, Any]] | None = None,
    parked_entries: list[dict[str, Any]] | None = None,
    plugin: bool = True,
    held_stands: list[str] | None = None,
    flow_projection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the run-time delivery lanes in one call (COM-516, WID-084).

    ``held_stands`` are the rows «N verifications on stand <rev12>» of the
    stands held for their verification group (COM-1438), reported as is.

    ``element_id`` (with ``storage``) narrows the rows to that element and its
    model-tree descendants. Without the delivery plugin (``plugin=False``) only
    the analysis, manager, owner and closed-plan lanes are returned; the
    plugin adds coding, testing and devops.

    ``legacy_entries`` (``list_legacy_elements()``, COM-742) fill the
    ``legacy`` lane, separate from the planned work.

    ``parked_entries`` (``list_parked_elements()``, COM-1504) fill the
    ``parked`` lane: element, reason, author and until/release of each; a
    parked element is in no other lane, so it is neither ``no_plan`` work nor
    a stalled plan.

    Built from what already exists, with no store of its own: the
    ``delivery_state`` projection (elements and their plans), the role
    queues (``queue_entries``: ``{role: [QueueEntry.as_dict(), ...]}``,
    supplied by the caller from the delivery plugin) and the open questions
    (``questions.jsonl``). One row per element in flight with an event
    inside ``window``: ``element``, ``source``, ``plan``, ``where_now``
    (running task / waiting slot / parked / question / gate / deploy /
    between steps N min), ``last_plan_event`` and ``next_step``. A row in
    the ``owner`` lane carries its ``question_id``.

    Without the ``delivery_state`` projection (no delivery plugin) the core
    fills the analysis and manager lanes from the ``element_versions``
    projection and the model (``storage``), next to the open questions; with
    neither, only the open questions fill the board and the ``reason`` says
    why. With no row in the window it answers ``available: False`` with a
    ``reason``.



    A task whose push a role pause holds (COM-088) is in its role's lane with
    ``where_now.state == "held"`` and the marker «held: provider pause until
    <resume_at>»; once the pause lifts it is no longer held.




    """
    from src.agents.questions import QuestionList
    from src.extensions.symbols import PluginUnavailableError, plugin_symbol
    from src.journal.seq_cache import cached_events

    try:
        held_pushes = plugin_symbol("pipeline_data.role_pause", "held_pushes")
    except PluginUnavailableError:

        def held_pushes(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
            return []

    # Batch-warm the hot-window kinds this call reads so a cold server does one
    # archive query instead of dozens of sequential queries on journal_archive.db.
    try:
        cached_events(
            project_path,
            (
                "delivery/blue-promoted",
                "delivery/blue-revision-promoted",
                "delivery/deploy-fix-task-opened",
                "delivery/deploy-incident-opened",
                "delivery/deploy-incident-repeat",
                "delivery/deploy-incident-resolved",
                "delivery/deploy-retries-exhausted",
                "delivery/effective-slots",
                "delivery/green-stand-deployed",
                "delivery/plan-closed",
                "delivery/slot-derivation",
                "deployment/recorded",
                "escalation/manager",
                "evaluation/run",
                "llm/call-finished",
                "plan/applied",
                "plan/approved",
                "plan/closed",
                "plan/superseded",
                "plan/terminal",
                "task/claimed",
                "task/done",
                "task/failed",
                "task/pending",
                "task/queued",
                "verify/deferred",
            ),
        )
    except Exception:
        pass

    since_ts, window_used = _resolve_window(window)
    since = datetime.fromisoformat(since_ts)
    now = datetime.now(UTC)
    base: dict[str, Any] = {"window": window_used, "lanes": []}
    scope = _subtree_ids(storage, element_id) if element_id and storage else None
    narrowed = bool(element_id)  # the row loops below rebind element_id
    milestone_el = None
    milestone_missing = False
    if milestone_id:
        if storage is not None:
            try:
                milestone_el = storage.read_element(milestone_id)
            except Exception:
                milestone_missing = True
        else:
            milestone_missing = True
        milestone_scope = (
            set(_milestone_included_ids(milestone_el))
            if milestone_el is not None
            else set()
        )
        scope = milestone_scope if scope is None else (scope & milestone_scope)
        narrowed = True

    # Committed mode (COM-3263): the last committed snapshot straight from
    # the projection store's WAL pages — no folding, no projection-cache
    # key lock, so a concurrent writer holding the lock cannot stall the
    # board past the screen-load budget (REQ-099).
    projected = projection_get(project_path, key="delivery_state", committed=True)
    # Without the projection the board still lists the open questions (the
    # owner lane), so the Inbox stays reachable from it.
    unavailable = (
        f"delivery_state projection unavailable: {projected['error']}"
        if "error" in projected
        else None
    )
    state = (projected.get("state") or {}) if unavailable is None else {}
    elements: dict[str, dict[str, Any]] = state.get("elements") or {}
    plans: dict[str, dict[str, Any]] = state.get("plans") or {}
    if (
        unavailable
        or (not elements and not plans and not (projected.get("last_seq") or 0))
    ) and storage is not None:
        core = _core_board_elements(project_path, storage, since)
        if core is not None:
            elements, unavailable = core, None

    # A requirement's source is the source whose analysis named it.
    source_of: dict[str, str] = {}
    for element_id, el in elements.items():
        if el.get("kind") == "source":
            for req_id in el.get("requirement_ids") or []:
                source_of.setdefault(req_id, element_id)

    # Queue entries by element and by plan (composite "<plan>::<task>" id).
    entry_by_element: dict[str, dict[str, Any]] = {}
    entry_by_plan: dict[str, dict[str, Any]] = {}
    for role, entries in (queue_entries or {}).items():
        for entry in entries or []:
            entry = {**entry, "role": entry.get("role") or role}
            key = entry.get("element") or entry.get("source")
            if key:
                entry_by_element.setdefault(key, entry)
            plan_id, sep, _ = str(entry.get("task_id") or "").partition("::")
            if sep:
                entry_by_plan.setdefault(plan_id, entry)

    held_by_element: dict[str, dict[str, Any]] = {}
    held_by_plan: dict[str, dict[str, Any]] = {}
    for push in held_pushes(project_path, now):
        for held_element in push["element_ids"]:
            held_by_element.setdefault(held_element, push)
        plan_id, sep, _ = push["task_id"].partition("::")
        if sep:
            held_by_plan.setdefault(plan_id, push)

    open_questions = QuestionList(Path(project_path)).open_questions()
    question_by_element = {q.source: q for q in open_questions if q.source}

    summary_titles: dict[str, str] = {}
    summary_statuses: dict[str, str] = {}
    summary_tags: dict[str, list[str]] = {}
    summary_releases: dict[str, str] = {}
    summary_sources: set[str] = set()
    summary_non_sources: set[str] = set()
    summary_source_kinds: dict[str, str] = {}
    summary_loaded = False
    milestones: list[dict[str, Any]] = []
    if storage is not None and hasattr(storage, "list_all"):
        try:
            for s in storage.list_all():
                sid = getattr(s, "id", None)
                if not sid:
                    continue
                stitle = getattr(s, "title", None)
                if stitle:
                    summary_titles[sid] = stitle
                sstatus = getattr(s, "status", None)
                sstatus_val = getattr(sstatus, "value", sstatus)
                if sstatus_val:
                    summary_statuses[sid] = str(sstatus_val)
                stags = getattr(s, "tags", None)
                if stags:
                    summary_tags[sid] = [str(t) for t in stags if t]
                sattrs = getattr(s, "attributes", None)
                if isinstance(sattrs, dict):
                    rel = sattrs.get("release") or sattrs.get("milestone")
                    if isinstance(rel, str) and rel.strip():
                        summary_releases[sid] = rel.strip()
                stype = getattr(s, "element_type", None)
                stype_leaf = str(stype).rsplit(".", 1)[-1] if stype else ""
                saspect = getattr(s, "aspect", None)
                if stype_leaf == "milestone":
                    summary_non_sources.add(sid)
                    milestones.append(
                        {
                            "id": sid,
                            "title": stitle or sid,
                            "kind": sattrs.get("kind")
                            if isinstance(sattrs, dict)
                            else None,
                            "target": sattrs.get("target")
                            if isinstance(sattrs, dict)
                            else None,
                        }
                    )
                elif stype_leaf == "source" or (
                    saspect == "sources" and not stype_leaf
                ):
                    summary_sources.add(sid)
                    skind = _classify_source_kind(
                        sid,
                        title=stitle,
                        tags=summary_tags.get(sid),
                        attributes=sattrs if isinstance(sattrs, dict) else None,
                    )
                    if skind is not None:
                        summary_source_kinds[sid] = skind
                else:
                    summary_non_sources.add(sid)
            summary_loaded = True
        except Exception:
            summary_titles = {}
            summary_statuses = {}
            summary_tags = {}
            summary_releases = {}
            summary_sources = set()
            summary_non_sources = set()
            summary_source_kinds = {}
            summary_loaded = False
            milestones = []
    milestones.sort(key=lambda m: m["id"])

    def _is_source_element(eid: str | None) -> bool:
        if not eid:
            return False
        if eid in summary_sources:
            return True
        if eid in summary_non_sources:
            return False
        if (elements.get(eid) or {}).get("kind") == "source":
            return True
        if (
            not summary_loaded
            and storage is not None
            and hasattr(storage, "read_element")
        ):
            try:
                if not hasattr(storage, "exists") or storage.exists(eid):
                    el_obj = storage.read_element(eid)
                    el_type = str(getattr(el_obj, "element_type", "") or "").rsplit(
                        ".", 1
                    )[-1]
                    if el_type:
                        return el_type == "source"
                    return getattr(el_obj, "aspect", None) == "sources"
            except Exception:
                pass
        return eid.upper().startswith("SRC-")

    def _resolve_question_source(q_target: str | None) -> str | None:
        if not q_target:
            return None
        if q_target in source_of:
            return source_of[q_target]
        if _is_source_element(q_target):
            return q_target
        return None

    def _source_kind_of(
        src_id: str | None, *, fallback_title: str | None = None
    ) -> str | None:
        if not src_id:
            return None
        cached = summary_source_kinds.get(src_id)
        if cached is not None:
            return cached
        if src_id in summary_non_sources:
            return None
        if (
            not summary_loaded
            and storage is not None
            and hasattr(storage, "read_element")
        ):
            try:
                if not hasattr(storage, "exists") or storage.exists(src_id):
                    el_obj = storage.read_element(src_id)
                    el_type = str(getattr(el_obj, "element_type", "") or "").rsplit(
                        ".", 1
                    )[-1]
                    if el_type and el_type != "source":
                        return None
                    return _classify_source_kind(
                        src_id,
                        title=getattr(el_obj, "title", None),
                        tags=getattr(el_obj, "tags", None),
                        attributes=getattr(el_obj, "attributes", None),
                    )
            except Exception:
                pass
        if not _is_source_element(src_id):
            return None
        src_title = (
            summary_titles.get(src_id)
            or (elements.get(src_id) or {}).get("title")
            or fallback_title
        )
        return _classify_source_kind(
            src_id,
            title=src_title,
            tags=summary_tags.get(src_id),
            attributes=None,
        )

    @implements("COM-516", note="the element's title for its row.")
    def title_of(row_element: str | None) -> str | None:
        """"""
        if not row_element or storage is None:
            return None
        cached_title = summary_titles.get(row_element)
        if cached_title is not None:
            return cached_title
        return _model_title(project_path, storage, row_element)

    def queue_place(entry: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        lane = DELIVERY_BOARD_ROLE_LANES.get(entry["role"], "manager")
        if entry.get("status") == "claimed":
            claim = entry.get("claim") or {}
            return (
                lane,
                {
                    "state": "running",
                    "task_id": entry["task_id"],
                    "worker": claim.get("worker"),
                },
                "finish_task",
            )
        return (
            lane,
            {
                "state": "waiting",
                "task_id": entry["task_id"],
                "position": entry.get("position"),
            },
            "claim_task",
        )

    plan_activity = (
        _plan_activity(project_path)
        if any(el.get("plan_id") for el in elements.values())
        else None
    )
    promoted = (
        _promoted_targets(project_path)
        if any(el.get("status") == "tested" for el in elements.values())
        else None
    )
    rows: dict[str, tuple[str, dict[str, Any]]] = {}
    for element_id, el in elements.items():
        if scope is not None and element_id not in scope:
            continue
        if el.get("phase") == "closed" or (
            el.get("phase") == "released" and el.get("status") != "tested"
        ):
            continue
        if el.get("status") in ("confirmed", "deprecated", "deleted"):
            continue
        if (
            el.get("kind") == "source"
            and el.get("status") == "tested"
            and not el.get("plan_id")
        ):
            continue
        if summary_loaded:
            live_status = summary_statuses.get(element_id)
            if live_status in ("confirmed", "deprecated", "deleted"):
                continue
            if (
                el.get("kind") == "source"
                and live_status == "tested"
                and not el.get("plan_id")
            ):
                continue
            if (
                (summary_sources or summary_non_sources)
                and element_id not in summary_sources
                and element_id not in summary_non_sources
                and not el.get("plan_id")
                and element_id not in question_by_element
                and element_id not in entry_by_element
                and element_id not in held_by_element
            ):
                continue
        el_plan_id = el.get("plan_id")
        plan = plans.get(el_plan_id) if el_plan_id else None
        last_plan_event = (
            _plan_last_work_ts(project_path, el_plan_id, plan_activity)
            if el_plan_id
            else None
        )
        question = question_by_element.get(element_id)
        if not (
            _in_window(el.get("last_event_ts"), since)
            or _in_window(last_plan_event, since)
            or question is not None
        ):
            continue
        board_entry = entry_by_element.get(element_id) or (
            entry_by_plan.get(el_plan_id) if el_plan_id else None
        )
        held = held_by_element.get(element_id) or (
            held_by_plan.get(el_plan_id) if el_plan_id else None
        )
        pending_gate = next(
            (
                name
                for name, gate in (el.get("gates") or {}).items()
                if gate.get("state") == "pending"
                and gate.get("expected_subject") == "owner"
            ),
            None,
        )
        question_id = question.id if question is not None else None
        verified_wait = (
            _verified_plan_wait_target(
                project_path,
                element_id,
                el,
                el_plan_id,
                plan,
                flow_projection,
                promoted,
            )
            if board_entry is None and held is None
            else None
        )

        where: dict[str, Any]
        if question is not None:
            lane, where, nxt = (
                "owner",
                {"state": "question", "question_id": question_id},
                "answer_question",
            )
        elif pending_gate:
            lane, where, nxt = (
                "owner",
                {"state": "gate", "gate": pending_gate},
                "decide_gate",
            )
        elif verified_wait == "promotion":
            lane, where, nxt = (
                "devops" if plugin else "closed_unconfirmed",
                {
                    "state": "waiting_for_promotion",
                    "waiting_for": "promotion",
                    "minutes": _minutes_since(last_plan_event, now),
                },
                "promote",
            )
        elif verified_wait == "live_confirmation":
            lane, where, nxt = (
                "closed_unconfirmed",
                {
                    "state": "waiting_for_live_confirmation",
                    "waiting_for": "live_confirmation",
                    "minutes": _minutes_since(last_plan_event, now),
                },
                "confirm_live",
            )
        elif plan is not None and (
            plan.get("status") in ("done", "superseded")
            or plan.get("terminal")
            or plan.get("superseded_by")
        ):
            lane, where, nxt = (
                "closed_unconfirmed",
                {"state": "plan_closed", "plan_status": plan.get("status")},
                "confirm",
            )
        elif board_entry is not None:
            lane, where, nxt = queue_place(board_entry)
        elif held is not None:
            # manager's: its lane, with the held-by-provider-pause marker.
            lane, where, nxt = (
                DELIVERY_BOARD_ROLE_LANES.get(held["role"], "manager"),
                {
                    "state": "held",
                    "task_id": held["task_id"],
                    "reason": "provider_pause",
                    "resume_at": held["resume_at"],
                    "marker": f"held: provider pause until {held['resume_at']}",
                },
                "resume_after_pause",
            )
        elif plugin and plan is not None and plan.get("deploy"):
            deploy = plan["deploy"]
            lane, where, nxt = (
                "devops",
                {"state": "deploy", "deploy_state": deploy.get("state")},
                "deploy",
            )
        elif (
            el.get("escalation") == "manager"
            or el.get("phase") == "blocked"
            or (plan is not None and plan.get("status") in ("failed", "broken"))
        ):
            lane, where, nxt = (
                "manager",
                {"state": "parked", "reason": el.get("blocked_reason")},
                "replan",
            )
        elif plan is not None:
            lane, where, nxt = (
                "manager",
                {
                    "state": "between_steps",
                    "minutes": _minutes_since(last_plan_event, now),
                },
                "dispatch_next_task",
            )
        elif _source_work_delivered(el, elements) or el.get("kind") != "source":
            continue
        else:
            lane, where, nxt = (
                "analysis",
                {"state": "phase", "phase": el.get("phase")},
                "plan" if el.get("phase") == "reviewed" else "analyse",
            )

        if verified_wait is None and plan is not None and plan.get("stall_reason"):
            where["reason"] = plan["stall_reason"]
            where["end_condition"] = plan.get("stall_end_condition", "")
            where["defect"] = bool(plan.get("stall_defect"))
            if plan.get("reconcile_state") == "running":
                where["state"] = "running"
                if plan.get("reconcile_task_id") is not None:
                    where["task_id"] = plan["reconcile_task_id"]
                if plan.get("reconcile_heartbeat_age_seconds") is not None:
                    where["heartbeat_age_seconds"] = plan[
                        "reconcile_heartbeat_age_seconds"
                    ]

        rows[element_id] = (
            lane,
            {
                "element": element_id,
                "title": title_of(element_id),
                "source": element_id
                if el.get("kind") == "source"
                else source_of.get(element_id) or (board_entry or {}).get("source"),
                "plan": el_plan_id,
                "status": el.get("status"),
                "where_now": where,
                "last_plan_event": last_plan_event,
                "next_step": nxt,
                "question_id": question_id if lane == "owner" else None,
            },
        )

    # Queued work for an element the projection does not track yet.
    for element_id, entry in entry_by_element.items():
        if element_id in rows or element_id in elements:
            continue
        if scope is not None and element_id not in scope:
            continue
        lane, where, nxt = queue_place(entry)
        rows[element_id] = (
            lane,
            {
                "element": element_id,
                "title": title_of(element_id),
                "source": entry.get("source"),
                "plan": str(entry["task_id"]).partition("::")[0] or None,
                "status": "draft",
                "where_now": where,
                "last_plan_event": None,
                "next_step": nxt,
                "question_id": None,
            },
        )

    # Open questions about elements without a row: the Inbox stays reachable.
    for q in open_questions:
        key = q.source or q.id
        if key in rows or not _in_window(q.timestamp, since):
            continue
        if scope is not None and q.source not in scope:
            continue
        rows[key] = (
            "owner",
            {
                "element": q.source or None,
                "title": title_of(q.source),
                "source": _resolve_question_source(q.source),
                "plan": None,
                "status": "draft",
                "where_now": {"state": "question", "question_id": q.id},
                "last_plan_event": None,
                "next_step": "answer_question",
                "question_id": q.id,
            },
        )

    for item in legacy_entries or []:
        if scope is not None and item["element"] not in scope:
            continue
        rows[item["element"]] = (
            "legacy",
            {
                "element": item["element"],
                "title": item.get("title"),
                "sources": item.get("sources"),
                "plan": None,
                "status": item.get("status") or "draft",
                "where_now": {"state": "legacy"},
                "last_plan_event": None,
                "next_step": item.get("action", "owner_decision"),
                "choices": item.get("choices"),
                "question_id": None,
            },
        )

    for item in parked_entries or []:
        if scope is not None and item["element_id"] not in scope:
            continue
        rows[item["element_id"]] = (
            "parked",
            {
                "element": item["element_id"],
                "title": item.get("title"),
                "source": None,
                "plan": item.get("plan_id"),
                "status": "reviewed",
                "where_now": {"state": "parked"},
                "last_plan_event": None,
                "next_step": "unpark_element",
                "reason": item.get("reason"),
                "by": item.get("by"),
                "until": item.get("until"),
                "release": item.get("release"),
                "question_id": None,
            },
        )

    lanes: list[dict[str, Any]] = [
        {
            "lane": lane_id,
            "rows": _queue_ordered(
                [row for lane, row in rows.values() if lane == lane_id],
                entry_by_element,
            ),
        }
        for lane_id in DELIVERY_BOARD_LANES
        if plugin or lane_id not in _PLUGIN_LANES
    ]
    for lane_out in lanes:
        lane_out["count"] = len(lane_out["rows"])
        for row in lane_out["rows"]:
            row_el = row.get("element")
            if not row.get("title"):
                row["title"] = (
                    summary_titles.get(row_el)
                    if row_el and row_el in summary_titles
                    else _row_title(project_path, storage, row_el, elements)
                )
            row_src = row.get("source")
            row["source_kind"] = _source_kind_of(
                row_src,
                fallback_title=(
                    row.get("title") if row_src and row_src == row_el else None
                ),
            )
            src_key = row_src or row_el
            if src_key:
                row_tags = summary_tags.get(src_key) or (
                    summary_tags.get(row_el) if row_el else None
                )
                if row_tags and "tags" not in row:
                    row["tags"] = row_tags
                row_release = summary_releases.get(src_key) or (
                    summary_releases.get(row_el) if row_el else None
                )
                if row_release and not row.get("release"):
                    row["release"] = row_release
    _add_waiting_badges(project_path, lanes, question_by_element, now, storage=storage)
    _add_flow_budgets(
        lanes, project_path=project_path, now=now, flow_projection=flow_projection
    )
    failure_share = cached_by_seq(
        project_path,
        "delivery_board:deterministic_failure_share",
        lambda: _deterministic_failure_share(project_path),
        min_age_s=15.0,
    )
    if narrowed and failure_share:
        row_plans = {row.get("plan") for lane in lanes for row in lane["rows"]}
        failure_share = {
            **failure_share,
            "fix_rounds_per_plan": {
                plan: rounds
                for plan, rounds in (
                    failure_share.get("fix_rounds_per_plan") or {}
                ).items()
                if plan in row_plans
            },
        }

    # source; a value no call reported is None, not 0.
    from src.journal.llm_calls import sum_usage, usage_by_element

    try:
        usage = cached_by_seq(
            project_path,
            "delivery_board:usage_by_element",
            lambda: usage_by_element(project_path),
            min_age_s=15.0,
        )
    except Exception:
        usage = {}
    empty = {"tokens": None, "cost_usd": None, "time_s": None}
    by_source: dict[str, list[dict[str, Any]]] = {}
    for lane_out in lanes:
        for row in lane_out["rows"]:
            row["usage"] = usage.get(row.get("element")) or dict(empty)
            by_source.setdefault(row.get("source") or row.get("element"), []).append(
                row["usage"]
            )
    feature_usage = {src: sum_usage(parts) for src, parts in by_source.items()}
    result = {
        **base,
        "lanes": lanes,
        "milestones": milestones,
        "feature_usage": feature_usage,
        "last_seq": projected.get("last_seq", 0),
        "stand": _stand_state(project_path),
        "held_stands": list(held_stands or []),
        "deploy_failing": _deploy_failing(project_path),
        "deploy_failed_hosts": _deploy_failed_hosts(storage),
        **_release_holds(project_path, lanes),
        "deterministic_failure_share": failure_share,
        "parallelism_kpi": cached_by_seq(
            project_path,
            "delivery_board:parallelism_kpi",
            lambda: _parallelism_kpi(project_path),
            min_age_s=15.0,
        ),
        "serialisation_points": _serialisation_points(
            project_path, storage=storage, scope=scope
        ),
        "incident_banner": _journal_write_refused_banner(project_path),
        "project_mismatch_per_hour": _project_mismatch_per_hour(project_path),
        "convergence_burndown": cached_by_seq(
            project_path,
            "delivery_board:convergence_burndown",
            lambda: {
                "sources": compute_convergence_burndown(
                    project_path, days=14, unit="sources"
                ),
                "elements": compute_convergence_burndown(
                    project_path, days=14, unit="elements"
                ),
            },
            min_age_s=15.0,
        ),
    }
    if milestone_id:
        if milestone_el is not None:
            board_rows_by_el = {
                row["element"]: row
                for lane_out in lanes
                for row in lane_out["rows"]
                if row.get("element")
            }
            readiness = _compute_milestone_readiness(
                project_path,
                storage,
                milestone_el,
                elements=elements,
                plans=plans,
                question_by_element=question_by_element,
                board_rows=board_rows_by_el,
            )
            result["milestone"] = {
                "id": milestone_id,
                "title": getattr(milestone_el, "title", None) or milestone_id,
                "ready": readiness["ready"],
                "total": readiness["total"],
                "progress": readiness["summary"],
                "summary": readiness["summary"],
                "main_blocker": readiness["main_blocker"],
                "rows": readiness["rows"],
            }
        else:
            result["milestone"] = {
                "id": milestone_id,
                "title": milestone_id,
                "ready": 0,
                "total": 0,
                "progress": "0 of 0 ready",
                "summary": "0 of 0 ready",
                "main_blocker": None,
                "rows": [],
            }
    if not rows:
        empty_reason = (
            f"milestone {milestone_id!r} not found"
            if milestone_missing
            else unavailable
            or (
                f"no element in flight for milestone {milestone_id} in window {window_used}"
                if milestone_id
                else f"no element in flight in window {window_used}"
            )
        )
        return {
            **result,
            "available": False,
            "reason": empty_reason,
        }
    if unavailable:
        result["reason"] = unavailable
    return {**result, "available": True}


@implements("REQ-356.waiting_badge", "COM-3263")
def _add_waiting_badges(
    project_path: str | Path,
    lanes: list[dict[str, Any]],
    question_by_element: dict[str, Any],
    now: datetime,
    *,
    storage: Any = None,
) -> None:
    """Set ``waiting`` (reason, blocker) on every row that cannot move; a
    running row moves. The blockers belong to the delivery plugin: without it
    no row gets a badge.

    The badge lookup is memoized per board via
    :func:`~src.journal.seq_cache.cached_by_seq` with a reuse window
    (COM-3263): identical card inputs at the same journal sequence hand back
    the previous badge map instead of asking the plugin to rebuild it.
    """
    cards: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for lane_out in lanes:
        for row in lane_out["rows"]:
            where = row["where_now"]
            if where["state"] == "running":
                continue
            card_id = str(row.get("element") or where.get("question_id"))
            question = question_by_element.get(row.get("element"))
            stall = str(where.get("reason") or "")
            if where["state"] == "held":
                stall = f"hold:{stall}"
            # Only a named hold, defect or failed task stops a card.
            stopped = where.get("defect") or stall.startswith(
                ("hold:", "tasks_failed:")
            )
            cards[card_id] = (
                row,
                {
                    "id": card_id,
                    "plan": row.get("plan"),
                    "open_question": where.get("question_id")
                    or (question.id if question is not None else None),
                    "stall_reason": stall if stopped else None,
                },
            )
    if not cards:
        return
    badges = _waiting_badges(
        project_path, [card for _, card in cards.values()], now, storage=storage
    )
    for card_id, badge in badges.items():
        cards[card_id][0]["waiting"] = badge


def _waiting_badges(
    project_path: str | Path,
    cards: list[dict[str, Any]],
    now: datetime,
    *,
    storage: Any = None,
) -> dict[str, Any]:
    """The plugin's waiting-badge map for ``cards``, memoized per board input.

    Keyed by a fingerprint of the card payloads, so a changed board (new
    stalls, moved cards) misses while unchanged repeats hit
    (:func:`~src.journal.seq_cache.cached_by_seq`, COM-3263).
    """
    from src.extensions.symbols import plugin_symbol

    try:
        badges_of = plugin_symbol("delivery.board_card_facts", "card_waiting_badges")
    except ImportError:
        return {}
    digest = hashlib.sha256(
        json.dumps(cards, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]
    return cast(
        "dict[str, Any]",
        cached_by_seq(
            project_path,
            f"delivery_board:waiting_badges:{digest}",
            lambda: badges_of(project_path, cards, now, storage=storage),
            min_age_s=_BOARD_SUBFOLD_REUSE_S,
        ),
    )


@implements("COM-2888", "WID-084")
def _add_flow_budgets(
    lanes: list[dict[str, Any]],
    *,
    project_path: str | Path | None = None,
    now: datetime | None = None,
    flow_projection: dict[str, Any] | None = None,
) -> None:
    """Attach ``flow_budget`` (stage, time_in_stage_s, budget_s, overrun_s,
    is_over_budget) to every open element row on the delivery board.
    """
    from src.extensions.symbols import plugin_symbol

    try:
        format_budgets = plugin_symbol(
            "delivery.stage_flow_budget", "format_board_element_flow_budget"
        )
    except ImportError:
        return
    if flow_projection is None and project_path is not None:
        try:
            read_flow = plugin_symbol("journal_proj_flow", "read_flow_projection")
            flow_projection = read_flow(project_path, as_of=now)
        except Exception:
            flow_projection = None
    budgets = format_budgets(lanes, flow_projection=flow_projection)
    for lane_out in lanes:
        for row in lane_out["rows"]:
            element_id = row.get("element")
            if element_id and element_id in budgets:
                row["flow_budget"] = budgets[element_id]


def _row_title(
    project_path: str | Path,
    storage: Any,
    element_id: str | None,
    elements: dict[str, dict[str, Any]],
) -> str | None:
    """Title of a board row's element: the projection's, else the model's."""
    if not element_id:
        return None
    title = (elements.get(element_id) or {}).get("title")
    if title or storage is None:
        return title
    return _model_title(project_path, storage, element_id)


@implements("REQ-428")
def _model_title(project_path: str | Path, storage: Any, element_id: str) -> str | None:
    """Title of a board row's element in the model, else in its archive.

    An id the model index lacks (a coordinator's queue entry names its role,
    an archived element) is looked up in the archive only: ``read_element``
    would first rebuild the whole index for it, about 0.2 s per such row,
    which kept the Delivery tabs loading past one second (REQ-284, REQ-428).


    """
    from src.storage.archive import read_archived

    try:
        if storage.exists(element_id):
            return storage.read_element(element_id).title
        return read_archived(
            Path(project_path), element_id, schema=getattr(storage, "schema", None)
        ).title
    except Exception:
        return None


@implements("CON-089", "COM-208")
def _queue_ordered(
    lane_rows: list[dict[str, Any]], entry_by_element: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Order a lane's cards by the role queue ordering function.

    Rows backed by a queue entry stand in the order ``role_queue_view``
    returns for their role (the board has no sort rule of its own); the
    queue priority carries wave, then severity, then age. Other rows follow
    in their existing order. Without the delivery plugin the order is kept.



    """
    from src.extensions.registry import get_extension

    backed = [
        (row, entry_by_element[row["element"]])
        for row in lane_rows
        if row.get("element") in entry_by_element
    ]
    if not backed:
        return lane_rows
    by_role: dict[str, list[dict[str, Any]]] = {}
    for _, entry in backed:
        by_role.setdefault(entry["role"], []).append(entry)
    view = get_extension("delivery")
    position: dict[str, int] = {}
    for role, entries in by_role.items():
        ordered = view.role_queue_view(
            [
                {
                    "task_id": e["task_id"],
                    "priority": e.get("priority"),
                    "enqueued_at": float(e.get("enqueued_at") or 0),
                    "claimed": e.get("status") == "claimed",
                    "role": role,
                }
                for e in entries
            ],
            [(role, e["task_id"]) for e in entries],
        )
        if ordered is None:
            return lane_rows
        for item in ordered:
            position.setdefault(item["task_id"], len(position))
    first = {
        row["element"]: position.get(entry["task_id"], len(position))
        for row, entry in backed
    }
    queued = sorted(
        (r for r in lane_rows if r.get("element") in first),
        key=lambda r: first[r["element"]],
    )
    rest = [r for r in lane_rows if r.get("element") not in first]
    return queued + rest


@implements("COM-1072")
def _release_retry_state(project_path: str | Path) -> dict[str, Any] | None:
    """The release retry state of COM-1069 for the board and agent_health."""
    try:
        from src.extensions.symbols import plugin_symbol

        return plugin_symbol("delivery.release_retry", "release_retry_state")(
            Path(project_path)
        )
    except Exception:
        return None


@implements("COM-1085")
def _deterministic_failure_share(project_path: str | Path) -> dict[str, Any] | None:
    """Share of verifications failed on a deterministic criterion, its 20 % target
    and the FIX rounds per plan, from journal data, for the board and agent_health.


    """
    try:
        from src.extensions.symbols import plugin_symbol

        return plugin_symbol(
            "delivery.deterministic_failure_share", "deterministic_failure_share_state"
        )(project_path)
    except Exception:
        return None


@implements("COM-2922")
def _parallelism_kpi(project_path: str | Path) -> dict[str, Any] | None:
    """Coder pool parallelism KPI and holds by cause from journal data, for the board."""
    try:
        from src.extensions.symbols import plugin_symbol

        return plugin_symbol("ops.parallelism_kpi", "parallelism_kpi_state")(
            project_path
        )
    except Exception:
        return None


#: Reuse window (seconds) for the board's memoized sub-folds (COM-3263):
#: while the journal sequence stands still *and* the entry is younger than
#: this, a repeat poll hands back the previous answer untouched.
_BOARD_SUBFOLD_REUSE_S = 15.0


@implements("COM-2923", "COM-3263")
def _serialisation_points(
    project_path: str | Path,
    *,
    storage: Any = None,
    scope: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Multi-source elements acting as serialisation points and their queued plans, for the board.

    Memoized per board scope via :func:`~src.journal.seq_cache.cached_by_seq`
    with a reuse window (COM-3263): repeated polls at the same journal
    sequence hand back the previous report instead of rebuilding it.
    """
    scope_key = "*" if scope is None else ",".join(sorted(scope))
    return cached_by_seq(
        project_path,
        f"delivery_board:serialisation_points:{scope_key}",
        lambda: _serialisation_report(project_path, storage=storage, scope=scope),
        min_age_s=_BOARD_SUBFOLD_REUSE_S,
    )


def _serialisation_report(
    project_path: str | Path,
    *,
    storage: Any = None,
    scope: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Rebuild the serialisation-point report from scratch (unmemoized half)."""
    try:
        from src.extensions.symbols import plugin_symbol

        return plugin_symbol(
            "delivery.serialisation_points", "report_serialisation_points"
        )(project_path, storage=storage, element_ids=scope)
    except Exception:
        return []


@implements("COM-1246")
def _journal_write_refused_banner(project_path: str | Path) -> list[str]:
    """The delivery report banner naming ``incident/journal-write-refused`` while
    journal writes are refused, read from ``runtime/`` (not the journal); empty
    when writes are not refused.


    """
    try:
        from src.extensions.symbols import plugin_symbol

        lines = plugin_symbol(
            "delivery.journal_refusal_pause", "journal_write_refused_lines"
        )
        return lines(project_path)["delivery_banner"]
    except Exception:
        return []


def _project_mismatch_per_hour(project_path: str | Path) -> int:
    """KPI project_mismatch_per_hour for the board (COM-1361)."""
    from src.journal.store import project_mismatch_last_hour

    try:
        return project_mismatch_last_hour(project_path)
    except Exception:
        return 0


@implements("COM-991", "COM-1419")
def _release_holds(
    project_path: str | Path, lanes: list[dict[str, Any]]
) -> dict[str, Any]:
    """Incidents raised by refused server releases and the revisions whose
    promotion is paused by them (COM-991).


    """
    from src.extensions.symbols import plugin_symbol

    try:
        held_incidents = plugin_symbol("delivery.release_hold", "held_incidents")
        incidents = held_incidents(Path(project_path))
    except Exception:  # no delivery plugin: the board has no release holds
        incidents = []
    plans = next((l["count"] for l in lanes if l["lane"] == "devops"), 0)
    held_release = None
    if incidents:
        release_held_minutes = plugin_symbol(
            "delivery.release_hold", "release_held_minutes"
        )
        held_release = {
            "revision": incidents[0].get("revision"),
            "minutes": round(release_held_minutes(Path(project_path)), 1),
            "plans": plans,
        }
    return {
        "held_release": held_release,
        "release_retry_state": _release_retry_state(project_path),
        "release_incidents": incidents,
        "held_revisions": [i["revision"] for i in incidents if i.get("revision")],
    }


def delivery_board_schema() -> dict[str, Any]:
    return {
        "name": "delivery_board",
        "description": (
            "[Journal] Run-time delivery lanes in one call (analysis, manager, "
            "coding, testing, devops, owner, closed_unconfirmed): one row per "
            "element in flight with an event inside the window, from the "
            "delivery_state projection, the role queues and the open questions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "window": {
                    "type": "string",
                    "description": "Relative span, e.g. '24h', '7d', '4w'. Default '24h'.",
                },
                "element_id": {
                    "type": "string",
                    "description": "Only rows of this element and its model-tree descendants.",
                },
                "milestone_id": {
                    "type": "string",
                    "description": "Only rows of elements included by this milestone, with progress and main blocker summary.",
                },
            },
            "required": ["project_path"],
        },
    }


def element_view_schema() -> dict[str, Any]:
    return {
        "name": "element_view",
        "description": (
            "[Spec] One element's view along the time (design-time/run-time) x "
            "media (text/image/dynamic) axes, in one call. Combinations with "
            "no data return {available: false, reason} instead of an error."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element_id": {"type": "string", "description": "Element ID."},
                "time": {
                    "type": "string",
                    "description": f"One of: {list(_VALID_TIME)}. Default 'design-time'.",
                },
                "media": {
                    "type": "string",
                    "description": f"One of: {list(_VALID_MEDIA)}. Default 'text'.",
                },
                "window": {
                    "type": "string",
                    "description": (
                        "Relative span for the run-time axis, e.g. '24h', '7d', "
                        "'4w'. Default '24h'."
                    ),
                },
            },
            "required": ["project_path", "element_id"],
        },
    }


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    _stand_state,
    "8b9757f8a11952f6925d7a076b64b9c3bcc9a7c850c9fc6dc8ec66d98eb51c59",
    "b3630787bcaf50b53173e73f6fce9709f31a2ddf7c1d80263a845f015cf33b6b",
)
_native_source_policy(
    _deploy_failing,
    "0e301839dec7fe3996e0ecc382ac2e56b90d506af795a20ee4d100a26e43b19c",
    "cb66e5c445bae55a917d23167376728ddcd7046e0aba9244632b73ae164cd60a",
)
