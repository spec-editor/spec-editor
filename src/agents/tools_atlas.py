"""Atlas editing tools: revision-checked writes with a delta v2 acknowledgement.

New tools beside the unchanged agent write tools: they never merge by title,
never write without an ``expected_revision`` and answer a
:class:`WriteAcknowledgement` computed from the same transaction.




"""

import uuid
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from src.config.methodology import Methodology
from src.journal.context import status_provenance
from src.providers.base import ToolDef
from src.providers.base import make_tool_params as _params
from src.storage.adapter import StorageAdapter
from src.storage.models import (
    Element,
    ElementStatus,
    RelationshipEntry,
    StaleRevisionError,
)
from src.storage.relationships import refresh_snapshot
from src.tracing import implements, implements_module

implements_module("COM-1513", "COM-1514", "COM-1515")


@implements("COM-1514")
class WriteAcknowledgement(BaseModel):
    """Delta v2 of one atlas write: what changed and the new revision."""

    status: str = "ok"
    revision: str
    delta: dict[str, Any] = Field(default_factory=dict)


def _ack(previous: str, revision: str, **delta: Any) -> dict:
    full = {
        "version": 2,
        "previousRevision": previous,
        "created": [],
        "updated": [],
        "deleted": [],
        "relationshipsAdded": [],
        "relationshipsRemoved": [],
    }
    full.update(delta)
    return WriteAcknowledgement(revision=revision, delta=full).model_dump()


def _refusal(code: str, message: str, **extra: Any) -> dict:
    return {"status": "refused", "code": code, "message": message, **extra}


def _stale(exc: StaleRevisionError) -> dict:
    return _refusal(
        "stale_revision",
        str(exc),
        currentRevision=exc.current,
        changedElements=exc.changed,
    )


def _revisioned(storage: StorageAdapter) -> Any:
    """The storage seen as its revision-aware implementation (``_guard``
    checks ``apply_with_revision`` exists before any call goes through)."""
    return storage


def _guard(
    storage: StorageAdapter, expected: str, touched: list[str] | None = None
) -> dict | None:
    """A refusal when the storage has no revisions or a ``touched`` element
    changed after ``expected``; a write elsewhere does not refuse."""
    if not hasattr(storage, "apply_with_revision"):
        return _refusal("unsupported", "storage has no revision support")
    current = _revisioned(storage).current_revision()
    if expected != current:
        changed = _revisioned(storage).changed_since(expected, touched or [])
        if changed:
            return _stale(StaleRevisionError(expected, current, changed))
    return None


@implements("COM-1514")
async def atlas_allocate_id_tool(
    storage: StorageAdapter, aspect: str, element_type: str
) -> dict:
    """Reserve an id for a new element of ``element_type``; the revision is unchanged."""
    from src.agents.tools import _type_id_prefix

    try:
        new_id = storage.allocate_id(_type_id_prefix(storage, aspect, element_type))
    except Exception as exc:
        return _refusal("allocate_failed", str(exc))
    revision = (
        storage.current_revision() if hasattr(storage, "current_revision") else ""
    )
    return {"status": "ok", "id": new_id, "revision": revision}


