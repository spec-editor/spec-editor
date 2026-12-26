"""CLI subcommand: idempotent project migration.

``spec-editor migrate`` brings an existing project up to date with the
package's current methodology templates and tooling conventions:

1. Adds any element/relationship types that exist in the package template
   for the project's methodology but are missing from the project's own
   ``methodology.yaml`` (inserted textually, without reserializing the
   file), and bumps the ``version:`` field when the template is newer.
   This also covers two attribute-level sub-steps for element types the
   project already has: renaming an attribute that collides with a core
   Element field to the template's resolved name (a real text edit — see
   ``compute_colliding_attribute_renames``), and inserting declarations
   for attributes the template gained since (insert-only — see
   ``compute_attribute_declarations_to_add``). Also inserts, insert-only:
   top-level header fields ``domain:``/``tags:`` right before
   ``aspects:`` (see ``compute_missing_header_fields``), and top-level
   ``roles:`` entries the template declares but the project lacks (see
   ``compute_missing_roles``), anchored after ``skills:`` or at the end
   of the file.
2. Renames ``ENV-*`` elements/ids to ``HOST-*`` and ``DEP-*`` to ``CA-*``
   in the model, journal and ``local.yaml`` (REQ-086), and checks that every
   host has a kind of dev, test or prod.
3. Ensures the project's ``.gitignore`` excludes the runtime ``journal/``
   directory.
4. Gives every plan task already stored in the journal a valid
   ``ac_ref``/``path`` (REQ-053) — the one-off data migration REQ-010's
   own exception names, journaled as ``plan/migrated``.

Every step is idempotent: running the command again should report SKIP
for everything already done.
"""

import contextlib
import copy
import errno
import fcntl
import json
import os
import re
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import click
import yaml

from src.cli.commands import _BUILTIN_METHODOLOGIES, cli, console
from src.cli.options import json_output_option
from src.config.engine import resolve_project_path
from src.config.methodology import (
    _CORE_ELEMENT_FIELDS,
    get_aspect,
    get_element_type,
    load_methodology,
)
from src.config.project_runtime_paths import DOT_SPEC_EDITOR_DIR
from src.journal.native_streams import iter_events as _native_journal_iter
from src.journal.native_streams import source_policy as _native_source_policy
from src.storage.filesystem import shared_storage
from src.storage.relationships import content_fingerprint
from src.tracing import emit_op_event, implements
from src.utils.fs import pid_alive

EmitFn = Callable[[str, str], None]

_STATUS_COLORS = {
    "OK": "green",
    "SKIP": "dim",
    "WOULD": "cyan",
    "FAIL": "red",
}


# ======================================================================
# Step 1 — methodology.yaml textual migration
# ======================================================================


def compute_missing_types(
    template: dict, project: dict
) -> dict[str, dict[str, list[dict]]]:
    """Compute element/relationship types present in `template` but absent
    from `project`, compared per-aspect (matched by aspect ``name``).

    Only aspects that already exist in the project are considered — this
    command adds missing *types* to existing aspects, it never invents new
    aspects. Returns ``{aspect_name: {"element_types": [...],
    "relationship_types": [...]}}`` with an entry only for aspects that
    actually have something missing; the values are the full type
    definition dicts from the template (so callers can render them
    directly).
    """
    project_aspects = {
        a["name"]: a for a in (project.get("aspects") or []) if a.get("name")
    }
    missing: dict[str, dict[str, list[dict]]] = {}

    for t_aspect in template.get("aspects") or []:
        name = t_aspect.get("name")
        p_aspect = project_aspects.get(name)
        if p_aspect is None:
            continue  # aspect doesn't exist in project — out of scope

        p_et_names = {et["name"] for et in (p_aspect.get("element_types") or [])}
        p_rt_names = {rt["name"] for rt in (p_aspect.get("relationship_types") or [])}

        missing_ets = [
            et
            for et in (t_aspect.get("element_types") or [])
            if et.get("name") not in p_et_names
        ]
        missing_rts = [
            rt
            for rt in (t_aspect.get("relationship_types") or [])
            if rt.get("name") not in p_rt_names
        ]

        if missing_ets or missing_rts:
            missing[name] = {
                "element_types": missing_ets,
                "relationship_types": missing_rts,
            }

    return missing


def compute_parent_declarations_to_add(
    template: dict, project: dict
) -> dict[str, dict[str, object]]:
    """Compute, per aspect, ``{element_type_name: parent_value}`` for types
    that exist in BOTH ``template`` and ``project`` where the template
    explicitly declares ``parent`` (the key is present in its dict, even
    when the value is ``null``/``None``) but the project's own block for
    that same type has no ``parent`` key at all.

    Mirrors ``ElementTypeDef.has_declared_parent()``
    (``src/config/methodology.py``) at the raw-dict level: presence of the
    ``"parent"`` key — not its value — is what "declared" means here, so a
    project that already wrote ``parent: null`` is left alone (idempotent).
    """
    project_aspects = {
        a["name"]: a for a in (project.get("aspects") or []) if a.get("name")
    }
    result: dict[str, dict[str, object]] = {}

    for t_aspect in template.get("aspects") or []:
        name = t_aspect.get("name")
        p_aspect = project_aspects.get(name)
        if p_aspect is None:
            continue  # aspect doesn't exist in project — out of scope

        p_ets = {
            et["name"]: et
            for et in (p_aspect.get("element_types") or [])
            if et.get("name")
        }

        additions: dict[str, object] = {}
        for t_et in t_aspect.get("element_types") or []:
            et_name = t_et.get("name")
            if not et_name or "parent" not in t_et:
                continue  # template doesn't declare parent for this type
            p_et = p_ets.get(et_name)
            if p_et is None or "parent" in p_et:
                continue  # not in project yet, or project already declares it
            additions[et_name] = t_et["parent"]

        if additions:
            result[name] = additions

    return result


def compute_colliding_attribute_renames(
    template: dict, project: dict
) -> dict[str, dict[str, tuple[str, str]]]:
    """Detect a project-declared attribute that collides with a core
    Element field (``_CORE_ELEMENT_FIELDS``), which the template has since
    resolved by renaming it — a methodology template can never itself
    declare such a collision (``Methodology._drop_core_field_collisions``
    would drop it), so if the project still has one, it predates that
    rename.

    Matched structurally, not by a hardcoded name pair: for an element
    type present in BOTH ``template`` and ``project``, if the project
    declares exactly one attribute whose name collides with a core field,
    and the template declares exactly one attribute name that the project
    entirely lacks, the collision is resolved to that one new name — the
    template's only "new" attribute for that type is the renamed
    successor of the project's only colliding one. Ambiguous cases (zero
    or more than one on either side) are left alone rather than guessed.

    Returns ``{aspect_name: {element_type_name: (old_name, new_name)}}``.
    """
    project_aspects = {
        a["name"]: a for a in (project.get("aspects") or []) if a.get("name")
    }
    result: dict[str, dict[str, tuple[str, str]]] = {}

    for t_aspect in template.get("aspects") or []:
        name = t_aspect.get("name")
        p_aspect = project_aspects.get(name)
        if p_aspect is None:
            continue  # aspect doesn't exist in project — out of scope

        p_ets = {
            et["name"]: et
            for et in (p_aspect.get("element_types") or [])
            if et.get("name")
        }

        renames: dict[str, tuple[str, str]] = {}
        for t_et in t_aspect.get("element_types") or []:
            et_name = t_et.get("name")
            p_et = p_ets.get(et_name) if et_name else None
            if p_et is None:
                continue  # whole type missing — compute_missing_types' job

            p_attr_names = {
                a["name"] for a in (p_et.get("attributes") or []) if a.get("name")
            }
            t_attr_names = {
                a["name"] for a in (t_et.get("attributes") or []) if a.get("name")
            }

            colliding = [n for n in p_attr_names if n in _CORE_ELEMENT_FIELDS]
            if len(colliding) != 1:
                continue  # none, or ambiguous — be conservative, skip

            new_names = t_attr_names - p_attr_names
            if len(new_names) != 1:
                continue  # no single unambiguous successor — skip

            renames[et_name] = (colliding[0], next(iter(new_names)))

        if renames:
            result[name] = renames

    return result


def compute_attribute_declarations_to_add(
    template: dict, project: dict
) -> dict[str, dict[str, list[dict]]]:
    """Compute, per (aspect, element_type) present in BOTH ``template`` and
    ``project``, the attribute definitions the template declares that the
    project's own block for that type entirely lacks (matched by
    attribute ``name``). Returns ``{aspect_name: {element_type_name:
    [attr_dict, ...]}}`` with an entry only where something is missing;
    values are the template's own attribute definition dicts, rendered
    directly.

    Never proposes removing or renaming an attribute the project already
    has — pass a ``project`` with ``compute_colliding_attribute_renames``'s
    renames already applied (see ``_project_with_renames_applied``) so a
    collision's resolved name isn't *also* proposed as a fresh insertion.
    """
    project_aspects = {
        a["name"]: a for a in (project.get("aspects") or []) if a.get("name")
    }
    result: dict[str, dict[str, list[dict]]] = {}

    for t_aspect in template.get("aspects") or []:
        name = t_aspect.get("name")
        p_aspect = project_aspects.get(name)
        if p_aspect is None:
            continue  # aspect doesn't exist in project — out of scope

        p_ets = {
            et["name"]: et
            for et in (p_aspect.get("element_types") or [])
            if et.get("name")
        }

        type_additions: dict[str, list[dict]] = {}
        for t_et in t_aspect.get("element_types") or []:
            et_name = t_et.get("name")
            p_et = p_ets.get(et_name) if et_name else None
            if p_et is None:
                continue  # whole type missing — compute_missing_types' job

            p_attr_names = {
                a["name"] for a in (p_et.get("attributes") or []) if a.get("name")
            }
            missing_attrs = [
                a
                for a in (t_et.get("attributes") or [])
                if a.get("name") and a["name"] not in p_attr_names
            ]
            if missing_attrs:
                type_additions[et_name] = missing_attrs

        if type_additions:
            result[name] = type_additions

    return result


def compute_missing_roles(template: dict, project: dict) -> list[dict]:
    """Compute top-level ``roles:`` entries present in `template` but
    absent (by ``name``) from `project`'s own ``roles:`` list.

    If the project has no ``roles:`` key at all, every ELIGIBLE role in
    the template is "missing" (first-time adoption). A role is only
    eligible if every aspect it names is already one of the project's own
    aspects — same "aspect must already exist in the project" scoping as
    ``compute_missing_types`` et al., since a role referencing an aspect
    the project doesn't have would make the project's methodology.yaml
    fail ``Methodology``'s role-aspect validation once inserted. Such a
    role is simply left for a later migrate run, once/if the project
    adopts that aspect too. Returns the template's own role dicts,
    rendered directly.
    """
    project_role_names = {
        r["name"]
        for r in (project.get("roles") or [])
        if isinstance(r, dict) and r.get("name")
    }
    project_aspect_names = {
        a["name"] for a in (project.get("aspects") or []) if a.get("name")
    }
    result: list[dict] = []
    for r in template.get("roles") or []:
        if not isinstance(r, dict) or not r.get("name"):
            continue
        if r["name"] in project_role_names:
            continue
        role_aspects = set(r.get("aspects") or [])
        if not role_aspects <= project_aspect_names:
            continue
        result.append(r)
    return result


def compute_missing_header_fields(template: dict, project: dict) -> dict[str, object]:
    """Compute top-level header fields (``domain``, ``tags``) that
    `template` declares and `project` entirely lacks.

    Insert-only, like every other sub-step here: a project that already
    has *some* value for ``domain``/``tags`` (even a different one from
    the template's) is left alone — this only fills in a field that
    doesn't exist in the project's methodology.yaml at all.
    """
    additions: dict[str, object] = {}
    if "domain" in template and "domain" not in project:
        additions["domain"] = template["domain"]
    if "tags" in template and "tags" not in project:
        additions["tags"] = template["tags"]
    return additions


