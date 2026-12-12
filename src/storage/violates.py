"""Read-only release evidence shared by model validation and explicit migration."""

from collections.abc import Callable, Iterable
from datetime import UTC
from typing import Any

from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-1810")


RELEASE_EVENT_KINDS = ("deployment/recorded", "delivery/blue-promoted")


@implements("COM-1810")
def check_released_violates(
    storage: Any, bug_ids: list[str], released: Callable[[str], str | None]
) -> list[str]:
    """Report each link left on a released bug, without changing the model."""
    stale = []
    for bug_id in bug_ids:
        if not released(bug_id):
            continue
        try:
            source = storage.read_element(bug_id)
        except KeyError:
            continue
        stale += [
            f"{bug_id}->{entry.target}"
            for entry in source.relationships.get("violates", [])
        ]
    return stale


def released_bug_sources(storage: Any, events: Iterable[Any]) -> dict[str, str]:
    """Resolve bug sources from shipped releases/promotions and their derived work items."""
    released = {}
    for event in events:
        payload = event.payload
        promoted = event.kind == "delivery/blue-promoted"
        if not promoted and (
            event.kind != "deployment/recorded"
            or payload.get("purpose") != "release"
            or payload.get("status") != "live"
        ):
            continue
        release = (
            (payload.get("revision") if promoted else None)
            or payload.get("snapshot_revision_id")
            or payload.get("commit")
            or payload.get("version")
            or payload.get("deployment_id")
        )
        if not release:
            continue
        metadata = payload.get("metadata") or {}
        candidates = set(payload.get("source_ids") or metadata.get("source_ids") or [])
        skip = {payload.get("host"), payload.get("deployment_id")}
        for eid in payload.get("element_ids") or event.elements or []:
            if eid in skip:
                continue
            try:
                element = storage.read_element(eid)
            except KeyError:
                continue
            if element.element_type.rsplit(".", 1)[-1] == "source":
                candidates.add(element.id)
            candidates.update(element.derived_from or [])
        for source_id in candidates:
            try:
                source = storage.read_element(source_id)
            except KeyError:
                continue
            if source.element_type.rsplit(".", 1)[-1] == "source":
                released[source_id] = str(release)
    return released


def _done(source: Any, target: Any) -> bool:
    """A link is finished when its source is confirmed/deprecated or its target deprecated."""
    status = lambda e: getattr(e.status, "value", e.status)  # noqa: E731
    return status(source) in ("confirmed", "deprecated") or (
        target is not None and status(target) == "deprecated"
    )


@implements("COM-1808")
def resolve_violates_links(
    storage: Any, resolved_by: str, element_id: str | None = None
) -> list[str]:
    """Set ``resolved_at`` and the confirming plan or version on open violates links.

    Resolves each open link whose source is confirmed or deprecated or whose
    target is deprecated; with ``element_id`` only links of that source or
    onto that target. Links are kept, resolved ones are not touched again.
    Returns ``source->target`` of the links resolved now.


    """
    from copy import deepcopy
    from datetime import datetime

    from src.journal.context import status_provenance

    now = datetime.now(UTC).isoformat()
    resolved: list[str] = []
    for summary in storage.list_all():
        if "violates" not in summary.relationships:
            continue
        source = storage.read_element(summary.id)
        if all(e.resolved_at for e in source.relationships.get("violates", [])):
            continue
        updated = deepcopy(source)
        changed = False
        for entry in updated.relationships["violates"]:
            if entry.resolved_at:
                continue
            if element_id and element_id not in (source.id, entry.target):
                continue
            try:
                target = storage.read_element(entry.target)
            except KeyError:
                target = None
            if _done(source, target):
                entry.resolved_at, entry.resolved_by = now, resolved_by
                resolved.append(f"{source.id}->{entry.target}")
                changed = True
        if changed:
            storage.write_element(
                updated, **status_provenance("agent:delivery-coordinator")
            )
            path = getattr(storage, "_project_path", None)
            for entry in updated.relationships["violates"]:
                if entry.resolved_at != now or entry.resolved_by != resolved_by:
                    continue
                emit_op_event(
                    "delivery/violates-resolved",
                    "info",
                    "delivery/violates-resolved",
                    {
                        "link": {"source": source.id, "target": entry.target},
                        "source": source.id,
                        "resolved_by": resolved_by,
                        "resolved_at": now,
                    },
                    project_path=str(path) if path else None,
                    elements=[source.id, entry.target],
                    element_id="COM-1808",
                    delivery=True,
                    operation="resolve_violates_links",
                )
    return resolved


@implements("COM-2458", "COM-2458.refuse_self_violates")
def refuse_self_violates(source_id: str, target_id: str) -> str | None:
    """Return the refusal message for a violates link from an element to itself."""
    if source_id == target_id:
        return f"A violates relationship from '{source_id}' to itself is refused"
    return None


@implements("COM-2458")
def remove_self_violates(storage: Any) -> list[str]:
    """Remove every existing violates self-link (such as CON-112's) via
    ``remove_relationship_tool`` so removals are journalled; return the element ids.
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    import src.agents.tools as agent_tools

    async def _remove_all() -> list[str]:
        removed: list[str] = []
        for summary in storage.list_all():
            element = storage.read_element(summary.id)
            links = element.relationships.get("violates", [])
            if not any(e.target == element.id for e in links):
                continue
            result = await agent_tools.remove_relationship_tool(
                storage, element.id, "violates", element.id
            )
            if result.get("status") == "ok" and result.get("removed"):
                removed.append(element.id)
        return removed

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_remove_all())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _remove_all()).result()