@implements(
    "COM-1514", "REQ-200", note="model_copy does not validate: a raw str status"
)
async def atlas_write_element_tool(
    storage: StorageAdapter,
    intent: str,
    expected_revision: str,
    id: str,
    aspect: str = "",
    element_type: str = "",
    title: str | None = None,
    content: str | None = None,
    parent: str | None = None,
    tags: list[str] | None = None,
    status: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> dict:
    """Create (allocated id, never merged by title) or update (provided fields only)."""
    if intent not in ("create", "update"):
        return _refusal("bad_intent", "intent must be 'create' or 'update'")
    if (refusal := _guard(storage, expected_revision, [id])) is not None:
        return refusal

    # broke every Atlas edit at write time ('str' has no attribute 'value').
    try:
        status_value = ElementStatus(status) if status else None
    except ValueError:
        return _refusal("bad_status", f"Unknown status '{status}'")
    if intent == "create":
        if storage.exists(id):
            return _refusal(
                "id_taken", f"Id '{id}' is taken; create never merges by title"
            )
        if not (aspect and element_type and title):
            return _refusal(
                "missing_fields", "create needs aspect, element_type and title"
            )
        element = Element(
            aspect=aspect,
            element_type=element_type,
            id=id,
            title=title,
            content=content or "",
            parent=parent,
            tags=tags or [],
            attributes=attributes or {},
        )
        if status_value:
            element.status = status_value
    else:
        try:
            stored = storage.read_element(id)
        except KeyError:
            return _refusal("not_found", f"Element '{id}' not found")
        update: dict[str, Any] = {}
        for name, value in (
            ("title", title),
            ("content", content),
            ("parent", parent),
            ("tags", tags),
            ("status", status_value),
        ):
            if value is not None:
                update[name] = value
        if attributes is not None:
            update["attributes"] = {**stored.attributes, **attributes}
        element = stored.model_copy(update=update)
    try:
        _, revision = _revisioned(storage).apply_with_revision(
            expected_revision, element, intent, **status_provenance()
        )
    except StaleRevisionError as exc:
        return _stale(exc)
    except Exception as exc:
        return _refusal("write_refused", str(exc))
    key = "created" if intent == "create" else "updated"
    return _ack(expected_revision, revision, **{key: [id]})


@implements("COM-1514")
async def atlas_delete_element_tool(
    storage: StorageAdapter, expected_revision: str, element_id: str
) -> dict:
    """Delete through the storage cascade, only at the expected revision."""
    if (refusal := _guard(storage, expected_revision, [element_id])) is not None:
        return refusal
    if not storage.exists(element_id):
        return _refusal("not_found", f"Element '{element_id}' not found")
    try:
        _, revision = _revisioned(storage).delete_with_revision(
            expected_revision, element_id
        )
    except StaleRevisionError as exc:
        return _stale(exc)
    return _ack(expected_revision, revision, deleted=[element_id])


@implements("REQ-154")
def _rule_violation(
    storage: StorageAdapter,
    methodology: Methodology | None,
    source: Element,
    target: Element,
    rel_type: str,
) -> str | None:
    """The methodology rule (ends or cardinality) the new record breaks, if any.

    A name such as ``depends_on`` or ``consists_of`` is declared by several
    aspects; the declaration whose source aspects admit the source is the one
    that applies (SRC-BUG-996).


    """
    declared = [
        rt
        for aspect in (methodology.aspects if methodology else [])
        for rt in aspect.relationship_types
        if rt.name == rel_type
    ]
    source_rules = [
        d for d in declared if not d.source_aspects or source.aspect in d.source_aspects
    ]
    rt = next(
        (
            d
            for d in source_rules
            if not d.target_aspects or target.aspect in d.target_aspects
        ),
        source_rules[0] if source_rules else declared[0] if declared else None,
    )
    if rt is None:
        return (
            f"rule: relationship type '{rel_type}' is not declared by the methodology"
        )
    if rt.source_aspects and source.aspect not in rt.source_aspects:
        return (
            f"rule: '{rel_type}' source aspect must be one of "
            f"{', '.join(rt.source_aspects)}, got '{source.aspect}'"
        )
    if rt.target_aspects and target.aspect not in rt.target_aspects:
        return (
            f"rule: '{rel_type}' target aspect must be one of "
            f"{', '.join(rt.target_aspects)}, got '{target.aspect}'"
        )
    if rt.cardinality in ("1-to-1", "1-to-many"):
        for e in storage.list_all():
            if e.id != source.id and any(
                r.target == target.id for r in e.relationships.get(rel_type, [])
            ):
                return (
                    f"rule: cardinality {rt.cardinality} of '{rel_type}': "
                    f"'{target.id}' is already the target of '{e.id}'"
                )
    if rt.cardinality == "1-to-1" and source.relationships.get(rel_type):
        return (
            f"rule: cardinality 1-to-1 of '{rel_type}': "
            f"'{source.id}' already has a target"
        )
    return None


@implements("COM-1515", "COM-2458")
async def atlas_add_relationship_tool(
    storage: StorageAdapter,
    expected_revision: str,
    source_id: str,
    rel_type: str,
    target_id: str,
    role: str = "relates_to",
    methodology: Methodology | None = None,
) -> dict:
    """Add one exact relationship record with its own record id.

    Parallel records between the same ends are kept apart, never collapsed.


    """
    touched = [source_id, target_id]
    if (refusal := _guard(storage, expected_revision, touched)) is not None:
        return refusal
    try:
        source = storage.read_element(source_id)
        target = storage.read_element(target_id)
    except KeyError as exc:
        return _refusal("not_found", f"Element {exc} not found")
    if rel_type == "violates":
        from src.storage.violates import refuse_self_violates

        if refusal_msg := refuse_self_violates(source_id, target_id):
            return _refusal("self_violates", refusal_msg)
    if rule := _rule_violation(storage, methodology, source, target, rel_type):
        return _refusal("methodology_rule", rule)
    entry = RelationshipEntry(
        role=role, target=target_id, record_id=uuid.uuid4().hex[:12]
    )
    try:
        refresh_snapshot(entry, source, target)
    except Exception:
        pass
    source.relationships.setdefault(rel_type, []).append(entry)
    try:
        _, revision = _revisioned(storage).apply_with_revision(
            expected_revision, source, "update", **status_provenance()
        )
    except StaleRevisionError as exc:
        return _stale(exc)
    except Exception as exc:
        return _refusal("write_refused", str(exc))
    record = {
        "recordId": entry.record_id,
        "source": source_id,
        "type": rel_type,
        "role": role,
        "target": target_id,
    }
    return _ack(expected_revision, revision, relationshipsAdded=[record])


@implements("COM-1515")
async def atlas_remove_relationship_tool(
    storage: StorageAdapter,
    expected_revision: str,
    source_id: str,
    record_id: str,
) -> dict:
    """Remove exactly the record ``record_id``; parallel records stay."""
    if (refusal := _guard(storage, expected_revision, [source_id])) is not None:
        return refusal
    try:
        source = storage.read_element(source_id)
    except KeyError:
        return _refusal("not_found", f"Element '{source_id}' not found")
    removed = None
    for rel_type, entries in list(source.relationships.items()):
        for entry in entries:
            if entry.record_id == record_id:
                removed = {
                    "recordId": record_id,
                    "source": source_id,
                    "type": rel_type,
                    "role": entry.role,
                    "target": entry.target,
                }
                entries.remove(entry)
                break
        if removed:
            if not entries:
                del source.relationships[rel_type]
            break
    if removed is None:
        return _refusal("not_found", f"Relationship record '{record_id}' not found")
    try:
        _, revision = _revisioned(storage).apply_with_revision(
            expected_revision, source, "update", **status_provenance()
        )
    except StaleRevisionError as exc:
        return _stale(exc)
    return _ack(expected_revision, revision, relationshipsRemoved=[removed])


_REV = {"type": "string", "description": "Revision the client last saw"}

ATLAS_RW_TOOLS: list[ToolDef] = [
    ToolDef(
        name="atlas_allocate_id",
        description="Reserve an id for a new element; the revision is unchanged.",
        parameters=_params(
            {"aspect": {"type": "string"}, "element_type": {"type": "string"}},
            ["aspect", "element_type"],
        ),
    ),
    ToolDef(
        name="atlas_write_element",
        description=(
            "Create (allocated id, refused when taken, never merged by title) or "
            "update (only provided fields change) an element at expected_revision."
        ),
        parameters=_params(
            {
                "intent": {"type": "string", "enum": ["create", "update"]},
                "expected_revision": _REV,
                "id": {"type": "string"},
                "aspect": {"type": "string"},
                "element_type": {"type": "string"},
                "title": {"type": "string"},
                "content": {"type": "string"},
                "parent": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "status": {"type": "string"},
                "attributes": {"type": "object"},
            },
            ["intent", "expected_revision", "id"],
        ),
    ),
    ToolDef(
        name="atlas_delete_element",
        description="Delete an element with the storage cascade at expected_revision.",
        parameters=_params(
            {"expected_revision": _REV, "element_id": {"type": "string"}},
            ["expected_revision", "element_id"],
        ),
    ),
    ToolDef(
        name="atlas_add_relationship",
        description="Add one exact relationship record (own record id) at expected_revision.",
        parameters=_params(
            {
                "expected_revision": _REV,
                "source_id": {"type": "string"},
                "rel_type": {"type": "string"},
                "target_id": {"type": "string"},
                "role": {"type": "string"},
            },
            ["expected_revision", "source_id", "rel_type", "target_id"],
        ),
    ),
    ToolDef(
        name="atlas_remove_relationship",
        description="Remove one relationship record by record id at expected_revision.",
        parameters=_params(
            {
                "expected_revision": _REV,
                "source_id": {"type": "string"},
                "record_id": {"type": "string"},
            },
            ["expected_revision", "source_id", "record_id"],
        ),
    ),
]

ATLAS_TOOL_NAMES = frozenset(t.name for t in ATLAS_RW_TOOLS)


@implements("COM-1514")
def add_atlas_tools_handlers(
    handlers: dict[str, Callable], storage: StorageAdapter, methodology: Methodology
) -> None:
    """Register the atlas handlers; MCP and HTTP share these callables."""
    handlers.update(
        {
            "atlas_allocate_id": lambda **kw: atlas_allocate_id_tool(storage, **kw),
            "atlas_write_element": lambda **kw: atlas_write_element_tool(storage, **kw),
            "atlas_delete_element": lambda **kw: atlas_delete_element_tool(
                storage, **kw
            ),
            "atlas_add_relationship": lambda **kw: atlas_add_relationship_tool(
                storage, methodology=methodology, **kw
            ),
            "atlas_remove_relationship": lambda **kw: atlas_remove_relationship_tool(
                storage, **kw
            ),
        }
    )