def _project_with_renames_applied(
    project: dict, renames: dict[str, dict[str, tuple[str, str]]]
) -> dict:
    """Deep copy of ``project`` with each detected colliding attribute's
    ``name`` already renamed — used ONLY as input to
    ``compute_attribute_declarations_to_add`` so the rename's target name
    isn't also proposed as a separate insertion (the text-edit rename
    sub-step in ``insert_missing_methodology_blocks`` already produces it).
    """
    if not renames:
        return project
    projected = copy.deepcopy(project)
    p_aspects = {
        a["name"]: a for a in (projected.get("aspects") or []) if a.get("name")
    }
    for aspect_name, type_renames in renames.items():
        p_aspect = p_aspects.get(aspect_name)
        if p_aspect is None:
            continue
        p_ets = {
            et["name"]: et
            for et in (p_aspect.get("element_types") or [])
            if et.get("name")
        }
        for type_name, (old_name, new_name) in type_renames.items():
            p_et = p_ets.get(type_name)
            if p_et is None:
                continue
            for attr in p_et.get("attributes") or []:
                if attr.get("name") == old_name:
                    attr["name"] = new_name
    return projected


def _parse_major_minor(version: str) -> tuple[int, int]:
    m = re.match(r"^(\d+)\.(\d+)", str(version))
    if not m:
        return (0, 0)
    return int(m.group(1)), int(m.group(2))


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _find_aspects_section(lines: list[str]) -> tuple[int, int] | None:
    """Locate the top-level ``aspects:`` list.

    Returns (first_item_line_idx, item_indent) or None if it can't be found.
    """
    for i, line in enumerate(lines):
        if re.match(r"^aspects:[ \t]*(#.*)?$", line):
            for j in range(i + 1, len(lines)):
                if lines[j].strip() == "":
                    continue
                m = re.match(r"^(?P<indent>[ \t]*)-\s", lines[j])
                if not m:
                    return None
                return j, len(m.group("indent"))
            return None
    return None


def _aspect_blocks(
    lines: list[str], first_item_idx: int, item_indent: int
) -> list[tuple[str | None, int, int]]:
    """Return [(aspect_name, start_idx, end_idx), ...] (end_idx exclusive)."""
    markers: list[tuple[str | None, int]] = []
    i = first_item_idx
    n = len(lines)
    while i < n:
        line = lines[i]
        if line.strip() == "":
            i += 1
            continue
        indent = _indent_of(line)
        if indent < item_indent:
            break
        if indent == item_indent:
            if line[item_indent : item_indent + 2] != "- ":
                # A plain "key:" at the same column as the aspect item
                # markers only happens with "indentless" block sequences —
                # it's the next top-level key, i.e. the aspects: list ended.
                break
            m = re.match(r"^[ \t]*-\s*name:\s*(?P<name>\S+)\s*(#.*)?$", line)
            markers.append((m.group("name") if m else None, i))
        i += 1

    blocks: list[tuple[str | None, int, int]] = []
    for k, (name, start) in enumerate(markers):
        end = markers[k + 1][1] if k + 1 < len(markers) else i
        blocks.append((name, start, end))
    return blocks


def _find_key_line(lines: list[str], start: int, end: int, key: str) -> int | None:
    pattern = re.compile(rf"^(?P<indent>[ \t]+){re.escape(key)}:[ \t]*(#.*)?$")
    for i in range(start, end):
        if pattern.match(lines[i]):
            return i
    return None


def _first_block_item(
    lines: list[str], key_idx: int, end_bound: int
) -> tuple[int, int] | None:
    """Given the line index of a ``key:`` that introduces a block sequence,
    return (first_item_idx, item_indent), or None if the list can't be
    located (e.g. empty / flow-style)."""
    j = key_idx + 1
    while j < end_bound and lines[j].strip() == "":
        j += 1
    if j >= end_bound:
        return None
    m = re.match(r"^(?P<indent>[ \t]*)-\s", lines[j])
    if not m:
        return None
    return j, len(m.group("indent"))


def _find_own_title_line(
    lines: list[str], start: int, end: int, item_indent: int
) -> int | None:
    """Return the index of a block's own ``title:`` line — i.e. the one at
    ``item_indent + 2`` (a direct field of the item, sibling of ``name:``)
    — as opposed to a same-named ``title:`` nested deeper inside (e.g. an
    ``attributes:`` entry), which sits at a greater indentation."""
    field_indent = item_indent + 2
    for i in range(start, end):
        line = lines[i]
        if _indent_of(line) == field_indent and line.strip().startswith("title:"):
            return i
    return None


def _find_own_field_line(
    lines: list[str], start: int, end: int, item_indent: int, field_name: str
) -> int | None:
    """Generalizes ``_find_own_title_line`` to an arbitrary field name.

    Returns the index of a block's own ``<field_name>:`` line — i.e. one
    at ``item_indent + 2`` (a direct field of the item, sibling of
    ``name:``) — regardless of whether its value is inline (``parent:
    null``) or introduces a nested block (``attributes:``). Unlike
    ``_find_key_line`` (used for locating a block-sequence key to insert
    *into*), this matches an inline scalar field too.
    """
    field_indent = item_indent + 2
    prefix = f"{field_name}:"
    for i in range(start, end):
        line = lines[i]
        if _indent_of(line) == field_indent and line.strip().startswith(prefix):
            return i
    return None


def _end_of_list(
    lines: list[str], key_idx: int, end_bound: int
) -> tuple[int, int] | None:
    """Given the line index of a ``key:`` that introduces a block sequence,
    return (item_indent, insertion_index) where insertion_index points right
    after the last real content line belonging to that list, or None if the
    list can't be located (e.g. empty / flow-style)."""
    first = _first_block_item(lines, key_idx, end_bound)
    if first is None:
        return None
    j, item_indent = first

    last_content_idx = key_idx
    k = j
    while k < end_bound:
        line = lines[k]
        if line.strip() == "":
            k += 1
            continue
        indent = _indent_of(line)
        if indent < item_indent:
            break
        if indent == item_indent and not re.match(r"^[ \t]*-(\s|$)", line):
            # A plain "key:" at the same column as the list items themselves
            # only happens with "indentless" block sequences (item markers
            # aligned with their parent key) — it's a sibling mapping key,
            # i.e. the end of this list, not another item.
            break
        last_content_idx = k
        k += 1
    return item_indent, last_content_idx + 1


def _render_items(items: list[dict], indent: int) -> list[str]:
    dumped = yaml.safe_dump(items, sort_keys=False, allow_unicode=True)
    pad = " " * indent
    return [pad + ln if ln else ln for ln in dumped.splitlines()]


def _bump_version(lines: list[str], template: dict, project: dict) -> str | None:
    proj_version = str(project.get("version", "1.0"))
    tmpl_version = str(template.get("version", proj_version))
    if _parse_major_minor(tmpl_version) <= _parse_major_minor(proj_version):
        return None

    pattern = re.compile(r"^(version:\s*)(.*)$")
    for i, line in enumerate(lines):
        m = pattern.match(line)
        if m:
            lines[i] = f'{m.group(1)}"{tmpl_version}"'
            return f"version {proj_version} -> {tmpl_version}"
    return None


_TOP_LEVEL_KEY_RE = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_]*):")


def _top_level_key_line(lines: list[str], key: str) -> int | None:
    """Return the line index of a top-level (column-0) ``key:``, or None."""
    for i, line in enumerate(lines):
        m = _TOP_LEVEL_KEY_RE.match(line)
        if m and m.group("key") == key:
            return i
    return None


def _insert_header_fields(lines: list[str], fields: dict[str, object]) -> int:
    """Insert top-level header fields (``domain:``, ``tags:``) right
    before the top-level ``aspects:`` key — i.e. right after the
    ``description:`` block, matching the package templates' own key
    order (name, version, description, domain, tags, aspects, skills,
    roles). ``tags`` is rendered as an inline flow list to keep this a
    single-line insertion regardless of the file's block-list style
    elsewhere. Mutates `lines` in place. Returns the number of fields
    inserted.
    """
    if not fields:
        return 0
    aspects_idx = _top_level_key_line(lines, "aspects")
    if aspects_idx is None:
        return 0

    new_lines: list[str] = []
    if "domain" in fields:
        new_lines.append(f"domain: {fields['domain']}")
    if "tags" in fields:
        tags = cast(list, fields["tags"] or [])
        rendered = "[" + ", ".join(str(t) for t in tags) + "]"
        new_lines.append(f"tags: {rendered}")

    lines[aspects_idx:aspects_idx] = new_lines
    return len(new_lines)


def _insert_roles_block(lines: list[str], missing_roles: list[dict]) -> int:
    """Insert/extend the top-level ``roles:`` list.

    - If the project already has a top-level ``roles:`` key, the missing
      roles are appended at the end of that existing list (insert-only —
      never touches a role the project already has).
    - Otherwise a brand new ``roles:`` section is created, anchored right
      after the top-level ``skills:`` list when present (matching the
      package templates' own key order), or at the end of the file
      otherwise.

    Item indentation for a NEW ``roles:`` section mirrors the project's
    own top-level ``aspects:`` list (structurally analogous: a list of
    mappings, not a flat list of scalars like ``skills:``); when
    ``aspects:`` itself can't be located, falls back to a 2-space indent
    (the package templates' own convention). Mutates `lines` in place.
    Returns the number of roles actually inserted.
    """
    if not missing_roles:
        return 0

    aspects_section = _find_aspects_section(lines)
    item_indent = aspects_section[1] if aspects_section is not None else 2

    roles_key_idx = _top_level_key_line(lines, "roles")
    if roles_key_idx is not None:
        result = _end_of_list(lines, roles_key_idx, len(lines))
        if result is None:
            return 0
        existing_item_indent, insert_at = result
        lines[insert_at:insert_at] = _render_items(missing_roles, existing_item_indent)
        return len(missing_roles)

    skills_key_idx = _top_level_key_line(lines, "skills")
    if skills_key_idx is not None:
        result = _end_of_list(lines, skills_key_idx, len(lines))
        insert_at = result[1] if result is not None else len(lines)
    else:
        insert_at = len(lines)

    block = ["roles:"] + _render_items(missing_roles, item_indent)
    lines[insert_at:insert_at] = block
    return len(missing_roles)


def _insert_parent_declarations(
    lines: list[str], parent_additions: dict[str, dict[str, object]]
) -> int:
    """Insert a ``parent: <value>`` line right after the ``title:`` line of
    each (aspect, element_type) pair named in `parent_additions`, at the
    same indentation as that type's own ``name:``/``title:`` fields.
    Mutates `lines` in place.

    A type whose aspect, ``element_types:`` list, block, or own ``title:``
    line can't be textually located is skipped defensively (same posture
    as the missing-types insertion below) rather than raising. Returns the
    number of declarations actually inserted.
    """
    aspects_section = _find_aspects_section(lines)
    if aspects_section is None:
        return 0
    first_item_idx, item_indent = aspects_section
    aspect_blocks = _aspect_blocks(lines, first_item_idx, item_indent)
    aspect_map = {name: (start, end) for name, start, end in aspect_blocks if name}

    insertions: list[tuple[int, str]] = []
    for aspect_name, additions in parent_additions.items():
        bounds = aspect_map.get(aspect_name)
        if bounds is None:
            continue
        a_start, a_end = bounds
        et_key_idx = _find_key_line(lines, a_start, a_end, "element_types")
        if et_key_idx is None:
            continue
        et_first = _first_block_item(lines, et_key_idx, a_end)
        if et_first is None:
            continue
        et_first_idx, et_item_indent = et_first
        et_blocks = _aspect_blocks(lines, et_first_idx, et_item_indent)
        et_map = {name: (start, end) for name, start, end in et_blocks if name}

        for type_name, parent_value in additions.items():
            t_bounds = et_map.get(type_name)
            if t_bounds is None:
                continue
            t_start, t_end = t_bounds
            title_idx = _find_own_title_line(lines, t_start, t_end, et_item_indent)
            if title_idx is None:
                continue
            pad = " " * (et_item_indent + 2)
            rendered = "null" if parent_value is None else str(parent_value)
            insertions.append((title_idx + 1, f"{pad}parent: {rendered}"))

    for idx, new_line in sorted(insertions, key=lambda t: t[0], reverse=True):
        lines.insert(idx, new_line)

    return len(insertions)


