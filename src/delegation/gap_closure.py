"""COM-107's third clause: the strategy that closes one uncovered skill.

COM-107 names three ways a required skill a role's vector does not cover may
be closed: (a) a skill already in the internal catalog, (b) a skill an
external search finds, run through quarantine and a security scan before it
may be offered for approval, (c) — when neither of those closes it — a new
point in the SOUL × skills space instead of this skill. This module is (a)
and (b) as one decision, in the order COM-107 states them; (c) is the
fallback every caller already has to hand — the composer's own
``CREATE_NEW_ROLE`` action (:mod:`src.delegation.role_composer`) — so
:func:`close_skill_gap` never builds a role itself. What it returns when
neither (a) nor (b) closes the skill is :attr:`GapClosureMethod.NEW_ROLE`:
not a role, but the word for "compose one instead of this skill", which is
what a caller reads to decide to call the composer.

:func:`close_skill_gap` is deliberately not the search itself. ``discovered``
is the external index as a caller already fetched it
(:meth:`~skills_memory.discovery.SkillDiscoveryService.index`), the same
way :func:`~src.delegation.role_selection.select_role` takes ``distances`` as
data a caller measured rather than measuring them itself — the two triggers
COM-052 names (coverage below threshold while planning, a task entering
``blocked``) decide *when* to search, and this module only decides what a
result, once found, is worth.

Quarantining and scanning a match is
:meth:`~skills_memory.api.SkillsMemoryService.connect_external_skill`'s
job, unchanged; this module only reads the verdict it comes back with and
acts on COM-052's own rule — a ``dangerous`` verdict is refused for good, and
nothing here or downstream is allowed to approve past it, because
:meth:`~src.delegation.skill_catalog_service.SkillSecurityPolicy.marked_approved`
only ever lifts a *quarantine*, never a ``dangerous`` verdict
(:func:`~src.delegation.role_spec.check_skill` reads the verdict first). A
``safe`` verdict does not make the skill selectable either — it is marked
quarantined, pending the human approval COM-052 requires — so a caller that
sees :attr:`GapClosureMethod.EXTERNAL_SEARCH` still has no role to compose
with this skill yet, only a request now waiting on the approval board.

Pure aside from the one write :meth:`connect_external_skill` already owns and
the policy file each closure marks and saves: no owner is asked here, no role
is composed, and the internal-catalog gate is read, never bypassed.



"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.delegation.role_spec import SkillBlockReason, SkillScanVerdict, normalise_skill
from src.delegation.role_vector import SkillGap
from src.delegation.skill_catalog_service import SkillCatalogService
from src.tracing import implements, implements_module

implements_module("COM-107", "COM-052")


__all__ = [
    "GapClosureDecision",
    "GapClosureMethod",
    "close_skill_gap",
    "close_skill_gaps",
]


@implements("COM-107")
class GapClosureMethod(StrEnum):
    """Which of COM-107's ways closed one skill, or that none of them did."""

    #: (a) The skill was already in the internal catalog and selectable.
    INTERNAL_CATALOG = "internal_catalog"
    #: (b) An external listing was found, quarantined and scanned safe.
    EXTERNAL_SEARCH = "external_search"
    #: Neither closed the skill: a caller composes a new role instead of it.
    NEW_ROLE = "new_role"


def _default_fetch_content(entry: Any) -> str:
    """What is scanned when a caller supplies no fetcher: the listing itself.

    No connector in :mod:`skills_memory.discovery` downloads a skill's
    actual body yet — only its index listing — so the name and description
    are the only text there is to scan before quarantine. A caller that can
    fetch the real ``SKILL.md`` passes its own ``fetch_content``.
    """
    return f"{entry.name}\n{entry.description}"


@implements("COM-107")
class GapClosureDecision(BaseModel):
    """One skill, the way it was closed, and the numbers that decided it.

    :attr:`verdict` and :attr:`findings` are only set for
    :attr:`~GapClosureMethod.EXTERNAL_SEARCH` and for a
    :attr:`~GapClosureMethod.NEW_ROLE` decision an external scan produced —
    ``None`` means no scan ran at all, which is what tells a reader "not
    found" apart from "found, and refused".


    """

    model_config = ConfigDict(frozen=True)

    skill: str
    method: GapClosureMethod
    verdict: SkillScanVerdict | None = None
    #: The scan's own structured findings, passed through unchanged.
    findings: tuple[Any, ...] = ()  # the scan's ``ScanFinding`` items
    #: Whether the external pipeline quarantined a file over this skill.
    quarantined: bool = False
    justification: str


