"""Lean, non-overlapping role instruction prompt compiler for OrgRole definitions.

Compiles concise, domain-scoped prompt instructions directly from
:class:`src.agents.org_governance_dsl.OrgRole` (``purpose``, ``domains``,
``accountabilities``, and explicit ``constraints``), omitting empty sections
and deduplicating overlapping entries.
"""

from __future__ import annotations

from collections.abc import Iterable

from src.agents.org_governance_dsl import OrgRole, OrgSection
from src.tracing import implements, implements_module

implements_module("COM-3143")

__all__ = [
    "compile_org_role_instructions",
    "compile_role_instructions",
]


def _clean_text(value: str) -> str:
    return " ".join(value.strip().split())


def _prose_key(value: str) -> str:
    return _clean_text(value).rstrip(".;").casefold()


def _normalize_domain(value: str) -> str:
    cleaned = value.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _dedupe_domains(domains: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in domains:
        normalized = _normalize_domain(raw)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _dedupe_prose(
    items: Iterable[str],
    *,
    exclude_keys: set[str] | None = None,
) -> list[str]:
    seen: set[str] = set(exclude_keys) if exclude_keys else set()
    result: list[str] = []
    for raw in items:
        cleaned = _clean_text(raw)
        key = _prose_key(cleaned)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


@implements("COM-3143")
def compile_role_instructions(role: OrgRole) -> str:
    """Compile lean, non-overlapping role instructions from an :class:`OrgRole`.

    Emits the role header and ``Purpose`` followed by non-empty ``Domains``,
    ``Accountabilities``, and ``Constraints`` sections. Duplicate entries
    within each section are collapsed while preserving first-seen order, and
    accountabilities that repeat the purpose or an explicit constraint are
    omitted so explicit prohibitions remain authoritative without overlap.
    """
    if not isinstance(role, OrgRole):
        raise TypeError(f"role must be an OrgRole, got {type(role).__name__}")

    role_id = _clean_text(role.id)
    circle_id = _clean_text(role.circle)
    purpose = _clean_text(role.purpose)
    purpose_key = _prose_key(purpose)

    domains = _dedupe_domains(role.domains)
    constraints = _dedupe_prose(role.constraints)
    constraint_keys = {_prose_key(item) for item in constraints}
    accountabilities = _dedupe_prose(
        role.accountabilities,
        exclude_keys={purpose_key, *constraint_keys},
    )

    blocks: list[str] = [f"Role: {role_id} (circle: {circle_id})\nPurpose: {purpose}"]

    if domains:
        blocks.append("Domains:\n" + "\n".join(f"- {d}" for d in domains))
    if accountabilities:
        blocks.append(
            "Accountabilities:\n" + "\n".join(f"- {a}" for a in accountabilities)
        )
    if constraints:
        blocks.append("Constraints:\n" + "\n".join(f"- {c}" for c in constraints))

    return "\n\n".join(blocks)


@implements("COM-3143")
def compile_org_role_instructions(org: OrgSection, role_id: str) -> str:
    """Resolve ``role_id`` via :meth:`OrgSection.get_role` and compile its instructions."""
    if not isinstance(org, OrgSection):
        raise TypeError(f"org must be an OrgSection, got {type(org).__name__}")
    role = org.get_role(role_id)
    if role is None:
        raise KeyError(f"unknown org role: {role_id!r}")
    return compile_role_instructions(role)
