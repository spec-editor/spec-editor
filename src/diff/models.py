"""Pydantic models for element deltas and change sets (Phase 6.1d, 7.4).

See ``Product/v1-design-and-plan.md`` lines ~520-593, table 6.1d/6.1e, and
"phase 7" row 7.4 for the code-delta extension. These are pure data models —
the actual diffing lives in ``src/diff/compute.py`` (:func:`diff_versions`,
element deltas) and ``src/diff/code.py`` (code deltas, via ``GitPort``), with
scope resolution in ``src/diff/changeset.py`` (:func:`build_changeset`).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ActionLiteral = Literal["created", "updated", "deleted", "merged", "unknown"]
ContentOpLiteral = Literal["eq", "add", "del", "skip"]
ScopeKindLiteral = Literal[
    "element", "run", "run_tree", "change", "gate", "deployment", "window"
]
DeltaKindLiteral = Literal["element", "code"]


class FieldChange(BaseModel):
    """Before/after pair for one core field or one attribute."""

    before: Any = None
    after: Any = None


class RelationshipRef(BaseModel):
    """One relationship entry, for ``relationships_added``/``relationships_removed``."""

    type: str = Field(description="Relationship type name")
    target: str = Field(description="Target element id")
    role: str | None = Field(default=None, description="Role, if distinct from type")


class ContentDiffOp(BaseModel):
    """One line-diff op. ``text`` for eq/add/del; ``count`` for a collapsed skip."""

    op: ContentOpLiteral
    text: str | None = None
    count: int | None = None


class ElementDelta(BaseModel):
    """What changed between a "before" and an "after" version — of either a
    spec element (``kind="element"``, the original Phase 6.1 shape) or a
    delta kind a plugin owns (``kind="code"``; see docs/PLUGINS.md).

    ``before_hash``/``after_hash`` are, for an element delta, the blob
    hashes it was computed from (see ``src/storage/blobs.py``) — ``None``
    on the side that didn't exist (created: before_hash=None; deleted:
    after_hash=None); a non-``"element"`` kind's producer may address its
    own before/after content some other way instead.

    For a non-``"element"`` kind, this model's generic fields
    (``id``/``aspect``/``element_type``/``title``/``fields_changed``/
    ``content_diff``) take on whatever shape that kind's producer
    defines for it — see ``docs/PLUGINS.md`` and that producer's own
    documentation for specifics. ``linked_elements``/``linked_files``
    (below) stay each one kind's own field either way.
    """

    kind: DeltaKindLiteral = "element"
    id: str
    action: ActionLiteral
    aspect: str | None = None
    element_type: str | None = None
    title: str | None = None
    fields_changed: dict[str, FieldChange] = Field(default_factory=dict)
    attributes_changed: dict[str, FieldChange] = Field(default_factory=dict)
    relationships_added: list[RelationshipRef] = Field(default_factory=list)
    relationships_removed: list[RelationshipRef] = Field(default_factory=list)
    content_diff: list[ContentDiffOp] = Field(default_factory=list)
    before_hash: str | None = None
    after_hash: str | None = None
    linked_elements: list[str] = Field(
        default_factory=list,
        description="Code delta only: element ids this file implements.",
    )
    linked_files: list[str] = Field(
        default_factory=list,
        description="Element delta only: code file paths that implement it.",
    )


class ChangeScope(BaseModel):
    """The scope a :class:`ChangeSet` was built for."""

    kind: ScopeKindLiteral
    id: str | None = None
    since_ts: str | None = None
    until_ts: str | None = None
    agent: str | None = None


class ChangeSetStats(BaseModel):
    """Summary counters over a :class:`ChangeSet`'s deltas.

    ``created``/``updated``/``deleted``/``merged`` only ever count element
    deltas (``kind="element"``) — unchanged Phase 6.1 semantics. The
    ``code_*`` counters (Phase 7.4) summarize the code deltas instead.
    """

    created: int = 0
    updated: int = 0
    deleted: int = 0
    merged: int = 0
    agents: list[str] = Field(default_factory=list)
    runs: list[str] = Field(default_factory=list)
    code_files: int = 0
    code_added: int = 0
    code_deleted: int = 0
    code_truncated: bool = False


class ChangeSet(BaseModel):
    """First-before/last-after deltas for every element touched within a scope."""

    scope: ChangeScope
    deltas: list[ElementDelta] = Field(default_factory=list)
    stats: ChangeSetStats = Field(default_factory=ChangeSetStats)
