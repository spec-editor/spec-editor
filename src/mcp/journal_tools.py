"""Read-only MCP tools for the journal event stream and its projections.

Adds three tools to the MCP server (wired up in ``src/mcp/server.py``):

  - ``journal_query``     — filtered read over :meth:`JournalReader.iter_events`
  - ``projection_get``    — cached, incrementally-folded projection state
  - ``list_environments`` — implementation environments + their deployments
                             (grouped via the ``deployed_to`` relationship),
                             plus an open-bug count per environment

All three are pure reads: they never write to storage or to the journal.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from src.journal.projections import get_merged_projections, get_projection
from src.journal.reader import JournalReader
from src.storage.models import ElementStatus

# Mirrors the pattern enforced by JournalEvent.kind's own field_validator
# (src/journal/models.py: _KIND_PATTERN). Duplicated here rather than
# importing that private name, so this module only depends on the public
# JournalEvent/JournalReader/projections surface.
_KIND_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*$")

_DEFAULT_LIMIT = 200
_MAX_LIMIT = 2000

_PROJECT_PATH_PROPERTY = {
    "type": "string",
    "description": "Path to spec-editor project (directory with methodology.yaml)",
}


# ======================================================================
# journal_query
# ======================================================================


def journal_query(
    project_path: str | Path,
    *,
    kinds: list[str] | None = None,
    run_id: str | None = None,
    agent: str | None = None,
    element: str | None = None,
    since_ts: str | None = None,
    until_ts: str | None = None,
    min_seq: int | None = None,
    limit: int = _DEFAULT_LIMIT,
    order: str = "desc",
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
    if not (project_dir / "journal").is_dir():
        return {"events": [], "count": 0, "last_seq": 0, "truncated": False}

    if order not in ("asc", "desc"):
        order = "desc"
    try:
        limit_n = int(limit) if limit else _DEFAULT_LIMIT
    except (TypeError, ValueError):
        limit_n = _DEFAULT_LIMIT
    limit_n = max(1, min(limit_n, _MAX_LIMIT))

    reader = JournalReader(project_dir)
    matched = list(
        reader.iter_events(
            kinds=kinds,
            run_id=run_id,
            agent=agent,
            element=element,
            since_ts=since_ts,
            until_ts=until_ts,
            min_seq=min_seq,
        )
    )
    last_seq = reader.last_seq()
    total = len(matched)
    truncated = total > limit_n

    if order == "desc":
        window = matched[-limit_n:] if truncated else matched
        selected = list(reversed(window))
    else:
        selected = matched[:limit_n] if truncated else matched

    return {
        "events": [event.model_dump() for event in selected],
        "count": len(selected),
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
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# projection_get
# ======================================================================


def projection_get(project_path: str | Path, *, key: str) -> dict[str, Any]:
    """Return a registered projection's cached, incrementally-folded state.

    Uses :func:`src.journal.projections.get_projection`, which persists the
    fold result under ``journal/.projections/<key>.json`` and only folds in
    events newer than the cache on each call. Returns
    ``{"key", "state": <projection state>, "last_seq"}``.

    ``key`` may be a core key (:data:`PROJECTIONS`) or one a plugin
    registered via ``SpecEditorPlugin.register_projections``. If ``key``
    is not one of those, returns ``{"error": ...}`` listing the valid
    keys instead of raising.
    """
    valid_projections = get_merged_projections()
    if key not in valid_projections:
        valid = sorted(valid_projections.keys())
        return {"error": f"Unknown projection key {key!r}. Valid keys: {valid}"}

    state = get_projection(project_path, key)
    last_seq = state.get("last_seq", 0)
    if not isinstance(last_seq, int):
        last_seq = 0
    return {"key": key, "state": state, "last_seq": last_seq}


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
# list_environments
# ======================================================================


def list_environments(storage: Any) -> dict[str, Any]:
    """List implementation environments with their deployments and open-bug counts.

    Data source: ``storage.list_aspect("implementation")`` summaries, split
    into ``element_type == "environment"`` and ``element_type ==
    "deployment"``. A deployment is grouped under an environment via its
    ``deployed_to`` relationship target (``summary.relationships``);
    deployments with no resolvable target (missing relationship, or a
    target that isn't a known environment) are returned under
    ``deployments_unassigned`` instead.

    ``kind``/``log_channel``/``base_url`` (environment) and
    ``version``/``commit``/``deployed_at``/``build_artifact``/``change_id``
    (deployment) are read from ``summary.attributes`` — methodology-declared,
    type-specific attributes stored flat in frontmatter (see
    ``src/storage/parser.py``). A deployment's output ``status`` field is
    likewise its ``deploy_status`` attribute (deploying/live/failed/
    rolled_back) — NOT the element's own lifecycle status — since the
    methodology attribute is itself named ``deploy_status`` precisely to
    avoid colliding with ``Element``'s core ``status`` field; the output
    key stays ``status`` for API stability.

    ``bugs_open`` per environment counts ``storage.list_aspect("sources")``
    summaries whose id starts with ``SRC-BUG-``, whose status is not
    ``deprecated``, and whose ``attributes["environment"]`` equals the
    environment's id.
    """
    impl_summaries = storage.list_aspect("implementation")
    source_summaries = storage.list_aspect("sources")

    env_summaries = [s for s in impl_summaries if s.element_type == "environment"]
    dep_summaries = [s for s in impl_summaries if s.element_type == "deployment"]

    environments: dict[str, dict[str, Any]] = {}
    for summary in env_summaries:
        attrs = summary.attributes or {}

        bugs_open = sum(
            1
            for src in source_summaries
            if src.id.startswith("SRC-BUG-")
            and src.status != ElementStatus.DEPRECATED
            and (src.attributes or {}).get("environment") == summary.id
        )

        environments[summary.id] = {
            "id": summary.id,
            "title": summary.title,
            "status": summary.status.value,
            "kind": attrs.get("kind"),
            "log_channel": attrs.get("log_channel"),
            "base_url": attrs.get("base_url"),
            "deployments": [],
            "bugs_open": bugs_open,
        }

    deployments_unassigned: list[dict[str, Any]] = []
    for summary in dep_summaries:
        attrs = summary.attributes or {}

        dep_dict = {
            "id": summary.id,
            "title": summary.title,
            "status": attrs.get("deploy_status"),
            "version": attrs.get("version"),
            "commit": attrs.get("commit"),
            "deployed_at": attrs.get("deployed_at"),
            "build_artifact": attrs.get("build_artifact"),
            "change_id": attrs.get("change_id"),
        }

        target = None
        entries = (summary.relationships or {}).get("deployed_to")
        if entries:
            target = entries[0].target

        if target and target in environments:
            environments[target]["deployments"].append(dep_dict)
        else:
            deployments_unassigned.append(dep_dict)

    return {
        "environments": list(environments.values()),
        "deployments_unassigned": deployments_unassigned,
    }


def list_environments_schema() -> dict[str, Any]:
    return {
        "name": "list_environments",
        "description": (
            "[Journal] List implementation environments with their deployments "
            "(grouped via the deployed_to relationship) and an open-bug count "
            "per environment. Deployments with no resolvable target environment "
            "are returned under deployments_unassigned."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
            },
            "required": ["project_path"],
        },
    }
