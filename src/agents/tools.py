"""Agent tools (function calling): read, write, validation, metrics."""

import contextlib
import contextvars
import inspect
import json
import os
import re
import threading
import weakref
from collections.abc import Callable
from concurrent.futures import Future
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.agents.evidence.ignored_paths import guard_code_index_handler
from src.config.methodology import (
    SOURCE_KINDS,
    AttributeDef,
    Methodology,
    get_aspect,
    get_element_type,
)
from src.config.unknown_fields import reported_unknown_fields
from src.extensions.registry import get_extension, has_extension
from src.journal.context import status_provenance
from src.mcp.metrics import MetricsReport, compute_metrics, summary_revision
from src.mcp.validator import (
    ValidationReport,
    live_children_of_deprecated,
    validate,
)
from src.methodology.estimate import (
    ACCEPTANCE_KEY,
    ESTIMATE_KEY,
    EstimateError,
    is_requirement_change,
    validate_estimate,
)
from src.methodology.module_linkage import MODULES_ASPECT
from src.providers.base import ToolDef
from src.providers.base import make_tool_params as _params
from src.storage.adapter import StorageAdapter
from src.storage.models import (
    DependencyCycleRefusedError,
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementStatus,
    ElementSummary,
    Provenance,
    RelationshipEntry,
    StatusChangeActorMissingError,
)
from src.storage.queries import get_suspect_ids, get_unlinked_ids
from src.storage.relationships import (
    annotate_relationships,
    build_version_map,
    element_has_suspect_relationships,
    refresh_snapshot,
)
from src.tracing import implements, implements_module

implements_module(
    "COM-1951",
    "COM-1514",
    note="open-core analysis tools; a plugin's handler of the same name overrides.; atlas_* tools registered beside the unchanged agent tools.",
)


# ── Auth context ────────────────────────────────────────────────────

# Set by MCP server or other callers to identify the current user.
# Agents set this to their agent ID (e.g. "agent_1").
_tool_caller: contextvars.ContextVar[str] = contextvars.ContextVar(
    "_tool_caller", default=""
)
# Project path context — set by MCP server for auth resolution.
_tool_project_path: contextvars.ContextVar[str] = contextvars.ContextVar(
    "_tool_project_path", default=""
)


def set_tool_caller(caller: str, project_path: str = "") -> None:
    """Set the current tool caller identity for auth checks."""
    _tool_caller.set(caller)
    if project_path:
        _tool_project_path.set(project_path)


SYSTEM_CALLER = "system:host"


@contextlib.contextmanager
# source: SRC-BUG-796
def system_caller(project_path: str | Path):
    """Run internal host writes under the explicit system caller identity.

    Analysis apply, refine, manager remedies and engine writes enter this so
    the fail-closed :func:`_check_auth` sees a caller and a resolved project.
    A caller already set (an external, identified one) is kept.


    """
    if _tool_caller.get(""):
        yield
        return
    caller_token = _tool_caller.set(SYSTEM_CALLER)
    path_token = _tool_project_path.set(str(project_path))
    try:
        yield
    finally:
        _tool_project_path.reset(path_token)
        _tool_caller.reset(caller_token)


def _journal_refused_auth(
    project_path: str, caller: str, resource: str, action: str
) -> None:
    """Journal a refused write with the caller and the call path that made it."""
    if not project_path:
        return
    try:
        import traceback

        from src.journal.models import JournalEvent, now_ts
        from src.journal.store import append_event

        path = [
            f"{f.filename}:{f.lineno}:{f.name}"
            for f in traceback.extract_stack()[-8:-2]
        ]
        append_event(
            project_path,
            JournalEvent(
                seq=1,
                ts=now_ts(),
                kind="auth/refused",
                elements=[resource] if resource not in ("", "new", "*") else [],
                payload={
                    "caller": caller,
                    "action": action,
                    "resource": resource,
                    "path": path,
                },
            ),
        )
    except Exception:
        pass  # journaling must never turn a refusal into a crash


@implements("WID-042")
def get_tool_caller() -> str:
    """The caller identity of the call in flight, or ``""`` when none was set.

    Read by the tool surfaces that have to know *who* is calling rather than
    only whether the call is allowed — the owner-only composed-role switch of
    WID-042, which refuses every caller that is not the owner.


    """
    return _tool_caller.get("")


@implements("COM-1803", "REQ-010")
def _check_auth(storage: Any, resource: str, action: str) -> bool:
    """Check if the current caller can perform an action on a resource.

    Every call requires a caller identity and a resolved project. The
    project's AuthProvider decides whether to grant permission, including
    the noop provider used by single-user setups. Missing context and auth
    backend failures refuse the call.

    Args:
        storage: StorageAdapter (for finding project path)
        resource: Element ID or "*" for global actions
        action: "read", "write", "delete", "admin"



    """
    caller = _tool_caller.get("")
    project_path = _tool_project_path.get("")
    if not project_path:
        # Try to extract from storage
        if hasattr(storage, "_aspects_path"):
            pp = Path(storage._aspects_path).parent
            project_path = str(pp)

    if not caller or not project_path:
        if action in ("write", "delete"):
            _journal_refused_auth(project_path, caller, resource, action)
        return False

    try:
        from src.auth import create_auth_provider

        auth = create_auth_provider(project_path)
        allowed = auth.check(caller, resource, action)
    except Exception:
        return False  # Auth backend failure — refuse (fail-closed)
    if not allowed and action in ("write", "delete"):
        _journal_refused_auth(project_path, caller, resource, action)
    return allowed


# ======================================================================
# Read-only tools
# ======================================================================


def _storage_project_root(storage: StorageAdapter) -> Path | None:
    aspects = getattr(storage, "_aspects_path", None)
    root = Path(aspects).parent if aspects else getattr(storage, "_project_path", None)
    if not root:
        return None
    root_path = Path(root)
    return root_path if root_path.is_dir() else None


def _element_operation_list(
    storage: StorageAdapter,
    element: Any,
    *,
    marker_index: dict[str, list[Any]] | None = None,
) -> list[dict]:
    """COM-2565: the element's operations, each once, with its origin."""
    from src.mcp.operation_list import build_operation_list, code_operation_addresses

    root = _storage_project_root(storage)
    addresses = (
        code_operation_addresses(root, element_id=element.id, marker_index=marker_index)
        if root is not None or marker_index is not None
        else None
    )
    return build_operation_list(element, addresses)


def _element_code_location_anchors(
    storage: StorageAdapter,
    element: Any,
    *,
    marker_index: dict[str, list[Any]] | None = None,
) -> dict[str, Any] | None:
    """COM-2968: resolve symbol and @implements code-location anchors."""
    from src.code_index.bindings import held_index
    from src.storage.code_locations import resolve_code_location_anchor

    root = _storage_project_root(storage)
    if root is None:
        return None
    index = marker_index if marker_index is not None else held_index(root)
    resolution = resolve_code_location_anchor(element, root, marker_index=index)
    if not resolution["resolved"] and not resolution["stale"]:
        return None
    return resolution


@implements(
    "AE-004",
    "FIE-027",
    "FIE-033",
    "WID-063",
    "COM-2565",
    "COM-2968",
    note="suspect state per relationship, joined against; a link whose snapshot hasn't been migrated; has_suspect_relationships badge aggregate.",
)
async def read_element(
    storage: StorageAdapter, element_id: str, deep: bool = False
) -> dict:
    """Read full contents of a specification element by ID.

    If deep=True, also returns the element's children, parent, and
    relationship targets — providing full context in one call.


    """
    try:
        element = storage.read_element(element_id)
        result = element.model_dump()
        root = _storage_project_root(storage)
        marker_index: dict[str, list[Any]] | None = None
        if root is not None:
            from src.code_index.bindings import held_index

            marker_index = held_index(root)
        operations = _element_operation_list(
            storage, element, marker_index=marker_index
        )
        if operations:
            result["attributes"] = {**result["attributes"], "operations": operations}
        anchors = _element_code_location_anchors(
            storage, element, marker_index=marker_index
        )
        if anchors is not None:
            result["code_location_anchors"] = anchors

        # the already-loaded summary cache (no extra element content reads).

        # yet (see `spec-editor migrate`) reads with an explicit
        # has_snapshot=False marker, never suspect, never an error; reading
        # never mutates storage (REQ-010 — backfilling is a one-off,
        # explicit, journaled migration, not an implicit side effect here).

        if element.relationships:
            endpoint_ids = {
                element.id,
                *(
                    entry.target
                    for entries in element.relationships.values()
                    for entry in entries
                ),
            }
            version_map = {
                eid: summary.content_hash
                for eid, summary in storage.get_summaries(endpoint_ids).items()
            }
            result["relationships"] = annotate_relationships(
                element, version_map=version_map
            )
            result["has_suspect_relationships"] = element_has_suspect_relationships(
                result["relationships"]
            )
        else:
            result["has_suspect_relationships"] = False

        if deep:
            # Expand children
            if element.children:
                children_data = []
                for child_id in element.children:
                    try:
                        child = storage.read_element(child_id)
                        children_data.append(
                            child.model_dump(exclude={"children", "relationships"})
                        )
                    except KeyError:
                        children_data.append({"id": child_id, "error": "not found"})
                result["_children"] = children_data

            # Expand relationship targets (one level deep)
            if element.relationships:
                related_data: dict[str, list[dict]] = {}
                for rel_type, entries in element.relationships.items():
                    targets = []
                    for entry in entries:
                        try:
                            target = storage.read_element(entry.target)
                            targets.append(
                                {
                                    "id": target.id,
                                    "title": target.title,
                                    "aspect": target.aspect,
                                    "element_type": target.element_type,
                                }
                            )
                        except KeyError:
                            targets.append({"id": entry.target, "error": "not found"})
                    related_data[rel_type] = targets
                result["_related"] = related_data

            # Expand parent
            if element.parent:
                try:
                    parent = storage.read_element(element.parent)
                    result["_parent"] = {
                        "id": parent.id,
                        "title": parent.title,
                        "aspect": parent.aspect,
                    }
                except KeyError:
                    result["_parent"] = {"id": element.parent, "error": "not found"}

        return result
    except KeyError:
        return {"error": f"Element with ID '{element_id}' not found"}


@implements("COM-1627")
async def list_aspect(
    storage: StorageAdapter, aspect_name: str, offset: int = 0, limit: int = 0
) -> dict:
    """Get a list of all elements of a given aspect (short form).

    Args:
        aspect_name: Aspect name
        offset: Number of results to skip (0 = start)
        limit: Max results to return (0 = all)
    """
    root = getattr(storage, "_project_path", None)
    if aspect_name == "sources" and root is not None:
        from src.storage.orphan_sources import load_orphan_sources

        orphans = load_orphan_sources(root)
        visible = [e for e in storage.list_aspect(aspect_name) if e.id not in orphans]
        total = len(visible)
        elements = visible[offset:][: limit or None]
    else:
        elements = storage.list_aspect(aspect_name, offset=offset, limit=limit)
        total = storage.count_aspect(aspect_name)
    return {
        "aspect": aspect_name,
        "total": total,
        "count": len(elements),
        "elements": [e.model_dump() for e in elements],
    }


# The per-element fields ``list_all_elements`` ships. A whitelist, not a
# blacklist, so a new ``ElementSummary`` field cannot silently re-inflate
# the response: everything a list/board/tree screen lays out (identity,
# lane/status, hierarchy, edges) and nothing else. In particular
# ``attributes`` — whose bodies (acceptance criteria, analysis blocks,
# change requests) are unbounded and made up 45% of a 1.5 MiB response on
# this project — is served on demand by ``element_attributes`` instead,
# and ``content_hash`` is an internal join key no client reads.
_SUMMARY_FIELDS = (
    "aspect",
    "element_type",
    "id",
    "title",
    "status",
    "parent",
    "children",
    "relationships",
    "derived_from",
    "covered_by",
    "tags",
)

# ``fields="tree"``: only what a tree row shows (identity, lane/status,
# hierarchy); the two per-element flags are added as always. Leaves out
# the edges (``relationships`` alone was 45% of the answer on this
# project), ``tags``, ``covered_by`` and ``derived_from``. A key whose
# value is its default (``False``, ``None``, ``[]``, ``""``) is left out.
_TREE_FIELDS = (
    "aspect",
    "element_type",
    "id",
    "title",
    "status",
    "parent",
    "children",
)


@implements(
    "WID-061",
    "REQ-050",
    "REQ-038",
    "AE-003",
    "REQ-214",
    "COM-2128",
    "FIE-027",
    "WID-063",
    "WID-136",
    note="tree pages stay below the 1 MB MCP wire budget.; one read of the model feeds the unlinked flags,; suspect state per relationship, joined against; per-element badge + project-wide suspect count,; the .md file dates, the date columns' fallback; per-element unlinked flag, set regardless of; the tree list leaves out the keys that",
)
async def list_all_elements(
    storage: StorageAdapter,
    offset: int = 0,
    limit: int = 0,
    unlinked_only: bool = False,
    fields: str = "",
) -> dict:
    """Get a list of all project elements (summary fields only).

    Per element: :data:`_SUMMARY_FIELDS` plus ``has_suspect_relationships``
    and ``is_unlinked``. Attributes are NOT included — fetch the ones you
    need through ``element_attributes`` (or ``read_element`` for a single
    element), so the size of this response tracks the element *count*
    rather than the total size of every attribute body in the project.







    Args:
        offset: Number of results to skip (0 = start)
        limit: Max results to return (0 = all)
        unlinked_only: If True, only return elements with no incoming or
            outgoing relationships
        fields: ``"tree"`` for :data:`_TREE_FIELDS` plus the two flags
            only; anything else (default) for the full summary
    """
    # Refresh index to pick up disk changes from external tools (reengineer CLI etc.)
    # — cheap fingerprint check, only rebuilds when the aspects tree actually changed.
    storage.refresh_if_changed()

    # the suspect flags and the paths; no per-element bridge call.
    summaries = storage.list_all()
    unlinked_ids = get_unlinked_ids(storage, summaries)
    unlinked_id_set = set(unlinked_ids)
    unlinked_count = len(unlinked_ids)

    if unlinked_only:
        elements = [e for e in summaries if e.id in unlinked_id_set]
        total = len(elements)
        if offset:
            elements = elements[offset:]
        if limit:
            elements = elements[:limit]
    else:
        elements = summaries[offset:] if offset else summaries
        if limit:
            elements = elements[:limit]
        total = len(summaries)

    # the summary cache already loaded above (no extra element content reads).

    # computed over the full project regardless of the offset/limit/
    # unlinked_only slice returned in "elements" (mirrors unlinked_count).
    tree_only = fields == "tree"
    wanted = _TREE_FIELDS if tree_only else _SUMMARY_FIELDS
    version_map = None if tree_only else {s.id: s.content_hash for s in summaries}
    suspect_ids = set(get_suspect_ids(storage, summaries))
    paths = {} if tree_only else storage.get_element_paths()
    element_dicts: list[dict[str, Any]] = []
    page_bytes = 0
    next_offset = None
    for e in elements:
        full = e.model_dump()
        d = {k: full[k] for k in wanted if k in full}
        if e.relationships and version_map is not None:
            d["relationships"] = annotate_relationships(e, version_map=version_map)
        d["has_suspect_relationships"] = e.id in suspect_ids
        if not tree_only:
            # when the journal holds no timestamp for the element.
            try:
                st = os.stat(paths.get(e.id) or "")
                d["file_created"] = datetime.fromtimestamp(
                    getattr(st, "st_birthtime", st.st_ctime), tz=UTC
                ).isoformat()
                d["file_modified"] = datetime.fromtimestamp(
                    st.st_mtime, tz=UTC
                ).isoformat()
            except OSError:
                pass

        # the unlinked_only param (like has_suspect_relationships above) and
        # free: unlinked_id_set is already computed for unlinked_count. It
        # lets the web UI's "No links" filter and the Orphan Elements
        # report read off the page load's single list_all_elements response
        # instead of each issuing a second, unlinked_only call.
        d["is_unlinked"] = e.id in unlinked_id_set
        if tree_only:
            # hold their default (false flag, no parent, no children; 22% of
            # it on this project); the web UI's fetchElementTree restores them.
            d = {k: v for k, v in d.items() if v not in (False, None, [], "")}
            row_bytes = len(json.dumps(d, ensure_ascii=True)) + 2
            if page_bytes + row_bytes > 400_000:
                if not element_dicts:
                    return {"error": f"Tree row {e.id} exceeds the response budget"}
                next_offset = offset + len(element_dicts)
                break
            page_bytes += row_bytes
        element_dicts.append(d)

    return {
        "total": total,
        "unlinked_count": unlinked_count,
        "suspect_count": len(suspect_ids),
        "elements": element_dicts,
        **({"next_offset": next_offset} if next_offset is not None else {}),
    }