def _locate_aspect_element_types(
    lines: list[str], aspect_name: str
) -> tuple[dict[str, tuple[int, int]], int] | None:
    """Locate `aspect_name`'s ``element_types:`` block.

    Returns ``({element_type_name: (start, end)}, et_item_indent)``, or
    None if the aspects section, the named aspect, or its
    ``element_types:`` list can't be textually located — the same
    defensive "skip rather than raise" posture as the rest of this
    module's textual insertion helpers.
    """
    aspects_section = _find_aspects_section(lines)
    if aspects_section is None:
        return None
    first_item_idx, item_indent = aspects_section
    aspect_blocks = _aspect_blocks(lines, first_item_idx, item_indent)
    aspect_map = {name: (start, end) for name, start, end in aspect_blocks if name}
    bounds = aspect_map.get(aspect_name)
    if bounds is None:
        return None
    a_start, a_end = bounds
    et_key_idx = _find_key_line(lines, a_start, a_end, "element_types")
    if et_key_idx is None:
        return None
    et_first = _first_block_item(lines, et_key_idx, a_end)
    if et_first is None:
        return None
    et_first_idx, et_item_indent = et_first
    et_blocks = _aspect_blocks(lines, et_first_idx, et_item_indent)
    et_map = {name: (start, end) for name, start, end in et_blocks if name}
    return et_map, et_item_indent


def _apply_colliding_attribute_renames(
    lines: list[str], renames: dict[str, dict[str, tuple[str, str]]]
) -> list[str]:
    """Rename each detected colliding attribute in place: a real text edit
    of that one ``- name: <old>`` line inside the (aspect, element_type)
    block — NOT an insertion, unlike every other sub-step in this module.
    The attribute's own ``title:`` line is left untouched (the project
    keeps its historical title text; only the name that collides with a
    core Element field changes). Mutates `lines` in place.

    Returns one "rename colliding attribute `<old>` -> `<new>` on
    `<type>`" change description per rename actually applied.
    """
    changes: list[str] = []
    for aspect_name, type_renames in renames.items():
        located = _locate_aspect_element_types(lines, aspect_name)
        if located is None:
            continue
        et_map, _et_item_indent = located

        for type_name, (old_name, new_name) in type_renames.items():
            t_bounds = et_map.get(type_name)
            if t_bounds is None:
                continue
            t_start, t_end = t_bounds
            attrs_key_idx = _find_key_line(lines, t_start, t_end, "attributes")
            if attrs_key_idx is None:
                continue
            attr_first = _first_block_item(lines, attrs_key_idx, t_end)
            if attr_first is None:
                continue
            attr_first_idx, attr_item_indent = attr_first
            attr_blocks = _aspect_blocks(lines, attr_first_idx, attr_item_indent)

            for attr_name, attr_start, _attr_end in attr_blocks:
                if attr_name != old_name:
                    continue
                m = re.match(
                    r"^(?P<indent>[ \t]*-\s*name:\s*)\S+(?P<rest>.*)$",
                    lines[attr_start],
                )
                if not m:
                    break
                lines[attr_start] = f"{m.group('indent')}{new_name}{m.group('rest')}"
                changes.append(
                    f"rename colliding attribute `{old_name}` → "
                    f"`{new_name}` on {type_name}"
                )
                break

    return changes


def _insert_attribute_declarations(
    lines: list[str], attribute_additions: dict[str, dict[str, list[dict]]]
) -> int:
    """Insert missing attribute declarations for (aspect, element_type)
    pairs that exist in BOTH template and project (see
    ``compute_attribute_declarations_to_add``) — insert-only, same as
    ``_insert_parent_declarations``: never touches an attribute the
    project already declares.

    New items are inserted at the end of that type's own ``attributes:``
    list, at the same indentation as its existing sibling ``- name:``
    items. When the type has no ``attributes:`` key yet, one is created
    right after its ``title:``/``parent:`` line (whichever is later —
    checked fresh against `lines`, so this naturally lands after a
    `parent:` line the parent-declarations sub-step just inserted, when
    that sub-step ran first). Mutates `lines` in place.

    Returns the number of attributes actually inserted.
    """
    insertions: list[tuple[int, list[str]]] = []
    n_added = 0

    for aspect_name, type_additions in attribute_additions.items():
        located = _locate_aspect_element_types(lines, aspect_name)
        if located is None:
            continue
        et_map, et_item_indent = located

        for type_name, new_attrs in type_additions.items():
            if not new_attrs:
                continue
            t_bounds = et_map.get(type_name)
            if t_bounds is None:
                continue
            t_start, t_end = t_bounds
            attrs_key_idx = _find_key_line(lines, t_start, t_end, "attributes")

            if attrs_key_idx is not None:
                result = _end_of_list(lines, attrs_key_idx, t_end)
                if result is None:
                    continue
                attr_item_indent, insert_at = result
                insertions.append(
                    (insert_at, _render_items(new_attrs, attr_item_indent))
                )
                n_added += len(new_attrs)
            else:
                field_indent = et_item_indent + 2
                anchor_idx = _find_own_title_line(lines, t_start, t_end, et_item_indent)
                # `parent:` is an inline scalar field (e.g. `parent: null`),
                # not a block-sequence key — `_find_key_line` only matches
                # a key with nothing (or a comment) after the colon, so it
                # would never find it; `_find_own_field_line` matches the
                # field regardless of its value shape.
                parent_idx = _find_own_field_line(
                    lines, t_start, t_end, et_item_indent, "parent"
                )
                if parent_idx is not None and (
                    anchor_idx is None or parent_idx > anchor_idx
                ):
                    anchor_idx = parent_idx
                if anchor_idx is None:
                    continue
                block_lines = [f"{' ' * field_indent}attributes:"]
                block_lines += _render_items(new_attrs, field_indent + 2)
                insertions.append((anchor_idx + 1, block_lines))
                n_added += len(new_attrs)

    for idx, new_lines in sorted(insertions, key=lambda t: t[0], reverse=True):
        lines[idx:idx] = new_lines

    return n_added


def insert_missing_methodology_blocks(
    text: str, template: dict, project: dict
) -> tuple[str, list[str]]:
    """Textually insert into `text` (the project's methodology.yaml source)
    any element/relationship type blocks that `template` has and `project`
    (its parsed form) lacks, without reserializing the whole file. Also:

    - Renames an attribute that collides with a core Element field to the
      template's resolved name (a real text edit — see
      ``compute_colliding_attribute_renames``).
    - Inserts any ``parent:`` declarations the template has for types the
      project already has but didn't declare a parent for (see
      ``compute_parent_declarations_to_add``).
    - Inserts any attribute declarations the template gained for types the
      project already has (see ``compute_attribute_declarations_to_add``)
      — insert-only, never removes or renames an attribute the project
      already declares (that's the rename sub-step's job, above).
    - Bumps the top-level ``version:`` line when the template's is newer.

    Returns (new_text, change_descriptions). An empty change list means
    nothing needed to change (fully idempotent — safe to call repeatedly).
    """
    changes: list[str] = []
    missing = compute_missing_types(template, project)

    trailing_newline = text.endswith("\n")
    lines = text.split("\n")
    if trailing_newline:
        lines = lines[:-1]

    # ── Sub-step: header fields (`domain:`, `tags:`) the template
    # declares and the project entirely lacks. Applied first — it only
    # ever inserts lines strictly before `aspects:`, so it never
    # invalidates offsets any later sub-step computes fresh afterward.
    header_additions = compute_missing_header_fields(template, project)
    if header_additions:
        n_header = _insert_header_fields(lines, header_additions)
        if n_header:
            changes.append(f"added header fields: {sorted(header_additions)}")

    # ── Sub-step: rename a colliding attribute to the template's resolved
    # name. Applied FIRST — a real text edit (not insert-only) of that
    # one `- name: <old>` line — so the attribute-declarations sub-step
    # below sees the renamed name as already present via
    # `_project_with_renames_applied` and doesn't also propose inserting
    # it as a brand new attribute.
    renames = compute_colliding_attribute_renames(template, project)
    if renames:
        changes.extend(_apply_colliding_attribute_renames(lines, renames))

    # ── Sub-step: `parent:` declarations for types that already exist in
    # both template and project. Applied before the missing-types insertion
    # below (which recomputes all line indices fresh from `lines`), so the
    # two sub-steps never see stale offsets from one another.
    parent_additions = compute_parent_declarations_to_add(template, project)
    if parent_additions:
        n_added = _insert_parent_declarations(lines, parent_additions)
        if n_added:
            changes.append(f"added parent declarations: {n_added}")

    # ── Sub-step: attribute declarations for types that already exist in
    # both template and project. Uses a renamed-in-memory copy of
    # `project` (see docstring above) purely to compute what's still
    # missing — applied against `lines`, which already has the rename
    # sub-step's edit baked in.
    project_for_attrs = _project_with_renames_applied(project, renames)
    attribute_additions = compute_attribute_declarations_to_add(
        template, project_for_attrs
    )
    if attribute_additions:
        n_attrs_added = _insert_attribute_declarations(lines, attribute_additions)
        if n_attrs_added:
            added_names = sorted(
                {
                    attr["name"]
                    for type_additions in attribute_additions.values()
                    for attrs in type_additions.values()
                    for attr in attrs
                }
            )
            changes.append(f"added attribute declarations: {added_names}")

    aspects_section = _find_aspects_section(lines)
    if aspects_section is not None and missing:
        first_item_idx, item_indent = aspects_section
        blocks = _aspect_blocks(lines, first_item_idx, item_indent)
        block_map = {name: (start, end) for name, start, end in blocks if name}

        # Process aspects from the last one in the file to the first, so that
        # inserting lines into one aspect never invalidates the (previously
        # computed) line indices of an aspect that appears earlier in the file.
        ordered_names = sorted(
            (n for n in missing if n in block_map),
            key=lambda n: block_map[n][0],
            reverse=True,
        )

        for aspect_name in ordered_names:
            start, end = block_map[aspect_name]
            spec = missing[aspect_name]
            missing_ets = spec.get("element_types") or []
            missing_rts = spec.get("relationship_types") or []
            if not missing_ets and not missing_rts:
                continue

            et_key_idx = _find_key_line(lines, start, end, "element_types")
            if et_key_idx is None:
                continue  # can't locate anchor — skip this aspect defensively
            field_indent = _indent_of(lines[et_key_idx])

            rt_key_idx = _find_key_line(
                lines, et_key_idx + 1, end, "relationship_types"
            )

            insertions: list[tuple[int, list[str]]] = []
            handled_rts = False

            if missing_rts and rt_key_idx is not None:
                result = _end_of_list(lines, rt_key_idx, end)
                if result is not None:
                    rt_item_indent, rt_insert_at = result
                    rt_lines = _render_items(missing_rts, rt_item_indent)
                    insertions.append((rt_insert_at, rt_lines))
                    changes.append(
                        f"{aspect_name}: +relationship_types "
                        f"{[t['name'] for t in missing_rts]}"
                    )
                    handled_rts = True

            need_new_rt_key = (
                bool(missing_rts) and not handled_rts and rt_key_idx is None
            )
            et_result = _end_of_list(lines, et_key_idx, end)

            if (missing_ets or need_new_rt_key) and et_result is not None:
                et_item_indent, et_insert_at = et_result
                block_lines: list[str] = []
                if missing_ets:
                    block_lines += _render_items(missing_ets, et_item_indent)
                    et_added = [t["name"] for t in missing_ets]
                    changes.append(f"{aspect_name}: +element_types {et_added}")
                if need_new_rt_key:
                    block_lines.append(f"{' ' * field_indent}relationship_types:")
                    block_lines += _render_items(missing_rts, field_indent)
                    changes.append(
                        f"{aspect_name}: +relationship_types "
                        f"{[t['name'] for t in missing_rts]} (new section)"
                    )
                insertions.append((et_insert_at, block_lines))

            for at_idx, new_lines in sorted(
                insertions, key=lambda t: t[0], reverse=True
            ):
                lines[at_idx:at_idx] = new_lines

    # ── Sub-step: top-level `roles:` the template declares (by name) that
    # the project lacks. Applied after the aspects/attributes sub-steps
    # above (which only ever touch lines inside the `aspects:` section)
    # and before the version bump — recomputes its own anchors fresh
    # against the current `lines`, so ordering relative to the others
    # doesn't matter.
    missing_roles = compute_missing_roles(template, project)
    if missing_roles:
        n_roles = _insert_roles_block(lines, missing_roles)
        if n_roles:
            changes.append(f"+roles {[r['name'] for r in missing_roles]}")

    version_change = _bump_version(lines, template, project)
    if version_change:
        changes.append(version_change)

    new_text = "\n".join(lines)
    if trailing_newline:
        new_text += "\n"
    return new_text, changes


