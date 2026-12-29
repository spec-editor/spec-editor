"""Pydantic data models: elements, relationships, aspects."""

import json
import re
from datetime import date, datetime
from enum import Enum
from typing import Any, Protocol

from pydantic import BaseModel, Field, field_validator, model_validator

from src.storage.content_store import ContentStore
from src.tracing import implements


@implements("REQ-010", "COM-2397", note="(old status values are removed, not read)")
class ElementStatus(str, Enum):
    """Requirements element lifecycle — aligned with STATUSES.md.

    draft ──→ reviewed ──→ tested ──→ confirmed
      │          │
      │          └──→ blocked ──→ draft (PM refine)
      │
      └──→ deprecated (no longer needed / auto-resolved)


    """

    DRAFT = "draft"  # Requires analysis/refinement (analysis-coordinator)
    REVIEWED = "reviewed"  # Ready for implementation (coding agent)

    TESTED = "tested"  # Criteria passed; awaiting post-promotion live evidence
    CONFIRMED = "confirmed"  # Observed working on the live host
    BLOCKED = "blocked"  # Cannot fix, needs PM/analyst refinement
    DEPRECATED = "deprecated"  # No longer relevant / auto-closed


DELIVERED_STATUSES = frozenset({ElementStatus.TESTED, ElementStatus.CONFIRMED})


@implements("REQ-458")
def is_delivered(status: ElementStatus | str) -> bool:
    """True when an element counts as delivered / verification finished.

    The one place that knows which statuses are delivered; a new delivered
    status is added here.


    """
    try:
        return ElementStatus(status) in DELIVERED_STATUSES
    except ValueError:
        return False


@implements("COM-410")
class ElementPathConflictError(Exception):
    """Raised when two or more files exist for the same element id."""

    def __init__(self, element_id: str, paths: list[str]) -> None:
        self.element_id = element_id
        self.paths = list(paths)
        super().__init__(
            f"Element '{element_id}' has {len(self.paths)} files: "
            f"{', '.join(self.paths)}. Refusing to write; no file was touched."
        )


@implements("COM-1513")
class StaleRevisionError(Exception):
    """Raised when a write's expectedRevision is not the current revision.

    Names the current revision; nothing was changed.


    """

    def __init__(
        self, expected: str, current: str, changed: list[str] | None = None
    ) -> None:
        self.expected = expected
        self.current = current
        self.changed = list(changed or [])
        named = (
            f" Changed touched elements: {', '.join(self.changed)}."
            if self.changed
            else ""
        )
        super().__init__(
            f"Stale revision '{expected}': the current revision is "
            f"'{current}'.{named} Nothing was changed."
        )


@implements("COM-446", "COM-447")
class ElementIdConflictError(Exception):
    """Raised when creating a new element whose id is already taken.

    Checked against the model's element-id index (not by comparing file
    paths), so it fires even when the new element's canonical path would
    land in a different parent directory than the existing one.



    """

    def __init__(self, element_id: str) -> None:
        self.element_id = element_id
        super().__init__(
            f"Element with ID '{element_id}' already exists. "
            f"Use a different ID or delete the existing one."
        )


class StatusChangeActorMissingError(ValueError):
    """Raised when a write changes an element's status without naming an actor.

    The write is refused; a status change is always attributable.
    """

    def __init__(self, element_id: str, old_status: str, new_status: str) -> None:
        self.element_id = element_id
        super().__init__(
            f"Cannot change status of '{element_id}' ({old_status} -> {new_status}): "
            f"no actor named. Pass actor= (and run_id=) to write_element."
        )


class DeprecateWithLiveChildrenError(ValueError):
    """Raised when a write deprecates an element that still has live children.

    A child is live while it is not deprecated and still names the element as
    its parent; the same change must re-parent or deprecate each one first.
    """

    def __init__(self, element_id: str, children: list[str]) -> None:
        self.element_id = element_id
        self.children = children
        super().__init__(
            f"Cannot deprecate '{element_id}': live children "
            f"{', '.join(children)}. Re-parent or deprecate them in the same change."
        )


@implements("COM-2857")
class DependencyCycleRefusedError(ValueError):
    def __init__(self, cycle: list[str]) -> None:
        self.cycle = cycle
        super().__init__(f"Dependency cycle detected: {' -> '.join(cycle)}")


@implements("COM-2458")
class SelfViolatesRefusedError(ValueError):
    """Raised when a write attempts to store a violates link from an element to itself."""

    def __init__(self, element_id: str, message: str) -> None:
        self.element_id = element_id
        super().__init__(message)


