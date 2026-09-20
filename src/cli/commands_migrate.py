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
2. Creates ``environment`` elements (aspect ``implementation``) for any
   entries listed under ``environments:`` in ``local.yaml`` that don't
   already exist.
3. Ensures the project's ``.gitignore`` excludes the runtime ``journal/``
   directory.

Every step is idempotent: running the command again should report SKIP
for everything already done.
"""

import copy
import re
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import click
import yaml

from src.cli.commands import _BUILTIN_METHODOLOGIES, cli, console
from src.config.engine import resolve_project_path
from src.config.methodology import (
    _CORE_ELEMENT_FIELDS,
    get_aspect,
    get_element_type,
    load_methodology,
)
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus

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
        r["name"] for r in (project.get("roles") or []) if isinstance(r, dict) and r.get("name")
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
        tags = fields["tags"] or []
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
                lines[attr_start] = (
                    f"{m.group('indent')}{new_name}{m.group('rest')}"
                )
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
                anchor_idx = _find_own_title_line(
                    lines, t_start, t_end, et_item_indent
                )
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
            changes.append(
                f"+roles {[r['name'] for r in missing_roles]}"
            )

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
        et: dict = {"name": net["name"], "title": net["title"]}
        if "parent" in net:
            et["parent"] = net["parent"]
        attrs = net.get("attributes") or []
        if attrs:
            et["attributes"] = [
                {
                    "name": a["name"],
                    "type": a.get("type", "string"),
                    "title": a["title"],
                }
                for a in attrs
            ]
        aspect.setdefault("element_types", []).append(et)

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
            template_path = _BUILTIN_METHODOLOGIES / "waterfall.yaml"
        else:
            emit(
                "SKIP",
                f"methodology — no template for methodology '{name}' and project "
                "lacks 'implementation'/'sources' aspects to fall back to waterfall",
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
                et = get_element_type(reloaded, aspect_name, type_name)
                if et is None:
                    raise ValueError(
                        f"element_type '{type_name}' missing after write"
                    )
                if not et.has_declared_parent() or et.parent != parent_value:
                    raise ValueError(
                        f"parent declaration for '{type_name}' not applied "
                        f"(expected parent={parent_value!r}, got "
                        f"declared={et.has_declared_parent()!r} "
                        f"value={et.parent!r})"
                    )
        for aspect_name, type_renames in renames.items():
            for type_name, (old_name, new_name) in type_renames.items():
                et = get_element_type(reloaded, aspect_name, type_name)
                if et is None:
                    raise ValueError(f"element_type '{type_name}' missing after write")
                attr_names = {a.name for a in et.attributes}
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
                et = get_element_type(reloaded, aspect_name, type_name)
                if et is None:
                    raise ValueError(f"element_type '{type_name}' missing after write")
                attr_names = {a.name for a in et.attributes}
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
                    raise ValueError(
                        f"role '{role['name']}' still missing after write"
                    )
    except Exception as exc:
        shutil.copy2(backup_path, method_path)
        emit("FAIL", f"methodology — verification failed, restored backup: {exc}")
        return

    emit("OK", f"methodology — {summary} (backup: {backup_path.name})")


# ======================================================================
# Step 2 — environments from local.yaml
# ======================================================================


def _environment_content(env: dict) -> str:
    title = env.get("title", env.get("id", ""))
    kind = env.get("kind", "")
    log_channel = env.get("log_channel", "")
    base_url = env.get("base_url", "")
    return (
        f"# {title}\n\n"
        "| Field | Value |\n"
        "| --- | --- |\n"
        f"| kind | {kind} |\n"
        f"| log_channel | {log_channel} |\n"
        f"| base_url | {base_url} |\n"
    )


def _migrate_environments(project_path: Path, *, dry_run: bool, emit: EmitFn) -> None:
    local_path = project_path / "local.yaml"
    if not local_path.exists():
        emit("SKIP", "environments — local.yaml not found")
        return

    try:
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        emit("FAIL", f"environments — could not parse local.yaml: {exc}")
        return

    environments = local_data.get("environments")
    if not environments:
        emit(
            "SKIP",
            "environments — local.yaml has no `environments:` list "
            "(expected schema: [{id: ENV-prod, title: Production, kind: prod, "
            "log_channel: loki-prod, base_url: https://...}])",
        )
        return

    storage = FilesystemStorage(project_path)
    for env in environments:
        env_id = env.get("id")
        if not env_id:
            emit("FAIL", f"environments — entry missing `id`: {env!r}")
            continue
        if storage.exists(env_id):
            emit("SKIP", f"environments — {env_id} already exists")
            continue
        if dry_run:
            title = env.get("title", env_id)
            emit("WOULD", f"environments — create {env_id} ({title})")
            continue

        element = Element(
            aspect="implementation",
            element_type="environment",
            id=env_id,
            title=env.get("title", env_id),
            status=ElementStatus.REVIEWED,
            content=_environment_content(env),
            tags=["environment", env.get("kind", "")],
            attributes={
                "kind": env.get("kind", ""),
                "log_channel": env.get("log_channel", ""),
                "base_url": env.get("base_url", ""),
            },
        )
        # dedupe_by_title=False: env_id is a caller-assigned unique id from
        # local.yaml's `environments:` list — a title collision with an
        # existing environment must create a new element, not merge away.
        storage.write_element(element, dedupe_by_title=False)
        emit("OK", f"environments — created {env_id}")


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
# migrate command
# ======================================================================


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
def migrate_cmd(path: str, dry_run: bool, yes: bool) -> None:
    """Idempotently migrate a project to the current methodology/tooling conventions.

    Steps: add methodology types the template gained since the project's
    methodology.yaml was last touched, create local.yaml `environments:` as
    `environment` elements, and make sure `journal/` is gitignored.

    \b
    Preview:  spec-editor migrate -p . --dry-run
    Apply:    spec-editor migrate -p . --yes
    """
    project_path = Path(path).resolve()
    resolved = resolve_project_path(project_path)
    if resolved is not None:
        project_path = resolved

    console.print(f"[bold]Migrating project[/bold] at {project_path}")
    if dry_run:
        console.print("[dim](dry run — no changes will be written)[/dim]")
    console.print()

    proceed = dry_run or yes or click.confirm("Proceed with migration?", default=True)
    if not proceed:
        console.print("[yellow]Aborted — no changes made.[/yellow]")
        return

    counts = {"OK": 0, "SKIP": 0, "WOULD": 0, "FAIL": 0}

    def emit(status: str, message: str) -> None:
        counts[status] += 1
        color = _STATUS_COLORS.get(status, "white")
        console.print(f"[{color}]{status:<5}[/{color}] {message}")

    _migrate_methodology(project_path, dry_run=dry_run, emit=emit)
    _migrate_environments(project_path, dry_run=dry_run, emit=emit)
    _migrate_gitignore(project_path, dry_run=dry_run, emit=emit)

    console.print()
    console.print(
        f"[bold]Summary:[/bold] {counts['OK']} OK, {counts['SKIP']} SKIP, "
        f"{counts['WOULD']} WOULD, {counts['FAIL']} FAIL"
    )

    if counts["FAIL"]:
        raise SystemExit(1)
