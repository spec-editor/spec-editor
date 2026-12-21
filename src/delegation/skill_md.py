"""``SKILL.md`` format: parsing and rendering one skill file.

Per COM-051 the skills catalog is stored in the ``SKILL.md`` shape (the
agentskills.io convention): a directory per skill,
``data/skills/<skill-id>/SKILL.md``, holding YAML front-matter followed by a
markdown body. Front-matter carries the two fields the level-1 index needs
(``name``, ``description``), the phrases the level-2 list matches on
(``triggers``), and everything else the skill needs to run under
``metadata`` (``tools``, ``requires_owner_confirmation``); the markdown body
is the prompt itself, read in full only for the level-3 view.

This module only turns one file into a :class:`Skill`
and back — never a directory of files. It also has the
one primitive the three-level prompt disclosure
is built on: :func:`load_skill_metadata` reads a file's front matter — name,
description, triggers, tools — without keeping its body, which is what lets
level 1 (the index) and level 2 (a selected skill's metadata) stay cheap no
matter how much a skill's prompt has to say. Only level 3 (the full view) ever
calls :func:`load_skill_md`.


"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import frontmatter
from pydantic import BaseModel, ConfigDict, Field

from src.tracing import implements, implements_module

implements_module("COM-051", "COM-3025")


__all__ = [
    "Skill",
    "SKILL_MD_FILENAME",
    "build_reengineer_skill_text",
    "load_skill_catalog",
    "load_skill_md",
    "load_skill_metadata",
    "parse_skill_md",
    "render_skill_md",
]

#: The file name a skill directory must contain to be loadable.
SKILL_MD_FILENAME = "SKILL.md"


@implements("COM-2295", note="use the runtime's reengineer status constants.")
def _resolve_skill_text(name: str, text: str) -> str:
    """"""
    if name == "reengineer":
        from src.providers.mcp_access import (
            REENGINEER_STATUS_REVIEWED,
            REENGINEER_STATUS_TESTED,
        )

        text = text.replace("{{REENGINEER_STATUS_TESTED}}", REENGINEER_STATUS_TESTED)
        text = text.replace(
            "{{REENGINEER_STATUS_REVIEWED}}", REENGINEER_STATUS_REVIEWED
        )
    return text


PARENT_TYPES_PLACEHOLDER = "{{REENGINEER_PARENT_TYPES}}"
STARTING_RULES_PLACEHOLDER = "{{REENGINEER_STARTING_RULES}}"
_WRITTEN_ASPECT = re.compile(r"aspect=(\w+)")


def _starting_rules_instruction(methodology: Any) -> str:
    source_aspect = "sources"
    source_type = "source"
    if methodology is not None:
        for aspect in getattr(methodology, "aspects", ()):
            if aspect.name == "sources" and getattr(aspect, "element_types", None):
                type_names = [et.name for et in aspect.element_types]
                source_type = "source" if "source" in type_names else type_names[0]
                break
    return (
        "Starting architecture rule proposals (awaiting owner approval):\n"
        "- From the discovered project structure (layers, one data-access layer, "
        "one gateway to the LLM), emit draft starting architecture rule proposals "
        f"as {source_aspect}.{source_type} elements tagged `architecture-rule` and "
        "`rule-proposal`.\n"
        "- Set `status=draft` and `owner_approved=false` on every proposed rule; "
        "never auto-approve starting rules.\n"
        "- Keep every proposed rule valid under the project methodology (declared "
        "element type and declared attributes only)."
    )


@implements("COM-2746", "COM-3025", note="list, per element type the run writes, the")
def build_reengineer_skill_text(text: str, methodology: Any) -> str:
    """
    parent types the project methodology allows, and instruct emitting
    unapproved starting architecture rule proposals from discovered structure.

    The run writes into the aspects the skill text names (``aspect=…``). Every
    element type ``methodology`` declares in them is listed, screen types
    included, with its allowed parents read from ``methodology`` at build time:
    the declared types, none (an empty list), or any (no rule for the type).
    """
    written = set(_WRITTEN_ASPECT.findall(text))
    rules = methodology.requirement_form
    lines: list[str] = []
    for aspect in methodology.aspects:
        if aspect.name not in written:
            continue
        for element_type in aspect.element_types:
            parents = (
                rules.allowed_parent_types(aspect.name, element_type.name)
                if rules
                else None
            )
            if parents is None:
                allowed = "any (the methodology declares no restriction)"
            else:
                allowed = ", ".join(parents) or "none (set no parent)"
            lines.append(f"- {aspect.name}.{element_type.name}: parent types {allowed}")
    listing = (
        "Allowed parent types (from the project methodology; any other parent "
        "fails strict validation):\n" + "\n".join(lines)
    )
    rendered = text.replace(PARENT_TYPES_PLACEHOLDER, listing)
    starting_rules = _starting_rules_instruction(methodology)
    if STARTING_RULES_PLACEHOLDER in rendered:
        rendered = rendered.replace(STARTING_RULES_PLACEHOLDER, starting_rules)
    elif starting_rules not in rendered:
        rendered = f"{rendered.rstrip()}\n\n{starting_rules}"
    return rendered


@implements("MOD-013", "MOD-015")
class Skill(BaseModel):
    """A role skill — prompt and toolset, loaded from a ``SKILL.md``/YAML entry.

    ``requires_owner_confirmation`` is the one thing about a skill that is not
    about its content: whether the owner has to approve a run of it before it
    starts. It defaults to ``False`` because a skill is a competence, not a
    request, and the ``delegate`` skill (MOD-015) states it explicitly so a
    reader of ``data/skills/delegate/SKILL.md`` can see that its cycle is
    fully automatic. Spelled ``requiresOwnerConfirmation`` in YAML.



    """

    model_config = ConfigDict(populate_by_name=True)

    name: str
    description: str = ""
    prompt: str = ""  # if empty — use the caller's own default
    tools: list[str] = Field(default_factory=list)  # tool names (if empty — all)
    requires_owner_confirmation: bool = Field(
        default=False, alias="requiresOwnerConfirmation"
    )
    #: Phrases that make this skill relevant to a task; carried into the
    #: level-2 disclosure list alongside the other metadata (COM-051).
    triggers: list[str] = Field(default_factory=list)
    #: Human-curated protection guard: pinned skills are never overwritten or
    #: archived (COM-3169).
    pinned: bool = False
    #: Recoverable archive flag: archived skills stay on disk for restoration
    #: (COM-3169).
    archived: bool = False


def parse_skill_md(text: str) -> Skill:
    """Parse one ``SKILL.md`` document's text into a :class:`Skill`.

    The body (everything after the closing ``---``) becomes ``prompt``;
    reengineer status tokens resolve from the runtime constants.
    ``metadata.tools`` and ``metadata.requires_owner_confirmation``
    are read from the nested ``metadata`` mapping so a skill file keeps its
    execution details separate from the ``name``/``description``/``triggers``
    the disclosure levels read directly.
    """
    post = frontmatter.loads(text)
    front: dict[str, Any] = post.metadata
    metadata: dict[str, Any] = front.get("metadata") or {}
    return Skill(
        name=front["name"],
        description=_resolve_skill_text(front["name"], front.get("description", "")),
        triggers=list(front.get("triggers") or []),
        pinned=bool(front.get("pinned", False)),
        archived=bool(front.get("archived", False)),
        tools=list(metadata.get("tools") or []),
        requiresOwnerConfirmation=bool(
            metadata.get("requires_owner_confirmation", False)
        ),
        prompt=_resolve_skill_text(front["name"], post.content.strip("\n")),
    )


def load_skill_md(path: Path) -> Skill:
    """Read and parse a ``SKILL.md`` file at ``path``."""
    return parse_skill_md(path.read_text(encoding="utf-8"))


@implements("COM-051")
def load_skill_catalog(
    catalog_dirs: Sequence[Path], names: Sequence[str]
) -> dict[str, Skill]:
    """Load the explicitly requested skills from ``<skill-id>/SKILL.md`` files.

    The one catalog loader (COM-051): only ``<dir>/<skill-id>/SKILL.md`` is
    read, only the skills named in ``names`` are loaded (an empty list loads
    nothing), a skill whose body is empty is skipped, and a later directory
    wins a name clash.


    """
    catalog: dict[str, Skill] = {}
    for skill_id in names:
        for catalog_dir in catalog_dirs:
            skill_file = catalog_dir / skill_id / SKILL_MD_FILENAME
            if not skill_file.is_file():
                continue
            skill = load_skill_md(skill_file)
            if skill.prompt.strip():
                catalog[skill_id] = skill
    return catalog


@implements("COM-051")
def load_skill_metadata(path: Path) -> dict[str, Any]:
    """The front matter of one ``SKILL.md`` file, its body left unkept.

    The file still has to be read off disk once, but only
    ``post.metadata`` — ``name``, ``description``, ``triggers`` and the
    nested ``metadata`` block — is returned; the parsed body
    (``post.content``) is dropped the moment this call returns. This is
    what the prompt disclosure reader builds level 1 and level 2
    from, so neither one grows with how long a skill's prompt is.


    """
    post = frontmatter.loads(path.read_text(encoding="utf-8"))
    metadata: dict[str, Any] = dict(post.metadata)
    if "description" in metadata:
        metadata["description"] = _resolve_skill_text(
            metadata["name"], metadata["description"]
        )
    return metadata


def render_skill_md(skill: Skill) -> str:
    """Render ``skill`` back into ``SKILL.md`` text (front-matter + body).

    The inverse of :func:`parse_skill_md`, used by the migration generator
    (``scripts/migrate_skills_to_skillmd.py``) and by anything else that
    needs to write a skill out in the catalog's canonical format.
    """
    front_matter: dict[str, Any] = {
        "name": skill.name,
        "description": skill.description,
        "triggers": list(skill.triggers),
        "metadata": {
            "tools": list(skill.tools),
            "requires_owner_confirmation": skill.requires_owner_confirmation,
        },
    }
    if skill.pinned:
        front_matter["pinned"] = True
    if skill.archived:
        front_matter["archived"] = True
    post = frontmatter.Post(content=skill.prompt.strip("\n") + "\n", **front_matter)
    return frontmatter.dumps(post) + "\n"