@implements(
    "REQ-050", "COM-1520", note="derived record id alongside each relationship record"
)
async def element_attributes(
    storage: StorageAdapter,
    element_ids: list[str] | None = None,
) -> dict:
    """Attributes of the named elements — the half ``list_all_elements`` drops.

    ``element_ids`` is required in spirit: omitting it returns every
    element's attributes, which is exactly the payload ``list_all_elements``
    stopped shipping, so ask for the ids a screen actually needs.

    Returns ``{"attributes": {<id>: {...}}, "count": n, "missing": [...]}``;
    an unknown id lands in ``missing`` rather than raising. Read straight
    off the summary cache — no element content is re-read.



    Args:
        element_ids: Element ids to fetch attributes for (omit for all)
    """
    storage.refresh_if_changed()
    summaries = {e.id: e for e in storage.list_all()}
    by_id = {eid: (e.attributes or {}) for eid, e in summaries.items()}

    if element_ids is None:
        selected = by_id
        missing: list[str] = []
    else:
        selected = {eid: by_id[eid] for eid in element_ids if eid in by_id}
        missing = [eid for eid in element_ids if eid not in by_id]

    from src.storage.filesystem import relationship_record_ids

    relationships = {}
    for eid in selected:
        ids = relationship_record_ids(summaries[eid])
        relationships[eid] = {
            rel_type: [
                {"id": rid, "role": entry.role, "target": entry.target}
                for entry, rid in zip(
                    summaries[eid].relationships[rel_type], rids, strict=True
                )
            ]
            for rel_type, rids in ids.items()
        }
    return {
        "attributes": selected,
        "relationships": relationships,
        "count": len(selected),
        "missing": missing,
    }


async def search_elements(
    storage: StorageAdapter, query: str, offset: int = 0, limit: int = 0
) -> dict:
    """Full-text search across elements by ID, title, and content.

    Args:
        query: Search string
        offset: Number of results to skip (0 = start)
        limit: Max results to return (0 = all)
    """
    all_results = storage.search(query)
    found = len(all_results)
    if offset or limit:
        if offset:
            sliced = all_results[offset:]
        else:
            sliced = all_results
        if limit:
            sliced = sliced[:limit]
        elements = [r.model_dump() for r in sliced]
    else:
        elements = [r.model_dump() for r in all_results]
    return {
        "query": query,
        "found": found,
        "elements": elements,
    }


@implements("FIE-027", note="suspect state per relationship, joined against")
async def find_related(storage: StorageAdapter, element_id: str) -> dict:
    """Find all elements related to the specified one.


    the summary cache already loaded by storage.find_related() (no extra
    element content reads).
    """
    related = storage.find_related(element_id)
    version_map = build_version_map(storage)
    related_dicts = []
    for r in related:
        d = r.model_dump()
        if r.relationships:
            d["relationships"] = annotate_relationships(r, version_map=version_map)
        d["has_suspect_relationships"] = element_has_suspect_relationships(
            d["relationships"] if r.relationships else {}
        )
        related_dicts.append(d)
    return {
        "element_id": element_id,
        "related_count": len(related),
        "related": related_dicts,
    }


@implements("WID-062")
async def get_lineage(storage: StorageAdapter, element_id: str) -> dict:
    """Full ancestor/descendant lineage of an element (WID-062)."""
    from src.storage.lineage import build_lineage

    try:
        return build_lineage(
            storage, element_id, project_path=_tool_project_path.get("") or None
        )
    except KeyError:
        return {"error": f"Element with ID '{element_id}' not found"}


@implements("AE-005", "COM-1104")
async def get_methodology_tool(methodology: Methodology) -> dict:
    """Get the description of the current methodology."""
    return {
        "name": methodology.name,
        "version": methodology.version,
        "description": methodology.description,
        "aspects": [
            {
                "name": a.name,
                "title": a.title,
                "default_diagram": a.default_diagram,
                "element_types": [
                    {
                        "name": et.name,
                        "title": et.title,
                        # Declared parent + attributes (methodology is the
                        # single source of truth): the web editing form
                        # builds its fields from these.
                        "parent": et.parent,
                        "attributes": [
                            {"name": attr.name, "type": attr.type, "title": attr.title}
                            for attr in (et.attributes or [])
                        ],
                    }
                    for et in a.element_types
                ],
                "relationship_types": [
                    {
                        "name": rt.name,
                        "title": rt.title,
                        "source_aspects": rt.source_aspects,
                        "target_aspects": rt.target_aspects,
                        "cardinality": rt.cardinality,
                    }
                    for rt in a.relationship_types
                ],
                **(
                    {
                        "visual": a.visual.model_dump(
                            exclude_none=True, exclude_defaults=True
                        )
                    }
                    if a.visual
                    else {}
                ),
            }
            for a in methodology.aspects
        ],
        "roles": [
            {
                "name": r.name,
                "title": r.title,
                "skills": list(r.skills or []),
                "aspects": list(r.aspects or []),
                "analysis": bool(getattr(r, "analysis", False)),
            }
            for r in (getattr(methodology, "roles", None) or [])
        ],
    }


@implements("COM-1456", "WID-058", "CON-020")
async def run_validate_tool(
    storage: StorageAdapter,
    methodology: Methodology,
    request_id: str | None = None,
    acknowledge_failed: bool = False,
) -> dict:
    """Single-flight explicit validation; a call joins the active durable run.

    Waits at most the configured duration, then returns the run id and state
    ``running``; the run continues. Disconnecting never interrupts fixes.
    ``acknowledge_failed`` releases a held failed run and starts one new run.






    """
    import asyncio
    import uuid

    from src.mcp.validation_requests import ValidationRequests, wait_seconds

    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return await _perform_validation(storage, methodology)
    requests = ValidationRequests(project_path)
    context = contextvars.copy_context()
    run_id = requests.start(
        request_id if request_id is not None else uuid.uuid4().hex,
        lambda: context.run(asyncio.run, _perform_validation(storage, methodology)),
        acknowledge_failed=acknowledge_failed,
    )
    try:
        result = await requests.wait(run_id, timeout=wait_seconds())
    except TimeoutError:
        return {"run_id": run_id, "state": "running"}
    result["unknown_fields"] = {
        file: tuple(fields) for file, fields in result["unknown_fields"].items()
    }
    return result


@implements(
    "COM-462",
    "AE-008",
    "MOD-005.reported_unknown_fields",
    "COM-2447",
    note="rebuild from model files and rerun once.",
)
async def _perform_validation(
    storage: StorageAdapter, methodology: Methodology
) -> dict:
    """Run MCP validation.

    Also reports draft sources without an analysis task for longer than
    ``SPEC_EDITOR_DRAFT_ANALYSIS_MINUTES`` (default 30), from the queue
    state at call time; the UI shows the warning from this result.





    """
    import os
    import time

    started = time.monotonic()
    phases = {}
    phase = "queue_lookup"
    phase_started = started
    project_path = getattr(storage, "_project_path", None)
    try:
        queued: set[str] | None = None
        if project_path is not None:
            from src.mcp.validation_requests import ValidationNotStartedError

            try:
                found = get_extension("delivery").analysis_queued_sources(project_path)
                if inspect.isawaitable(found):
                    found = await found
                queued = found
            except Exception as exc:
                raise ValidationNotStartedError(str(exc)) from exc
        phases["queue_lookup_ms"] = round((time.monotonic() - phase_started) * 1000, 1)
        phase, phase_started = "validation", time.monotonic()

        def _validate() -> ValidationReport:
            return validate(
                storage,
                methodology,
                fix=True,
                analysis_queued=queued,
                draft_threshold_minutes=float(
                    os.environ.get("SPEC_EDITOR_DRAFT_ANALYSIS_MINUTES", "30")
                ),
            )

        report: ValidationReport = _validate()
        phases["validation_ms"] = round((time.monotonic() - phase_started) * 1000, 1)
        phase, phase_started = "refine", time.monotonic()
        if project_path is not None:
            queued_refines = get_extension("delivery").queue_acceptance_refines(
                report, storage, project_path
            )
            if inspect.isawaitable(queued_refines):
                await queued_refines
        result = report.model_dump()
        # Config fields the loaders skipped (MOD-005.reported_unknown_fields).
        result["unknown_fields"] = reported_unknown_fields()
        return result
    finally:
        # Keep backend cost separate from the bounded HTTP/UI wait, including
        # preparation and mutation failures that never produce a report.
        phases[f"{phase}_ms"] = round((time.monotonic() - phase_started) * 1000, 1)
        phases["total_ms"] = round((time.monotonic() - started) * 1000, 1)
        from src.config import get_logger

        log = get_logger(__name__)
        (log.warning if phases["total_ms"] > 200 else log.info)(
            "validation_backend_timing",
            project_path=str(project_path),
            phase=phase,
            **phases,
        )


#: (resolved project, host) -> (fingerprint, built at, report)
_METRICS_MEMO: dict[tuple[str, str], tuple[object, float, MetricsReport]] = {}
#: (resolved project, host) -> (report instance, dumped dict)
_METRICS_DUMP_MEMO: dict[tuple[str, str], tuple[MetricsReport, dict]] = {}
#: resolved project -> (weakref(storage), summary_generation, model_hash)
_METRICS_MODEL_HASH_MEMO: dict[str, tuple[Any, tuple[int, int, int, int], int]] = {}
_ORIG_FS_LIST_ALL: Any = None
_ORIG_SEQ_CACHED_EVENTS: Any = None
#: Moving runtime windows are refreshed at this interval even without new events.
_METRICS_MAX_AGE_S = 5.0
#: How long a call after a change waits for the refreshed report before
#: answering from the held one (the REQ-099 budget is 2 s per call).
_METRICS_WAIT_S = 0.15
#: (resolved project, host) -> the refresh of that report running off the request path.
_METRICS_REFRESH: dict[tuple[str, str], Future] = {}
_METRICS_REFRESH_STATIC: dict[tuple[str, str], object] = {}
_METRICS_REFRESH_LOCK = threading.Lock()


@implements("REQ-409", "REQ-409.hold_screen_load_budget", silent=True)
def _model_summary_hash(storage: StorageAdapter, resolved_project: str) -> int:
    """Hash of all element summaries, reused O(1) while FilesystemStorage's held index is unchanged."""
    global _ORIG_FS_LIST_ALL
    from src.storage.filesystem import FilesystemStorage

    if _ORIG_FS_LIST_ALL is None:
        _ORIG_FS_LIST_ALL = FilesystemStorage.list_all
    if (
        isinstance(storage, FilesystemStorage)
        and "list_all" not in storage.__dict__
        and FilesystemStorage.list_all is _ORIG_FS_LIST_ALL
    ):
        gen = storage.summary_generation()
        cached = _METRICS_MODEL_HASH_MEMO.get(resolved_project)
        if cached is not None and cached[0]() is storage and cached[1] == gen:
            return cached[2]
        digest = hash(
            tuple(sorted((s.id, summary_revision(s)) for s in storage.list_all()))
        )
        _METRICS_MODEL_HASH_MEMO[resolved_project] = (weakref.ref(storage), gen, digest)
        return digest
    return hash(tuple(sorted((s.id, summary_revision(s)) for s in storage.list_all())))


def _runtime_db_revision(
    project_path: str | Path,
) -> tuple[tuple[int, int] | None, ...]:
    """``(mtime_ns, size)`` of ``op_events.db`` and its ``-wal`` companion."""
    from src.journal.store import op_db_path

    runtime_path = op_db_path(project_path)
    runtime_revision: list[tuple[int, int] | None] = []
    for path in (runtime_path, Path(str(runtime_path) + "-wal")):
        try:
            stat = path.stat()
            runtime_revision.append((stat.st_mtime_ns, stat.st_size))
        except OSError:
            runtime_revision.append(None)
    return tuple(runtime_revision)


@implements("COM-2237", "REQ-409", silent=True)
def _refresh_metrics(
    storage: StorageAdapter, host: str | None, key: tuple[str, str], fingerprint: object
) -> Future:
    """The one running refresh of the held report ``key``, started if none runs.

    The refresh stores its report in ``_METRICS_MEMO`` when it finishes, even
    when no caller waits for it any more.


    """
    import time

    static_fp = (
        fingerprint[:3]
        if isinstance(fingerprint, tuple) and len(fingerprint) == 4
        else fingerprint
    )
    project_path = getattr(storage, "_project_path", None)
    with _METRICS_REFRESH_LOCK:
        running = _METRICS_REFRESH.get(key)
        if (
            running is not None
            and not running.done()
            and _METRICS_REFRESH_STATIC.get(key) == static_fp
        ):
            return running
        future: Future = Future()
        _METRICS_REFRESH[key] = future
        _METRICS_REFRESH_STATIC[key] = static_fp

    def _run() -> None:
        try:
            report = compute_metrics(storage, host=host)
            dumped = report.model_dump()
        except BaseException as exc:  # handed to the waiting caller
            future.set_exception(exc)
            return
        stored_fp = (
            (*fingerprint[:3], _runtime_db_revision(project_path))
            if project_path is not None
            and isinstance(fingerprint, tuple)
            and len(fingerprint) == 4
            else fingerprint
        )
        with _METRICS_REFRESH_LOCK:
            if _METRICS_REFRESH.get(key) is future:
                _METRICS_MEMO[key] = (stored_fp, time.monotonic(), report)
                _METRICS_DUMP_MEMO[key] = (report, dumped)
        future.set_result(report)

    threading.Thread(target=_run, name="run-metrics-refresh", daemon=True).start()
    return future


