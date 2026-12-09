"""ChangeSet construction — spec-only scopes (Phase 6.1e).

:func:`build_changeset` resolves one of three scopes to a set of element
ids, each with the run ids (if any) it should be restricted to, then for
every element collapses *all* matching versions down to the *first*
``before_hash`` and the *last* ``after_hash`` — so an element touched
three times within the same run yields exactly one
:class:`~src.diff.models.ElementDelta`, never three.

Scopes (spec-only — see ``docs/PLUGINS.md``'s "``changeset_get``
override" note for why several other scopes and code deltas are
plugin-only):
  - ``element``  — the element's entire version history.
  - ``run``      — elements touched by exactly this run (from the
    ``element_versions`` projection's per-run index — no other
    projection needed).
  - ``window``   — every element with a version in ``[since_ts, until_ts]``
    (optionally further filtered by ``agent``).

The remaining scopes and code deltas (git-backed, unioned in via
``include_code``) all need plugin-only infrastructure — a plugin
re-registers the ``changeset_get`` MCP tool (same name) with a
``build_changeset`` that supports the full set of scopes and code
deltas, overriding this core, spec-only one when installed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from src.diff.compute import diff_versions
from src.diff.models import ChangeScope, ChangeSet, ChangeSetStats, ElementDelta
from src.journal.projections.element_versions import read_element_versions
from src.storage.content_store import ContentStore
from src.storage.filesystem import shared_storage

VALID_SCOPE_KINDS: frozenset[str] = frozenset({"element", "run", "window"})


def build_changeset(
    project_path: str | Path,
    scope_kind: str,
    scope_id: str | None = None,
    *,
    since_ts: str | None = None,
    until_ts: str | None = None,
    agent: str | None = None,
    include_content: bool = False,
    include_code: bool = True,
    storage: Any = None,
) -> ChangeSet:
    """Build a :class:`ChangeSet` for the given scope.

    ``since_ts``/``until_ts``/``agent`` are additional filters applied on
    top of whatever the scope itself implies (e.g. ``scope_kind="run"``
    plus ``agent=...`` narrows to one agent's versions within that run).
    They are the *only* selector for ``scope_kind="window"``.

    ``include_code`` is accepted for signature compatibility with the plugin's
    extended ``build_changeset`` (see the module docstring) but
    is a no-op here: this core, spec-only implementation never computes
    code deltas, regardless of its value.
    """
    if scope_kind not in VALID_SCOPE_KINDS:
        raise ValueError(
            f"Unknown scope_kind {scope_kind!r}; expected one of "
            f"{sorted(VALID_SCOPE_KINDS)} (a plugin may register further "
            "scope kinds)"
        )

    project_path = Path(project_path)
    scope = ChangeScope(
        kind=scope_kind,  # type: ignore[arg-type]
        id=scope_id,
        since_ts=since_ts,
        until_ts=until_ts,
        agent=agent,
    )

    ev_state = read_element_versions(
        project_path, element_id=scope_id if scope_kind == "element" else None
    )
    elements_state: dict[str, Any] = ev_state.get("elements", {})

    storage = storage or shared_storage(project_path)

    # Validates scope_id up front (raises ValueError if required and
    # missing) even when elements_state is empty — an empty journal must
    # not mask a caller error.
    element_filters = _resolve_scope(ev_state, scope_kind, scope_id)

    schema = getattr(storage, "schema", None)
    blobs = ContentStore(project_path, subdir="blobs")

    deltas: list[ElementDelta] = []
    agents_seen: set[str] = set()
    runs_seen: set[str] = set()

    for element_id in sorted(element_filters):
        run_ids = element_filters[element_id]
        versions = _filtered_versions(
            elements_state,
            element_id,
            run_ids=run_ids,
            since_ts=since_ts,
            until_ts=until_ts,
            agent=agent,
        )
        if not versions:
            continue

        first_version = versions[0]
        last_version = versions[-1]
        before_hash = first_version.get("before_hash")
        after_hash = last_version.get("after_hash")
        net_action = _net_action(versions, before_hash, after_hash)

        # Text mode (the default) reads str, never bytes.
        before_text = (
            cast("str | None", blobs.get(before_hash)) if before_hash else None
        )
        after_text = cast("str | None", blobs.get(after_hash)) if after_hash else None

        delta = diff_versions(
            before_text,
            after_text,
            schema,
            element_id=element_id,
            action=net_action,
            before_hash=before_hash,
            after_hash=after_hash,
            include_content=include_content,
        )
        deltas.append(delta)

        for version in versions:
            if version.get("agent"):
                agents_seen.add(version["agent"])
            if version.get("run_id"):
                runs_seen.add(version["run_id"])

    stats = _compute_stats(deltas, agents_seen, runs_seen)

    return ChangeSet(scope=scope, deltas=deltas, stats=stats)


# ── Scope resolution ──


def _resolve_scope(
    ev_state: dict[str, Any],
    scope_kind: str,
    scope_id: str | None,
) -> dict[str, set[str] | None]:
    """Return ``{element_id: run_ids-or-None}`` for the (spec-only) scope."""
    if scope_kind == "window":
        return dict.fromkeys(ev_state.get("elements", {}))

    if not scope_id:
        raise ValueError(f"scope_id is required for scope_kind={scope_kind!r}")

    if scope_kind == "element":
        return {scope_id: None}

    if scope_kind == "run":
        run_elements = ev_state.get("runs", {}).get(scope_id, {}).get("elements", {})
        return {eid: {scope_id} for eid in run_elements}

    raise AssertionError(f"unreachable scope_kind {scope_kind!r}")  # pragma: no cover


# ── Version filtering + collapsing ──


def _filtered_versions(
    elements_state: dict[str, Any],
    element_id: str,
    *,
    run_ids: set[str] | None,
    since_ts: str | None,
    until_ts: str | None,
    agent: str | None,
) -> list[dict[str, Any]]:
    entry = elements_state.get(element_id)
    if not entry:
        return []
    result = []
    for version in entry.get("versions", []):
        if run_ids is not None and version.get("run_id") not in run_ids:
            continue
        if since_ts is not None and (version.get("ts") or "") < since_ts:
            continue
        if until_ts is not None and (version.get("ts") or "") > until_ts:
            continue
        if agent is not None and version.get("agent") != agent:
            continue
        result.append(version)
    return result  # already ascending by seq (fold appends in journal order)


def _net_action(
    versions: list[dict[str, Any]], before_hash: str | None, after_hash: str | None
) -> str:
    """The net action for a first-before/last-after collapsed set of versions.

    ``merged`` wins outright (it can't be expressed by hash presence alone).
    Otherwise the *last* version's own recorded action decides "deleted" —
    this also covers the create-then-delete-within-scope case (both hashes
    end up ``None``, which on hashes alone would be indistinguishable from
    "nothing happened") — then hash presence decides created/updated;
    "unknown" is reserved for the (should not occur via this path) case of
    no information at all.
    """
    actions = {v.get("action") for v in versions}
    if "merged" in actions:
        return "merged"
    if versions[-1].get("action") == "deleted":
        return "deleted"
    if before_hash is None and after_hash is None:
        return "unknown"
    if before_hash is None:
        return "created"
    if after_hash is None:
        return "deleted"
    return "updated"


def _compute_stats(
    deltas: list[ElementDelta], agents_seen: set[str], runs_seen: set[str]
) -> ChangeSetStats:
    """Element-only stats (Phase 6.1 semantics, unchanged)."""
    stats = ChangeSetStats(agents=sorted(agents_seen), runs=sorted(runs_seen))
    for delta in deltas:
        if delta.action == "created":
            stats.created += 1
        elif delta.action == "updated":
            stats.updated += 1
        elif delta.action == "deleted":
            stats.deleted += 1
        elif delta.action == "merged":
            stats.merged += 1
    return stats
