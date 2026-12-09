"""Domain-specific methodology generation (contract 6.5c).

"LLM proposes, host commits" — the same posture as a plugin's own
methodology formulator: the model is asked
for a YAML-only document describing ONLY the domain's own aspects and
roles (never the kernel — ``data/methodologies/_kernel.yaml``, the
invariant part spec-editor's own code depends on by name). This module
(the host) then, and ONLY then:

1. Rejects a proposal that names an aspect like a kernel aspect (the
   kernel is merged in verbatim by the host below — it must never be
   generated).
2. Merges the kernel's own aspects around the generated ones: the
   kernel's first aspect first, the generated aspects in the middle, the
   kernel's remaining aspect(s) last (for today's two-aspect kernel:
   ``sources``, *generated*, ``implementation``) — see
   :func:`_merge_aspects`.
3. Rewires the kernel's own relationship types that point at aspects
   outside the kernel (e.g. the catalog's ``violates``/``implements``/
   ``tested_by`` point at waterfall-specific aspects like ``modules`` —
   see :func:`_rewire_relationship_type`) to point at the *generated*
   aspects instead, since a generated methodology has none of the
   catalog's own domain aspects.
4. Restricts every role's ``skills`` to the package's own offered skill
   list (the ``data/skills/`` SKILL.md catalog) — an invented skill name
   is silently dropped, never trusted.
5. Validates the merged result via ``Methodology.model_validate`` (every
   existing validator runs: declared parents, role-aspect references,
   core-field collisions) and :func:`~src.config.methodology.check_kernel`
   (must come back empty — guaranteed by construction, since the kernel's
   own element/relationship types are copied in verbatim).
6. Retries ONCE (mirroring ``Formulator._formulate_once``) with the
   previous error appended, then gives up.

Nothing is ever written to disk from here — :meth:`MethodologyGenerator.generate`
only returns the proposal; the caller (``spec-editor init``/
``spec-editor methodology generate``) writes ``methodology.yaml`` only
after an explicit human confirmation, and never for a non-interactive
run without ``--generate-methodology --yes``.
"""

from __future__ import annotations

from typing import Any, cast

import yaml
from pydantic import BaseModel, ValidationError

from src.config.methodology import (
    _CORE_ELEMENT_FIELDS,
    AspectDef,
    Methodology,
    check_kernel,
    load_kernel,
)
from src.llm.gateway import gateway_complete
from src.providers.base import LLMProvider, Message, MessageRole
from src.tracing import implements
from src.utils.yaml_repair import safe_load_lenient

_MAX_ATTEMPTS = 2
_TEMPERATURE = 0.4
# Reasoning models (DeepSeek V4 Pro) count their thinking against this
# budget: 4 096 truncated a 5-aspect proposal mid-YAML on a live run.
_MAX_TOKENS = 16384
_METHODOLOGY_VERSION = "1.2"


class MethodologyGenerationError(RuntimeError):
    """Raised when the model's proposal is still invalid after all retries.

    Carries the last host-validation error text; the caller writes
    nothing to disk when this is raised.
    """


class GeneratedMethodology(BaseModel):
    """A generated-and-merged-and-validated methodology, not yet written."""

    yaml_text: str
    methodology: Methodology
    summary: str


# ======================================================================
# Offered skills (from the package's own data/skills/ catalog — never
# hardcoded, so this module names no methodology-specific vocabulary)
# ======================================================================


@implements("COM-051")
def _offered_skills() -> list[str]:
    """The shipped catalog's skill names, read from its ``SKILL.md`` files.

    Front matter only (:func:`~skills_memory.skill_md.load_skill_metadata`)
    — the offered list needs names, never prompt bodies.


    """
    from src.config._data_path import data_path
    from src.delegation.skill_md import SKILL_MD_FILENAME, load_skill_metadata

    catalog = data_path("skills")
    if not catalog.is_dir():
        return []
    names: list[str] = []
    for skill_md in sorted(catalog.glob(f"*/{SKILL_MD_FILENAME}")):
        name = load_skill_metadata(skill_md).get("name")
        if name:
            names.append(name)
    return names


# ======================================================================
# Prompt rendering
# ======================================================================