@implements(
    "REQ-048",
    "REQ-099",
    "REQ-409",
    "REQ-409.hold_screen_load_budget",
    "COM-2237",
    "MOD-005.update_metrics_incrementally",
    silent=True,
)
def _memoized_metrics(storage: StorageAdapter, host: str | None) -> MetricsReport:
    """The metrics report, shared by every aspect's dashboard read.

    Reused while no element, operation store or verify / code-change / deploy
    journal event changed. Moving runtime windows expire after
    ``_METRICS_MAX_AGE_S``. The journal's global seq is no key here: every
    tool call journals itself.

    After an element change ``compute_metrics`` re-reads only the changed
    elements (held per-element contributions). The recompute runs off the
    request path: a call after a model or verify/code/deploy change waits for it
    at most ``_METRICS_WAIT_S`` and otherwise answers from the held report,
    which the refresh then replaces; a call with only ``op_events.db-wal`` churn
    or moving-window expiry starts a background refresh and answers from the
    held report at once without waiting. Only with nothing held is the report
    computed in the call.

    """
    global _ORIG_SEQ_CACHED_EVENTS
    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return compute_metrics(storage, host=host)
    import time

    from src.journal import seq_cache
    from src.mcp.journal_tools import _VERIFY_KINDS
    from src.mcp.metrics import CODE_CHANGED_KIND, HOST_DEPLOYED_KIND

    if _ORIG_SEQ_CACHED_EVENTS is None:
        _ORIG_SEQ_CACHED_EVENTS = seq_cache.cached_events
    resolved_project = seq_cache._resolved(project_path)
    kinds = (*_VERIFY_KINDS, CODE_CHANGED_KIND, HOST_DEPLOYED_KIND)
    if seq_cache.cached_events is _ORIG_SEQ_CACHED_EVENTS:
        last_event_seq, event_count = seq_cache.cached_events_stamp(project_path, kinds)
    else:
        events = seq_cache.cached_events(project_path, kinds)
        last_event_seq = events[-1].seq if events else 0
        event_count = len(events)
    fingerprint = (
        _model_summary_hash(storage, resolved_project),
        last_event_seq,
        event_count,
        _runtime_db_revision(project_path),
    )
    key = (resolved_project, host or "")
    hit = _METRICS_MEMO.get(key)
    if hit is None:
        return _refresh_metrics(storage, host, key, fingerprint).result()
    if hit[0] == fingerprint and (
        not hit[2].runtime_values or time.monotonic() - hit[1] < _METRICS_MAX_AGE_S
    ):
        return hit[2]
    static_changed = not (
        isinstance(hit[0], tuple) and len(hit[0]) == 4 and hit[0][:3] == fingerprint[:3]
    )
    refresh = _refresh_metrics(storage, host, key, fingerprint)
    if not static_changed:
        if refresh.done() and refresh.exception() is None:
            return refresh.result()
        return hit[2]
    try:
        return refresh.result(timeout=_METRICS_WAIT_S)
    except TimeoutError:
        return hit[2]


@implements("AE-006", "CON-032", "CON-059", "REQ-409")
async def run_metrics_tool(
    storage: StorageAdapter, host: str | None = None, aspect: str | None = None
) -> dict:
    """Compute specification connectivity metrics (run figures for ``host``).

    With ``aspect`` the read is scoped to that aspect's dashboard figures
    (``*`` for the whole model): one aggregate call per aspect.




    """
    report = _memoized_metrics(storage, host)
    if aspect is None:
        project_path = getattr(storage, "_project_path", None)
        if project_path is None:
            return report.model_dump()
        from src.journal import seq_cache

        dump_key = (seq_cache._resolved(project_path), host or "")
        cached_dump = _METRICS_DUMP_MEMO.get(dump_key)
        if cached_dump is not None and cached_dump[0] is report:
            return dict(cached_dump[1])
        dumped = report.model_dump()
        _METRICS_DUMP_MEMO[dump_key] = (report, dumped)
        return dict(dumped)
    if aspect == "*":
        row = report.all_aspects
    else:
        row = next(
            (c for c in report.coverage_by_aspect if c.aspect_id == aspect), None
        )
    if row is None:
        return {"error": f"unknown aspect '{aspect}'"}
    return {"host": report.host, **row.model_dump()}


#: (resolved project, aspect) -> (model + code fingerprint, scan result).
_COVERAGE_MEMO: dict[tuple[str, str], tuple[object, dict]] = {}
#: (resolved project, aspect) -> (fingerprint, the one scan running for it).
_COVERAGE_RUNNING: dict[tuple[str, str], tuple[object, Future]] = {}
_COVERAGE_LOCK = threading.Lock()


@implements("COM-648", "REQ-454", "REQ-104", "MOD-005.coverage")
async def coverage_divergence_tool(
    storage: StorageAdapter, aspect: str | None = None
) -> dict:
    """The four model/code divergence sections of ``spec-editor coverage``.

    Same data as the CLI report, so the Traceability Matrix Report in the UI
    shows identical numbers.


    Computed only for the requested ``aspect`` and memoized per aspect by the
    model and code revision, never by journal seq age; concurrent callers share
    one scan, which runs off the caller's thread. The result is shared: read-only.





    """
    import asyncio

    from src.journal.seq_cache import cached_events
    from src.mcp.metrics import CODE_CHANGED_KIND

    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return {"error": "storage has no project path"}

    def _build() -> dict:
        sections = get_extension("delivery").coverage_divergence(
            storage, project_path, aspect
        )
        if sections is None:
            return {
                "error": "model/code divergence is provided by the delivery plugin, which is not installed"
            }
        sections["implements_share"] = {
            d: list(v) for d, v in sections["implements_share"].items()
        }
        return sections

    # The key is the model (element hashes) and the code (last code/changed
    # event); appended journal events of other kinds do not invalidate it.
    code_events = cached_events(project_path, (CODE_CHANGED_KIND,))
    fingerprint = (
        hash(tuple(sorted((s.id, s.content_hash) for s in storage.list_all()))),
        code_events[-1].seq if code_events else 0,
    )
    key = (str(Path(project_path).resolve()), aspect or "*")
    with _COVERAGE_LOCK:
        hit = _COVERAGE_MEMO.get(key)
        if hit is not None and hit[0] == fingerprint:
            return hit[1]
        running = _COVERAGE_RUNNING.get(key)
        if running is None or running[0] != fingerprint:
            future: Future = Future()
            running = _COVERAGE_RUNNING[key] = (fingerprint, future)

            def _run(
                future: Future = future, fingerprint: object = fingerprint
            ) -> None:
                try:
                    value = _build()
                except BaseException as exc:
                    with _COVERAGE_LOCK:
                        if _COVERAGE_RUNNING.get(key, (None, None))[1] is future:
                            del _COVERAGE_RUNNING[key]
                    future.set_exception(exc)
                    return
                with _COVERAGE_LOCK:
                    _COVERAGE_MEMO[key] = (fingerprint, value)
                    if _COVERAGE_RUNNING.get(key, (None, None))[1] is future:
                        del _COVERAGE_RUNNING[key]
                future.set_result(value)

            # off the caller's thread, so the engine sweep does not wait for the scan
            threading.Thread(
                target=_run, name="coverage-divergence", daemon=True
            ).start()
    return await asyncio.wrap_future(running[1])


@implements("COM-1033", "MOD-005.code_bindings")
async def code_bindings_tool(storage: StorageAdapter, element_id: str) -> dict:
    """An element's ``@implements`` bindings from the coverage index.

    With the delivery plugin, reads the one held index that the
    ``coverage_divergence`` scan fills (refreshed on ``code/changed``). Without
    it, the open-core marker scanner builds the index. A MOD-* element
    aggregates its children's bindings with counts.



    """
    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return {"error": "storage has no project path"}
    element = storage.read_element(element_id)
    if element is None:
        return {"error": f"element '{element_id}' not found"}
    known = {s.id for s in storage.list_all()}
    children = (
        list(getattr(element, "children", None) or [])
        if element_id.startswith("MOD-")
        else None
    )
    delivery = get_extension("delivery")
    if not has_extension("delivery"):
        from src.code_index.bindings import element_bindings, held_index

        return element_bindings(element_id, held_index(project_path), known, children)
    state = delivery.code_bindings_index(project_path)
    return {
        **delivery.element_bindings(
            element_id, state.index, known, state.last_change, children, state.roots
        ),
        "revision": state.revision,
    }


@implements("REQ-394")
async def code_bindings_batch_tool(storage: StorageAdapter, element_ids: list) -> dict:
    """``code_bindings`` for many elements in one call: ``{by_element: {id: answer}}``."""
    return {
        "by_element": {
            str(i): await code_bindings_tool(storage, str(i)) for i in element_ids
        }
    }


def _build_provider_from_block(
    block: dict[str, Any],
    project_path: str = "",
):
    """Build an LLM provider from a ``{provider, model, ...}`` config dict."""
    from src.config.settings import AgentConfig, create_provider

    return create_provider(
        AgentConfig(
            provider=str(block["provider"]),
            model=str(block["model"]),
            temperature=float(block.get("temperature", 0.7)),
            max_tokens=int(block.get("max_tokens", 4096)),
        ),
        project_path=project_path,
    )


@implements("COM-2730", note="the account of init / account setup, never")
def _get_provider_for_project(project_path: str = ""):
    """Create an LLM provider for a project.

    Precedence:
      1. local.yaml's ``agents:`` block (or legacy top-level ``agent_1:``) —
         via :meth:`AgentsConfig.from_yaml`.
      2. local.yaml's top-level ``llm: {provider, model, temperature?,
         max_tokens?}`` block — the documented default route (see
         ``local.example.yaml``) — honored only when (1) has no explicit
         ``agent_1`` config of its own, so an explicit ``agents:`` block
         always wins.
      3. The ``llm.models`` account record of ``init`` / ``account setup``,
         unless ``SPEC_EDITOR__AGENT_1__PROVIDER`` is set (COM-2730).
      4. Env vars (``SPEC_EDITOR__AGENT_1__*``) / hardcoded gpt-4o default.
    """
    import os
    from pathlib import Path

    from src.config.settings import AgentConfig, AgentsConfig, create_provider

    if project_path:
        local_yaml = Path(project_path) / "local.yaml"
        if local_yaml.exists():
            from src.config.layered_settings import read_project_settings

            raw: dict = read_project_settings(project_path)

            agents_data = raw.get("agents", raw)
            has_agent_1 = isinstance(agents_data, dict) and isinstance(
                agents_data.get("agent_1"), dict
            )
            if has_agent_1:
                try:
                    agents_config = AgentsConfig.from_yaml(local_yaml)
                    return create_provider(
                        agents_config.agent_1, project_path=project_path
                    )
                except Exception:
                    pass

            # No explicit agents.agent_1 config — honor the documented
            # default route (top-level llm:) before falling any further.
            llm_block = raw.get("llm")
            if (
                isinstance(llm_block, dict)
                and llm_block.get("provider")
                and llm_block.get("model")
            ):
                try:
                    return create_provider(
                        AgentConfig(
                            provider=str(llm_block["provider"]),
                            model=str(llm_block["model"]),
                            temperature=float(llm_block.get("temperature", 0.7)),
                            max_tokens=int(llm_block.get("max_tokens", 4096)),
                        ),
                        project_path=project_path,
                    )
                except Exception:
                    pass

            # the default provider below.
            from src.providers.provider_setup import configured_account_record

            record = configured_account_record(project_path)
            if record and not os.environ.get("SPEC_EDITOR__AGENT_1__PROVIDER"):
                return create_provider(
                    AgentConfig(
                        provider="claude-code",
                        model=str(record.get("model") or "opus"),
                    ),
                    project_path=project_path,
                )

    # Fall back to env vars
    agents_config = AgentsConfig(
        agent_1=AgentConfig(
            provider=os.environ.get("SPEC_EDITOR__AGENT_1__PROVIDER", "openai"),
            model=os.environ.get("SPEC_EDITOR__AGENT_1__MODEL", "gpt-4o"),
            temperature=float(
                os.environ.get("SPEC_EDITOR__AGENT_1__TEMPERATURE", "0.7")
            ),
            max_tokens=int(os.environ.get("SPEC_EDITOR__AGENT_1__MAX_TOKENS", "4096")),
        ),
    )
    return create_provider(agents_config.agent_1, project_path=project_path or None)


@implements("COM-1626")
async def capture_requirement_tool(
    storage: StorageAdapter,
    text: str,
    title: str = "",
    project_path: str = "",
    project_key: str | None = None,
    workspace_path: str | None = None,
) -> dict:
    """Capture a requirement from user input, with full preprocessing pipeline.

    A chat of another workspace writes no source here (``skipped`` /
    ``foreign_project``); when the chat's project is unknown on an installation
    with several projects the capture asks (``needs_project``) instead of
    writing (COM-1626).



    Pipeline:
      1. Spam filter (RequirementClassifier)
      2. Fact extraction (FactExtractor → title, description, aspect, priority)
      3. Dedup check (DiffEngine)
      4. Create SRC element with extracted data
    """
    from src.ingestion.analyzer import DiffEngine
    from src.ingestion.preprocessor import (
        ExtractedFact,
        FactExtractor,
        RequirementClassifier,
    )
    from src.providers.base import Message, MessageRole
    from src.storage.models import Element, ElementStatus

    refusal = _guard_write_identity(storage, project_key, workspace_path)
    if refusal is not None:
        unknown = not project_key and not workspace_path
        return {
            "status": "needs_project" if unknown else "skipped",
            "reason": "project_unknown" if unknown else "foreign_project",
            "message": refusal["message"],
        }

    # ── Resolve project path ──
    pp = project_path or str(getattr(storage, "_project_path", ""))

    # ── Phase 1: Spam filter (async — avoid nested asyncio.run) ──
    provider = None
    classification = None
    try:
        provider = _get_provider_for_project(pp)
        from src.ingestion.preprocessor import _CLASSIFY_PROMPT

        messages = [
            Message(
                role=MessageRole.SYSTEM, content="You are a requirements analyser."
            ),
            Message(role=MessageRole.USER, content=_CLASSIFY_PROMPT.format(text=text)),
        ]
        from src.llm.gateway import gateway_complete

        response = await gateway_complete(
            "ingestion", messages, project_path=pp or None, provider=provider
        )
        classification = RequirementClassifier._parse_response(response.content or "")
    except Exception:
        classification = None  # LLM unavailable → assume it's a requirement

    if classification is not None and not classification.is_requirement:
        return {
            "status": "skipped",
            "reason": "spam",
            "detail": classification.reasoning[:200],
        }

    # ── Phase 2: Fact extraction (async) ──
    try:
        from src.ingestion.preprocessor import _EXTRACT_PROMPT

        messages = [
            Message(
                role=MessageRole.SYSTEM, content="You are a requirements extractor."
            ),
            Message(role=MessageRole.USER, content=_EXTRACT_PROMPT.format(text=text)),
        ]
        from src.llm.gateway import gateway_complete

        response = await gateway_complete(
            "ingestion", messages, project_path=pp or None, provider=provider
        )
        fact = FactExtractor._parse_response(response.content or "", source_text=text)
    except Exception:
        fact = ExtractedFact(
            title=title or text[:80].replace("\n", " ").strip(),
            description=text,
            aspect="modules",
            priority="medium",
        )

    # ── Phase 3: Dedup check ──
    try:
        diff_engine = DiffEngine(storage)
        diff = diff_engine.analyze(fact.title, fact.description)
    except Exception:
        diff = None

    if diff is not None and diff.is_duplicate:
        return {
            "status": "skipped",
            "reason": "duplicate",
            "matched_id": diff.matched_id,
            "matched_title": diff.matched_title,
        }

    # ── Phase 4: Create SRC element (storage assigns the id — COM-446) ──
    short_title = fact.title or title or text[:80].replace("\n", " ").strip()

    element = Element(
        id="",
        aspect="sources",
        element_type="source",
        title=short_title,
        content=fact.description or text,
        status=ElementStatus.DRAFT,
        tags=["copilot-chat", "auto-captured"],
    )
    storage.write_element(
        element, id_prefix="SRC", **status_provenance("agent:copilot")
    )
    el_id = element.id
    return {
        "status": "ok",
        "element_id": el_id,
        "title": short_title,
        "aspect": fact.aspect,
        "priority": fact.priority,
        "message": f"Requirement captured as {el_id}",
    }


