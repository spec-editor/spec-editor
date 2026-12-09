"""Diff: structural + content diffs between element versions, and ChangeSets.

Phase 6.1 (``Product/v1-design-and-plan.md`` lines ~520-593). Every version
of an element is content-addressed text stored by
:class:`~src.storage.content_store.ContentStore`; :func:`~src.diff.compute.diff_versions`
parses two such texts (with the methodology's own
:class:`~src.storage.parser.ParseSchema`) and produces one
:class:`~src.diff.models.ElementDelta`; :func:`~src.diff.changeset.build_changeset`
resolves a scope (element/run/run_tree/change/gate/deployment/window) to a
set of elements and collapses each to a first-before/last-after delta,
returning a :class:`~src.diff.models.ChangeSet`.

Only ``Element``'s own core fields are ever named in ``src/diff/compute.py``
— methodology-specific data (attribute names, element types) is read
generically off ``Element.attributes``/``Element.relationships``, never
hardcoded.
"""

from __future__ import annotations

from src.diff.changeset import VALID_SCOPE_KINDS, build_changeset
from src.diff.compute import diff_versions
from src.diff.models import (
    ChangeScope,
    ChangeSet,
    ChangeSetStats,
    ContentDiffOp,
    ElementDelta,
    FieldChange,
    RelationshipRef,
)

__all__ = [
    "ChangeScope",
    "ChangeSet",
    "ChangeSetStats",
    "ContentDiffOp",
    "ElementDelta",
    "FieldChange",
    "RelationshipRef",
    "VALID_SCOPE_KINDS",
    "build_changeset",
    "diff_versions",
]