@implements("COM-2685")
class NonElementIdError(KeyError, ValueError):
    """Raised by read_element for an id that cannot be an element id by form
    (a criterion id ``AC-<n>``, a criterion ref ``<element>#AC-<n>``, a run
    id ``<role>-<12 hex>``).

    Raised before any index lookup: no index refresh, no file read. It is a
    ``KeyError`` too, so a caller that treats a missing element as
    ``KeyError`` still sees "no such element".
    """

    def __init__(self, element_id: str) -> None:
        self.element_id = element_id
        super().__init__(
            f"'{element_id}' cannot be an element id; "
            f"resolve a criterion ref to its element before reading"
        )

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


#: A run id: ``new_run_id``'s ``<role>-<12 hex>`` or a bare 12-hex dispatch id.
_RUN_ID_RE = re.compile(r"(?:[A-Za-z0-9_]+-)*[0-9a-f]{12}")


@implements("COM-2685.refuse_non_element_id", silent=True)
def is_non_element_id(element_id: str) -> bool:
    """True when the id's form excludes it from being an element id: empty,
    a criterion id ``AC-<n>``, a criterion ref ``<element>#AC-<n>`` or a run id."""
    return (
        not element_id
        or "#" in element_id
        or re.fullmatch(r"AC-\d+", element_id) is not None
        or _RUN_ID_RE.fullmatch(element_id) is not None
    )


@implements("COM-519")
class ElementNotFoundForUpdateError(Exception):
    """Raised when an update is declared for an id no element answers to.

    The write is refused; no element is created silently.


    """

    def __init__(self, element_id: str) -> None:
        self.element_id = element_id
        super().__init__(
            f"Cannot update '{element_id}': no element with this ID exists. "
            f"Declare intent='create' to create a new element."
        )


@implements("COM-793")
class ContentShrinkRefusedError(Exception):
    """Raised by ``write_element(refuse_shrink=True)`` when an update would
    replace stored content with shorter incoming content. Nothing is written.


    """

    def __init__(self, element_id: str, stored_len: int, incoming_len: int) -> None:
        self.element_id = element_id
        self.stored_len = stored_len
        self.incoming_len = incoming_len
        super().__init__(
            f"Refused to shrink content of '{element_id}': stored content is "
            f"{stored_len} chars, incoming is {incoming_len} chars."
        )


@implements("COM-2088")
class PointsOnConfirmedSourceRefusedError(ValueError):
    """Raised when a write adds points to a confirmed source. Nothing is written."""

    def __init__(self, element_id: str, added: list[str]) -> None:
        self.element_id = element_id
        self.added = added
        super().__init__(
            f"Refused to add {len(added)} point(s) to confirmed source "
            f"'{element_id}': file a new source for the added points."
        )


@implements("COM-521", "COM-794")
class WriteResult(BaseModel):
    """Outcome of ``write_element``: the id that now holds the content and
    whether a create was merged into an existing same-titled element.
    ``kept_fields`` names every field whose value came from the stored element.



    """

    element_id: str
    merged: bool = False
    kept_fields: list[str] = []


@implements("COM-520")
class ElementFilePathExistsError(Exception):
    """Raised by :func:`src.storage.create_file.create_element_file` when the
    target path is already occupied on disk.


    """

    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(
            f"Cannot create element file at '{path}': a file already exists there."
        )