# ======================================================================
# Write tools (Agent 1 and Agent 2 only)
# ======================================================================


async def _check_parent_cycle(
    storage: StorageAdapter, new_element_id: str, proposed_parent_id: str
) -> bool:
    """Check if setting parent=proposed_parent_id for new_element_id creates a cycle.

    Walks up the parent chain from proposed_parent_id and returns True
    if new_element_id appears in the ancestor chain (i.e., cycle detected).

    This is O(depth) — walks at most the depth of the tree.
    """
    visited: set[str] = set()
    current_id: str | None = proposed_parent_id

    while current_id and current_id not in visited:
        if current_id == new_element_id:
            return True  # CYCLE: new element would be its own ancestor
        visited.add(current_id)
        try:
            current_el = storage.read_element(current_id)
            current_id = current_el.parent or None
        except Exception:
            break  # element not found — stop walking

    return False


@implements("DSC-015")
def _type_id_prefix(storage: StorageAdapter, aspect: str, element_type: str) -> str:
    """The id prefix for a new element of ``element_type``.

    The prefix the project's existing elements of that type already carry
    wins (e.g. detailed_scenario -> DSC), so a new element continues their
    numbering; a type with no elements yet falls back to the initials of
    its name (high_level_scenario -> HLS) or its first three letters
    (module -> MOD).


    """
    counts: dict[str, int] = {}
    try:
        for s in storage.list_aspect(aspect):
            pfx, _, num = s.id.rpartition("-")
            if s.element_type == element_type and pfx and num.isdigit():
                counts[pfx] = counts.get(pfx, 0) + 1
    except Exception:
        counts = {}
    if counts:
        return max(counts, key=lambda p: counts[p])
    words = element_type.replace("_", " ").replace("-", " ").split()
    pfx = "".join(w[0] for w in words).upper()
    if len(pfx) < 2:
        pfx = element_type[:3].upper()
    return pfx


def _module_ids(storage: StorageAdapter) -> set[str]:
    """The ids of the project's Modules aspect — what ``estimate.modules`` is
    allowed to name (FIE-024).

    A module created earlier in the same AnalysisDoc is already stored by the
    time the requirement that points at it is applied, so a document that
    extends the decomposition and binds a requirement to the new module passes.
    """
    return {e.id for e in storage.list_all() if e.aspect == MODULES_ASPECT}


def _coerce_attribute_value(value: Any, type_: str) -> tuple[Any, str | None]:
    """Coerce/validate a single attribute value against its declared type.

    Returns ``(coerced_value, None)`` on success, or ``(None, error_message)``
    on a type mismatch that can't be coerced. ``value is None`` (explicit
    clear) is always allowed and passed through unchanged.
    """
    if value is None:
        return None, None

    if type_ == "number":
        if isinstance(value, bool):
            return None, "expected number, got boolean"
        if isinstance(value, (int, float)):
            return value, None
        if isinstance(value, str):
            try:
                num = float(value)
            except ValueError:
                return None, f"expected number, got non-numeric string {value!r}"
            return (int(num) if num.is_integer() else num), None
        return None, f"expected number, got {type(value).__name__}"

    if type_ == "boolean":
        if isinstance(value, bool):
            return value, None
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true", None
        return None, f"expected boolean, got {value!r}"

    if type_ == "object":
        if isinstance(value, dict):
            return value, None
        return None, f"expected object, got {type(value).__name__}"

    if type_ == "list":
        if isinstance(value, list):
            return value, None
        return None, f"expected list, got {type(value).__name__}"

    # "string" (default) — accept any JSON scalar and coerce to str.
    if isinstance(value, str):
        return value, None
    if isinstance(value, (dict, list)):
        return None, f"expected string, got {type(value).__name__}"
    return str(value), None


@implements(
    "COM-1626.guard_write_project", "COM-2267", "COM-2791.count_strict_projects"
)
def _guard_write_identity(
    storage: Any, project_key: str | None, project_path: str | None
) -> dict | None:
    """``project/mismatch`` refusal when the caller's identity is not the storage's.

    Compares the caller's key and optional path with the storage's project.
    A storage without a project.yaml has no identity to guard.



    """
    root = getattr(storage, "_project_path", None)
    if root is None or not (Path(root) / "project.yaml").exists():
        return None
    from src.config.project_identity import load_project_identity

    try:
        own_key = load_project_identity(root).key
    except Exception:
        return None
    own_path = str(Path(root).resolve())
    path_ok = bool(project_path) and Path(project_path or "").resolve() == Path(
        own_path
    )
    if not project_key and (not project_path or path_ok):
        from src.config.project_registry import count_strict_projects, registry_home

        try:
            one_project = count_strict_projects(registry_home()) <= 1
        except Exception:
            one_project = True
        if one_project:
            return None
    if project_key == own_key and (not project_path or path_ok):
        return None
    return {
        "status": "error",
        "error": "project/mismatch",
        "message": (
            f"project/mismatch: caller key={project_key or ''!r} path={project_path or ''!r}; "
            f"engine key={own_key!r} path={own_path!r}"
        ),
    }


@implements("REQ-490")
def _guard_tool_own_write(
    aspect: str,
    element_type: str,
    element_id: str,
    attributes: dict[str, Any] | None,
) -> dict | None:
    """Refuse tool-own element writes into a project's aspects."""
    from src.journal.context import get_run_context
    from src.providers.mcp_access import is_reengineer_role
    from src.roles.self_improvement import reengineer_tool_own_element_refusal

    if is_reengineer_role(get_run_context().get("agent") or ""):
        refusal = reengineer_tool_own_element_refusal(
            aspect, element_type, element_id=element_id, attributes=attributes
        )
        if refusal is not None:
            return {"status": "error", "element_id": element_id, "message": refusal}
    norm_type = (element_type or "").strip().lower()
    norm_id = (element_id or "").strip().upper()
    owner_role = (
        str(attributes.get("owner_role") or "").strip().lower()
        if isinstance(attributes, dict)
        else ""
    )
    if norm_type == "kpi" and (
        owner_role == "reengineer" or norm_id.startswith("KPI-REENGINEER-")
    ):
        return {
            "status": "error",
            "element_id": element_id,
            "message": (
                "tool-own element (metrics/kpi for reengineer) belongs in the "
                "installation store, not in project aspects"
            ),
        }
    return None


@implements("COM-446", "COM-522")
async def allocate_id_tool(
    storage: StorageAdapter,
    prefix: str,
    project_key: str | None = None,
    project_path: str | None = None,
) -> dict:
    """Reserve and return the next free id for ``prefix`` (e.g. ``"MOD"``).

    Lets a caller obtain an id before writing the element it belongs to —
    e.g. to reference it from a sibling created in the same turn — without
    ever computing "max + 1" itself; the id is reserved atomically by
    storage the moment this returns, the same way ``write_element``'s own
    ``id_prefix`` issuance works.



    """
    refusal = _guard_write_identity(storage, project_key, project_path)
    if refusal is not None:
        return refusal
    try:
        new_id = storage.allocate_id(prefix)
        return {"status": "ok", "id": new_id}
    except Exception as exc:
        return {"status": "error", "message": str(exc)}


@implements("REQ-145")
def _installation_facts_error(attrs: dict[str, Any]) -> str | None:
    """Error text for a bad machine fact on an installation host, else None."""
    for key in (
        "queue_url",
        "state_dir",
        "build_store",
        "memory_limit",
        "engine_revision",
    ):
        if key in attrs and not str(attrs[key] or "").strip():
            return f"Installation host attribute '{key}' must not be empty."
    if "port_range" in attrs:
        pr = attrs["port_range"]
        if not (
            isinstance(pr, list)
            and len(pr) == 2
            and all(
                isinstance(p, int) and not isinstance(p, bool) and 0 < p < 65536
                for p in pr
            )
            and pr[0] <= pr[1]
        ):
            return "Installation host attribute 'port_range' must be [first, last] ports, first <= last."
    if "stand_ports" in attrs:
        sp = attrs["stand_ports"]
        if not isinstance(sp, dict):
            return "Installation host attribute 'stand_ports' must be a mapping."
    return None


_batch_live_children_checked: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_batch_live_children_checked", default=False
)
_batch_write_preflight: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_batch_write_preflight", default=False
)


@implements("COM-1306.check_live_children")
def _live_child_refusal(
    storage: StorageAdapter, pending: dict[str, dict[str, Any]]
) -> dict | None:
    """Refuse a write that leaves a live element under a deprecated parent.

    ``pending`` maps element id -> ``{"status": ..., "parent": ...}`` (None =
    unchanged) applied over the stored model; only violations touching a
    written id count, so unrelated old ones do not block a write.


    """
    elements = {el.id: el for el in storage.list_all()}
    for element_id, change in pending.items():
        update = {
            k: v for k, v in change.items() if v is not None and (k != "parent" or v)
        }
        if "status" in update:
            try:
                update["status"] = ElementStatus(update["status"] or "draft")
            except ValueError as exc:
                return {
                    "status": "error",
                    "error_type": "ValueError",
                    "message": str(exc),
                }
        if element_id in elements:
            elements[element_id] = elements[element_id].model_copy(update=update)
        else:
            elements[element_id] = ElementSummary(
                id=element_id,
                aspect=change.get("aspect", ""),
                element_type=change.get("element_type", ""),
                title=change.get("title", element_id),
                status=update.get("status", ElementStatus.DRAFT),
                parent=update.get("parent"),
            )
    bad = {
        parent: [c for c in live if parent in pending or c in pending]
        for parent, live in live_children_of_deprecated(elements.values()).items()
    }
    bad = {parent: live for parent, live in bad.items() if live}
    if not bad:
        return None
    named = "; ".join(f"{p}: {', '.join(live)}" for p, live in sorted(bad.items()))
    return {
        "status": "error",
        "error_type": "live_child_of_deprecated_parent",
        "live_children": bad,
        "message": (
            "live_child_of_deprecated_parent: refused, nothing written. "
            f"Deprecate or re-home these live children first: {named}"
        ),
    }


_CHECK_SOURCE_TITLE_RE = re.compile(
    r"^Confirmed source\b.+\bhas open elements?\b", re.IGNORECASE
)
_BUG_DETECTED_BY = frozenset({"loki", "file", "acceptance_test", "ops"})
_CHECK_DETECTED_BY = frozenset(
    {"consistency", "consistency_check", "check", "health_check"}
)
_CHECK_ACTOR_TOKENS = ("validator", "consistency", "check", "sweep")


@implements("COM-3046", "COM-3046.default_source_kind")
def default_source_kind(
    *,
    element_id: str = "",
    title: str = "",
    tags: list[str] | tuple[str, ...] | None = None,
    attributes: dict[str, Any] | None = None,
    actor: str | None = None,
    from_actor: str | None = None,
) -> str:
    """Resolve the default ``kind`` for a newly filed source element.

    Preserves an explicit valid ``kind`` if present. Otherwise defaults bug
    filings to ``bug``, check/consistency filings to ``check``, sources filed
    by the operator or by the system/agent to ``technical``, and remaining
    owner-facing filings to ``feature``.
    """
    attrs = attributes if isinstance(attributes, dict) else {}
    raw_kind = attrs.get("kind")
    if isinstance(raw_kind, str):
        normalized = raw_kind.strip().lower()
        if normalized in SOURCE_KINDS:
            return normalized

    upper_id = (element_id or "").strip().upper()
    tag_set = {str(t).strip().lower() for t in (tags or ()) if t}
    detected_by = str(attrs.get("detected_by") or "").strip().lower()

    if (
        upper_id.startswith(("SRC-BUG", "SRC-BP-", "BUG-"))
        or "-BUG-" in upper_id
        or "bug" in tag_set
        or detected_by in _BUG_DETECTED_BY
    ):
        return "bug"

    effective_actor = (from_actor or actor or "").strip().lower()
    if (
        "check" in tag_set
        or "consistency" in tag_set
        or detected_by in _CHECK_DETECTED_BY
        or (title and _CHECK_SOURCE_TITLE_RE.search(title.strip()))
        or (
            effective_actor
            and effective_actor != "human:owner"
            and any(tok in effective_actor for tok in _CHECK_ACTOR_TOKENS)
        )
    ):
        return "check"

    if (
        "technical" in tag_set
        or effective_actor in ("human:operator", "operator", "system")
        or effective_actor.startswith(("system:", "agent:"))
    ):
        return "technical"

    return "feature"