def _template_dict_from_delta(project_data: dict, delta: dict) -> dict:
    """Build a synthetic "template" dict (as :func:`insert_missing_methodology_blocks`
    expects) that is just `project_data` plus the delta's new items —
    contract 6.5d's per-task ``methodology_delta``, applied by reusing
    this module's own insert-only machinery verbatim, the same way it
    already applies a package template's new types onto an existing
    project. The caller (a plugin's own methodology-delta validator, run
    before the ``formulate`` step is even requested) has already
    host-validated the delta — this function does not re-validate aspect/
    element_type existence, it just renders the requested additions.
    """
    template = copy.deepcopy(project_data)
    aspects_by_name = {
        a["name"]: a for a in (template.get("aspects") or []) if a.get("name")
    }

    for net in delta.get("new_element_types") or []:
        aspect = aspects_by_name.get(net.get("aspect"))
        if aspect is None:
            continue
        new_et: dict = {"name": net["name"], "title": net["title"]}
        if "parent" in net:
            new_et["parent"] = net["parent"]
        attrs = net.get("attributes") or []
        if attrs:
            new_et["attributes"] = [
                {
                    "name": a["name"],
                    "type": a.get("type", "string"),
                    "title": a["title"],
                }
                for a in attrs
            ]
        aspect.setdefault("element_types", []).append(new_et)

    for na in delta.get("new_attributes") or []:
        aspect = aspects_by_name.get(na.get("aspect"))
        if aspect is None:
            continue
        for et in aspect.get("element_types") or []:
            if et.get("name") == na.get("element_type"):
                et.setdefault("attributes", []).append(
                    {
                        "name": na["name"],
                        "type": na.get("type", "string"),
                        "title": na["title"],
                    }
                )
                break

    for nrt in delta.get("new_relationship_types") or []:
        aspect = aspects_by_name.get(nrt.get("aspect"))
        if aspect is None:
            continue
        rt = {
            "name": nrt["name"],
            "title": nrt["title"],
            "source_aspects": list(nrt.get("source_aspects") or []),
            "target_aspects": list(nrt.get("target_aspects") or []),
        }
        aspect.setdefault("relationship_types", []).append(rt)

    return template