def coerce_iso_timestamp(value: Any) -> Any:
    """Coerce YAML-parsed datetime/date values into ISO-8601 strings."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


@implements("ENT-002", "FIE-027", "FIE-013", "FIE-012")
class RelationshipEntry(BaseModel):
    """Element relationship record: role + target element ID."""

    role: str = Field(description="Role in the relationship (parent, child, or custom)")

    target: str = Field(description="Target element ID")
    record_id: str | None = Field(
        default=None,
        description="Id of this exact relationship record (atlas tools, COM-1515)",
    )
    linked_at: str | None = Field(
        default=None,
        description=(
            "ISO-8601 timestamp of link creation, or of the last user "
            "confirmation (FIE-027, WID-063) — whichever is more recent. "
            "None for links created before this field existed."
        ),
    )
    source_version: str | None = Field(
        default=None,
        description=(
            "Content fingerprint (src.storage.relationships.content_fingerprint) "
            "of the owning (source) element, captured as of ``linked_at`` — "
            "used for suspect-link detection (FIE-027, WID-063). None for "
            "links created before this field existed, or when the "
            "fingerprint could not be captured."
        ),
    )
    target_version: str | None = Field(
        default=None,
        description=(
            "Content fingerprint of the target element, captured as of "
            "``linked_at`` — used for suspect-link detection (FIE-027, "
            "WID-063)."
        ),
    )
    confirmed_by: str | None = Field(
        default=None,
        description=(
            "Identity of the user who last confirmed this relationship "
            "(FIE-027). None if never explicitly confirmed, or after the "
            "link was deleted/recreated."
        ),
    )
    confirmed_at: str | None = Field(
        default=None,
        description=(
            "ISO-8601 timestamp of the last user confirmation (FIE-027). "
            "None if never explicitly confirmed, or after the link was "
            "deleted/recreated."
        ),
    )
    state: str | None = Field(
        default=None,
        description="Delivery state recorded on the link (violates: fix_verified, COM-1807)",
    )
    resolved_at: str | None = Field(
        default=None,
        description="ISO-8601 time a violates link was resolved (COM-1808); None while open",
    )
    resolved_by: str | None = Field(
        default=None,
        description="Plan or version that resolved the violates link (COM-1808)",
    )

    @field_validator("linked_at", "confirmed_at", "resolved_at", mode="before")
    @classmethod
    def _coerce_timestamps(cls, value: Any) -> Any:
        return coerce_iso_timestamp(value)


@implements("COM-2902", "COM-2967", "COM-3260")
class Provenance(BaseModel):
    """Requirement provenance source."""

    source: str = Field(
        default="",
        description="Primary source path (file:line, document, section, ...)",
    )
    sources: list[str] = Field(
        default_factory=list,
        description="Every source file path the element is built from",
    )
    symbol: str = Field(
        default="",
        description=(
            "Primary stable symbol anchor (module path plus function, route, or class)"
        ),
    )
    symbols: list[str] = Field(
        default_factory=list,
        description="Every stable symbol anchor the element is anchored to",
    )
    origin_project: str = Field(
        default="",
        description="Originating project identifier for cross-project bridged import sources",
    )
    origin_event: str = Field(
        default="",
        description="Originating event identifier for cross-project bridged import sources",
    )
    confidence: float = Field(
        default=1.0, ge=0.0, le=1.0, description="Confidence in the requirement (0..1)"
    )

    @field_validator("origin_project", "origin_event", mode="before")
    @classmethod
    def _coerce_origin_fields(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @model_validator(mode="after")
    def _normalize_sources(self) -> "Provenance":
        cleaned_source = self.source.strip()
        seen: list[str] = []
        if cleaned_source:
            seen.append(cleaned_source)
        for item in self.sources:
            entry = str(item).strip()
            if entry and entry not in seen:
                seen.append(entry)
        if not cleaned_source and seen:
            cleaned_source = seen[0]
        self.source = cleaned_source
        self.sources = seen

        cleaned_symbol = self.symbol.strip()
        seen_symbols: list[str] = []
        if cleaned_symbol:
            seen_symbols.append(cleaned_symbol)
        for item in self.symbols:
            entry = str(item).strip()
            if entry and entry not in seen_symbols:
                seen_symbols.append(entry)
        if not cleaned_symbol and seen_symbols:
            cleaned_symbol = seen_symbols[0]
        self.symbol = cleaned_symbol
        self.symbols = seen_symbols
        self.origin_project = self.origin_project.strip()
        self.origin_event = self.origin_event.strip()
        return self


@implements("COM-2902", "COM-2967", "COM-3260")
def merge_provenance(
    existing: Provenance | None, incoming: Provenance | None
) -> Provenance | None:
    """Union source file paths and symbol anchors when merging provenance."""
    if existing is None:
        return incoming
    if incoming is None:
        return existing
    primary = existing.source or incoming.source
    combined: list[str] = []
    for path in (*existing.sources, *incoming.sources):
        if path and path not in combined:
            combined.append(path)
    primary_symbol = existing.symbol or incoming.symbol
    combined_symbols: list[str] = []
    for sym in (*existing.symbols, *incoming.symbols):
        if sym and sym not in combined_symbols:
            combined_symbols.append(sym)
    return Provenance(
        source=primary,
        sources=combined,
        symbol=primary_symbol,
        symbols=combined_symbols,
        origin_project=existing.origin_project or incoming.origin_project,
        origin_event=existing.origin_event or incoming.origin_event,
        confidence=max(existing.confidence, incoming.confidence),
    )


@implements(
    "ENT-001",
    "FIE-002",
    "FIE-003",
    "FIE-001",
    "FIE-004",
    "FIE-006",
    "FIE-007",
    "FIE-009",
    "FIE-008",
    "FIE-005",
)
class Element(BaseModel):
    """Full requirements element model.

    Corresponds to a single .md file with YAML frontmatter.

    """

    aspect: str = Field(description="Name of the aspect to which the element belongs")

    element_type: str = Field(description="Element type according to the methodology")

    id: str = Field(description="Unique identifier within the project")

    title: str = Field(description="Human-readable element name")

    status: ElementStatus = Field(
        default=ElementStatus.DRAFT, description="Lifecycle status"
    )

    parent: str | None = Field(
        default=None, description="Parent element ID (decomposition)"
    )
    children: list[str] = Field(
        default_factory=list, description="Child element IDs (decomposition)"
    )

    relationships: dict[str, list[RelationshipEntry]] = Field(
        default_factory=dict,
        description="Typed relationships: {relationship_type: [RelationshipEntry, ...]}",
    )
    tags: list[str] = Field(
        default_factory=list, description="Tags for search and categorization"
    )
    provenance: Provenance | None = Field(
        default=None, description="Source of the requirement's origin"
    )

    derived_from: list[str] = Field(
        default_factory=list,
        description="IDs of elements from which this one is derived",
    )
    covered_by: list[str] = Field(
        default_factory=list, description="IDs of elements that cover this one"
    )
    implementation_architect: dict[str, Any] | None = Field(
        default=None,
        description="Implementation decisions made by the Implementation Architect agent. "
        "Keys: structure, domain_style, ddd_type, template, layer, ports, adapters. "
        "Other agents SHOULD NOT read or modify this field.",
    )
    attributes: dict[str, Any] = Field(
        default_factory=dict,
        description="Type-specific attributes declared by the methodology "
        "for this element type",
    )

    content: str = Field(
        default="",
        description="Markdown body of the element (without YAML frontmatter)",
    )


@implements("COM-2195")
class _FingerprintContent(Protocol):
    """Fields shared by full elements and fast index parsing."""

    title: str
    status: ElementStatus
    attributes: dict[str, Any]
    content: str


@implements("FIE-027")
def content_fingerprint(element: _FingerprintContent) -> str:
    """Hash of ``element``'s substantive content: title/status/attributes/
    content. Excludes relationships and parent/children bookkeeping, so
    that editing the relationship graph itself (this link, or any other
    link on the same element) can never trip suspicion on its own — only a
    change to the endpoint's own content does.

    Stored as :attr:`ElementSummary.content_hash` (computed once, when the
    summary is built from a full ``Element`` that already has its content
    in hand) and as the snapshot on a :class:`RelationshipEntry`
    (``source_version``/``target_version``); comparing the two without
    re-reading any element's content is how suspect-link detection
    (FIE-027) stays cheap in bulk read paths.


    """
    payload = {
        "title": element.title,
        "status": str(element.status),
        "attributes": element.attributes,
        "content": element.content,
    }
    return ContentStore.hash_of(json.dumps(payload, sort_keys=True, default=str))


class ElementSummary(BaseModel):
    """Lightweight version of an element for lists (without content)."""

    aspect: str
    element_type: str
    id: str
    title: str
    status: ElementStatus = ElementStatus.DRAFT
    parent: str | None = None
    children: list[str] = Field(default_factory=list)
    relationships: dict[str, list[RelationshipEntry]] = Field(default_factory=dict)
    derived_from: list[str] = Field(default_factory=list)
    covered_by: list[str] = Field(default_factory=list)
    implementation_architect: dict[str, Any] | None = Field(default=None)
    tags: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    content_hash: str | None = Field(
        default=None,
        description=(
            "content_fingerprint() of the element, captured when this "
            "summary was built — the join key for cheap suspect-link "
            "detection (FIE-027) across every element without re-reading "
            "any element's content."
        ),
    )


def element_to_summary(element: Element) -> ElementSummary:
    """Create an ElementSummary from a full Element."""
    return ElementSummary(
        aspect=element.aspect,
        element_type=element.element_type,
        id=element.id,
        title=element.title,
        status=element.status,
        parent=element.parent,
        children=element.children or [],
        relationships=element.relationships or {},
        derived_from=element.derived_from or [],
        covered_by=element.covered_by or [],
        tags=element.tags,
        attributes=element.attributes or {},
        content_hash=content_fingerprint(element),
    )