@implements(
    "DSC-015",
    "ENT-006",
    "COM-514",
    "COM-1463",
    "COM-2099.check_estimate_scope",
    "REQ-198",
    "REQ-199",
    "COM-1338",
    "COM-1306.check_live_children",
    "COM-066",
    "COM-2099",
    "COM-1702",
    "COM-446",
    "COM-447",
    "COM-519",
    "COM-521",
    "COM-702",
    "COM-979",
    "COM-2458",
    "COM-2654",
    "COM-2967",
    "COM-3046",
    "COM-3046.default_source_kind",
    note="id generated from the type prefix, aspect and; evidence-based confidence, not the 1.0 default; typed storage refusals keep their type name",
)
async def write_element_tool(
    storage: StorageAdapter,
    methodology: Methodology,
    aspect: str = "",
    element_type: str = "",
    title: str = "",
    id: str = "",
    content: str = "",
    parent: str | None = None,
    children: list[str] | None = None,
    relationships: dict | None = None,
    tags: list[str] | None = None,
    status: str | None = None,
    provenance_source: str | None = None,
    provenance_sources: list[str] | None = None,
    provenance_symbol: str | None = None,
    provenance_symbols: list[str] | None = None,
    provenance_confidence: float | None = None,
    derived_from: list[str] | None = None,
    attributes: dict[str, Any] | None = None,
    intent: str = "",
    from_actor: str | None = None,
    note: str | None = None,
    project_key: str | None = None,
    project_path: str | None = None,
    require_estimate: bool = True,
) -> dict:
    """Create a new or update an existing specification element.

    ``project_key`` / ``project_path`` are the caller's project identity
    (COM-1626); a missing or foreign one is refused with ``project/mismatch``
    before anything is allocated or written.

    ``from_actor`` / ``note`` are the write's provenance: a source created by a
    human actor, or by the operator ``from_actor="human:owner"`` with a note,
    is owner-approved at creation (COM-979).


    element_type checked against the methodology, parent hierarchy checked,
    parent cycles refused via ``_check_parent_cycle``, title+aspect
    de-duplication done by storage (``merged=True``).

    ``intent`` ("create" | "update") declares what the caller means and is
    executed as declared and is required. A create merged by title answers
    ``merged=True`` with the existing element's id. A create
    onto a taken id and an update of an unknown id are both refused.

    For UPDATES (id already exists): only id is required. Other fields
    are inherited from the existing element if not provided.
    For CREATES (new id): aspect, element_type, title are required.

    Auth: checks write permission via AuthProvider if configured.

    A write that is a RequirementChange of an AnalysisDoc
    (:func:`src.methodology.estimate.is_requirement_change`) is where the
    mandatory ``estimate`` block is checked, deterministically and before
    anything is written: the answer names the absent field in ``field`` --
    Updates that preserve the content, title, acceptance and estimate need
    no estimate block, including metadata edits and deprecation-only changes.





    """
    refusal = _guard_write_identity(storage, project_key, project_path)
    if refusal is not None:
        return {**refusal, "element_id": id}

    # ── Auth check ──
    if not _check_auth(storage, id or "new", "write"):
        return {
            "status": "error",
            "element_id": id,
            "message": "Access denied: insufficient permissions to write elements",
        }

    # For updates, inherit missing fields from existing element
    if intent not in ("create", "update"):
        return {
            "status": "error",
            "element_id": id,
            "message": f"intent is required: 'create' or 'update', got '{intent}'.",
        }
    is_update = intent == "update"
    if not is_update and id and storage.exists(id):
        return {
            "status": "error",
            "element_id": id,
            "error_type": "ElementIdConflictError",
            "message": str(ElementIdConflictError(id)),
        }
    if is_update:
        # DSC-015: an update of an id nothing answers to is refused with the
        # storage's own typed error (COM-519), not a misleading "Unknown aspect".
        if not id or not storage.exists(id):
            return {
                "status": "error",
                "element_id": id,
                "error_type": "ElementNotFoundForUpdateError",
                "message": str(ElementNotFoundForUpdateError(id)),
            }
        try:
            current = storage.read_element(id)
            if not aspect:
                aspect = current.aspect
            if not element_type:
                element_type = current.element_type
            if not title:
                title = current.title
            if parent is None:
                parent = current.parent
        except Exception:
            pass

    tool_own_refusal = _guard_tool_own_write(aspect, element_type, id, attributes)
    if tool_own_refusal is not None:
        return tool_own_refusal

    # Time placeholders are replaced before validation and storage, so the
    # stored text and its single revision already hold the time.
    from src.utils.placeholders import project_zone, substitute_time_placeholders

    title, content, substitutions, unknown_placeholders = substitute_time_placeholders(
        title, content, project_zone(getattr(storage, "_project_path", None))
    )

    # ID for a new element is assigned by storage at write time (COM-446),
    # not computed here from a snapshot — only the prefix is derived now.
    auto_id_prefix: str | None = None
    if not id:
        auto_id_prefix = _type_id_prefix(storage, aspect, element_type)
    # Validate aspect and element_type against methodology
    aspect_def = get_aspect(methodology, aspect)
    if aspect_def is None:
        valid_aspects = [a.name for a in methodology.aspects]
        return {
            "status": "error",
            "element_id": id,
            "message": f"Unknown aspect '{aspect}'. Valid aspects: {', '.join(valid_aspects)}",
        }
    valid_types = [et.name for et in aspect_def.element_types]
    if element_type not in valid_types:
        return {
            "status": "error",
            "element_id": id,
            "message": f"Unknown element_type '{element_type}' in aspect '{aspect}'. Valid types: {', '.join(valid_types)}",
        }

    # ── Validate + coerce attributes against the methodology ──
    coerced_attributes: dict[str, Any] = {}
    if attributes:
        et_def_for_attrs = get_element_type(methodology, aspect, element_type)
        declared = {
            a.name: a for a in (et_def_for_attrs.attributes if et_def_for_attrs else [])
        }
        # A type the methodology counts as a requirement carries acceptance
        # criteria (requirement_form), so they are written on this one path.

        form = methodology.requirement_form
        if form is not None and form.is_requirement_type(aspect, element_type):
            declared.setdefault(
                ACCEPTANCE_KEY,
                AttributeDef(
                    name=ACCEPTANCE_KEY, type="list", title="Acceptance criteria"
                ),
            )
        unknown = sorted(k for k in attributes if k not in declared)
        if unknown:
            return {
                "status": "error",
                "element_id": id,
                "message": (
                    f"Unknown attribute(s) {unknown} for element_type '{element_type}' "
                    f"in aspect '{aspect}'. Declared attributes: {sorted(declared)}"
                ),
            }
        for key, value in attributes.items():
            coerced, err = _coerce_attribute_value(value, declared[key].type)
            if err:
                return {
                    "status": "error",
                    "element_id": id,
                    "message": f"Attribute '{key}': {err}",
                }
            coerced_attributes[key] = coerced
        if element_type == "host" and coerced_attributes.get("installation") is True:
            fact_err = _installation_facts_error(coerced_attributes)
            if fact_err:
                return {"status": "error", "element_id": id, "message": fact_err}

    # ── Validate parent via methodology hierarchy ──
    from src.config.methodology import get_hierarchy

    hierarchy = get_hierarchy(methodology, aspect)
    if hierarchy:
        expected_parent_type = hierarchy.get(element_type)
        if expected_parent_type and not parent:
            return {
                "status": "error",
                "element_id": id,
                "message": (
                    f"Element type '{element_type}' in aspect '{aspect}' "
                    f"MUST have a parent of type '{expected_parent_type}'. "
                    f"Add parent='ID' to write_element."
                ),
            }
        # Validate parent type (soft warning, not error — agent might reference
        # a parent from a different aspect or a not-yet-created element)
        if parent and expected_parent_type:
            try:
                parent_el = storage.read_element(parent)
                parent_el_type = parent_el.element_type
                if parent_el_type != expected_parent_type:
                    # Special case: same type can be nested (section→section, module→module)
                    if parent_el_type != element_type:
                        return {
                            "status": "error",
                            "element_id": id,
                            "message": (
                                f"Element '{id}' (type '{element_type}') should have "
                                f"parent of type '{expected_parent_type}', but "
                                f"'{parent}' is type '{parent_el_type}'. "
                                f"Hierarchy: {hierarchy}"
                            ),
                        }
            except Exception:
                pass  # parent not found yet — OK, might be created later

    if not _batch_live_children_checked.get() and (status or parent is not None):
        refusal = _live_child_refusal(
            storage,
            {
                id or f"(new element: {title})": {
                    "status": status,
                    "parent": parent,
                    "aspect": aspect,
                    "element_type": element_type,
                    "title": title,
                }
            },
        )
        if refusal is not None:
            return {**refusal, "element_id": id}

    # ── Cycle detection ──
    if parent:
        cycled = await _check_parent_cycle(storage, id, parent)
        if cycled:
            return {
                "status": "error",
                "element_id": id,
                "message": (
                    f"Cycle detected: setting parent='{parent}' for '{id}' "
                    f"would create a loop through ancestors. "
                    f"Choose a different parent or leave empty."
                ),
            }

    try:
        # For updates: inherit existing fields not explicitly provided
        existing = None
        inherited_relationships = None
        inherited_provenance = None
        if is_update and id:
            try:
                existing = storage.read_element(id)
                if children is None and existing.children:
                    children = existing.children
                if not relationships and existing.relationships:
                    # Keep the stored entries as-is (no dump/re-parse round
                    # trip) so the on-disk serialization stays identical.
                    inherited_relationships = existing.relationships
                if status is None:
                    status = existing.status.value
                if (
                    provenance_source is None
                    and not provenance_sources
                    and provenance_symbol is None
                    and not provenance_symbols
                ):
                    inherited_provenance = existing.provenance
                if tags is None and existing.tags:
                    tags = existing.tags
                if not content and existing.content:
                    content = existing.content
                if derived_from is None and existing.derived_from:
                    derived_from = existing.derived_from
                # Same rule as tags: omitted (None) inherits, an explicit {}
                # clears. Before 1.4 an update without `attributes` silently
                # wiped the declared attributes (found by the web editor, 9.6).
                if attributes is None and existing.attributes:
                    coerced_attributes = dict(existing.attributes)
            except Exception:
                pass

        rel_entries: dict[str, list[RelationshipEntry]] = {}
        if inherited_relationships:
            rel_entries = dict(inherited_relationships)
        elif relationships:
            for rel_type, entries in relationships.items():
                if isinstance(entries, list):
                    rel_entries[rel_type] = [
                        RelationshipEntry(**e) if isinstance(e, dict) else e
                        for e in entries
                    ]

        if id:
            from src.storage.violates import refuse_self_violates

            for entry in rel_entries.get("violates", []):
                violates_refusal = refuse_self_violates(id, entry.target)
                if violates_refusal:
                    return {
                        "status": "error",
                        "element_id": id,
                        "message": violates_refusal,
                    }

        # An acceptance list holds each id once (COM-066): two entries with the
        # same id are refused by name, before anything is written.

        seen_criterion_ids: set[str] = set()
        for entry in coerced_attributes.get(ACCEPTANCE_KEY) or []:
            criterion_id = entry.get("id") if isinstance(entry, dict) else None
            if not criterion_id:
                continue
            if criterion_id in seen_criterion_ids:
                return {
                    "status": "error",
                    "element_id": id,
                    "message": (
                        f"Duplicate acceptance criterion id '{criterion_id}' in "
                        f"'{id}': each id may appear once"
                    ),
                }
            seen_criterion_ids.add(criterion_id)

        # ── ENT-006: the estimate block of the RequirementChange ──
        # Applying a change to a requirement is where the estimate is checked:
        # deterministically, before the element is written, and with the
        # offending field named. It is checked here, against the element as it
        # is about to be stored, so that a field the change does not restate is
        # judged on the value it inherits — that is the estimate, the criteria
        # and the Modules links the requirement already carries.
        if require_estimate and is_requirement_change(aspect, derived_from):
            # An update that restates only some attributes (e.g. just the
            # estimate) is stored merged over the element's own attributes,
            # so the criteria it does not restate are the ones the element
            # already carries.
            acceptance = coerced_attributes.get(ACCEPTANCE_KEY)
            if is_update and ACCEPTANCE_KEY not in coerced_attributes:
                try:
                    acceptance = (storage.read_element(id).attributes or {}).get(
                        ACCEPTANCE_KEY
                    )
                except Exception:
                    acceptance = None
            content_unchanged = (
                existing is not None
                and content == (existing.content or "")
                and title == existing.title
            )
            # COM-2099: metadata edits and unchanged fields sent back by a
            # reader are written as-is, without requiring an estimate block.
            # This includes deprecation-only writes (COM-514).
            existing_attrs = (existing.attributes or {}) if existing else {}
            estimate_unchanged = (
                ESTIMATE_KEY not in coerced_attributes
                or coerced_attributes.get(ESTIMATE_KEY)
                == existing_attrs.get(ESTIMATE_KEY)
            )
            plain_update = (
                is_update
                and existing is not None
                and content_unchanged
                and estimate_unchanged
                and acceptance == existing_attrs.get(ACCEPTANCE_KEY)
            )
            if not plain_update:
                # The id reading lives in the delivery plugin; without it the
                # criteria-count rule is skipped (validate_estimate allows that).
                criterion_ids = get_extension("delivery").criterion_ids(acceptance)
                try:
                    validate_estimate(
                        coerced_attributes.get(ESTIMATE_KEY),
                        criteria_count=(
                            None if criterion_ids is None else len(criterion_ids)
                        ),
                        is_edit=is_update,
                        known_module_ids=_module_ids(storage),
                    )
                except EstimateError as exc:
                    return {
                        "status": "error",
                        "element_id": id,
                        "field": exc.field,
                        "message": str(exc),
                    }

        status = status or "draft"
        prov = inherited_provenance
        if (
            provenance_source
            or provenance_sources
            or provenance_symbol
            or provenance_symbols
        ):
            sources_list = list(provenance_sources or [])
            primary = provenance_source or (sources_list[0] if sources_list else "")
            symbols_list = list(provenance_symbols or [])
            primary_symbol = provenance_symbol or (
                symbols_list[0] if symbols_list else ""
            )
            if is_update and existing is not None and existing.provenance is not None:
                if not primary and not sources_list:
                    primary = existing.provenance.source
                    sources_list = list(existing.provenance.sources)
                if not primary_symbol and not symbols_list:
                    primary_symbol = existing.provenance.symbol
                    symbols_list = list(existing.provenance.symbols)
            prov_kwargs: dict[str, Any] = {
                "source": primary,
                "sources": sources_list,
                "symbol": primary_symbol,
                "symbols": symbols_list,
            }
            if provenance_confidence is not None:
                prov_kwargs["confidence"] = provenance_confidence
            prov = Provenance(**prov_kwargs)

        write_prov = status_provenance()
        if status and from_actor:
            # Actor claims on a status transition are validated: only an
            # authenticated caller may claim human:operator, and only when no
            # agent role is ambient; anything else (human:owner, unknown) is refused.
            if (
                from_actor != "human:operator"
                or not get_tool_caller()
                or write_prov["actor"]
            ):
                return {
                    "status": "error",
                    "element_id": id,
                    "message": (
                        f"from_actor '{from_actor}' is refused for a status transition: "
                        "only an authenticated human:operator may be claimed"
                    ),
                }
            write_prov["actor"] = from_actor

        if (
            aspect == "sources"
            and element_type == "source"
            and not is_update
            and not coerced_attributes.get("kind")
        ):
            coerced_attributes["kind"] = default_source_kind(
                element_id=id,
                title=title,
                tags=tags,
                attributes=coerced_attributes,
                actor=write_prov["actor"] or get_tool_caller(),
                from_actor=from_actor,
            )

        element = Element(
            aspect=aspect,
            element_type=element_type,
            id=id,
            title=title,
            content=content,
            parent=parent,
            children=children or [],
            relationships=rel_entries,
            tags=tags or [],
            status=ElementStatus(status),
            provenance=prov,
            derived_from=derived_from or [],
            attributes=coerced_attributes,
        )
        if _batch_write_preflight.get():
            if (
                is_update
                and existing
                and existing.status != element.status
                and not write_prov["actor"]
            ):
                raise StatusChangeActorMissingError(
                    id, existing.status.value, element.status.value
                )
            return {"status": "ok", "_element": element}
        result = storage.write_element(
            element,
            id_prefix=auto_id_prefix,
            intent="update" if is_update else "create",
            actor=write_prov["actor"],
            run_id=write_prov["run_id"],
        )
        id = result.element_id
        if result.merged:
            return {
                "status": "ok",
                "element_id": id,
                "aspect": element.aspect,
                "merged": True,
                "kept_fields": list(result.kept_fields),
                "message": f"Merged into existing element '{id}'; no new element created",
                "substitutions": substitutions,
                "unknown_placeholders": unknown_placeholders,
            }

        if aspect == "sources" and not is_update:
            try:
                created = storage.read_element(id)
                attrs = dict(created.attributes or {})
                if get_extension("delivery").record_source_provenance(
                    getattr(storage, "_project_path", "."),
                    id,
                    attrs,
                    status_provenance()["actor"],
                    from_actor,
                    note,
                    created.content,
                ):
                    created.attributes = attrs
                    storage.write_element(created, **status_provenance())
            except Exception:
                pass  # provenance is best-effort; the source stays unapproved

        # Auto-update parent's children list + add consists_of relationship
        if parent:
            try:
                with storage.parent_update_lock():
                    parent_el = storage.read_element(parent)
                    if id not in (parent_el.children or []):
                        parent_el.children = (parent_el.children or []) + [id]
                    # Add consists_of relationship if same aspect
                    if element.aspect == parent_el.aspect:
                        rels = parent_el.relationships or {}
                        entry = RelationshipEntry(role="consists_of", target=id)
                        consists_of = rels.get("consists_of", [])
                        if not any(e.target == id for e in consists_of):
                            # Snapshot both endpoints, same as add_relationship_tool
                            # (ENT-002, FIE-027) — best-effort, never blocks the write.
                            try:
                                refresh_snapshot(entry, parent_el, element)
                            except Exception:
                                pass
                            rels["consists_of"] = consists_of + [entry]
                        parent_el.relationships = rels
                    storage.write_element(
                        parent_el, **status_provenance("agent:copilot")
                    )
            except Exception:
                pass  # parent may not exist yet

        return {
            "status": "ok",
            "element_id": id,
            "aspect": element.aspect,
            "merged": False,
            "kept_fields": list(result.kept_fields),
            "message": f"Element '{id}' written",
            "substitutions": substitutions,
            "unknown_placeholders": unknown_placeholders,
        }
    except Exception as exc:
        return {
            "status": "error",
            "element_id": id,
            "error_type": type(exc).__name__,
            "message": str(exc),
        }