_SYSTEM_PROMPT = """\
You are the Methodology Generator in Spec Editor.

Given a description of a problem domain, propose a DOMAIN-SPECIFIC \
methodology: the vocabulary of specification aspects for that domain, and \
the agent roles that would author and maintain elements in them.

You NEVER propose the invariant kernel aspects -- the host merges those in \
automatically, verbatim, around what you propose. The kernel aspect names \
are given to you below; never reuse one of them for a domain aspect.

You NEVER write to any project. You only propose; the host validates your \
proposal against its own schema and against the kernel, merges it, and only \
a human decides whether to write it to disk.

Respond with YAML ONLY -- no markdown code fences, no prose before or after \
the document -- matching EXACTLY this schema:

name: <short slug, e.g. "mobile_banking">
description: <string -- what this methodology is for>
domain: <string -- the domain, e.g. "mobile banking">
tags: [<string>, ...]              # a few keywords for catalog search
aspects:
  - name: <slug, e.g. "compliance_rules">
    title: <human title>
    description: <string>
    visual:                      # OPTIONAL graph-drawing hint; omit unless useful
      graph: {nodes: [<element_type>], layout: <string>}
    element_types:
      - name: <slug>
        title: <human title>
        parent: <name of another element_type in THIS SAME aspect, or null for a root type>
        attributes:
          - name: <slug>
            type: string | number | boolean | object | list
            title: <human title>
      # every element_type MUST declare `parent` explicitly -- use null for a root
    relationship_types:
      - name: <slug>
        title: <human title>
        source_aspects: [<aspect name>, ...]   # your own aspects only
        target_aspects: [<aspect name>, ...]   # your own aspects only
        cardinality: 1-to-1 | 1-to-many | many-to-many
roles:
  - name: <slug>
    title: <human title>
    description: <string>
    skills: [<skill name>, ...]    # ONLY from the offered skill list below -- never invent one
    aspects: [<aspect name>, ...]  # ONLY from the aspects YOU proposed above
    analysis: true | false         # true if this role reviews/discusses in the analytical supervisor's rounds

Rules:
- Propose 2 to 6 domain aspects (not more), with clear, non-overlapping names.
- Never name a domain aspect after one of the kernel aspects listed below.
- Every relationship_type's source_aspects/target_aspects must name aspects \
YOU proposed above -- never a kernel aspect (the host wires the kernel's \
own relationships to your aspects automatically).
- Output nothing but the YAML document."""


def _render_prompt(
    domain_text: str,
    language: str,
    kernel_aspect_names: list[str],
    offered_skills: list[str],
) -> list[Message]:
    system = _SYSTEM_PROMPT
    system += (
        "\n\n## Kernel aspect names (never reuse these for a domain aspect)\n"
        + ", ".join(kernel_aspect_names)
    )
    system += "\n\n## Offered skills (choose skills ONLY from this list)\n" + (
        ", ".join(offered_skills) if offered_skills else "(none offered)"
    )
    if language and language != "en":
        system += f"\n\nWrite every title/description in language code '{language}'."

    user = f"Generate a methodology for this domain:\n\n{domain_text}"
    return [
        Message(role=MessageRole.SYSTEM, content=system),
        Message(role=MessageRole.USER, content=user),
    ]


def _strip_code_fences(text: str) -> str:
    stripped = (text or "").strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.split("\n")
    lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


# ======================================================================
# Kernel merge (steps 1-3 of the module docstring)
# ======================================================================


def _rewire_names(
    names: list[str], kernel_aspect_names: set[str], generated_aspect_names: list[str]
) -> list[str]:
    """Keep every kernel-aspect name in `names` as-is; replace every
    non-kernel name (a catalog-specific aspect the kernel template was
    written against, e.g. ``modules``) with the full list of *generated*
    aspect names, deduplicated, appended after whatever kernel names
    remain. A `names` list containing only kernel aspects is returned
    unchanged.
    """
    kept = [n for n in names if n in kernel_aspect_names]
    dropped_non_kernel = any(n not in kernel_aspect_names for n in names)
    if dropped_non_kernel:
        for g in generated_aspect_names:
            if g not in kept:
                kept.append(g)
    return kept


