"""Structural + content diff between two element versions (Phase 6.1d).

:func:`diff_versions` is a pure function: given the raw markdown text of a
"before" and an "after" version (either may be ``None`` — no version, e.g.
created/deleted) and the methodology's :class:`~src.storage.parser.ParseSchema`
(the same one storage itself parses with), it returns an
:class:`~src.diff.models.ElementDelta`.

Only ``Element``'s own core fields are ever named here (aspect,
element_type, title, status, parent, tags, derived_from, covered_by,
children) — everything methodology-specific is data, read generically off
``Element.attributes``/``Element.relationships`` (see the module docstring
in ``src/diff/__init__.py`` and the task's "never hardcode" rule).
"""

from __future__ import annotations

import difflib
from typing import Any

from src.diff.models import ContentDiffOp, ElementDelta, FieldChange, RelationshipRef
from src.storage.models import Element, ElementStatus
from src.storage.parser import ParseSchema, parse_md_text

# Core Element fields compared structurally. Deliberately excludes
# `attributes` (handled separately, generically) and `relationships`
# (handled separately, as added/removed sets) and `content`/`id`/
# `implementation_architect`/`provenance` (not part of this contract).
_CORE_FIELDS: tuple[str, ...] = (
    "aspect",
    "element_type",
    "title",
    "status",
    "parent",
    "tags",
    "derived_from",
    "covered_by",
    "children",
)

# Fields whose "absent" value should be treated as [] rather than None, so
# a missing side (created/deleted) doesn't spuriously diff against the
# Element model's own list-field default.
_LIST_FIELDS: frozenset[str] = frozenset(
    {"tags", "derived_from", "covered_by", "children"}
)

_CONTEXT_LINES = 3


def diff_versions(
    before_text: str | None,
    after_text: str | None,
    schema: ParseSchema | None = None,
    *,
    element_id: str | None = None,
    action: str | None = None,
    before_hash: str | None = None,
    after_hash: str | None = None,
    include_content: bool = True,
) -> ElementDelta:
    """Diff a "before" and "after" version of one element.

    ``before_text``/``after_text`` are raw ``.md`` text (frontmatter +
    body), as stored by :class:`~src.storage.content_store.ContentStore` — ``None``
    means that side has no version (created: before_text=None; deleted:
    after_text=None). ``action``, if not given, is derived from which
    sides are present ("created"/"deleted"/"updated"/"unknown"); pass it
    explicitly to preserve an action the hash-presence rule can't express
    (e.g. "merged").
    """
    before_el = (
        parse_md_text(before_text, schema=schema) if before_text is not None else None
    )
    after_el = (
        parse_md_text(after_text, schema=schema) if after_text is not None else None
    )

    if action is None:
        if before_el is None and after_el is not None:
            action = "created"
        elif before_el is not None and after_el is None:
            action = "deleted"
        elif before_el is not None and after_el is not None:
            action = "updated"
        else:
            action = "unknown"

    resolved_id = (
        element_id
        or (after_el.id if after_el else None)
        or (before_el.id if before_el else None)
        or ""
    )
    aspect = (after_el.aspect if after_el else None) or (
        before_el.aspect if before_el else None
    )
    element_type = (after_el.element_type if after_el else None) or (
        before_el.element_type if before_el else None
    )
    title = (after_el.title if after_el else None) or (
        before_el.title if before_el else None
    )

    fields_changed = _diff_core_fields(before_el, after_el)
    attributes_changed = _diff_attributes(before_el, after_el)
    relationships_added, relationships_removed = _diff_relationships(
        before_el, after_el
    )

    if include_content:
        before_content = (before_el.content if before_el else "") or ""
        after_content = (after_el.content if after_el else "") or ""
        content_diff = _content_diff(before_content, after_content)
    else:
        content_diff = []

    return ElementDelta(
        id=resolved_id,
        action=action,  # type: ignore[arg-type]
        aspect=aspect,
        element_type=element_type,
        title=title,
        fields_changed=fields_changed,
        attributes_changed=attributes_changed,
        relationships_added=relationships_added,
        relationships_removed=relationships_removed,
        content_diff=content_diff,  # type: ignore[arg-type]
        before_hash=before_hash,
        after_hash=after_hash,
    )