@implements("COM-107", "COM-052")
def close_skill_gap(
    skill: str,
    *,
    catalog: SkillCatalogService,
    project_path: str | Path,
    discovered: Sequence[Any] = (),
    memory: Any | None = None,
    fetch_content: Callable[[Any], str] = _default_fetch_content,
) -> tuple[GapClosureDecision, SkillCatalogService]:
    """Close ``skill`` COM-107's way, and the catalog service as the closure left it.

    (a) is asked first: :meth:`~SkillCatalogService.check` against the
    internal catalog, and a skill already selectable there closes the gap
    without touching ``discovered`` at all. Only a skill absent from the
    catalog (:attr:`~src.delegation.role_spec.SkillBlockReason.NOT_IN_CATALOG`)
    is worth an external search — a skill the catalog already holds but
    refuses (``dangerous``, quarantined, unscanned, every tool prohibited) has
    a reason of its own that a second copy from outside would not fix.

    (b) is asked next, over ``discovered`` — an already-fetched external index,
    matched on the skill's own canonical name. A match is handed to
    ``memory.connect_external_skill`` (quarantine and scan, unchanged) and the
    verdict decides what comes back: ``dangerous`` marks the name permanently
    refused (:meth:`~SkillCatalogService.mark_dangerous`) and the closure
    falls through to :attr:`GapClosureMethod.NEW_ROLE`, since no approval may
    ever lift that verdict; anything else marks it merely
    :meth:`~SkillCatalogService.quarantine`\\ d, pending a human, and the
    closure is :attr:`GapClosureMethod.EXTERNAL_SEARCH` — found, not yet
    usable.

    No match, no ``discovered`` at all, or no ``memory`` to quarantine through
    falls straight to :attr:`GapClosureMethod.NEW_ROLE`: (c) is a caller's
    decision, not this function's, so it is reported rather than acted on.

    Every mark this function makes is saved before it returns, so the catalog
    service handed back is not only updated in memory but is the one already
    on disk at ``project_path``.



    """
    name = normalise_skill(skill)
    blocked = catalog.check(name)

    if blocked is None:
        return (
            GapClosureDecision(
                skill=name,
                method=GapClosureMethod.INTERNAL_CATALOG,
                justification=(
                    f"{name!r} is already in the internal catalog and selectable"
                ),
            ),
            catalog,
        )

    if (
        blocked.reason is not SkillBlockReason.NOT_IN_CATALOG
        or not discovered
        or memory is None
    ):
        return (
            GapClosureDecision(
                skill=name,
                method=GapClosureMethod.NEW_ROLE,
                justification=(
                    f"{blocked.justification}; no external search closed {name!r}, "
                    "a new role is composed instead of this skill"
                ),
            ),
            catalog,
        )

    entry = next((item for item in discovered if item.name == name), None)
    if entry is None:
        return (
            GapClosureDecision(
                skill=name,
                method=GapClosureMethod.NEW_ROLE,
                justification=(
                    f"{blocked.justification}; external search found no listing for "
                    f"{name!r}, a new role is composed instead of this skill"
                ),
            ),
            catalog,
        )

    source = ", ".join(entry.sources) or entry.name

    with tempfile.TemporaryDirectory() as tmp_dir:
        source_path = Path(tmp_dir) / f"{name}.md"
        source_path.write_text(fetch_content(entry), encoding="utf-8")
        connection = memory.connect_external_skill(source_path)

    if connection.verdict is SkillScanVerdict.DANGEROUS:
        updated = catalog.mark_dangerous(name)
        updated.save(project_path)
        found = "; ".join(finding.describe() for finding in connection.findings)
        return (
            GapClosureDecision(
                skill=name,
                method=GapClosureMethod.NEW_ROLE,
                verdict=connection.verdict,
                findings=connection.findings,
                quarantined=True,
                justification=(
                    f"{name!r} was found by external search ({source}) but "
                    f"scanned dangerous ({found}); refused "
                    "for good, a new role is composed instead of this skill"
                ),
            ),
            updated,
        )

    updated = catalog.quarantine(name)
    updated.save(project_path)
    return (
        GapClosureDecision(
            skill=name,
            method=GapClosureMethod.EXTERNAL_SEARCH,
            verdict=connection.verdict,
            findings=connection.findings,
            quarantined=True,
            justification=(
                f"{name!r} was found by external search ({source}), scanned "
                "safe and quarantined pending a human's approval"
            ),
        ),
        updated,
    )


@implements("COM-107")
def close_skill_gaps(
    missing: Sequence[str] | SkillGap,
    *,
    catalog: SkillCatalogService,
    project_path: str | Path,
    discovered: Sequence[Any] = (),
    memory: Any | None = None,
    fetch_content: Callable[[Any], str] = _default_fetch_content,
) -> tuple[tuple[GapClosureDecision, ...], SkillCatalogService]:
    """:func:`close_skill_gap` run over every skill of a gap, in its own order.

    Every mark a closure makes is visible to the closures after it — a skill
    scanned dangerous in this call is already refused by
    :meth:`~SkillCatalogService.check` for the next name in ``missing``, the
    same way the internal catalog gate already reads it.


    """
    names = missing.missing if isinstance(missing, SkillGap) else tuple(missing)
    decisions: list[GapClosureDecision] = []
    current = catalog
    for skill in names:
        decision, current = close_skill_gap(
            skill,
            catalog=current,
            project_path=project_path,
            discovered=discovered,
            memory=memory,
            fetch_content=fetch_content,
        )
        decisions.append(decision)
    return tuple(decisions), current