@implements("COM-1306.check_live_children")
def _deprecations_last(
    storage: StorageAdapter, items: list[dict], pending: dict[str, dict[str, Any]]
) -> list[int]:
    """Write order of a batch: deprecations after the rest, deepest first.

    Storage refuses to deprecate an element that still has a live child, so
    the children are re-homed or deprecated before their parent is written.
    """

    def key(index: int) -> tuple[bool, int]:
        element_id = items[index].get("id")
        if (
            items[index].get("status") != "deprecated"
            or pending.get(element_id or "", {}).get("status") != "deprecated"
        ):
            return False, 0
        seen: set[str] = set()
        while element_id and element_id not in seen:
            seen.add(element_id)
            try:
                element_id = storage.read_element(element_id).parent
            except KeyError:
                break
        return True, -len(seen)

    return sorted(range(len(items)), key=key)


@implements("COM-923", "COM-1306.check_live_children", note="the batch is one change,")
async def write_elements_tool(
    storage: StorageAdapter,
    methodology: Methodology,
    elements: list[dict] | None = None,
    project_key: str | None = None,
    project_path: str | None = None,
) -> dict:
    """Write a list of elements in one call (same fields as ``write_element``).

    The storage lock is taken and the index refreshed once for the batch;
    each element updates the in-memory index only for itself. An invalid
    entry is reported in ``results`` and does not stop the others. Before
    writing, validate the entries and check their combined resulting state;
    leaving a live child under a deprecated parent refuses the whole batch.


    """

    # checked against the state it produces, in any item order.
    refusal = _guard_write_identity(storage, project_key, project_path)
    if refusal is not None:
        return refusal
    items = elements or []
    results: list[dict] = []
    token = _batch_live_children_checked.set(True)
    try:
        with storage.batch_write():
            previews: list[dict] = []
            pending: dict[str, dict[str, Any]] = {}
            preflight = _batch_write_preflight.set(True)
            try:
                for index, item in enumerate(items):
                    preview = await write_element_tool(
                        storage,
                        methodology,
                        **{
                            "project_key": project_key,
                            "project_path": project_path,
                            **item,
                        },
                    )
                    previews.append(preview)
                    if preview.get("status") != "ok":
                        continue
                    element = preview.pop("_element")
                    element_id = (
                        element.id or f"(new element #{index + 1}: {element.title})"
                    )
                    if element_id not in pending:
                        pending[element_id] = {
                            "status": element.status.value,
                            "parent": element.parent,
                            "aspect": element.aspect,
                            "element_type": element.element_type,
                            "title": element.title,
                        }
                    else:
                        # Repeated updates inherit earlier changes in this batch.
                        pending[element_id].update(
                            {
                                k: item[k]
                                for k in ("status", "parent")
                                if item.get(k) is not None
                                and (k != "parent" or item[k])
                            }
                        )
            finally:
                _batch_write_preflight.reset(preflight)
            refusal = _live_child_refusal(storage, pending) if pending else None
            if refusal is not None:
                return {**refusal, "written": 0, "failed": len(items), "results": []}
            # A creation merged into an existing element answers with the kept
            # id; later items of this batch naming the dropped id as parent are
            # re-pointed to it, so no child references a non-existent element.
            kept_ids: dict[str, str] = {}
            answers: dict[int, dict] = {}
            for index in _deprecations_last(storage, items, pending):
                item, preview = items[index], previews[index]
                if preview.get("status") != "ok":
                    answers[index] = preview
                    continue
                if item.get("parent") in kept_ids:
                    item = {**item, "parent": kept_ids[item["parent"]]}
                answer = await write_element_tool(
                    storage,
                    methodology,
                    **{
                        "project_key": project_key,
                        "project_path": project_path,
                        **item,
                    },
                )
                if (
                    answer.get("merged")
                    and item.get("id")
                    and answer.get("element_id") != item["id"]
                ):
                    kept_ids[item["id"]] = answer["element_id"]
                answers[index] = answer
            results = [answers[index] for index in range(len(items))]
    finally:
        _batch_live_children_checked.reset(token)
    failed = sum(1 for r in results if r.get("status") != "ok")
    return {
        "status": "ok" if not failed else "partial",
        "written": len(results) - failed,
        "failed": failed,
        "results": results,
    }


@implements("HLS-008", "COM-1626.guard_write_project", "COM-1849")
async def delete_element_tool(
    storage: StorageAdapter,
    element_id: str,
    force: bool = False,
    project_key: str | None = None,
    project_path: str | None = None,
) -> dict:
    """Delete a specification element by ID.

    If SPEC_EDITOR__RESTRICT_SOURCE_DELETION=true (default), SRC-*
    elements are protected from deletion by AI agents. force=True carries
    the human confirmation from the VS Code or web UI dialog, independently
    of which process launched the server.

    Auth: checks delete permission via AuthProvider if configured.
    Before deletion, saves a copy to .spec-editor/archive/deleted/ for audit.



    """
    refusal = _guard_write_identity(storage, project_key, project_path)
    if refusal is not None:
        return {**refusal, "element_id": element_id}

    # ── Auth check ──
    if not _check_auth(storage, element_id, "delete"):
        return {
            "status": "error",
            "element_id": element_id,
            "message": "Access denied: insufficient permissions to delete elements",
        }

    from src.config import Settings

    # MCP arguments reach the handler without schema validation. Only the
    # boolean true sent by a confirmed UI action carries human confirmation.
    if (
        force is not True
        and element_id.startswith("SRC-")
        and Settings().restrict_source_deletion
    ):
        return {
            "status": "error",
            "element_id": element_id,
            "message": (
                "SRC elements are protected from deletion by agents. "
                "Confirm deletion in the VS Code or web UI to delete."
            ),
        }
    try:
        # The audit copy must be saved before removing the element.
        element = storage.read_element(element_id)
        try:
            if hasattr(storage, "_aspects_path"):
                archive_dir = (
                    storage._aspects_path.parent
                    / ".spec-editor"
                    / "archive"
                    / "deleted"
                )
                archive_dir.mkdir(parents=True, exist_ok=True)
                import time

                ts = time.time_ns()
                archive = archive_dir / f"{element_id}_{ts}.json"
                with archive.open("x", encoding="utf-8") as audit:
                    audit.write(element.model_dump_json(indent=2))
        except OSError as exc:
            return {
                "status": "error",
                "element_id": element_id,
                "message": f"Cannot save the deletion audit copy: {exc}",
            }

        storage.delete_element(element_id)
        return {
            "status": "ok",
            "element_id": element_id,
            "message": f"Element '{element_id}' deleted",
        }
    except KeyError:
        return {
            "status": "error",
            "element_id": element_id,
            "message": "Element not found",
        }


@implements("COM-1803")
async def stale_code_paths_tool(storage: StorageAdapter) -> dict:
    """Report elements whose code_locations or provenance.source name nonexistent files."""
    from src.storage.code_locations import stale_report

    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return {"error": "storage has no project path"}
    return stale_report(storage, Path(project_path))


@implements("COM-1803")
async def sync_code_locations_tool(
    storage: StorageAdapter, drop_missing: bool = False
) -> dict:
    """Repair moved code_locations and provenance.source paths, keeping deleted files reported by default."""
    from src.storage.code_locations import sync_code_locations

    project_path = getattr(storage, "_project_path", None)
    if project_path is None:
        return {"error": "storage has no project path"}
    return sync_code_locations(storage, Path(project_path), drop_missing=drop_missing)


@implements("COM-928", "MOD-001.cleanup_deprecated_sources")
async def cleanup_deprecated_sources_tool(
    storage: StorageAdapter, approved: bool = False
) -> dict:
    """Dry-run (default) or delete closed sources of any kind."""
    from src.services.source_cleanup import cleanup_deprecated_sources

    return cleanup_deprecated_sources(storage, approved=approved)


@implements(
    "FIE-027",
    "COM-2458",
    "COM-1103",
    "COM-2318",
    "COM-2743",
    "COM-2857",
    note="a violates link onto its own source is refused, nothing written.; refuse a target aspect outside the type's; name the relationship types that; refuse types absent from the project's methodology.",
)
async def add_relationship_tool(
    storage: StorageAdapter,
    source_id: str,
    rel_type: str,
    target_id: str,
    role: str = "relates_to",
    methodology: Methodology | None = None,
) -> dict:
    """Add a relationship between two elements."""
    try:
        element = storage.read_element(source_id)

        # Validate target exists
        if not storage.exists(target_id):
            return {
                "status": "error",
                "message": f"Target element '{target_id}' not found. Create it first with write_element.",
            }

        # Validate relationship type against methodology
        if methodology:
            from src.config.methodology import get_aspect, get_relationship_type

            aspect_def = get_aspect(methodology, element.aspect)
            valid_rels = (
                {rt.name for rt in aspect_def.relationship_types}
                if aspect_def
                else set()
            )
            if (
                rel_type not in valid_rels
                and get_relationship_type(methodology, rel_type) is None
            ):
                return {
                    "status": "error",
                    "message": (
                        f"Relationship type '{rel_type}' is unknown for aspect "
                        f"'{element.aspect}' and not global. "
                        f"Valid types: {', '.join(sorted(valid_rels))}"
                    ),
                }

        if rel_type == "violates":
            from src.storage.violates import refuse_self_violates

            refusal = refuse_self_violates(source_id, target_id)
            if refusal:
                return {"status": "error", "message": refusal}

        if any(e.target == target_id for e in element.relationships.get(rel_type, [])):
            return {"status": "ok", "message": "Relationship already exists"}

        # target_aspects or a used 1-to-1 / 1-to-many cardinality; nothing is written.
        if methodology:
            from src.config.methodology import get_relationship_type as _get_rt

            # A name such as depends_on may be declared separately for
            # sources and modules. Validate against this source's own type.
            aspect_def = get_aspect(methodology, element.aspect)
            rt_def = (
                next(
                    (rt for rt in aspect_def.relationship_types if rt.name == rel_type),
                    None,
                )
                if aspect_def
                else None
            )
            if rt_def is None:
                rt_def = _get_rt(methodology, rel_type)
            if rt_def is not None:
                target_aspect = storage.read_element(target_id).aspect
                if rt_def.target_aspects and target_aspect not in rt_def.target_aspects:
                    # do link this source aspect to the refused target aspect.
                    alternatives = sorted(
                        {
                            rt.name
                            for a in methodology.aspects
                            for rt in a.relationship_types
                            if element.aspect in rt.source_aspects
                            and target_aspect in rt.target_aspects
                        }
                    )
                    hint = (
                        f" Allowed alternative: {', '.join(alternatives)}."
                        if alternatives
                        else ""
                    )
                    return {
                        "status": "error",
                        "message": (
                            f"Relationship '{rel_type}' cannot target aspect "
                            f"'{target_aspect}'. Allowed target aspects: "
                            f"{', '.join(rt_def.target_aspects)}.{hint}"
                        ),
                    }
                if rt_def.cardinality == "1-to-1" and element.relationships.get(
                    rel_type
                ):
                    return {
                        "status": "error",
                        "message": (
                            f"Cardinality {rt_def.cardinality} of '{rel_type}' is used: "
                            f"'{source_id}' already has a target"
                        ),
                    }
                if rt_def.cardinality == "1-to-1":
                    if storage.read_element(target_id).relationships.get(rel_type):
                        return {
                            "status": "error",
                            "message": (
                                f"Cardinality {rt_def.cardinality} of '{rel_type}' is used: "
                                f"'{target_id}' already has a target"
                            ),
                        }
                    linked_from = next(
                        (
                            e.id
                            for e in storage.list_all()
                            if e.id != source_id
                            and any(
                                r.target == source_id
                                for r in e.relationships.get(rel_type, [])
                            )
                        ),
                        None,
                    )
                    if linked_from:
                        return {
                            "status": "error",
                            "message": (
                                f"Cardinality {rt_def.cardinality} of '{rel_type}' is used: "
                                f"'{source_id}' is already the target of '{linked_from}'"
                            ),
                        }
                if rt_def.cardinality in ("1-to-1", "1-to-many"):
                    taken = next(
                        (
                            e.id
                            for e in storage.list_all()
                            if e.id != source_id
                            and any(
                                r.target == target_id
                                for r in e.relationships.get(rel_type, [])
                            )
                        ),
                        None,
                    )
                    if taken:
                        return {
                            "status": "error",
                            "message": (
                                f"Cardinality {rt_def.cardinality} of '{rel_type}' is used: "
                                f"'{target_id}' is already the target of '{taken}'"
                            ),
                        }

        entry = RelationshipEntry(role=role, target=target_id)
        if rel_type not in element.relationships:
            element.relationships[rel_type] = []

        # Snapshot linked_at + both endpoints' content fingerprints at link
        # creation, for suspect-link detection (ENT-002, FIE-027, WID-063).
        # Best-effort: a target that fails to read leaves the snapshot
        # unset rather than blocking link creation. A fresh link is never
        # pre-confirmed (refresh_snapshot clears confirmed_by/confirmed_at).
        try:
            target_element = storage.read_element(target_id)
            refresh_snapshot(entry, element, target_element)
        except Exception:
            pass

        element.relationships[rel_type].append(entry)
        storage.write_element(element, **status_provenance("agent:copilot"))
        return {
            "status": "ok",
            "message": f"Relationship {rel_type} -> {target_id} added",
        }
    except DependencyCycleRefusedError as exc:
        return {"status": "error", "message": str(exc)}
    except KeyError:
        return {"status": "error", "message": f"Element '{source_id}' not found"}
    except FileNotFoundError as exc:
        return {
            "status": "error",
            "message": f"Element '{source_id}' file missing (index stale?): {exc}",
        }


