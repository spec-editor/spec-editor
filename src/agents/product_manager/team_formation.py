"""The starting team of roles, formed at ``init`` — COM-080's two halves, wired.

The analysis (:mod:`src.agents.product_manager.domain_analysis`) says what the
project's domain requires; the composer
(:func:`src.delegation.role_composer.compose_role`) builds a role out of
catalog skills. Neither reads the project and neither writes anything, which is
deliberate — both are pure. This module is the one place where they meet the
project on disk: it reads COM-080's four inputs out of the project directory,
runs the analysis over them, asks the Agents tree which required skills nobody
holds yet, and composes exactly one role per uncovered skill.

The team is formed against the tree as it already stands:

* the methodology's own roles are the *declared* half — a methodology that
  declares an ``analyst`` holding ``system_analyst`` has already staffed that
  skill, so nothing is composed for it;
* ``agents.composed.yaml`` is the *composed* half, which is what makes a second
  ``init`` over the same project compose nothing: every role the first one
  created covers its skill and is found again.

One role per uncovered skill rather than one role for all of them: the roles
are the team's members, and a skill the project turns out not to need should be
switchable off (WID-042) on its own rather than through the one role that
happens to carry it too.

Nothing here asks the owner anything — «the operation does not require confirmation
from the owner» is taken literally — so each decision leaves its justification
behind instead: a ``team/composed`` record is appended for every composed role
(:mod:`src.delegation.composed_journal`) *before* the role is stored, and the
record's number goes onto the role, so the file and the journal point at each
other. The record carries the whole rationale and not only the prose — the
trigger (``init``, since this is the formation at initialisation), the skill
the domain required, the role that came out of it and the diff, which for a
role composed from nothing is everything it holds.

A required skill the catalog gate refuses (quarantined, unscanned,
``dangerous``, or prohibited down to its last tool) does not stop the rest of
the team: it comes back on :attr:`TeamFormation.blocked` for the caller to
report, since a team formed without it is still a team, while a role composed
without it would not do the work it was composed for.


"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from src.agents.product_manager.domain_analysis import (
    ConnectedSource,
    DomainAnalysisRequest,
    ModuleSummary,
    RequiredSkillsProfile,
    SourceKind,
    analyze_domain,
)
from src.delegation.composed_journal import (
    ComposedAction,
    ComposedJournalEntry,
    ComposedTrigger,
    DecisionAuthor,
    ManagerRole,
    append_entry,
    entry_for_role,
)
from src.delegation.role_composer import compose_role
from src.delegation.role_selection import AgentsTree, RoleCandidate, find_covering_role
from src.delegation.role_spec import (
    Author,
    BlockedSkill,
    RoleJournalRef,
    RoleProvenance,
    RoleSpec,
    SkillCatalog,
    normalise_skill,
)
from src.delegation.role_store import load_composed_roles, save_composed_roles
from src.delegation.role_vector import SkillVector
from src.delegation.skill_catalog_service import load_catalog
from src.journal.models import now_ts
from src.storage.parser import parse_md_file
from src.tracing import implements, implements_module

implements_module("COM-080")


if TYPE_CHECKING:  # pragma: no cover - typing only
    from src.config.methodology import Methodology

__all__ = [
    "COMPOSED_ROLE_PREFIX",
    "PRODUCT_MANAGER",
    "CoveredSkill",
    "TeamFormation",
    "domain_request",
    "form_starting_team",
    "load_skill_catalog",
    "read_modules",
    "read_sources",
]

#: Who the decisions of this module are taken by — COM-082 allows two managers
#: and the starting team is the Product Manager's.
PRODUCT_MANAGER = DecisionAuthor(role=ManagerRole.PRODUCT_MANAGER)

#: Composed role names are derived from the skill they cover and marked, so a
#: reader of ``agents.composed.yaml`` can tell them from a declared role.
COMPOSED_ROLE_PREFIX = "composed"

#: Where a project keeps the sources connected to it.
SOURCE_DIRECTORIES: tuple[str, ...] = ("source", "sources_raw")

#: Which connected files are read as logs rather than as documents.
LOG_SUFFIXES = frozenset({".log", ".jsonl"})


@implements("COM-080")
class CoveredSkill(BaseModel):
    """A required skill an existing role already holds, and which role that is."""

    model_config = ConfigDict(frozen=True)

    skill: str
    #: The role of the Agents tree — declared or already composed — that holds it.
    role: str


@implements("COM-080")
class TeamFormation(BaseModel):
    """What forming the starting team came to, with the reasons for all of it."""

    model_config = ConfigDict(frozen=True)

    #: What the project's domain requires (COM-080's analysis).
    profile: RequiredSkillsProfile = RequiredSkillsProfile()
    #: The roles composed for the skills nobody held, in required-skill order.
    composed: tuple[RoleSpec, ...] = ()
    #: The required skills an existing role already covers.
    covered: tuple[CoveredSkill, ...] = ()
    #: Required skills the catalog gate refused, so no role was composed for them.
    blocked: tuple[BlockedSkill, ...] = ()
    #: The ``team/composed`` records appended, one per composed role.
    journal: tuple[ComposedJournalEntry, ...] = ()

    @property
    def composed_names(self) -> tuple[str, ...]:
        """The names the composed roles were stored under."""
        return tuple(role.name for role in self.composed)

    @property
    def summary(self) -> str:
        """The formation as one line — what ``init`` prints and journals quote."""
        if self.profile.is_empty:
            return "no starting team: the project's domain description is empty"
        composed = ", ".join(self.composed_names) or "none"
        return (
            f"{len(self.profile.requirements)} required skills, "
            f"{len(self.covered)} already covered, composed [{composed}]"
        )


@implements("COM-080")
def load_skill_catalog(project_path: str | Path) -> SkillCatalog:
    """The catalog the starting team may be composed from.

    The catalog service's own read
    (:func:`src.delegation.skill_catalog_service.load_catalog`): the skills
    shipped with spec-editor and the ones the project added, with the marks
    the project put on them (``skills.security.yaml``) already applied, so a
    skill quarantined or scanned ``dangerous`` is refused here exactly as it
    is when a single task's role is composed.


    """
    return load_catalog(project_path)


@implements("COM-080")
def read_modules(project_path: str | Path) -> tuple[ModuleSummary, ...]:
    """The Modules aspect of the project, as the analysis reads it.

    An absent aspect is an empty one — a project initialised for the first time
    has modelled nothing yet — and a file the parser cannot read is passed over
    rather than taking the whole formation down with it.


    """
    root = Path(project_path) / "aspects" / "modules"
    if not root.is_dir():
        return ()

    modules: list[ModuleSummary] = []
    for path in sorted(root.rglob("*.md")):
        try:
            element = parse_md_file(path)
        except Exception:
            continue
        modules.append(
            ModuleSummary(
                id=element.id or path.stem,
                title=element.title,
                text=element.content,
                tags=tuple(element.tags),
            )
        )
    return tuple(modules)


@implements("COM-080")
def read_sources(project_path: str | Path) -> tuple[ConnectedSource, ...]:
    """The sources connected to the project, by kind.

    At ``init`` a source is connected but not yet ingested, so only its kind is
    read: a log is a log by its suffix, anything else a document.


    """
    sources: list[ConnectedSource] = []
    for directory in SOURCE_DIRECTORIES:
        root = Path(project_path) / directory
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            sources.append(
                ConnectedSource(
                    name=path.name,
                    kind=(
                        SourceKind.LOG
                        if path.suffix.lower() in LOG_SUFFIXES
                        else SourceKind.DOCUMENT
                    ),
                )
            )
    return tuple(sources)


@implements("COM-080")
def domain_request(
    project_path: str | Path,
    methodology: Methodology | None = None,
    *,
    project_tags: Sequence[str] = (),
) -> DomainAnalysisRequest:
    """COM-080's four inputs, read off the project directory.

    ``project_tags`` is the one input the project does not keep in a file of
    its own: at ``init`` it is what the owner said the project is about.


    """
    return DomainAnalysisRequest.from_methodology(
        methodology,
        project_tags=tuple(tag for tag in project_tags if tag.strip()),
        sources=read_sources(project_path),
        modules=read_modules(project_path),
    )


def _free_name(skill: str, tree: AgentsTree) -> str:
    """A name for the role covering ``skill``, free in ``tree``.

    Derived from the skill, so forming the team twice proposes the same name,
    and suffixed when the name is taken, so composing never proposes to
    overwrite a role that already exists under it.
    """
    stem = normalise_skill(f"{COMPOSED_ROLE_PREFIX}_{skill}")
    name = stem
    ordinal = 2
    while tree.get(name) is not None:
        name = f"{stem}_{ordinal}"
        ordinal += 1
    return name


@implements("COM-080")
def form_starting_team(
    project_path: str | Path,
    methodology: Methodology | None = None,
    *,
    project_tags: Sequence[str] = (),
    catalog: SkillCatalog | None = None,
    project_prohibitions: Sequence[str] = (),
    composed_at: str = "",
    author: DecisionAuthor = PRODUCT_MANAGER,
) -> TeamFormation:
    """Analyse the project's domain and compose the roles nobody covers yet.

    The whole of COM-080's ``init`` half, in order: the analysis over the four
    inputs, the Agents tree (the methodology's declared roles and the records
    already in ``agents.composed.yaml``), and then, for each required skill no
    selectable role of that tree holds, one role composed through the composer,
    justified in ``team/composed`` and stored.

    The owner is not asked at any point. ``catalog`` defaults to the project's
    own (:func:`load_skill_catalog`) and ``composed_at`` to now, both so a test
    — or a caller replaying a decision — can pin them.

    Composing is skipped entirely for an empty profile: a project that says
    nothing about its domain requires no skills and therefore no starting team.


    """
    project = Path(project_path)
    profile = analyze_domain(
        domain_request(project, methodology, project_tags=project_tags)
    )
    if profile.is_empty:
        return TeamFormation(profile=profile)

    declared = {
        role.name: tuple(role.skills)
        for role in (methodology.roles if methodology is not None else ())
    }
    tree = AgentsTree.from_roles(
        declared=declared,
        composed=load_composed_roles(
            project, project_prohibitions=project_prohibitions
        ),
    )
    skills = catalog if catalog is not None else load_skill_catalog(project)
    stamp = composed_at or now_ts()

    covered: list[CoveredSkill] = []
    composed: list[RoleSpec] = []
    blocked: list[BlockedSkill] = []
    entries: list[ComposedJournalEntry] = []

    for requirement in profile.requirements:
        vector = SkillVector(skills=(requirement.skill,))
        existing = find_covering_role(tree, vector)
        if existing is not None:
            covered.append(CoveredSkill(skill=requirement.skill, role=existing.name))
            continue

        composition = compose_role(
            vector,
            skills,
            name=_free_name(requirement.skill, tree),
            purpose=(
                f"covers the required skill {requirement.skill!r} "
                "of the project's domain"
            ),
            project_prohibitions=project_prohibitions,
            provenance=RoleProvenance(composed_by=author.role.value, composed_at=stamp),
        )
        if composition.role is None:
            blocked.extend(composition.blocked)
            continue

        # The journal is written first so the record's number can go onto the
        # role: the decision is what justifies the record in the file, and a
        # role stored without its justification could not be read back to one.
        entry = append_entry(
            project,
            entry_for_role(
                composition.role,
                action=ComposedAction.CREATED,
                author=author,
                justification=(
                    f"{requirement.justification}; {composition.justification}"
                ),
                ts=stamp,
                # The rest of the rationale, as structure rather than prose:
                # this is ``init``, the skill the domain required, and the role
                # that came out of it — composed from nothing, so the diff is
                # everything it holds.
                trigger=ComposedTrigger.INIT,
                required_skills=(requirement.skill,),
                previous_skills=(),
            ),
        )
        role = composition.role.model_copy(
            update={"journal": RoleJournalRef(seq=entry.seq)}
        )
        composed.append(role)
        entries.append(entry)
        tree = AgentsTree(
            candidates=(*tree.candidates, RoleCandidate.from_composed(role))
        )

    if composed:
        # The Product Manager is an agent: the save carries no SOUL
        # description, and one slipped into a composed record is refused
        # there rather than reaching the file (ENT-007).
        save_composed_roles(project, composed, author=Author.AGENT)

    return TeamFormation(
        profile=profile,
        composed=tuple(composed),
        covered=tuple(covered),
        blocked=tuple(blocked),
        journal=tuple(entries),
    )