# ── Internals ──


def _jsonable(value: Any) -> Any:
    """Enum -> its value; everything else passed through, for stable JSON."""
    if isinstance(value, ElementStatus):
        return value.value
    return value


def _diff_core_fields(
    before_el: Element | None, after_el: Element | None
) -> dict[str, FieldChange]:
    changed: dict[str, FieldChange] = {}
    for field in _CORE_FIELDS:
        b_val = getattr(before_el, field, None) if before_el is not None else None
        a_val = getattr(after_el, field, None) if after_el is not None else None
        if field in _LIST_FIELDS:
            b_val = b_val if b_val is not None else []
            a_val = a_val if a_val is not None else []
        if b_val != a_val:
            changed[field] = FieldChange(
                before=_jsonable(b_val), after=_jsonable(a_val)
            )
    return changed


def _diff_attributes(
    before_el: Element | None, after_el: Element | None
) -> dict[str, FieldChange]:
    before_attrs = (before_el.attributes if before_el else {}) or {}
    after_attrs = (after_el.attributes if after_el else {}) or {}
    changed: dict[str, FieldChange] = {}
    for key in sorted(set(before_attrs) | set(after_attrs)):
        b_val = before_attrs.get(key)
        a_val = after_attrs.get(key)
        if b_val != a_val:
            changed[key] = FieldChange(before=b_val, after=a_val)
    return changed


def _relationship_set(
    element: Element | None,
) -> set[tuple[str, str, str | None]]:
    if element is None:
        return set()
    result: set[tuple[str, str, str | None]] = set()
    for rel_type, entries in (element.relationships or {}).items():
        for entry in entries:
            result.add((rel_type, entry.target, entry.role))
    return result


def _diff_relationships(
    before_el: Element | None, after_el: Element | None
) -> tuple[list[RelationshipRef], list[RelationshipRef]]:
    before_rels = _relationship_set(before_el)
    after_rels = _relationship_set(after_el)
    added = sorted(after_rels - before_rels)
    removed = sorted(before_rels - after_rels)
    return (
        [
            RelationshipRef(type=t, target=target, role=role)
            for t, target, role in added
        ],
        [
            RelationshipRef(type=t, target=target, role=role)
            for t, target, role in removed
        ],
    )


def _content_diff(before_content: str, after_content: str) -> list[dict]:
    """Unified line-op diff, with long unchanged runs collapsed to a skip op.

    Returns ``[]`` when the two bodies are identical (no point rendering
    the whole file as "unchanged context" when nothing changed at all).
    """
    before_lines = before_content.splitlines()
    after_lines = after_content.splitlines()

    matcher = difflib.SequenceMatcher(a=before_lines, b=after_lines, autojunk=False)
    opcodes = matcher.get_opcodes()
    if len(opcodes) == 1 and opcodes[0][0] == "equal":
        return []

    ops: list[ContentDiffOp] = []
    last_idx = len(opcodes) - 1
    for idx, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            eq_lines = after_lines[j1:j2]
            n = len(eq_lines)
            head_ctx = 0 if idx == 0 else _CONTEXT_LINES
            tail_ctx = 0 if idx == last_idx else _CONTEXT_LINES
            if n > head_ctx + tail_ctx + 1:
                for line in eq_lines[:head_ctx]:
                    ops.append(ContentDiffOp(op="eq", text=line))
                skipped = n - head_ctx - tail_ctx
                ops.append(ContentDiffOp(op="skip", count=skipped))
                if tail_ctx:
                    for line in eq_lines[n - tail_ctx :]:
                        ops.append(ContentDiffOp(op="eq", text=line))
            else:
                for line in eq_lines:
                    ops.append(ContentDiffOp(op="eq", text=line))
        elif tag == "delete":
            for line in before_lines[i1:i2]:
                ops.append(ContentDiffOp(op="del", text=line))
        elif tag == "insert":
            for line in after_lines[j1:j2]:
                ops.append(ContentDiffOp(op="add", text=line))
        elif tag == "replace":
            for line in before_lines[i1:i2]:
                ops.append(ContentDiffOp(op="del", text=line))
            for line in after_lines[j1:j2]:
                ops.append(ContentDiffOp(op="add", text=line))

    return [op.model_dump() for op in ops]