@implements("FIE-027")
async def confirm_relationship_tool(
    storage: StorageAdapter,
    source_id: str,
    rel_type: str,
    target_id: str,
    confirmed_by: str,
) -> dict:
    """Confirm a relationship, clearing its suspect-link state.

    Re-takes both endpoints' content fingerprints, refreshes ``linked_at``,
    and records ``confirmed_by``/``confirmed_at`` — after this, the
    relationship's ``suspect`` flag reads false until either endpoint
    changes again (ENT-002, FIE-027; backend half of WID-063's confirm
    action). Snapshots the entry's prior fields first, so that if
    persisting the change fails, the entry is restored and the
    relationship's state is left exactly as it was.


    """
    try:
        element = storage.read_element(source_id)
    except KeyError:
        return {"status": "error", "message": f"Element '{source_id}' not found"}

    entry = next(
        (e for e in element.relationships.get(rel_type, []) if e.target == target_id),
        None,
    )
    if entry is None:
        return {
            "status": "error",
            "message": f"Relationship {rel_type} -> {target_id} not found",
        }

    try:
        target_element = storage.read_element(target_id)
    except KeyError:
        return {
            "status": "error",
            "message": f"Target element '{target_id}' not found",
        }

    prior = entry.model_copy()
    refresh_snapshot(entry, element, target_element, confirmed_by=confirmed_by)
    try:
        storage.write_element(element, **status_provenance("agent:copilot"))
    except Exception as exc:
        entry.linked_at = prior.linked_at
        entry.source_version = prior.source_version
        entry.target_version = prior.target_version
        entry.confirmed_by = prior.confirmed_by
        entry.confirmed_at = prior.confirmed_at
        return {
            "status": "error",
            "message": f"Failed to confirm relationship {rel_type} -> {target_id}: {exc}",
        }

    return {
        "status": "ok",
        "message": f"Relationship {rel_type} -> {target_id} confirmed",
    }


@implements("COM-1807", "COM-1809")
async def set_relationship_state_tool(
    storage: StorageAdapter,
    source_id: str,
    rel_type: str,
    target_id: str,
    state: str,
) -> dict:
    """Record delivery state without replacing the link or its provenance."""
    from copy import deepcopy

    try:
        element = storage.read_element(source_id)
    except KeyError:
        return {"status": "error", "message": f"Element '{source_id}' not found"}
    entries = [
        e for e in element.relationships.get(rel_type, []) if e.target == target_id
    ]
    if not entries:
        return {
            "status": "error",
            "message": f"Relationship {rel_type} -> {target_id} not found",
        }
    if all(e.state == state for e in entries):
        return {"status": "ok", "changed": False}
    updated = deepcopy(element)
    for entry in updated.relationships[rel_type]:
        if entry.target == target_id:
            entry.state = state
    storage.write_element(updated, **status_provenance("agent:delivery-coordinator"))
    return {"status": "ok", "changed": True}


async def remove_relationship_tool(
    storage: StorageAdapter,
    source_id: str,
    rel_type: str,
    target_id: str,
) -> dict:
    """Remove a relationship between elements."""
    try:
        element = storage.read_element(source_id)
        removed = any(
            e.target == target_id for e in element.relationships.get(rel_type, [])
        )
        if removed:
            from copy import deepcopy

            element = deepcopy(element)
            element.relationships[rel_type] = [
                e for e in element.relationships[rel_type] if e.target != target_id
            ]
            if not element.relationships[rel_type]:
                del element.relationships[rel_type]
            storage.write_element(element, **status_provenance("agent:copilot"))
        return {
            "status": "ok",
            "removed": removed,
            "message": f"Relationship {rel_type} -> {target_id} removed",
        }
    except KeyError:
        return {"status": "error", "message": f"Element '{source_id}' not found"}


def _resolve_module(storage: StorageAdapter, element_id: str) -> str:
    """Resolve which module (modules aspect) an element belongs to.

    Walks relationships, parent chain, and derived_from to find the
    nearest element in the ``modules`` aspect.  Falls back to the first
    non-``sources`` aspect if no module is found.
    """
    # ── BFS through spec connections ──
    visited: set[str] = {element_id}
    queue: list[str] = [element_id]
    while queue:
        current_id = queue.pop(0)
        try:
            current = storage.read_element(current_id)
        except Exception:
            continue

        # Check relationships for module targets
        for entries in (current.relationships or {}).values():
            for entry in entries:
                if entry.target in visited:
                    continue
                visited.add(entry.target)
                try:
                    target = storage.read_element(entry.target)
                    if target.aspect == "modules":
                        return target.id
                    queue.append(entry.target)
                except Exception:
                    pass

        # Walk parent
        if current.parent and current.parent not in visited:
            visited.add(current.parent)
            queue.append(current.parent)

        # Walk derived_from
        for src_id in current.derived_from or []:
            if src_id not in visited:
                visited.add(src_id)
                queue.append(src_id)

    # ── Fallback: first non-sources aspect ──
    aspects: set[str] = set()
    for e in storage.list_all():
        if e.aspect and e.aspect != "sources":
            aspects.add(e.aspect)
    return sorted(aspects)[0] if aspects else "?"


# ======================================================================
# Delegation tools (src.agents.delegation) — agent-facing wrappers around
# DelegationService; see delegation.py's module docstring for the full
# decompose/select/delegate/accept protocol these implement.
# Kept out of the server-mediated-only write tools on purpose — those
# must never reach an agent (see docs/PLUGINS.md).
# ======================================================================


# ======================================================================
# ToolDef — JSON Schema for function calling
# ======================================================================


RO_TOOLS: list[ToolDef] = [
    ToolDef(
        name="read_element",
        description="[Spec] Read an element by ID. Use deep=true to also get children, parent, and relationship targets in one call. Returns aspect, element_type, title, status, parent, children, relationships, content.",
        parameters=_params(
            {
                "element_id": {"type": "string", "description": "Element ID"},
                "deep": {
                    "type": "boolean",
                    "description": "If true, also returns children, parent, and relationship targets (full context in one call)",
                },
            },
            ["element_id"],
        ),
    ),
    ToolDef(
        name="list_aspect",
        description="[Spec] List all elements of an aspect with optional pagination (REQ-003).",
        parameters=_params(
            {
                "aspect_name": {"type": "string", "description": "Aspect name"},
                "offset": {
                    "type": "integer",
                    "description": "Number of results to skip (default 0)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 0 = all)",
                },
            },
            ["aspect_name"],
        ),
    ),
    ToolDef(
        name="list_all_elements",
        description=(
            "[Spec] List all project elements with optional pagination (REQ-003). "
            "Summary fields only (id, aspect, element_type, title, status, parent, "
            "children, relationships, derived_from, covered_by, tags) — element "
            "attributes are NOT included; get them from element_attributes."
        ),
        parameters=_params(
            {
                "offset": {
                    "type": "integer",
                    "description": "Number of results to skip (default 0)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 0 = all)",
                },
                "unlinked_only": {
                    "type": "boolean",
                    "description": "Only return elements with no incoming or "
                    "outgoing relationships (default false)",
                },
                "fields": {
                    "type": "string",
                    "description": "'tree' — only id, title, status, element_type, "
                    "aspect, parent, children, is_unlinked, "
                    "has_suspect_relationships (no relationships, tags, "
                    "covered_by, derived_from). Omit for the full summary",
                },
            },
        ),
    ),
    ToolDef(
        name="element_attributes",
        description=(
            "[Spec] Attributes of specific elements — the part list_all_elements "
            "deliberately leaves out. Returns {attributes: {id: {...}}, count, "
            "missing}. Pass the ids you need; omitting element_ids returns every "
            "element's attributes and is as heavy as it sounds."
        ),
        parameters=_params(
            {
                "element_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Element ids to fetch attributes for "
                    "(omit for all elements)",
                },
            },
        ),
    ),
    ToolDef(
        name="search_elements",
        description=(
            "[Spec] Full-text search by ID, title, and content with optional "
            "pagination (REQ-003). Substring match over the model's own "
            "elements only — it never touches the semantic code index; "
            "for natural-language search over the codebase use "
            "search_semantic instead."
        ),
        parameters=_params(
            {
                "query": {"type": "string", "description": "Search query"},
                "offset": {
                    "type": "integer",
                    "description": "Number of results to skip (default 0)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 0 = all)",
                },
            },
            ["query"],
        ),
    ),
    ToolDef(
        name="find_related",
        description="[Spec] Find elements related to the specified one.",
        parameters=_params(
            {"element_id": {"type": "string", "description": "Element ID"}},
            ["element_id"],
        ),
    ),
    ToolDef(
        name="get_lineage",
        description=(
            "[Spec] Full transitive ancestor/descendant lineage of an element "
            "(WID-062), grouped by direction and relationship type."
        ),
        parameters=_params(
            {"element_id": {"type": "string", "description": "Element ID"}},
            ["element_id"],
        ),
    ),
    ToolDef(
        name="get_methodology",
        description="[Spec] Get the methodology description.",
        parameters=_params({}),
    ),
    ToolDef(
        name="run_validate",
        description="[Spec] Run MCP specification validation.",
        parameters=_params(
            {
                "request_id": {
                    "type": "string",
                    "description": "Stable identity for safe retry; a call joins the active run whatever its id.",
                },
                "acknowledge_failed": {
                    "type": "boolean",
                    "description": "Release a held failed run and start one new run.",
                },
            }
        ),
    ),
    ToolDef(
        name="run_metrics",
        description="[Spec] Compute connectivity metrics.",
        parameters=_params(
            {
                "host": {
                    "type": "string",
                    "description": "Host id for the run figures",
                },
                "aspect": {
                    "type": "string",
                    "description": "Return only this aspect's dashboard figures ('*' = whole model)",
                },
            }
        ),
    ),
    ToolDef(
        name="code_bindings",
        description="[Spec] An element's @implements code bindings (path, line, symbol, language, revision, drift); a MOD aggregates its children.",
        parameters=_params(
            {
                "element_id": {"type": "string", "description": "Element ID"},
                "element_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Batch form: many element IDs in one call; the answer is {by_element: {id: answer}}",
                },
            },
            [],
        ),
    ),
    ToolDef(
        name="coverage_divergence",
        description="[Spec] Model/code divergence sections of the coverage report.",
        parameters=_params({}),
    ),
    ToolDef(
        name="stale_code_paths",
        description="[Spec] Report elements whose declared code_locations or provenance.source name nonexistent files.",
        parameters=_params({}),
    ),
    # get_context_for_file: both schema AND handler are
    # plugin-owned — a plugin's own register_mcp_tool_schemas() adds them
    # back (readonly=True) when installed, so tools/list genuinely shows
    # no plugin-owned tools without a plugin installed (see
    # docs/PLUGINS.md).
]

from src.agents.tools_code import CODE_RO_TOOLS, add_code_tools_handlers  # noqa: E402
from src.agents.tools_questions import (
    QUESTIONS_RO_TOOLS,
    QUESTIONS_RW_TOOLS,
    add_question_tools_handlers,
)
from src.agents.tools_skills import (  # noqa: E402
    SKILLS_RO_TOOLS,
    add_skill_tools_handlers,
)

RO_TOOLS.extend(CODE_RO_TOOLS)
RO_TOOLS.extend(QUESTIONS_RO_TOOLS)
# Levels 2 and 3 of the skills catalog: read-only, and only ever reached by
# a role's own explicit call — the prompt itself carries level 1 alone
# (COM-051).
RO_TOOLS.extend(SKILLS_RO_TOOLS)