def apply_methodology_delta(project_path: Path, delta: dict) -> tuple[str, str]:
    """Apply a per-task ``methodology_delta`` (contract 6.5d) to
    ``<project_path>/methodology.yaml``, insert-only, by reusing
    :func:`insert_missing_methodology_blocks` — the exact same textual-
    insertion machinery ``spec-editor migrate`` uses to bring a project up
    to date with a package template — fed a synthetic "template" that is
    just the project's own methodology plus the delta's new items (see
    :func:`_template_dict_from_delta`).

    Writes a timestamped ``.bak-*`` backup before writing (matching
    ``_migrate_methodology``'s own fail-safe posture), and restores it
    (raising) if the written file doesn't reload with every delta item
    actually present.

    Returns ``(change_summary, backup_filename)`` on success.

    Raises:
        ValueError: ``methodology.yaml`` missing/unparsable, the delta
            produced no textual change (e.g. already applied), or
            post-write verification failed (the backup is restored before
            raising).
    """
    method_path = project_path / "methodology.yaml"
    if not method_path.exists():
        raise ValueError(f"methodology.yaml not found at {method_path}")

    project_text = method_path.read_text(encoding="utf-8")
    try:
        project_data = yaml.safe_load(project_text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"could not parse methodology.yaml: {exc}") from exc

    template_data = _template_dict_from_delta(project_data, delta)
    new_text, changes = insert_missing_methodology_blocks(
        project_text, template_data, project_data
    )
    if not changes:
        raise ValueError(
            "methodology_delta produced no textual change (already applied?)"
        )

    backup_path = method_path.with_name(
        f"methodology.yaml.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    )
    shutil.copy2(method_path, backup_path)
    method_path.write_text(new_text, encoding="utf-8")

    try:
        reloaded = load_methodology(method_path)
        for net in delta.get("new_element_types") or []:
            et = get_element_type(reloaded, net["aspect"], net["name"])
            if et is None:
                raise ValueError(
                    f"element_type '{net['name']}' still missing after write"
                )
        for na in delta.get("new_attributes") or []:
            et = get_element_type(reloaded, na["aspect"], na["element_type"])
            if et is None or na["name"] not in {a.name for a in et.attributes}:
                raise ValueError(
                    f"attribute '{na['name']}' still missing on "
                    f"'{na['element_type']}' after write"
                )
        for nrt in delta.get("new_relationship_types") or []:
            aspect = get_aspect(reloaded, nrt["aspect"])
            if aspect is None or nrt["name"] not in {
                rt.name for rt in aspect.relationship_types
            }:
                raise ValueError(
                    f"relationship_type '{nrt['name']}' still missing after write"
                )
    except Exception as exc:
        shutil.copy2(backup_path, method_path)
        raise ValueError(f"verification failed, restored backup: {exc}") from exc

    return "; ".join(changes), backup_path.name


def _migrate_methodology(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    method_path = project_path / "methodology.yaml"
    if not method_path.exists():
        emit("SKIP", "methodology — methodology.yaml not found")
        return

    project_text = method_path.read_text(encoding="utf-8")
    try:
        project_data = yaml.safe_load(project_text) or {}
    except yaml.YAMLError as exc:
        emit("FAIL", f"methodology — could not parse methodology.yaml: {exc}")
        return

    name = project_data.get("name")
    template_path = _BUILTIN_METHODOLOGIES / f"{name}.yaml" if name else None
    if template_path is None or not template_path.is_file():
        aspect_names = {a.get("name") for a in project_data.get("aspects") or []}
        if {"implementation", "sources"} <= aspect_names:
            from src.config.methodology import MethodologyManager

            template_path = MethodologyManager().find("software") or (
                _BUILTIN_METHODOLOGIES / "software.yaml"
            )
        else:
            emit(
                "SKIP",
                f"methodology — no template for methodology '{name}' and project "
                "lacks 'implementation'/'sources' aspects to fall back to default",
            )
            return

    template_data = yaml.safe_load(template_path.read_text(encoding="utf-8")) or {}

    new_text, changes = insert_missing_methodology_blocks(
        project_text, template_data, project_data
    )

    if not changes:
        emit(
            "SKIP",
            f"methodology — already up to date with template '{template_path.stem}'",
        )
        return

    summary = "; ".join(changes)

    if dry_run:
        emit("WOULD", f"methodology — {summary}")
        return

    missing = compute_missing_types(template_data, project_data)
    parent_additions = compute_parent_declarations_to_add(template_data, project_data)
    renames = compute_colliding_attribute_renames(template_data, project_data)
    attribute_additions = compute_attribute_declarations_to_add(
        template_data, _project_with_renames_applied(project_data, renames)
    )
    header_additions = compute_missing_header_fields(template_data, project_data)
    missing_roles = compute_missing_roles(template_data, project_data)

    backup_path = method_path.with_name(
        f"methodology.yaml.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    )
    shutil.copy2(method_path, backup_path)
    method_path.write_text(new_text, encoding="utf-8")

    try:
        reloaded = load_methodology(method_path)
        for aspect_name, spec in missing.items():
            r_aspect = get_aspect(reloaded, aspect_name)
            if r_aspect is None:
                raise ValueError(f"aspect '{aspect_name}' missing after write")
            et_names = {et.name for et in r_aspect.element_types}
            rt_names = {rt.name for rt in r_aspect.relationship_types}
            for et in spec["element_types"]:
                if et["name"] not in et_names:
                    raise ValueError(f"element_type '{et['name']}' still missing")
            for rt in spec["relationship_types"]:
                if rt["name"] not in rt_names:
                    raise ValueError(f"relationship_type '{rt['name']}' still missing")
        for aspect_name, additions in parent_additions.items():
            for type_name, parent_value in additions.items():
                etype = get_element_type(reloaded, aspect_name, type_name)
                if etype is None:
                    raise ValueError(f"element_type '{type_name}' missing after write")
                if not etype.has_declared_parent() or etype.parent != parent_value:
                    raise ValueError(
                        f"parent declaration for '{type_name}' not applied "
                        f"(expected parent={parent_value!r}, got "
                        f"declared={etype.has_declared_parent()!r} "
                        f"value={etype.parent!r})"
                    )
        for aspect_name, type_renames in renames.items():
            for type_name, (old_name, new_name) in type_renames.items():
                etype = get_element_type(reloaded, aspect_name, type_name)
                if etype is None:
                    raise ValueError(f"element_type '{type_name}' missing after write")
                attr_names = {a.name for a in etype.attributes}
                if new_name not in attr_names:
                    raise ValueError(
                        f"renamed attribute '{new_name}' (from '{old_name}') "
                        f"not present on '{type_name}' after write"
                    )
                if old_name in attr_names:
                    raise ValueError(
                        f"colliding attribute '{old_name}' still present on "
                        f"'{type_name}' after rename"
                    )
        for aspect_name, type_additions in attribute_additions.items():
            for type_name, new_attrs in type_additions.items():
                etype = get_element_type(reloaded, aspect_name, type_name)
                if etype is None:
                    raise ValueError(f"element_type '{type_name}' missing after write")
                attr_names = {a.name for a in etype.attributes}
                for attr in new_attrs:
                    if attr["name"] not in attr_names:
                        raise ValueError(
                            f"attribute '{attr['name']}' still missing on "
                            f"'{type_name}' after write"
                        )
        for field_name, expected_value in header_additions.items():
            actual = getattr(reloaded, field_name, None)
            if actual != expected_value:
                raise ValueError(
                    f"header field '{field_name}' not applied "
                    f"(expected {expected_value!r}, got {actual!r})"
                )
        if missing_roles:
            role_names = {role.name for role in reloaded.roles}
            for role in missing_roles:
                if role["name"] not in role_names:
                    raise ValueError(f"role '{role['name']}' still missing after write")
    except Exception as exc:
        shutil.copy2(backup_path, method_path)
        emit("FAIL", f"methodology — verification failed, restored backup: {exc}")
        return

    emit("OK", f"methodology — {summary} (backup: {backup_path.name})")


# ======================================================================
# Step 2 — environment/deployment ids -> host / code_artifact (REQ-086)
# ======================================================================

_OLD_ID_RE = re.compile(r"\b(ENV|DEP)-([A-Za-z0-9][A-Za-z0-9_-]*)")
_HOST_KINDS = ("dev", "test", "prod")


def _old_id_files(project_path: Path) -> list[Path]:
    files = [
        f
        for root in ("aspects", "journal")
        for f in (project_path / root).rglob("*")
        if f.is_file() and f.suffix in (".md", ".json", ".jsonl", ".yaml")
    ]
    local = project_path / "local.yaml"
    return files + ([local] if local.exists() else [])


@implements("REQ-086")
def _migrate_hosts(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """One-off REQ-086 pass: ENV-* -> HOST-*, DEP-* -> CA-*, type environment -> host.



    Rewrites every id mention (relationships, ``verified:`` tags, content,
    journal events, local.yaml) and renames the element files; then checks
    that every host has a kind of dev / test / prod.
    """
    texts = {}
    for f in _old_id_files(project_path):
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if _OLD_ID_RE.search(text):
            texts[f] = text
    impl = project_path / "aspects" / "implementation"
    old_element_files = sorted(
        f for f in impl.glob("*.md") if _OLD_ID_RE.fullmatch(f.stem)
    )
    old_ids = sorted(
        {m.group(0) for t in texts.values() for m in _OLD_ID_RE.finditer(t)}
    )
    if not old_ids and not old_element_files:
        emit("SKIP", "hosts — no ENV-*/DEP-* ids left")
    else:
        if dry_run:
            emit(
                "WOULD", f"hosts — rewrite {len(old_ids)} old ids in {len(texts)} files"
            )
        else:
            storage = shared_storage(project_path)
            mapping = {}
            for old in old_ids:
                mapping[old] = (
                    "HOST-" + old[4:]
                    if old.startswith("ENV-")
                    else storage.allocate_id("CA")
                )
            for f, text in texts.items():
                text = _OLD_ID_RE.sub(lambda m: mapping[m.group(0)], text)
                f.write_text(text, encoding="utf-8")
            for f in old_element_files:
                new = impl / f"{mapping[f.stem]}.md"
                f.rename(new)
                new.write_text(
                    new.read_text(encoding="utf-8").replace(
                        "element_type: environment", "element_type: host"
                    ),
                    encoding="utf-8",
                )
            emit_op_event(
                "model/hosts_migrated",
                "info",
                "model/hosts_migrated",
                {"mapping": mapping},
                project_path=project_path,
                delivery=True,
                element_id="REQ-086",
                operation="model/hosts_migrated",
                outcome="ok",
            )
            emit("OK", f"hosts — renamed {len(mapping)} ids in {len(texts)} files")

    if dry_run:
        return
    for f in sorted(impl.glob("HOST-*.md")):
        front = yaml.safe_load(f.read_text(encoding="utf-8").split("---")[1]) or {}
        if front.get("kind") not in _HOST_KINDS:
            emit("FAIL", f"hosts — {f.stem} has no valid kind (dev, test, prod)")


# ======================================================================
# Step 3 — journal/ in .gitignore
# ======================================================================

# Anchored to the project root on purpose: a bare ``journal/`` also ignores
# ``src/journal/`` (the journal source package) — found 2026-09-19 when the
# whole package turned out to be un-committable.
_JOURNAL_GITIGNORE_LINE = "/journal/"
_LEGACY_JOURNAL_GITIGNORE_LINE = "journal/"


def ensure_gitignore_line(path: Path, line: str) -> bool:
    """Ensure `line` is present in the .gitignore at `path`.

    Creates the file if it doesn't exist, appends the line if the file
    exists but lacks it, and does nothing if it's already present.
    Returns True if the file was created or modified, False if it was
    already up to date.
    """
    if path.exists():
        text = path.read_text(encoding="utf-8")
        if line in text.splitlines():
            return False
        if text and not text.endswith("\n"):
            text += "\n"
        text += line + "\n"
        path.write_text(text, encoding="utf-8")
        return True

    path.write_text(line + "\n", encoding="utf-8")
    return True


def _migrate_gitignore(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    gitignore_path = project_path / ".gitignore"
    existing_lines: list[str] = []
    if gitignore_path.exists():
        existing_lines = gitignore_path.read_text(encoding="utf-8").splitlines()

    if _JOURNAL_GITIGNORE_LINE in existing_lines:
        emit("SKIP", f"gitignore — `{_JOURNAL_GITIGNORE_LINE}` already present")
        return

    if _LEGACY_JOURNAL_GITIGNORE_LINE in existing_lines:
        # Upgrade the unanchored pattern written by earlier versions: it
        # matched any directory named journal, including src/journal/.
        if dry_run:
            emit(
                "WOULD",
                f"gitignore — replace `{_LEGACY_JOURNAL_GITIGNORE_LINE}` with "
                f"`{_JOURNAL_GITIGNORE_LINE}` (the unanchored pattern also ignores src/journal/)",
            )
            return
        replaced = [
            _JOURNAL_GITIGNORE_LINE if ln == _LEGACY_JOURNAL_GITIGNORE_LINE else ln
            for ln in existing_lines
        ]
        gitignore_path.write_text("\n".join(replaced) + "\n", encoding="utf-8")
        emit(
            "OK",
            f"gitignore — replaced `{_LEGACY_JOURNAL_GITIGNORE_LINE}` with `{_JOURNAL_GITIGNORE_LINE}`",
        )
        return

    if dry_run:
        verb = "append to" if gitignore_path.exists() else "create"
        emit("WOULD", f"gitignore — {verb} .gitignore with `{_JOURNAL_GITIGNORE_LINE}`")
        return

    changed = ensure_gitignore_line(gitignore_path, _JOURNAL_GITIGNORE_LINE)
    if changed:
        emit("OK", f"gitignore — added `{_JOURNAL_GITIGNORE_LINE}`")
    else:
        emit("SKIP", f"gitignore — `{_JOURNAL_GITIGNORE_LINE}` already present")


# ======================================================================
# Step 4 — relationship linked_at/version snapshots (FIE-027)
# ======================================================================


def _earliest_change_ts(project_path: Path, element_id: str) -> str | None:
    """Best-effort timestamp of `element_id`'s EARLIEST recorded version
    from the `element_versions` journal projection — used as a stand-in
    for a relationship's missing `linked_at` when backfilling, since
    elements themselves carry no creation timestamp and the journal is the
    only place anything resembling one is recorded. None when the journal
    is disabled or has no history for this element.
    """
    try:
        from src.journal.projections import get_projection

        state = get_projection(project_path, "element_versions")
    except Exception:
        return None
    versions = state.get("elements", {}).get(element_id, {}).get("versions") or []
    return versions[0]["ts"] if versions else None


#: The journal event this migration records itself with, mirroring
#: REQ-053's `plan/migrated` (REQ-010's own named exception: a one-off,
#: explicit, journaled migration of already-stored project-model data).
RELATIONSHIP_MIGRATED_KIND = "relationship/migrated"


@implements("FIE-027")
def _migrate_relationship_snapshots(
    project_path: Path, *, dry_run: bool, emit: EmitFn
) -> None:
    """Backfill `linked_at`/`source_version`/`target_version` on every
    relationship entry that predates those fields (FIE-027,
    @implements("FIE-033")): `linked_at` from the owning element's
    earliest known journal timestamp (falling back to now when the journal
    has no history for it), and the version snapshots from both endpoints'
    CURRENT content fingerprints — there is no historical content to
    recover, so a freshly migrated entry simply starts non-suspect.
    Idempotent: an entry that already has `linked_at` is left untouched.

    This is the one-off, explicit, journaled migration REQ-010's own
    exception names — a relationship written before these fields existed
    is never lazily upgraded as a side effect of reading it; it reads with
    an explicit `has_snapshot=False` marker (never suspect, never an
    error) until an operator runs `spec-editor migrate`, which records one
    `relationship/migrated` event per element it backfills.
    """
    storage = shared_storage(project_path)
    summaries = storage.list_all()

    ids_needing_backfill = [
        summary.id
        for summary in summaries
        if any(
            entry.linked_at is None
            for entries in summary.relationships.values()
            for entry in entries
        )
    ]

    if not ids_needing_backfill:
        emit("SKIP", "relationships — all snapshots already backfilled")
        return

    if dry_run:
        for element_id in ids_needing_backfill:
            emit("WOULD", f"relationships — backfill snapshots on {element_id}")
        return

    for element_id in ids_needing_backfill:
        try:
            element = storage.read_element(element_id)
        except Exception as exc:
            emit("FAIL", f"relationships — {element_id}: {exc}")
            continue

        backfilled = 0
        for entries in element.relationships.values():
            for entry in entries:
                if entry.linked_at is not None:
                    continue
                try:
                    target = storage.read_element(entry.target)
                except Exception:
                    target = None
                entry.linked_at = (
                    _earliest_change_ts(project_path, element.id)
                    or datetime.now().isoformat()
                )
                entry.source_version = content_fingerprint(element)
                entry.target_version = (
                    content_fingerprint(target) if target is not None else None
                )
                backfilled += 1

        storage.write_element(element)
        emit_op_event(
            RELATIONSHIP_MIGRATED_KIND,
            "info",
            RELATIONSHIP_MIGRATED_KIND,
            {"element_id": element_id, "backfilled": backfilled},
            project_path=project_path,
            elements=[element_id],
            element_id="FIE-027",
            delivery=True,
            operation=RELATIONSHIP_MIGRATED_KIND,
            outcome="ok",
        )
        emit("OK", f"relationships — backfilled snapshots on {element_id}")


# ======================================================================
# Step 5 — questions.counter initialization (REQ-051)
# ======================================================================


@implements("REQ-051")
def _migrate_question_counter(
    project_path: Path, *, dry_run: bool, emit: EmitFn
) -> None:
    """Seed ``questions.counter`` from the high-water mark already in
    ``questions.jsonl`` if the stored value doesn't cover it yet (REQ-051)
    — makes the 2026-09-25 incident's manual counter fix (SRC-BUG-092)
    unnecessary on both a brand-new deployment and one dropped onto an
    existing ``questions.jsonl``. A no-op when the counter already covers
    every id on disk (including a project with no ``questions.jsonl`` yet).
    """
    from src.agents.question_ids import QuestionStore

    result = QuestionStore(project_path).migrate(dry_run=dry_run)
    if result["new_value"] == result["old_value"]:
        emit("SKIP", f"questions.counter — already at {result['old_value']}")
        return

    verb = "WOULD" if dry_run else "OK"
    emit(
        verb,
        f"questions.counter — {result['old_value']} -> {result['new_value']} "
        f"({result['questions_considered']} questions considered)",
    )


@implements("COM-885")
def migrate_question_element_links(
    project_path: Path, *, dry_run: bool, emit: EmitFn
) -> int:
    """One-time: give every open question that predates COM-885 its context
    ``element_ids``, taken from the ``escalation/human`` journal event that
    carries its id, and journal the run as ``question/migrated``.

    Where no event names the question, the ``[team:delivery][ID,ID]`` prefix
    of its text is read once, here, and nowhere else. The delivery_state
    projection no longer stores a question_id, so there is nothing to read
    from it. Returns the number of questions linked; a second run links none.
    """
    import re

    from src.agents.questions import QuestionList
    from src.journal.reader import JournalReader

    questions = QuestionList(project_path)
    open_unlinked = [
        q for q in questions.list_open() if not q.context.get("element_ids")
    ]
    unlinked = {q.id for q in open_unlinked}
    linked: dict[str, list[str]] = {}
    if unlinked:
        for event in _native_journal_iter(
            JournalReader(project_path), kinds=["escalation/human"]
        ):
            payload = event.payload or {}
            question_id = payload.get("question_id")
            ids = [str(e) for e in (payload.get("element_ids") or event.elements or [])]
            if question_id in unlinked and ids:
                linked[question_id] = ids
        prefix = re.compile(r"^\s*\[team:[^\]]*\]\[([^\]]+)\]")
        for q in open_unlinked:
            match = prefix.match(q.question)
            if q.id not in linked and match:
                ids = [i.strip() for i in match.group(1).split(",") if i.strip()]
                if ids:
                    linked[q.id] = ids
    if not linked:
        emit("SKIP", "question element links — no open question needs linking")
        return 0
    if dry_run:
        emit("WOULD", f"question element links — {len(linked)} question(s) to link")
        return len(linked)
    for question_id, ids in linked.items():
        questions.update_context(question_id, element_ids=ids)
    emit_op_event(
        "question/migrated",
        "info",
        "question/migrated",
        {"migration": "question_element_links", "questions": linked},
        project_path=str(project_path),
        elements=sorted({e for ids in linked.values() for e in ids}),
        element_id="COM-885",
        delivery=True,
        operation="question/migrated",
        outcome="ok",
    )
    emit("OK", f"question element links — {len(linked)} question(s) linked")
    return len(linked)


@implements("COM-2001")
def _migrate_stored_audience(
    project_path: Path, *, dry_run: bool, emit: EmitFn
) -> None:
    """One-off: stored open technical / ``[team:…]`` / team-routed questions
    get audience ``team`` (``QuestionList.migrate_stored_audience``)."""
    from src.agents.questions import QuestionList

    changed = QuestionList(project_path).migrate_stored_audience(dry_run=dry_run)
    if dry_run:
        n = len(changed)
        emit(
            "WOULD" if n else "SKIP", f"question audience — {n} question(s) to correct"
        )
        return
    if changed:
        emit("OK", f"question audience — {len(changed)} question(s) set to team")
    else:
        emit("SKIP", "question audience — no stored question needs correcting")


# ======================================================================
# Step 6 — stored plan tasks: ac_ref/path (REQ-053)
# ======================================================================


@implements("REQ-053")
def _migrate_plan_tasks(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Give every plan task already stored in the journal a valid
    ``ac_ref`` and ``path`` (REQ-053), recording each repaired plan as a
    ``plan/migrated`` event — the one-off migration REQ-010's own
    exception names, without which the plans written before those fields
    became required stay unreadable (SRC-BUG-081).

    A step of the delivery cycle, so it only runs where that cycle is
    installed: with the ``cycle`` plugin absent there are no plans in the
    journal to migrate and the step reports SKIP. Idempotent, like every
    other step — a second run finds nothing to fix.
    """
    from src.extensions.registry import get_extension

    result = get_extension("delivery").migrate_plan_tasks(project_path, dry_run=dry_run)
    if result is None:
        emit("SKIP", "plan tasks — the delivery cycle is not installed")
        return
    if not result["migrated"]:
        emit(
            "SKIP",
            f"plan tasks — {len(result['skipped'])} plan(s) already carry ac_ref/path",
        )
        return

    verb = "WOULD" if dry_run else "OK"
    for migrated in result["migrated"]:
        emit(
            verb,
            f"plan tasks — {migrated['plan_id']}: "
            f"{migrated['fixed_tasks']} task(s) given ac_ref/path",
        )


# ======================================================================
# Step 8a — storage-written journal events onto the emit shape (COM-511)
# ======================================================================

JOURNAL_EVENTS_MIGRATED_KIND = "migrate/journal_events_completed"

#: kind -> (fields every event has, optional fields only some actions carry)
_STORAGE_EVENT_SHAPES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "element/changed": (
        (
            "element_id",
            "action",
            "aspect",
            "element_type",
            "status",
            "before_hash",
            "after_hash",
            "path",
        ),
        ("attempted_id", "attempted_title"),
    ),
    "status/transition": (("element_id", "old_status", "new_status", "by"), ()),
}


def _conform_storage_event(obj: dict) -> dict | None:
    """Return ``obj`` rewritten into the ``emit`` shape, or None if it already is."""
    shape = _STORAGE_EVENT_SHAPES.get(obj.get("kind", ""))
    payload = obj.get("payload")
    if shape is None or not isinstance(payload, dict):
        return None
    required, optional = shape
    fixed = {k: payload.get(k) for k in required}
    fixed.update({k: payload[k] for k in optional if k in payload})
    elements = obj.get("elements")
    element_id = fixed["element_id"]
    if not isinstance(elements, list) or (element_id and element_id not in elements):
        elements = [element_id] if element_id else []
    if fixed == payload and elements == obj.get("elements"):
        return None
    return {**obj, "payload": fixed, "elements": elements}


@implements("COM-511")
def _migrate_journal_storage_events(
    project_path: Path, *, dry_run: bool, emit: EmitFn
) -> None:
    """Carry forward the events the removed storage journal wrapper stored (COM-511).

    Checks every stored ``element/changed`` / ``status/transition`` event
    against the shape ``emit`` produces and rewrites the ones that differ;
    the run is journaled once as ``migrate/journal_events_completed``. A
    re-run finds nothing to rewrite and records nothing.
    """
    from src.journal.rotation import journal_files
    from src.storage.atomic_write import atomic_write_text

    journal_dir = project_path / "journal"
    rewrites: list[tuple[Path, list[str]]] = []
    changed = 0
    for jf in journal_files(journal_dir):
        lines = jf.read_text(encoding="utf-8").splitlines()
        file_changed = 0
        for i, raw in enumerate(lines):
            try:
                obj = json.loads(raw)
                fixed = _conform_storage_event(obj)
            except (ValueError, AttributeError):
                continue  # corrupt line: readers skip it too
            if fixed is not None:
                lines[i] = json.dumps(fixed, ensure_ascii=False)
                file_changed += 1
        if file_changed:
            rewrites.append((jf, lines))
            changed += file_changed
    if not changed:
        emit("SKIP", "journal events — storage events already in the emit shape")
        return
    if dry_run:
        emit("WOULD", f"journal events — rewrite {changed} storage event(s)")
        return
    from src.journal.index import load_or_build_index

    for jf, lines in rewrites:
        atomic_write_text(jf, "\n".join(lines) + "\n")
        load_or_build_index(journal_dir, jf)
    emit_op_event(
        JOURNAL_EVENTS_MIGRATED_KIND,
        "info",
        JOURNAL_EVENTS_MIGRATED_KIND,
        {"rewritten": changed},
        project_path=project_path,
        element_id="COM-511",
        delivery=True,
        operation=JOURNAL_EVENTS_MIGRATED_KIND,
        outcome="ok",
    )
    emit("OK", f"journal events — {changed} storage event(s) rewritten")


# ======================================================================
# Step 8b — trigger on stored task/queued events (COM-434)
# ======================================================================

TASK_TRIGGERS_MIGRATED_KIND = "migrate/task_triggers_completed"


@implements("COM-434")
def _migrate_task_triggers(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Give every stored ``task/queued`` event the trigger COM-434 requires.

    Rewrites the events wherever the journal currently lives — the
    tracestorage store once it is enabled, ``journal/*.jsonl`` before — and
    journals the run once as ``migrate/task_triggers_completed``. A re-run
    finds every event already carrying a trigger and records nothing.
    """
    from src.extensions.registry import get_extension

    delivery = get_extension("delivery")
    changed = _rewrite_stored_events(
        project_path, "task/queued", delivery.backfill_trigger, dry_run=dry_run
    )
    if not changed:
        emit(
            "SKIP", "task triggers — every task/queued event already carries a trigger"
        )
        return
    if dry_run:
        emit(
            "WOULD", f"task triggers — add a trigger to {changed} task/queued event(s)"
        )
        return
    emit_op_event(
        TASK_TRIGGERS_MIGRATED_KIND,
        "info",
        TASK_TRIGGERS_MIGRATED_KIND,
        {"backfilled": changed},
        project_path=project_path,
        element_id="COM-434",
        delivery=True,
        operation=TASK_TRIGGERS_MIGRATED_KIND,
        outcome="ok",
    )
    emit("OK", f"task triggers — {changed} task/queued event(s) given a trigger")


@implements("COM-1454")
def _migrate_profile_events(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Give every stored ``profile/recorded`` event the process, duration,
    samples, revision and host COM-1454 requires, from its artefact, and
    journal the run once as ``profile/migrated``. A re-run changes nothing.


    """
    from src.profiling import PROFILE_MIGRATED_KIND, upgrade_profile_event

    changed = _rewrite_stored_events(
        project_path,
        "profile/recorded",
        lambda record: upgrade_profile_event(project_path, record),
        dry_run=dry_run,
    )
    if not changed:
        emit("SKIP", "profile events — every profile/recorded event has its full shape")
        return
    if dry_run:
        emit("WOULD", f"profile events — complete {changed} profile/recorded event(s)")
        return
    emit_op_event(
        PROFILE_MIGRATED_KIND,
        "info",
        PROFILE_MIGRATED_KIND,
        {"backfilled": changed},
        project_path=project_path,
        element_id="COM-1454",
        delivery=True,
        operation=PROFILE_MIGRATED_KIND,
        outcome="ok",
    )
    emit("OK", f"profile events — {changed} profile/recorded event(s) completed")


def _rewrite_stored_events(
    project_path: Path,
    kind: str,
    fix: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    dry_run: bool,
) -> int:
    """Replace every stored ``kind`` event for which ``fix`` returns a record —
    wherever the journal currently lives: the tracestorage store once it is
    enabled, ``journal/*.jsonl`` before. Returns how many were (or, on a dry
    run, would be) rewritten.
    """
    from src.journal import store
    from src.legacy_db import check

    check(store.db_path(project_path), __name__)
    if store.is_enabled(project_path):
        conn = store.connect(project_path, create=False)
        assert conn is not None
        try:
            rows = conn.execute(
                "SELECT seq, data FROM journal_events WHERE data LIKE ?",
                (f'%"kind":"{kind}"%',),
            ).fetchall()
            updates = []
            for seq, data in rows:
                fixed = fix(json.loads(data))
                if fixed is not None:
                    dumped = json.dumps(
                        fixed, ensure_ascii=False, separators=(",", ":")
                    )
                    updates.append((dumped, seq))
            changed = len(updates)
            if changed and not dry_run:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    "UPDATE journal_events SET data = ? WHERE seq = ?", updates
                )
                conn.execute("COMMIT")
        finally:
            conn.close()
    else:
        from src.journal.index import load_or_build_index
        from src.journal.rotation import journal_files
        from src.storage.atomic_write import atomic_write_text

        journal_dir = project_path / "journal"
        rewrites: list[tuple[Path, list[str]]] = []
        changed = 0
        for jf in journal_files(journal_dir):
            lines = jf.read_text(encoding="utf-8").splitlines()
            file_changed = 0
            for i, raw in enumerate(lines):
                try:
                    fixed = fix(json.loads(raw))
                except (ValueError, AttributeError):
                    continue  # corrupt line: readers skip it too
                if fixed is not None:
                    lines[i] = json.dumps(fixed, ensure_ascii=False)
                    file_changed += 1
            if file_changed:
                rewrites.append((jf, lines))
                changed += file_changed
        if changed and not dry_run:
            for jf, lines in rewrites:
                atomic_write_text(jf, "\n".join(lines) + "\n")
                load_or_build_index(journal_dir, jf)
    return changed


# ======================================================================
# Step 8 — journal jsonl -> tracestorage (COM-602)
# ======================================================================


@implements("COM-602", "COM-2136", "COM-2172", note="(report_unimported_events)")
def _migrate_journal_store(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Consolidate with rollback and measurements."""
    from src.journal.consolidation import (
        consolidate_journal_store,
        is_consolidated,
        pending_reason,
    )

    if is_consolidated(project_path):
        emit("SKIP", "journal store — already consolidated")
        return
    if dry_run:
        emit(
            "WOULD",
            "journal store — snapshot, consolidate, verify and measure reads"
            f" ({pending_reason(project_path)})",
        )

        from src.journal.store import unimported_per_file

        for name, count in unimported_per_file(project_path).items():
            emit("NOTE", f"journal input {name}: {count} event(s) not in the store")
        from src.journal.consolidation import expected_step_durations

        for step, seconds in expected_step_durations(project_path).items():
            emit("NOTE", f"journal step {step}: expected {seconds} s")
        return
    report = consolidate_journal_store(project_path)
    emit("OK", "journal store — consolidated; rollback snapshot saved")
    for phase in ("before", "after"):
        data = report[phase]
        emit(
            "NOTE",
            f"{phase}: disk={data['disk_bytes']} B, store={data['store_bytes']} B, FTS={data['fts_bytes']} B",
        )
        emit(
            "NOTE",
            f"{phase} read ms: "
            + ", ".join(f"{name}={ms:.3f}" for name, ms in data["read_ms"].items()),
        )


# ======================================================================
# Step 8c — op_events rows -> unified schema (COM-842)
# ======================================================================

OP_EVENTS_MIGRATED_KIND = "migrate/op_events_completed"


@implements("COM-842")
def _migrate_op_events(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Bring stored op_events rows to the unified events.db schema (COM-842).

    Adds missing columns, fills empty level/message/host and archives rows
    with an empty operation to ``runtime/events_archive.db``; journaled once
    as ``migrate/op_events_completed``. A re-run changes nothing.
    """
    from src.journal import store

    if dry_run:
        emit("WOULD", "op events — migrate stored rows to the unified schema")
        return
    result = store.migrate_op_events(project_path)
    if not any(result.values()):
        emit("SKIP", "op events — stored rows already in the unified schema")
        return
    emit_op_event(
        OP_EVENTS_MIGRATED_KIND,
        "info",
        OP_EVENTS_MIGRATED_KIND,
        dict(result),
        project_path=project_path,
        element_id="COM-842",
        delivery=True,
        operation=OP_EVENTS_MIGRATED_KIND,
        outcome="ok",
    )
    emit(
        "OK",
        f"op events — {result['columns']} column(s) added, {result['populated']} value(s) "
        f"filled, {result['archived']} row(s) without operation archived",
    )


OP_TABLES_DROPPED_KIND = "migrate/op_tables_dropped_completed"


@implements("MOD-004", "COM-842", "COM-2740")
def _migrate_drop_op_tables(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Drop the dead op_events tables from runtime/events.db (COM-2740).

    A run that drops something is journaled once as
    ``migrate/op_tables_dropped_completed``; a re-run changes nothing and
    records nothing.
    """
    from src.journal import store

    if dry_run:
        emit(
            "WOULD",
            "op tables — drop op_events, op_events_run, op_events_element from events.db",
        )
        return
    dropped = store.drop_dead_op_tables(project_path)
    if not dropped:
        emit("SKIP", "op tables — none left in events.db")
        return
    emit_op_event(
        OP_TABLES_DROPPED_KIND,
        "info",
        OP_TABLES_DROPPED_KIND,
        {"dropped": dropped},
        project_path=project_path,
        element_id="COM-2740",
        delivery=True,
        operation=OP_TABLES_DROPPED_KIND,
        outcome="ok",
    )
    emit("OK", f"op tables — dropped {', '.join(dropped)} from events.db")


# ======================================================================
# Step 9 — monthly journal files -> daily files + indexes (COM-383)
# ======================================================================


@implements("COM-383")
def _migrate_journal_days(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Split ``journal/<YYYY-MM>.jsonl`` into day files and build their indexes."""
    from src.journal.rotation import monthly_files, split_monthly_journal

    files = monthly_files(project_path / "journal")
    if not files:
        emit("SKIP", "journal days — no monthly files")
        return
    if dry_run:
        emit(
            "WOULD",
            f"journal days — split {len(files)} monthly file(s) into daily files and indexes",
        )
        return
    result = split_monthly_journal(project_path)
    emit(
        "OK",
        f"journal days — {result['events']} event(s) split into {result['days']} day file(s)",
    )


# ======================================================================
# Step 10 — decision records out of the model (REQ-140)
# ======================================================================


@implements("REQ-140")
def _decision_record_ids(project_path: Path) -> list[str]:
    """Ids of the decision records under ``aspects/``: an element file in a
    ``decisions`` folder, under the aspect ``decisions`` or of the type
    ``decision``, whatever its id. Deleted copies are not records."""
    from src.storage.queries import find_decision_record_ids

    return find_decision_record_ids(project_path)


@implements(
    "REQ-140",
    "REQ-010",
    note="one explicit, journaled removal of the model's decision records",
)
def _migrate_decision_records(
    project_path: Path, *, dry_run: bool, emit: EmitFn
) -> None:
    """Delete every decision record and the ``aspects/decisions`` folder (REQ-140).

    A decision in force is a rule on the element it governs; who decided
    stays traceable through the deciding source and the journal. The
    removal is journaled once as ``model/decision_records_removed``.
    """
    from src.storage.queries import aspect_dir_exists, remove_empty_aspect_dir

    ids = _decision_record_ids(project_path)
    if not ids and not aspect_dir_exists(project_path, "decisions"):
        emit("SKIP", "decision records — none in the model")
        return
    if dry_run:
        emit("WOULD", f"decision records — delete {len(ids)}: {', '.join(ids)}")
        return
    storage = shared_storage(project_path)
    for element_id in ids:
        try:
            storage.delete_element(element_id)
        except KeyError as exc:
            emit("FAIL", f"decision records — {element_id}: {exc}")
    left = _decision_record_ids(project_path)
    if left:
        emit("FAIL", f"decision records — still in the model: {', '.join(left)}")
        return
    remove_empty_aspect_dir(project_path, "decisions")
    emit_op_event(
        "model/decision_records_removed",
        "info",
        "model/decision_records_removed",
        {"ids": ids},
        project_path=project_path,
        delivery=True,
        element_id="REQ-140",
        operation="model/decision_records_removed",
        outcome="ok",
    )
    emit("OK", f"decision records — deleted {len(ids)}: {', '.join(ids)}")


# ======================================================================
# migrate command
# ======================================================================


@implements("COM-1240")
@implements("COM-1288")
def _migrate_project_identity(
    project_path: Path, *, dry_run: bool, emit: EmitFn
) -> None:
    """Step: move the running project onto its key (COM-1240)."""
    from src.cli.migrate_project_identity import migrate_project_identity

    client = None
    try:
        import os

        import redis

        # The raw address, never get_queue_url: that reads project.yaml, which
        # this step may have to create first (SRC-BUG-471).
        url = os.environ.get("SPEC_EDITOR_QUEUE_URL", "")
        if not url:
            from src.config.layered_settings import load_settings

            url = load_settings(project_path).get_str("queue_url")
        if "redis" not in url:
            raise ValueError("no redis queue address")
        client = redis.Redis.from_url(url.split("?")[0])
        client.ping()
    except Exception:
        # No derivable queue address: the manifest and registry are still
        # written, the stream rename is reported as not done.
        client = None
        emit("NOTE", "project identity — stream rename not done: no queue address")

    class _Store:
        def keys(self, pattern: str) -> list[str]:
            if client is None:
                return []
            return [k.decode() for k in client.scan_iter(pattern)]

        def rename(self, old: str, new: str) -> None:
            assert client is not None
            client.rename(old, new)

        def delete(self, key: str) -> None:
            assert client is not None
            client.delete(key)

    from src.config.project_registry import registry_home

    migrate_project_identity(
        project_path,
        _Store(),
        home_dir=registry_home(),
        dry_run=dry_run,
        emit=emit,
    )


@implements("COM-1737")
def _migrate_agents_config(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Step: convert or retire a v1 agents.yaml (COM-1737)."""
    from src.agents.migrate_config import migrate_agents_config

    try:
        result = migrate_agents_config(project_path, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        emit("FAIL", f"agents.yaml: {exc}")
        return
    if result == "none":
        emit("SKIP", "agents.yaml: nothing to migrate")
    else:
        emit("WOULD" if dry_run else "OK", f"agents.yaml: v1 {result}")


class RuntimeDirsMigrationRefusedError(RuntimeError):
    """Raised when legacy runtime/logs migration is blocked by active processes, locks, or conflicts."""


def _is_flock_held(lock_path: Path) -> bool:
    """Return True if ``lock_path`` currently has an active POSIX ``flock``."""
    if not lock_path.is_file():
        return False
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except OSError:
        try:
            fd = os.open(lock_path, os.O_RDONLY)
        except OSError:
            return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            return True
        return False
    else:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _read_pid_from_file(path: Path) -> int | None:
    """Extract a positive integer PID from a plain text or JSON ``.pid`` file."""
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    if raw.isdigit():
        pid = int(raw)
        return pid if pid > 0 else None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if isinstance(data, dict):
        parsed_pid = data.get("pid")
        if (
            isinstance(parsed_pid, int)
            and not isinstance(parsed_pid, bool)
            and parsed_pid > 0
        ):
            return parsed_pid
    return None


def _find_active_runtime_blockers(project_path: Path) -> list[str]:
    """Return human-readable descriptions of active server, MCP, engine processes or locks."""
    from src.mcp.control_contour import (
        engine_process_file,
        engine_process_pid,
        supervisor_pid,
    )

    root = project_path.resolve()
    blockers: list[str] = []

    for record_path in (
        root / "runtime" / "mcp-http.json",
        root / DOT_SPEC_EDITOR_DIR / "runtime" / "mcp-http.json",
    ):
        if not record_path.is_file():
            continue
        try:
            data = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            pid = data.get("pid")
            if isinstance(pid, int) and not isinstance(pid, bool) and pid_alive(pid):
                port = data.get("port")
                port_info = f", port {port}" if isinstance(port, int) else ""
                rel = record_path.relative_to(root)
                blockers.append(
                    f"active MCP HTTP server (pid {pid}{port_info}, record {rel})"
                )

    sup_pid = supervisor_pid(root)
    if sup_pid is not None:
        blockers.append(f"active control contour supervisor (pid {sup_pid})")

    eng_pid = engine_process_pid(root)
    if eng_pid is not None:
        blockers.append(f"active engine process (pid {eng_pid})")

    for runtime_root in (root / "runtime", root / DOT_SPEC_EDITOR_DIR / "runtime"):
        if not runtime_root.is_dir():
            continue
        for pid_file in sorted(runtime_root.rglob("*.pid")):
            pid = _read_pid_from_file(pid_file)
            if pid is not None and pid_alive(pid):
                rel = pid_file.relative_to(root)
                blockers.append(f"active process recorded in {rel} (pid {pid})")

    candidate_locks: list[tuple[Path, str]] = [
        (engine_process_file(root).with_suffix(".lock"), "engine process lock"),
        (
            root / DOT_SPEC_EDITOR_DIR / "storage.lock",
            f"{DOT_SPEC_EDITOR_DIR}/storage.lock",
        ),
    ]
    for search_root in (
        root / "runtime",
        root / "logs",
        root / DOT_SPEC_EDITOR_DIR / "runtime",
        root / DOT_SPEC_EDITOR_DIR / "logs",
    ):
        if not search_root.is_dir():
            continue
        for path in sorted(search_root.rglob("*")):
            if path.is_file() and (path.name == ".lock" or path.suffix == ".lock"):
                candidate_locks.append((path, str(path.relative_to(root))))

    seen_locks: set[Path] = set()
    for lock_path, label in candidate_locks:
        try:
            resolved_lock = lock_path.resolve()
        except OSError:
            resolved_lock = lock_path
        if resolved_lock in seen_locks:
            continue
        seen_locks.add(resolved_lock)
        if _is_flock_held(lock_path):
            blockers.append(f"active lock held on {label}")

    return blockers


def _find_merge_conflicts(src: Path, dst: Path) -> list[str]:
    """Return relative paths that would collide when merging ``src`` into ``dst``."""
    conflicts: list[str] = []
    for item in sorted(src.rglob("*")):
        rel = item.relative_to(src)
        target = dst / rel
        if not target.exists():
            continue
        if item.is_dir() and target.is_dir():
            continue
        conflicts.append(str(rel))
    return conflicts


def _merge_directory(src: Path, dst: Path) -> None:
    """Move all entries from ``src`` into ``dst`` without overwriting existing files."""
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        target = dst / item.name
        if item.is_dir() and target.is_dir():
            _merge_directory(item, target)
        else:
            shutil.move(str(item), str(target))
    src.rmdir()


@implements("COM-3156")
def migrate_runtime_dirs(
    project_path: Path, *, dry_run: bool = False
) -> dict[str, str]:
    """Safely move legacy top-level ``runtime/`` and ``logs/`` into ``.spec-editor/``.

    Refuses with :class:`RuntimeDirsMigrationRefusedError` if any active
    server, MCP, or engine process or lock exists for ``project_path``, or if
    merging into an existing target directory would overwrite files.
    """
    root = Path(project_path).resolve()
    pairs = (
        ("runtime", root / "runtime", root / DOT_SPEC_EDITOR_DIR / "runtime"),
        ("logs", root / "logs", root / DOT_SPEC_EDITOR_DIR / "logs"),
    )

    if not any(src.exists() for _, src, _ in pairs):
        return {"runtime": "skipped", "logs": "skipped"}

    blockers = _find_active_runtime_blockers(root)
    if blockers:
        detail = "; ".join(blockers)
        raise RuntimeDirsMigrationRefusedError(
            f"Cannot migrate legacy runtime/logs directories for {root} while active "
            f"processes or locks exist: {detail}. Stop the running server, MCP, and "
            "engine processes (e.g. `spec-editor agents stop`) and re-run `spec-editor migrate`."
        )

    plan: list[tuple[str, Path, Path, str]] = []
    for name, src, dst in pairs:
        if not src.exists():
            plan.append((name, src, dst, "skipped"))
            continue
        if not src.is_dir():
            raise RuntimeDirsMigrationRefusedError(
                f"Cannot migrate legacy {name} path {src}: expected a directory. "
                "Remove or rename it manually and re-run `spec-editor migrate`."
            )
        if dst.exists():
            if not dst.is_dir():
                raise RuntimeDirsMigrationRefusedError(
                    f"Cannot migrate legacy {name} directory into {dst}: target exists "
                    "and is not a directory. Resolve it manually and re-run `spec-editor migrate`."
                )
            conflicts = _find_merge_conflicts(src, dst)
            if conflicts:
                sample = ", ".join(conflicts[:5])
                more = f" (+{len(conflicts) - 5} more)" if len(conflicts) > 5 else ""
                raise RuntimeDirsMigrationRefusedError(
                    f"Cannot merge legacy {name}/ into {dst}: conflicting files exist "
                    f"({sample}{more}). Reconcile them manually and re-run `spec-editor migrate`."
                )
            plan.append((name, src, dst, "merge"))
        else:
            plan.append((name, src, dst, "move"))

    result: dict[str, str] = {}
    for name, src, dst, action in plan:
        if action == "skipped":
            result[name] = "skipped"
        elif action == "move":
            if dry_run:
                result[name] = "would_move"
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                result[name] = "moved"
        elif action == "merge":
            if dry_run:
                result[name] = "would_merge"
            else:
                _merge_directory(src, dst)
                result[name] = "merged"

    return result


@implements("COM-3156")
def _migrate_runtime_dirs(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    """Step: move legacy top-level ``runtime/`` and ``logs/`` into ``.spec-editor/`` (COM-3156)."""
    try:
        result = migrate_runtime_dirs(project_path, dry_run=dry_run)
    except RuntimeDirsMigrationRefusedError as exc:
        emit("FAIL", f"runtime dirs — {exc}")
        return

    if all(status == "skipped" for status in result.values()):
        emit("SKIP", "runtime dirs — no legacy runtime/ or logs/ directories")
        return

    summary = ", ".join(
        f"{name}: {status}" for name, status in result.items() if status != "skipped"
    )
    emit("WOULD" if dry_run else "OK", f"runtime dirs — {summary}")


@cli.command(name="migrate")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would change without writing anything",
)
@click.option(
    "--yes",
    is_flag=True,
    help="Do not prompt for confirmation before writing",
)
@click.argument(
    "target",
    required=False,
    type=click.Choice(
        [
            "markers",
            "live-evidence",
            "settings",
            "project-identity",
            "violates-links",
            "live-steps",
            "journal-store",
            "journal-store-rollback",
            "decision-records",
            "runtime-dirs",
        ]
    ),
)
@json_output_option
@implements(
    "COM-2554",
    "COM-2553",
    "REQ-010",
    "COM-2136",
    "COM-1240",
    "COM-2042",
    "COM-1809",
    "COM-3156",
    note="source roots belong to the supplied code tree.; model data changes only on explicit migration.; explicit maintenance with a reversible result.; one unwrapped line per step, so a long; explicit one-off, never a startup migration.; deliberately explicit, never a startup migration.",
)
def migrate_cmd(
    path: str,
    dry_run: bool,
    yes: bool,
    target: str | None = None,
) -> None:
    """Idempotently migrate a project to the current methodology/tooling conventions.

    Steps: add methodology types the template gained since the project's
    methodology.yaml was last touched, rename ENV-*/DEP-* ids to HOST-*/CA-*
    (REQ-086), make sure `journal/` is gitignored, backfill
    `linked_at`/version snapshots (FIE-027) on relationships that predate
    them, seed `questions.counter` from `questions.jsonl` if it doesn't
    already cover it (REQ-051), give every plan task stored in the
    journal a valid `ac_ref`/`path` (REQ-053), give every stored
    `task/queued` event a trigger (COM-434), and give every stored
    `profile/recorded` event its process/duration/samples/revision/host
    (COM-1454).

    \b
    Preview:  spec-editor migrate -p . --dry-run
    Apply:    spec-editor migrate -p . --yes
    Violates preview: spec-editor migrate violates-links -p . --dry-run
    Violates apply:   spec-editor migrate violates-links -p . --yes
    Decision records: spec-editor migrate decision-records -p . (REQ-140)
    """
    project_path = Path(path).resolve()
    if target == "markers":
        from src.code_index.migrate_markers import migrate_markers

        try:
            preview = migrate_markers(project_path, dry_run=True, emit=console.print)
            if (
                not dry_run
                and preview
                and (yes or click.confirm("Rewrite source markers?", default=False))
            ):
                changed = migrate_markers(project_path, emit=console.print)
                console.print(f"Rewrote {len(changed)} files")
        except (SyntaxError, ValueError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc
        return
    resolved = resolve_project_path(project_path)
    if resolved is not None:
        project_path = resolved

    if target == "live-evidence":
        from src.config.live_signals import migrate_live_evidence

        changed = migrate_live_evidence(project_path, dry_run=dry_run)
        for relative in changed:
            console.print(f"{'WOULD' if dry_run else 'OK'} {relative}")
        return

    if target in ("journal-store", "journal-store-rollback"):
        from src.journal.consolidation import rollback_journal_store

        if target == "journal-store-rollback":
            if dry_run:
                console.print("Would restore the journal store rollback snapshot")
            else:
                rollback_journal_store(project_path)
                console.print("Journal store rollback restored")
        else:
            _migrate_journal_store(
                project_path,
                dry_run=dry_run,
                emit=lambda status, msg: console.print(f"{status:<5} {msg}"),
            )
        return

    if target == "settings":
        from src.config.layered_settings import (
            SettingsMigrationRefusedError,
            migrate_settings,
        )

        try:
            moved = migrate_settings(project_path, dry_run=dry_run)
        except SettingsMigrationRefusedError as exc:
            raise click.ClickException(str(exc)) from exc
        console.print(f"machine keys -> host element: {moved['machine']}")
        console.print(f"personal keys -> user.yaml: {moved['personal']}")
        console.print(f"account records -> accounts.yaml: {moved.get('accounts', [])}")
        return

    if target == "project-identity":
        # project path stays intact in narrow / non-tty output.
        _migrate_project_identity(
            project_path,
            dry_run=dry_run,
            emit=lambda status, msg: console.print(
                f"{status:<5} {msg}", soft_wrap=True
            ),
        )
        return

    if target == "decision-records":
        _migrate_decision_records(
            project_path,
            dry_run=dry_run,
            emit=lambda status, msg: console.print(
                f"{status:<5} {msg}", soft_wrap=True
            ),
        )
        return

    if target == "runtime-dirs":
        try:
            result = migrate_runtime_dirs(project_path, dry_run=dry_run)
        except RuntimeDirsMigrationRefusedError as exc:
            raise click.ClickException(str(exc)) from exc
        if all(status == "skipped" for status in result.values()):
            console.print(
                "SKIP  runtime dirs — no legacy runtime/ or logs/ directories"
            )
        else:
            tag = "WOULD" if dry_run else "OK"
            summary = ", ".join(
                f"{name}: {status}"
                for name, status in result.items()
                if status != "skipped"
            )
            console.print(f"{tag:<5} runtime dirs — {summary}")
        return

    if target == "live-steps":
        from src.cli.migrate_live_steps import migrate_live_steps

        migrate_live_steps(
            project_path,
            dry_run=dry_run,
            emit=lambda status, msg: console.print(f"{status:<5} {msg}"),
        )
        return

    if target == "violates-links":
        from src.extensions.registry import get_extension

        delivery = get_extension("delivery")
        preview = delivery.migrate_violates_links(project_path, dry_run=True)
        if preview is None:
            raise click.ClickException("The delivery cycle is not installed")

        def by_state(counts: dict[str, int]) -> str:
            return ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"

        console.print(
            f"violates links: {len(preview['removed'])} to remove, "
            f"{len(preview['fix_verified'])} to mark fix_verified; "
            f"by state: {by_state(preview['before'])}",
            soft_wrap=True,
        )
        if dry_run or not (preview["removed"] or preview["fix_verified"]):
            return
        if not yes and not click.confirm(
            "Apply violates-link migration?", default=False
        ):
            return
        result = delivery.migrate_violates_links(project_path, dry_run=False)
        console.print(
            f"violates links: {len(result['removed'])} removed, "
            f"{len(result['fix_verified'])} marked fix_verified; "
            f"before: {by_state(result['before'])}, after: {by_state(result['after'])}",
            soft_wrap=True,
        )
        return

    console.print(f"[bold]Migrating project[/bold] at {project_path}")
    if dry_run:
        console.print("[dim](dry run — no changes will be written)[/dim]")
    console.print()

    proceed = dry_run or yes or click.confirm("Proceed with migration?", default=True)
    if not proceed:
        console.print("[yellow]Aborted — no changes made.[/yellow]")
        return

    counts = {"OK": 0, "SKIP": 0, "WOULD": 0, "FAIL": 0, "NOTE": 0}

    def emit(status: str, message: str) -> None:
        counts[status] += 1
        color = _STATUS_COLORS.get(status, "white")
        console.print(f"[{color}]{status:<5}[/{color}] {message}")

    _migrate_methodology(project_path, dry_run=dry_run, emit=emit)
    _migrate_hosts(project_path, dry_run=dry_run, emit=emit)
    _migrate_gitignore(project_path, dry_run=dry_run, emit=emit)
    _migrate_relationship_snapshots(project_path, dry_run=dry_run, emit=emit)
    _migrate_question_counter(project_path, dry_run=dry_run, emit=emit)
    _migrate_plan_tasks(project_path, dry_run=dry_run, emit=emit)
    migrate_question_element_links(project_path, dry_run=dry_run, emit=emit)
    _migrate_stored_audience(project_path, dry_run=dry_run, emit=emit)
    _migrate_journal_days(project_path, dry_run=dry_run, emit=emit)
    _migrate_decision_records(project_path, dry_run=dry_run, emit=emit)
    _migrate_journal_storage_events(project_path, dry_run=dry_run, emit=emit)
    _migrate_task_triggers(project_path, dry_run=dry_run, emit=emit)
    _migrate_profile_events(project_path, dry_run=dry_run, emit=emit)
    _migrate_journal_store(project_path, dry_run=dry_run, emit=emit)
    _migrate_op_events(project_path, dry_run=dry_run, emit=emit)
    _migrate_drop_op_tables(project_path, dry_run=dry_run, emit=emit)
    _migrate_project_identity(project_path, dry_run=dry_run, emit=emit)
    _migrate_agents_config(project_path, dry_run=dry_run, emit=emit)
    _migrate_runtime_dirs(project_path, dry_run=dry_run, emit=emit)

    console.print()
    console.print(
        f"[bold]Summary:[/bold] {counts['OK']} OK, {counts['SKIP']} SKIP, "
        f"{counts['WOULD']} WOULD, {counts['FAIL']} FAIL"
    )

    if counts["FAIL"]:
        raise SystemExit(1)


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    migrate_question_element_links,
    "5db77d00932e0e10e1ecb9b9e698b82e357384b74340fbbb90c86857f0e17083",
    "d1a68948aa3df538a30673663d34d06b9661865b4b15c619294f8c35e11d8e66",
)