def _rewire_relationship_type(
    rt, kernel_aspect_names: set[str], generated_aspect_names: list[str]
):
    return rt.model_copy(
        update={
            "source_aspects": _rewire_names(
                rt.source_aspects, kernel_aspect_names, generated_aspect_names
            ),
            "target_aspects": _rewire_names(
                rt.target_aspects, kernel_aspect_names, generated_aspect_names
            ),
        }
    )


def _rewired_kernel_aspect_dict(
    aspect: AspectDef, kernel_aspect_names: set[str], generated_aspect_names: list[str]
) -> dict[str, Any]:
    rewired = aspect.model_copy(
        update={
            "relationship_types": [
                _rewire_relationship_type(
                    rt, kernel_aspect_names, generated_aspect_names
                )
                for rt in aspect.relationship_types
            ]
        }
    )
    return rewired.model_dump()


def _merge_aspects(
    kernel: Methodology, generated_aspects_raw: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """``[kernel.aspects[0], *generated, *kernel.aspects[1:]]`` — for
    today's kernel (``sources``, ``implementation``) this is exactly
    "sources first, generated aspects, implementation last", per contract
    6.5c. Generalizes to a kernel with more than two aspects by keeping
    every OTHER kernel aspect after the generated ones, in the kernel's
    own declared order.
    """
    kernel_aspect_names = {a.name for a in kernel.aspects}
    kernel_dicts = [
        _rewired_kernel_aspect_dict(
            a,
            kernel_aspect_names,
            [
                cast(str, g.get("name"))
                for g in generated_aspects_raw
                if isinstance(g, dict) and g.get("name")
            ],
        )
        for a in kernel.aspects
    ]
    if not kernel_dicts:
        return list(generated_aspects_raw)
    first, *rest = kernel_dicts
    return [first, *generated_aspects_raw, *rest]


@implements("COM-537", note="the kernel's common_attributes (e.g.")
def _build_methodology_dict(
    parsed: dict[str, Any], kernel: Methodology
) -> dict[str, Any]:
    generated_aspects_raw = [
        a for a in (parsed.get("aspects") or []) if isinstance(a, dict)
    ]
    merged_aspects = _merge_aspects(kernel, generated_aspects_raw)

    offered = set(_offered_skills())
    filtered_roles: list[dict[str, Any]] = []
    for role in parsed.get("roles") or []:
        if not isinstance(role, dict):
            continue
        role = dict(role)
        role["skills"] = [s for s in (role.get("skills") or []) if s in offered]
        filtered_roles.append(role)

    skills_union: list[str] = []
    for role in filtered_roles:
        for skill in role.get("skills") or []:
            if skill not in skills_union:
                skills_union.append(skill)

    return {
        "name": parsed.get("name", ""),
        "version": _METHODOLOGY_VERSION,
        "description": parsed.get("description", ""),
        "domain": parsed.get("domain", ""),
        "tags": list(parsed.get("tags") or []),
        "aspects": merged_aspects,
        # `operations`) are merged in verbatim, same as its aspects, so
        # check_kernel() below always comes back empty by construction.
        "common_attributes": [a.model_dump() for a in kernel.common_attributes],
        "skills": skills_union,
        "roles": filtered_roles,
    }


# ======================================================================
# Host-side fix-ups of a proposal (deterministic, noted in the summary)
# ======================================================================

_FALLBACK_ROLE_NAME = "analyst"


def _fix_core_field_collisions(parsed: dict[str, Any], notes: list[str]) -> None:
    """Rename any proposed attribute whose name shadows a core ``Element``
    field to ``<element_type>_<name>`` — the loader would otherwise drop it
    with a warning and the generated file would carry a dead attribute."""
    for aspect in parsed.get("aspects") or []:
        if not isinstance(aspect, dict):
            continue
        for et in aspect.get("element_types") or []:
            if not isinstance(et, dict):
                continue
            for attr in et.get("attributes") or []:
                if not isinstance(attr, dict):
                    continue
                name = attr.get("name")
                if name in _CORE_ELEMENT_FIELDS:
                    new_name = f"{et.get('name', 'x')}_{name}"
                    attr["name"] = new_name
                    notes.append(
                        f"attribute '{name}' of {aspect.get('name')}/{et.get('name')} "
                        f"renamed to '{new_name}' (collides with a core field)"
                    )


def _normalize_roles(
    parsed: dict[str, Any], known_aspects: set[str], notes: list[str]
) -> list[dict[str, Any]]:
    """Keep well-formed roles, dropping unknown skills/aspects (noted)."""
    offered = set(_offered_skills())
    roles: list[dict[str, Any]] = []
    for role in parsed.get("roles") or []:
        if not isinstance(role, dict) or not role.get("name"):
            continue
        role = dict(role)
        skills = [s for s in (role.get("skills") or []) if isinstance(s, str)]
        unknown_skills = [s for s in skills if s not in offered]
        if unknown_skills:
            notes.append(
                f"role '{role['name']}': dropped unknown skills {unknown_skills}"
            )
        role["skills"] = [s for s in skills if s in offered]
        aspects = [a for a in (role.get("aspects") or []) if isinstance(a, str)]
        unknown_aspects = [a for a in aspects if a not in known_aspects]
        if unknown_aspects:
            notes.append(
                f"role '{role['name']}': dropped unknown aspects {unknown_aspects}"
            )
        role["aspects"] = [a for a in aspects if a in known_aspects]
        roles.append(role)
    return roles


def _fallback_role(generated_aspects: list[str]) -> dict[str, Any]:
    """One analysis role over every generated aspect — used only when the
    model still proposes no roles on its last attempt, so the analysis
    supervisor always has at least one role to pick."""
    offered = _offered_skills()
    return {
        "name": _FALLBACK_ROLE_NAME,
        "title": "Analyst",
        "description": "Generic requirements analyst (host fallback — the model proposed no roles).",
        "skills": offered[:1],
        "aspects": list(generated_aspects),
        "analysis": True,
    }


def _parse_and_validate(
    raw_text: str,
    kernel: Methodology,
    notes: list[str] | None = None,
    *,
    final_attempt: bool = False,
) -> tuple[Methodology | None, str | None]:
    """Parse+validate+merge one raw model response. Never raises: returns
    ``(methodology, None)`` on success or ``(None, error_text)`` on any
    failure — ``error_text`` is what gets appended to the retry prompt.
    """
    text = _strip_code_fences(raw_text)
    try:
        parsed = safe_load_lenient(text)
    except yaml.YAMLError as exc:
        return None, f"YAML parse error: {exc}"

    if not isinstance(parsed, dict):
        return None, "Expected a YAML mapping at the top level."
    if not parsed.get("name"):
        return None, "Missing required field 'name'."

    generated_aspects_raw = parsed.get("aspects")
    if not isinstance(generated_aspects_raw, list) or not generated_aspects_raw:
        return None, "Missing or empty 'aspects' list."

    generated_names: list[str] = [
        cast(str, a.get("name"))
        for a in generated_aspects_raw
        if isinstance(a, dict) and a.get("name")
    ]
    kernel_aspect_names = {a.name for a in kernel.aspects}
    collisions = sorted(set(generated_names) & kernel_aspect_names)
    if collisions:
        return None, (
            f"Generated aspect name(s) {collisions} collide with kernel aspect "
            "name(s) — the kernel is merged in by the host and must never be "
            "generated. Rename your aspect(s) and try again."
        )

    if notes is None:
        notes = []
    _fix_core_field_collisions(parsed, notes)
    known_aspects = set(generated_names) | kernel_aspect_names
    roles = _normalize_roles(parsed, known_aspects, notes)
    if not roles:
        if not final_attempt:
            return None, (
                "The 'roles' list is missing or empty. Propose 2 to 6 roles "
                "(name, title, description, skills ONLY from the offered list, "
                "aspects ONLY from your own aspects, analysis: true|false)."
            )
        roles = [_fallback_role([n for n in generated_names if n])]
        notes.append(
            f"no roles proposed — host added fallback role '{_FALLBACK_ROLE_NAME}'"
        )
    parsed["roles"] = roles

    merged = _build_methodology_dict(parsed, kernel)
    try:
        methodology = Methodology.model_validate(merged)
    except ValidationError as exc:
        return None, f"Schema validation error: {exc}"

    missing = check_kernel(methodology)
    if missing:
        # Should be unreachable (the kernel's own element/relationship
        # types are copied in verbatim) — defensive, not a generated-YAML
        # failure mode in practice.
        return None, f"Kernel check failed after merge: {'; '.join(missing)}"

    return methodology, None


def _build_summary(methodology: Methodology) -> str:
    n_element_types = sum(len(a.element_types) for a in methodology.aspects)
    n_relationship_types = sum(len(a.relationship_types) for a in methodology.aspects)
    aspect_names = ", ".join(a.name for a in methodology.aspects)
    role_names = ", ".join(r.name for r in methodology.roles) or "(none)"
    return (
        f"{len(methodology.aspects)} aspects ({aspect_names}); "
        f"{n_element_types} element types; {n_relationship_types} relationship types; "
        f"{len(methodology.roles)} roles ({role_names})"
    )


def _looks_truncated(response: Any) -> bool:
    """True when the provider reports the output hit the token budget
    (``finish_reason == "length"`` or ``completion_tokens >= _MAX_TOKENS``)."""
    if getattr(response, "finish_reason", None) == "length":
        return True
    usage = getattr(response, "usage", None)
    completion = getattr(usage, "completion_tokens", 0) or 0
    return completion >= _MAX_TOKENS


class MethodologyGenerator:
    """Generates a domain-specific methodology proposal via `provider`.

    Args:
        provider: LLMProvider used for the generation call(s) — the model
            never gets a write tool, only ``complete()``.
    """

    def __init__(
        self, provider: LLMProvider, *, project_path: str | None = None
    ) -> None:
        self._provider = provider
        # Optional: when a project exists, its journal records the calls.
        self._project_path = project_path

    async def generate(
        self, domain_text: str, *, language: str = "en"
    ) -> GeneratedMethodology:
        """Generate, merge-with-kernel, and validate a methodology for
        `domain_text`. Never writes anything to disk.

        Raises:
            MethodologyGenerationError: the model's proposal was still
                invalid (or missing/malformed YAML) after
                :data:`_MAX_ATTEMPTS` attempts.
        """
        kernel = load_kernel()
        if kernel is None:
            raise MethodologyGenerationError(
                "Kernel methodology (data/methodologies/_kernel.yaml) could "
                "not be loaded — cannot generate a methodology without it."
            )

        kernel_aspect_names = [a.name for a in kernel.aspects]
        base_messages = _render_prompt(
            domain_text, language, kernel_aspect_names, _offered_skills()
        )

        error_text: str | None = None
        methodology: Methodology | None = None
        notes: list[str] = []
        for _attempt in range(1, _MAX_ATTEMPTS + 1):
            messages = list(base_messages)
            if error_text:
                messages.append(
                    Message(
                        role=MessageRole.USER,
                        content=(
                            "Your previous response was invalid: "
                            f"{error_text}\n\nFix it and respond with YAML ONLY, "
                            "following the schema exactly."
                        ),
                    )
                )
            response = await gateway_complete(
                "methodology-generator",
                messages,
                project_path=self._project_path or None,
                provider=self._provider,
                temperature=_TEMPERATURE,
                max_tokens=_MAX_TOKENS,
            )
            notes = []
            if _looks_truncated(response):
                error_text = (
                    "Your previous response was cut off by the output limit. "
                    "Propose fewer/shorter items (at most 4 aspects, 5 element "
                    "types per aspect, 3 attributes per type) so the whole "
                    "YAML document fits."
                )
                methodology = None
                continue
            methodology, error_text = _parse_and_validate(
                response.content or "",
                kernel,
                notes,
                final_attempt=_attempt == _MAX_ATTEMPTS,
            )
            if methodology is not None:
                break

        if methodology is None:
            raise MethodologyGenerationError(error_text or "unknown generation error")

        yaml_text = yaml.safe_dump(
            methodology.model_dump(mode="json"), sort_keys=False, allow_unicode=True
        )
        return GeneratedMethodology(
            yaml_text=yaml_text,
            methodology=methodology,
            summary=_build_summary(methodology)
            + ("; host notes: " + "; ".join(notes) if notes else ""),
        )