RW_TOOLS: list[ToolDef] = [
    ToolDef(
        name="allocate_id",
        description=(
            "Reserve and return the next free id for a prefix (e.g. 'MOD', "
            "'REQ'), without writing an element. Use when you need the id "
            "before creating the element (e.g. to reference it from a "
            "sibling in the same turn) instead of guessing 'max + 1' "
            "yourself."
        ),
        parameters=_params(
            {"prefix": {"type": "string", "description": "Id prefix, e.g. 'MOD'"}},
            ["prefix"],
        ),
    ),
    ToolDef(
        name="write_element",
        description="Create or update an element.",
        parameters=_params(
            {
                "aspect": {"type": "string", "description": "Aspect name"},
                "element_type": {"type": "string", "description": "Element type"},
                "id": {"type": "string", "description": "Unique ID"},
                "title": {"type": "string", "description": "Element title"},
                "content": {"type": "string", "description": "Markdown description"},
                "parent": {
                    "type": "string",
                    "description": "Parent ID (optional)",
                },
                "children": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Child element IDs",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tags",
                },
                "status": {
                    "type": "string",
                    "description": "draft, reviewed, confirmed, deprecated",
                },
                "provenance_source": {
                    "type": "string",
                    "description": "Source file of the requirement (for traceability)",
                },
                "provenance_sources": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Every source file path the element is built from",
                },
                "provenance_symbol": {
                    "type": "string",
                    "description": "Primary stable symbol anchor (path::symbol, path::Class.method, or path::METHOD /route)",
                },
                "provenance_symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Every stable symbol anchor the element is anchored to",
                },
                "derived_from": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "IDs of source requirements (SRC-*) from which the element is derived",
                },
                "attributes": {
                    "type": "object",
                    "description": (
                        "Type-specific attributes declared by the methodology "
                        "for this element type; see get_methodology"
                    ),
                },
                "from_actor": {
                    "type": "string",
                    "description": "Operator writes only: human:owner when relaying the owner's instruction (needs note)",
                },
                "note": {
                    "type": "string",
                    "description": "Quote of the owner's instruction (operator writes from human:owner)",
                },
                "intent": {
                    "type": "string",
                    "enum": ["create", "update"],
                    "description": (
                        "create a new element or update an existing one; the "
                        "answer carries merged=true and the existing id when a "
                        "create was merged into a same-titled element"
                    ),
                },
            },
            ["aspect", "element_type", "id", "title", "derived_from", "intent"],
        ),
    ),
    ToolDef(
        name="write_elements",
        description=(
            "Write a list of elements in one call (each item takes the "
            "write_element arguments); the index is updated incrementally."
        ),
        parameters=_params(
            {
                "elements": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "write_element argument objects",
                },
            },
            ["elements"],
        ),
    ),
    ToolDef(
        name="delete_element",
        description="Delete an element by ID. force=true requires human confirmation to delete protected sources.",
        parameters=_params(
            {
                "element_id": {"type": "string", "description": "Element ID"},
                "force": {
                    "type": "boolean",
                    "description": "Human confirmed deletion in the VS Code or web UI dialog",
                },
            },
            ["element_id"],
        ),
    ),
    ToolDef(
        name="cleanup_deprecated_sources",
        description=(
            "Select deprecated, or confirmed and released, sources of any kind "
            "whose linked elements are all confirmed or deprecated. Dry-run by "
            "default; approved=true (owner approval, once per batch) deletes them."
        ),
        parameters=_params(
            {
                "approved": {
                    "type": "boolean",
                    "description": "Owner approval: delete the selected batch",
                },
            },
            [],
        ),
    ),
    ToolDef(
        name="add_relationship",
        description="Add a relationship between elements.",
        parameters=_params(
            {
                "source_id": {"type": "string", "description": "Source element ID"},
                "rel_type": {"type": "string", "description": "Relationship type"},
                "target_id": {"type": "string", "description": "Target element ID"},
                "role": {"type": "string", "description": "Role in the relationship"},
            },
            ["source_id", "rel_type", "target_id"],
        ),
    ),
    ToolDef(
        name="remove_relationship",
        description="Remove a relationship.",
        parameters=_params(
            {
                "source_id": {"type": "string"},
                "rel_type": {"type": "string"},
                "target_id": {"type": "string"},
            },
            ["source_id", "rel_type", "target_id"],
        ),
    ),
    ToolDef(
        name="confirm_relationship",
        description=(
            "Confirm a relationship, clearing its suspect-link state "
            "(ENT-002, FIE-027): re-takes both endpoints' content "
            "snapshots, refreshes linked_at, and records confirmed_by/"
            "confirmed_at."
        ),
        parameters=_params(
            {
                "source_id": {"type": "string"},
                "rel_type": {"type": "string"},
                "target_id": {"type": "string"},
                "confirmed_by": {
                    "type": "string",
                    "description": "Confirming user's identity",
                },
            },
            ["source_id", "rel_type", "target_id", "confirmed_by"],
        ),
    ),
    ToolDef(
        name="sync_code_locations",
        description="[Spec] Repair moved code_locations and provenance.source paths when a single matching file exists, keeping deleted files reported.",
        parameters=_params(
            {
                "drop_missing": {
                    "type": "boolean",
                    "description": "Drop nonexistent code_locations entries instead of keeping them reported (default false)",
                },
            }
        ),
    ),
    ToolDef(
        name="request_clarification",
        description="Request clarification from a person: files a question with answer options in the Inbox and does not block work.",
        parameters=_params(
            {
                "project_path": {
                    "type": "string",
                    "description": "Path to project root",
                },
                "agent": {
                    "type": "string",
                    "description": "Get answers from a specific agent (Agent 1 / Agent 2)",
                },
                "question": {"type": "string", "description": "Question text"},
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Answer options for the user to choose from (required, non-empty)",
                },
            },
            ["project_path", "agent", "question", "options"],
        ),
    ),
    # report_complete/escalate/cleanup_fixed_bugs/notify_analysts_confirmed/
    # fix_bugs_parallel/set_log_config: both schema AND handler are
    # plugin-owned — see docs/PLUGINS.md.
]

RW_TOOLS.extend(QUESTIONS_RW_TOOLS)


from src.agents.open_core_analysis import ANALYSIS_TOOL_DEFS  # noqa: E402

RW_TOOLS.extend(ANALYSIS_TOOL_DEFS)


from src.agents.tools_atlas import ATLAS_RW_TOOLS  # noqa: E402

RW_TOOLS.extend(ATLAS_RW_TOOLS)

# plan_change/select_assignee/delegate_task/accept_result/compose_team
# (manager/delegation tools) and run_cycle/run_log_analysis/ingest_bugs/
# update_spec_from_bugs (cycle tools) are plugin-owned, schema and
# handler both — see docs/PLUGINS.md. What used to be DELEGATION_TOOLS/
# CYCLE_TOOLS module-level lists here no longer exist; a plugin supplies
# their schemas via register_mcp_tool_schemas().


def get_tool_definitions(writable: bool = False) -> list[ToolDef]:
    """Get ToolDefs. writable=True — all tools, otherwise only read-only."""
    if writable:
        return RO_TOOLS + RW_TOOLS
    return RO_TOOLS


# Handler dicts: tool name -> async callable


# Plugin-provided handlers merged into the read-only set (see
# build_read_only_handlers); build_all_handlers does not merge them again.
_RO_PLUGIN_TOOL_NAMES = (
    "get_context_for_file",
    "search_code",
    "read_file",
    "get_file_tree",
    "read_lints",
    "annotate_code",
    "search_symbol",
    "search_semantic",
)


@implements("COM-2375")
@implements("COM-001", note="check_handler_arguments")
def guard_argument_mismatch(handlers: dict[str, Callable]) -> dict[str, Callable]:
    """Wrap every handler so an argument mismatch becomes a tool error.

    Unknown, misspelled or missing arguments yield an error dict naming the
    unknown arguments and the expected parameters instead of raising.


    """

    def _wrap(name: str, fn: Callable) -> Callable:
        if getattr(fn, "_argument_guarded", False):
            return fn
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return fn
        params = sig.parameters
        if any(p.kind is p.VAR_KEYWORD for p in params.values()):
            return fn
        expected = [
            p.name
            for p in params.values()
            if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
        ]
        required = [
            p.name
            for p in params.values()
            if p.default is p.empty
            and p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
        ]

        def guarded(*args, **kwargs):
            try:
                sig.bind(*args, **kwargs)
            except TypeError:
                unknown = sorted(k for k in kwargs if k not in expected)
                missing = [r for r in required if r not in kwargs][
                    : max(0, len(required) - len(args))
                ]
                parts = []
                if unknown:
                    parts.append(f"unknown argument(s) {', '.join(unknown)}")
                if missing:
                    parts.append(f"missing required argument(s) {', '.join(missing)}")
                if not parts:
                    parts.append("arguments do not match")
                return {
                    "error": f"{name}: {'; '.join(parts)}; accepted arguments: "
                    f"{', '.join(expected) or 'none'}",
                    "unknown_arguments": unknown,
                    "missing_arguments": missing,
                    "expected_parameters": expected,
                    "required_parameters": required,
                }
            return fn(*args, **kwargs)

        guarded._argument_guarded = True  # type: ignore[attr-defined]
        return guarded

    return {n: _wrap(n, f) for n, f in handlers.items()}


def build_read_only_handlers(
    storage: StorageAdapter,
    methodology: Methodology,
    source_dir: str | None = None,
    spawner: Callable | None = None,
    agent_for_compact=None,
    srs_template_path: str = "srs_template.yaml",
) -> dict[str, Callable]:
    """Build a handler dict for read-only tools."""
    sd = source_dir or ""
    handlers: dict[str, Callable] = {
        "read_element": lambda element_id, deep=False: read_element(
            storage, element_id, deep
        ),
        "list_aspect": lambda aspect_name, offset=0, limit=0: list_aspect(
            storage, aspect_name, offset=offset, limit=limit
        ),
        "list_all_elements": lambda offset=0, limit=0, unlinked_only=False, fields="": (
            list_all_elements(
                storage,
                offset=offset,
                limit=limit,
                unlinked_only=unlinked_only,
                fields=fields,
            )
        ),
        "element_attributes": lambda element_ids=None: element_attributes(
            storage, element_ids=element_ids
        ),
        "search_elements": lambda query, offset=0, limit=0: search_elements(
            storage, query, offset=offset, limit=limit
        ),
        "find_related": lambda element_id: find_related(storage, element_id),
        "get_lineage": lambda element_id: get_lineage(storage, element_id),
        "get_methodology": lambda **__: get_methodology_tool(methodology),
        "run_validate": lambda request_id=None, acknowledge_failed=False, **__: (
            run_validate_tool(storage, methodology, request_id, acknowledge_failed)
        ),
        "run_metrics": lambda host=None, aspect=None, **__: run_metrics_tool(
            storage, host, aspect
        ),
        "code_bindings": lambda element_id=None, element_ids=None, **__: (
            code_bindings_batch_tool(storage, element_ids)
            if element_ids is not None
            else code_bindings_tool(storage, element_id or "")
        ),
        "coverage_divergence": lambda aspect=None, **__: coverage_divergence_tool(
            storage, aspect
        ),
        "stale_code_paths": lambda **__: stale_code_paths_tool(storage),
    }
    add_question_tools_handlers(handlers, sd)
    # The explicit way into levels 2 and 3 of the skills catalog (COM-051).
    add_skill_tools_handlers(handlers, sd)
    add_code_tools_handlers(
        handlers,
        storage,
        methodology,
        sd,
        spawner,
        agent_for_compact,
        srs_template_path,
    )

    # Plugin-provided handlers for the RO_TOOLS/CODE_RO_TOOLS entries
    # whose implementation is plugin-owned — only these (read-only, or
    # already write-capable-in-read-only-mode, e.g.
    # verify_implements/annotate_code) names, never a plugin's true
    # WRITE tools (plan_change, fix_bugs_parallel, ...), which must stay
    # absent from a read-only handler set.
    # The code-index tools among them: whatever they answer is put through the
    # shared ignore list of COM-267 before an agent — or a criterion's evidence
    # pack — ever sees it.
    _CODE_INDEX_TOOL_NAMES = (
        "search_code",
        "search_semantic",
        "search_symbol",
        "get_file_tree",
    )
    try:
        from pathlib import Path

        from src.hooks import get_plugins, merge_plugin_tools

        pp = str(Path(sd).parent) if sd else ""
        for plugin in get_plugins():
            try:
                extra = plugin.register_mcp_tools(storage, pp)
            except Exception:
                continue
            for name in _RO_PLUGIN_TOOL_NAMES:
                if name in (extra or {}):
                    handler = extra[name]
                    # COM-267: the code index answers through the same shared
                    # ignore list the criterion evidence pack collects with, so
                    # a vendored bundle cannot be indexed into any ranking.
                    if name in _CODE_INDEX_TOOL_NAMES:
                        handler = guard_code_index_handler(handler)
                    merge_plugin_tools(handlers, {name: handler}, plugin)
    except ImportError:
        pass

    return guard_argument_mismatch(handlers)


@implements("COM-1103", note="the tool's refusal dict is returned unchanged")
def build_all_handlers(
    storage: StorageAdapter,
    methodology: Methodology,
    source_dir: str | None = None,
    spawner: Callable | None = None,
    agent_for_compact=None,
    srs_template_path: str = "srs_template.yaml",
    ci_threshold: float = 0.7,
) -> dict[str, Callable]:
    """Build a handler dict for all tools (read + write).

    A set of write-capable manager tools (``plan_change``,
    ``select_assignee``, ``delegate_task``, ``accept_result``,
    ``compose_team``, ``escalate``, ``report_complete``,
    ``cleanup_fixed_bugs``, ``notify_analysts_confirmed``,
    ``fix_bugs_parallel``, ``set_log_config``) is
    plugin-owned — they are no longer wired here; a plugin registers
    them (when installed) via the generic
    ``plugin.register_mcp_tools(storage, pp)`` call below.
    """
    _sd = source_dir or ""

    handlers = build_read_only_handlers(
        storage, methodology, source_dir, spawner, agent_for_compact, srs_template_path
    )
    handlers.update(
        {
            "write_element": lambda **kw: write_element_tool(
                storage, methodology, **kw
            ),
            "write_elements": lambda **kw: write_elements_tool(
                storage, methodology, **kw
            ),
            "allocate_id": lambda prefix, project_key=None, project_path=None: (
                allocate_id_tool(storage, prefix, project_key, project_path)
            ),
            "delete_element": lambda element_id, force=False, project_key=None, project_path=None: (
                delete_element_tool(
                    storage, element_id, force, project_key, project_path
                )
            ),
            "cleanup_deprecated_sources": lambda approved=False: (
                cleanup_deprecated_sources_tool(storage, approved)
            ),
            "add_relationship": lambda **kw: add_relationship_tool(
                storage, **kw, methodology=methodology
            ),
            "remove_relationship": lambda **kw: remove_relationship_tool(storage, **kw),
            "confirm_relationship": lambda **kw: confirm_relationship_tool(
                storage, **kw
            ),
            "sync_code_locations": lambda drop_missing=False, **__: (
                sync_code_locations_tool(storage, drop_missing=drop_missing)
            ),
        }
    )
    add_question_tools_handlers(handlers, _sd)
    from src.agents.tools_atlas import add_atlas_tools_handlers

    add_atlas_tools_handlers(handlers, storage, methodology)

    # Plugin-provided tools (discovered via hooks — cycle tools and
    # manager tools such as plan_change/select_assignee/delegate_task/
    # accept_result/compose_team/escalate/report_complete/
    # cleanup_fixed_bugs/notify_analysts_confirmed/fix_bugs_parallel/
    # set_log_config; see docs/PLUGINS.md).
    # Derive project path from source_dir: source_dir is typically
    #   "{project_path}/source", so parent is the project root.
    try:
        from pathlib import Path

        from src.hooks import get_plugins, merge_plugin_tools

        pp = str(Path(_sd).parent) if _sd else ""
        for plugin in get_plugins():
            try:
                extra = plugin.register_mcp_tools(storage, pp)
            except Exception:
                continue
            merge_plugin_tools(
                handlers,
                {
                    n: f
                    for n, f in (extra or {}).items()
                    if n not in _RO_PLUGIN_TOOL_NAMES
                },
                plugin,
            )
    except ImportError:
        pass

    return guard_argument_mismatch(handlers)
