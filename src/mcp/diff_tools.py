"""Spec-only read-only MCP tools for diffs and change sets (Phase 6.1f).

Adds three tools to the MCP server (wired up in ``src/mcp/server.py``):

  - ``changeset_get``     — :func:`src.diff.changeset.build_changeset` over
    one of the three spec-only scopes (element/run/window). A plugin
    may re-register this same tool name with a version that supports
    additional scopes and code deltas, overriding this one when
    installed — see ``docs/PLUGINS.md``.
  - ``element_at``        — a parsed element plus its raw text, at one
    specific version (by blob hash).
  - ``element_versions``  — the ``element_versions`` projection's entry for
    one element (its version list + current hash).

``code_at`` (Phase 7.4 — reads one file's content from git) is
plugin-owned, along with the rest of the code-diff machinery.

All three are pure reads: they never write to storage or to the journal.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.diff.changeset import VALID_SCOPE_KINDS, build_changeset
from src.journal.projections.element_versions import read_element_versions
from src.storage.content_store import ContentStore
from src.storage.parser import parse_md_text
from src.tracing import implements

_PROJECT_PATH_PROPERTY = {
    "type": "string",
    "description": "Path to spec-editor project (directory with methodology.yaml)",
}


# ======================================================================
# changeset_get
# ======================================================================


@implements("COM-2028", note="the first plugin's ``changeset_builder`` answers")
def changeset_get(
    project_path: str | Path,
    storage: Any,
    *,
    scope_kind: str,
    scope_id: str | None = None,
    since_ts: str | None = None,
    until_ts: str | None = None,
    agent: str | None = None,
    include_content: bool = False,
    include_code: bool = True,
) -> dict[str, Any]:
    """Build and return a :class:`~src.diff.models.ChangeSet` as a plain dict.

    ``scope_kind`` must be one of :data:`~src.diff.changeset.VALID_SCOPE_KINDS`;
    an invalid value or a missing required ``scope_id`` returns
    ``{"error": ...}`` instead of raising. ``include_code`` (Phase 7.4,
    default true) unions in code deltas — see
    :func:`src.diff.changeset.build_changeset`'s docstring for the
    per-scope code-range rule.


    instead, when one is installed.
    """
    from src.hooks import get_plugins

    for plugin in get_plugins():
        builder = plugin.changeset_builder(storage, str(project_path))
        if builder is not None:
            return builder(
                scope_kind=scope_kind,
                scope_id=scope_id,
                since_ts=since_ts,
                until_ts=until_ts,
                agent=agent,
                include_content=include_content,
                include_code=include_code,
            )
    if scope_kind not in VALID_SCOPE_KINDS:
        return {
            "error": (
                f"Unknown scope_kind {scope_kind!r}; expected one of "
                f"{sorted(VALID_SCOPE_KINDS)}"
            )
        }
    try:
        changeset = build_changeset(
            project_path,
            scope_kind,
            scope_id,
            since_ts=since_ts,
            until_ts=until_ts,
            agent=agent,
            include_content=include_content,
            include_code=include_code,
            storage=storage,
        )
    except ValueError as exc:
        return {"error": str(exc)}
    return changeset.model_dump(mode="json")


def changeset_get_schema(scope_kinds: Any = None) -> dict[str, Any]:
    kinds = VALID_SCOPE_KINDS if scope_kinds is None else scope_kinds
    return {
        "name": "changeset_get",
        "description": (
            "[Diff] Build a ChangeSet: first-before/last-after deltas for every "
            "element touched within a scope. scope_kind is one of: element (an "
            "element's full history), run (one run's touched elements), "
            "run_tree (a run + its delegated descendants), change (an IMP: "
            "itself + runs whose brief carried its change_id + elements "
            "derived_from/resolves/tested_by it), gate (= change of the gate's "
            "element id), deployment (= change of the deployment's change_id "
            "attribute), window (since_ts/until_ts, optionally agent — no "
            "scope_id). include_content=false (default) omits the body diff."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "scope_kind": {
                    "type": "string",
                    "description": f"One of: {sorted(kinds)}.",
                },
                "scope_id": {
                    "type": "string",
                    "description": (
                        "Element/run id the scope resolves against. Required "
                        "for every scope_kind except 'window'."
                    ),
                },
                "since_ts": {
                    "type": "string",
                    "description": "ISO-8601 lower bound (inclusive) on version ts.",
                },
                "until_ts": {
                    "type": "string",
                    "description": "ISO-8601 upper bound (inclusive) on version ts.",
                },
                "agent": {
                    "type": "string",
                    "description": "Filter to versions written by this agent key.",
                },
                "include_content": {
                    "type": "boolean",
                    "description": (
                        "Include each delta's body content_diff (default false)."
                    ),
                },
                "include_code": {
                    "type": "boolean",
                    "description": (
                        "Union in code deltas (git-backed; default true). See "
                        "ElementDelta.kind: 'element' vs 'code'."
                    ),
                },
            },
            "required": ["project_path", "scope_kind"],
        },
    }


# ======================================================================
# element_at
# ======================================================================


def element_at(
    project_path: str | Path, storage: Any, *, element_id: str, hash: str
) -> dict[str, Any]:
    """Return the parsed element and raw text for one stored version.

    ``{"element": <Element dict>, "text": <raw .md text>}``, or
    ``{"error": ...}`` if no blob exists for ``hash``.
    """
    blobs = ContentStore(project_path, subdir="blobs")
    text = blobs.get(hash)
    if text is None:
        return {"error": f"No stored version found for hash {hash!r}"}
    assert isinstance(text, str)  # text-mode blob
    schema = getattr(storage, "schema", None)
    element = parse_md_text(text, schema=schema)
    return {"element": element.model_dump(mode="json"), "text": text}


def element_at_schema() -> dict[str, Any]:
    return {
        "name": "element_at",
        "description": (
            "[Diff] Get one stored version of an element by its blob hash: the "
            "parsed element plus its raw markdown text. Hashes come from "
            "element_versions or a ChangeSet's before_hash/after_hash."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element_id": {
                    "type": "string",
                    "description": (
                        "Element id this version belongs to (informational)."
                    ),
                },
                "hash": {
                    "type": "string",
                    "description": (
                        "The blob's sha256 hex digest (before_hash/after_hash)."
                    ),
                },
            },
            "required": ["project_path", "element_id", "hash"],
        },
    }


# ======================================================================
# element_versions
# ======================================================================


def element_versions(project_path: str | Path, *, element_id: str) -> dict[str, Any]:
    """Return the ``element_versions`` projection's entry for one element.

    ``{"element_id", "versions": [...], "current_hash"}``. An element with
    no recorded versions (never written, or journal disabled at write
    time) returns an empty ``versions`` list rather than an error.
    """
    state = read_element_versions(project_path, element_id=element_id)
    entry = state.get("elements", {}).get(element_id)
    if entry is None:
        return {"element_id": element_id, "versions": [], "current_hash": None}
    return {
        "element_id": element_id,
        "versions": entry.get("versions", []),
        "current_hash": entry.get("current_hash"),
    }


@implements("COM-1603")
def check_version_chain_tool(project_path: str | Path, storage: Any) -> dict[str, Any]:
    """One-time read-only check of the version chain (COM-1603)."""
    from src.journal.reader import JournalReader
    from src.storage.version_chain import check_version_chain

    events = [
        {
            "kind": ev.kind,
            "seq": ev.seq,
            "run_id": ev.run_id,
            "payload": dict(ev.payload or {}),
        }
        for ev in JournalReader(Path(project_path)).iter_events(
            kinds=["element/changed"]
        )
    ]
    return check_version_chain(project_path, storage._aspects_path, events)


def check_version_chain_schema() -> dict[str, Any]:
    return {
        "name": "check_version_chain",
        "description": (
            "[Diff] One-time check: list the elements whose file differs from "
            "their last recorded version and the chain breaks grouped by "
            "reason. Read-only; rewrites no file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"project_path": _PROJECT_PATH_PROPERTY},
            "required": ["project_path"],
        },
    }


def element_versions_schema() -> dict[str, Any]:
    return {
        "name": "element_versions",
        "description": (
            "[Diff] List one element's version history: for each version, "
            "seq/ts/run_id/agent/action/before_hash/after_hash, plus the "
            "element's current_hash. Read-only; returns an empty list if the "
            "element has no recorded versions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "element_id": {"type": "string", "description": "Element id."},
            },
            "required": ["project_path", "element_id"],
        },
    }
