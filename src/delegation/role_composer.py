"""The role composer: whether to make a new role, and how to build it.

Two halves, both of them pure.

:func:`compose_role` is the composer proper — COM-080's «creating
the missing RoleSpec through the role composer». It takes the set of skills the
work requires, runs every one of them through the catalog gate of
:mod:`src.delegation.role_spec` (quarantine, scan, the unappealable
``dangerous`` verdict) and returns either a :class:`~src.delegation.role_spec.RoleSpec`
whose rights are exactly the tools of the skills it attached, less every
prohibition it inherits — the project's, its structural type's and its
parent's, computed by the effective-permission service of
:mod:`src.delegation.role_permissions` — or no role at all and the reasons
why — a required
skill the catalog cannot supply safely is not silently dropped, because a
role composed without it would not do the work it was composed for. The SOUL
field is never written here: the composer is an agent, and
:attr:`~src.delegation.role_spec.RoleSpec.identity` belongs to the human.

That gate is where ENT-007's rule about the ``skills`` field of a RoleSpec is
enforced rather than merely stated: «the skill list exclusively from the catalog of
skills (SRC-BUG-036): quarantine and scan apply, skills marked
dangerous are not attached to composed-roles». Every entry of the list is
resolved against the :class:`~src.delegation.role_spec.SkillCatalog` and
nowhere else, the entry the catalog returns is what is attached
(:meth:`~src.delegation.role_spec.AttachedSkill.from_catalog`), and a name the
catalog does not hold — or holds under quarantine, unscanned, or scanned
``dangerous`` — never reaches
:attr:`~src.delegation.role_spec.RoleSpec.skills`. This function is the only
place in the package that attaches a skill to a composed role, so there is no
second door onto that field for a dangerous skill to come in through.

:func:`decide_role_strategy` is COM-108's rule itself.

COM-108 gives the composer two conditions for creating a new point in the
SOUL × skills space instead of hanging one more skill on an existing role:
the missing subset is too large, or the required skills conflict with the
role's current skills or its SOUL core. The rule fires on *either* of them and
falls through to the default — the skill is added to the nearest existing role
— when neither holds. This module sizes the gap:
:func:`decide_role_strategy` measures it with
:func:`~src.delegation.role_vector.compute_missing_skills` and compares both
of its numbers — the absolute size and the share of the role's vector —
against :class:`RoleComposerConfig`.

The conflict condition is detected in :mod:`src.delegation.role_conflict` and
read here as its result: a caller that passes a
:class:`~src.delegation.role_conflict.ConflictReport` with anything in it gets
a new role whatever the gap measures, because a skill that conflicts with the
role's tools, prohibitions or methodological position cannot be hung on it at
any size. The report rides on the decision, so the conflicting elements are
fixed in the justification rather than only counted.

The thresholds are configuration, not constants: every caller may pass its own
:class:`RoleComposerConfig`, and :data:`DEFAULT_ROLE_COMPOSER_CONFIG` is the
default it falls back to. Whichever condition fired is recorded on the
decision together with the numbers it fired on, so the justification always
carries its own arguments.

Those arguments are structure as well as prose. :class:`StrategyRationale` is
the decision's justification serialised — the applied condition, the size of
the gap, its share, both thresholds, the proximity of the role and the
conflicts the second condition was read off — and it is what the journal
(:mod:`src.delegation.composed_journal`), the ``read_composed_journal`` API
and the UI carry, so nobody has to parse a sentence to check the decision
against the numbers it was taken on. The proximity is measured here rather
than asserted: unless the caller passes COM-107's own distance, the rule takes
the Jaccard distance of the skill axis
(:func:`~src.delegation.role_space.skill_distance`) and names which metric the
number came from.

Pure: no registry, no IO, no owner prompt — the catalog is data the caller
passes in, and persisting what was composed belongs to
:mod:`src.delegation.role_store`.




"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from src.delegation.role_conflict import ConflictReport
from src.delegation.role_permissions import RolePermissions, effective_permissions
from src.delegation.role_space import skill_distance
from src.delegation.role_spec import (
    AttachedSkill,
    BlockedSkill,
    RoleDelegation,
    RoleLLM,
    RoleMemory,
    RoleProvenance,
    RoleSpec,
    RoleStructuralType,
    SkillCatalog,
    check_skill,
    normalise_skill,
)
from src.delegation.role_vector import (
    RoleVector,
    SkillGap,
    SkillVector,
    compute_missing_skills,
)
from src.tracing import implements, implements_module

implements_module("ENT-007", "COM-108", "COM-080")


__all__ = [
    "DEFAULT_ROLE_COMPOSER_CONFIG",
    "CompositionAction",
    "CompositionCondition",
    "CompositionDecision",
    "ProximityMetric",
    "RoleComposerConfig",
    "RoleComposition",
    "StrategyRationale",
    "compose_role",
    "decide_role_strategy",
]


@implements("COM-108")
class RoleComposerConfig(BaseModel):
    """The configurable thresholds of the "new role, not a skill" rule.

    Two numbers because the gap has two sizes: ``max_missing_skills`` bounds
    the absolute size of the missing subset, ``max_missing_share`` bounds it
    against the role's own vector. A gap strictly above either bound makes a
    new role; a gap within both is added to the nearest role.


    """

    model_config = ConfigDict(frozen=True)

    #: Largest missing subset still added to an existing role.
    max_missing_skills: int = Field(default=3, ge=0)
    #: Largest share of the role's vector still added to that role.
    max_missing_share: float = Field(default=0.5, ge=0.0)


#: The thresholds used when a caller passes none.
DEFAULT_ROLE_COMPOSER_CONFIG = RoleComposerConfig()


class CompositionAction(StrEnum):
    """What the composer does with the missing skills."""

    #: Hang the missing skills on the nearest existing role — the default.
    ADD_SKILL_TO_ROLE = "add_skill_to_role"
    #: Create a new point in the SOUL × skills space.
    CREATE_NEW_ROLE = "create_new_role"


class CompositionCondition(StrEnum):
    """Which rule of COM-108 the decision was taken by."""

    #: The absolute size of the gap went over ``max_missing_skills``.
    GAP_SIZE = "gap_size"
    #: The gap's share of the role's vector went over ``max_missing_share``.
    GAP_SHARE = "gap_share"
    #: The required skills conflict with the role's skills or its SOUL core —
    #: the condition detected in :mod:`src.delegation.role_conflict`.
    SKILL_CONFLICT = "skill_conflict"
    #: Neither bound was exceeded — the default branch.
    WITHIN_THRESHOLDS = "within_thresholds"


@implements("COM-108")
class ProximityMetric(StrEnum):
    """Which metric the proximity on a decision was measured under.

    The number means nothing without the metric it came from, so the two are
    always recorded together.


    """

    #: The Jaccard distance of the skill axis, measured by the rule itself
    #: (:func:`~src.delegation.role_space.skill_distance`).
    SKILL_JACCARD = "skill_jaccard"
    #: The distance the caller measured over the whole role space — COM-107's
    #: «proximity», as :class:`~src.delegation.role_index.NearestRole` carries it.
    ROLE_SPACE = "role_space"


#: The name the required vector is measured from, since a point needs one.
_REQUIRED_POINT = "required"


@implements("COM-108")
class StrategyRationale(BaseModel):
    """The applied condition and its numeric arguments, serialisable.

    The structured half of a decision's justification, and the half that
    travels: the journal stores it beside the prose
    (:attr:`~src.delegation.composed_journal.ComposedJournalEntry.decision`),
    ``read_composed_journal`` hands it to the UI, and a reader checking a
    decision months later reads the numbers rather than parsing the sentence.

    Everything COM-108 decides on is here — which condition fired, the size of
    the gap, its share, the two thresholds it was measured against, how far the
    role sits from the requirement and under which metric, and the conflicts
    the second condition was read off — so the record is enough to replay the
    rule and get the same answer.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: CompositionAction
    condition: CompositionCondition
    #: The nearest existing role the decision was taken about.
    role: str
    #: The absolute size of the missing subset — the first condition's argument.
    gap_size: int = Field(ge=0)
    #: That subset against the role's own vector — the same condition's other
    #: form, and what ``max_missing_share`` bounds.
    gap_share: float = Field(ge=0.0)
    #: The skills the role lacks, in the order the task vector asked for them.
    missing: tuple[str, ...] = ()
    #: How many skills the role holds — the denominator of :attr:`gap_share`.
    role_size: int = Field(default=0, ge=0)
    #: The absolute threshold in force when the decision was taken.
    max_missing_skills: int = Field(ge=0)
    #: The share threshold in force when the decision was taken.
    max_missing_share: float = Field(ge=0.0)
    #: How far the role sits from the requirement, in ``[0, 1]``.
    proximity: float = Field(ge=0.0, le=1.0)
    proximity_metric: ProximityMetric = ProximityMetric.SKILL_JACCARD
    #: The conflicts the second condition fired on, one line each; empty when
    #: nothing conflicted or no detector was run.
    conflicts: tuple[str, ...] = ()
    #: The same decision in prose, as the journal line reads it.
    justification: str = ""

    def to_json_dict(self) -> dict[str, Any]:
        """The rationale as the JSON object a record and an API response hold."""
        return self.model_dump(mode="json")

    @classmethod
    def from_json_dict(cls, data: Any) -> StrategyRationale:
        """Read a rationale back; an unknown key is a schema error, not a hole."""
        return cls.model_validate(data)


@implements("COM-108")
class CompositionDecision(BaseModel):
    """The decision, the condition that produced it and its numbers.

    ``justification`` is prose, but never prose alone: it repeats the numbers
    the condition fired on — or, for a conflict, the elements it fired on — so
    a decision read back from the journal can be checked against the
    thresholds and the conflicts that were in force. :attr:`rationale` is that
    same justification as structure, which is what leaves this module for the
    journal, the API and the UI.


    """

    model_config = ConfigDict(frozen=True)

    action: CompositionAction
    condition: CompositionCondition
    #: The nearest existing role the decision was taken about.
    role: str
    gap: SkillGap
    #: The thresholds the gap was measured against.
    config: RoleComposerConfig
    #: How far that role sits from the required vector, in ``[0, 1]``.
    proximity: float = Field(default=0.0, ge=0.0, le=1.0)
    #: Which metric :attr:`proximity` was measured under.
    proximity_metric: ProximityMetric = ProximityMetric.SKILL_JACCARD
    #: The conflict detector's result, when the caller ran it: kept whether or
    #: not anything conflicted, so the decision records that it was checked.
    conflict: ConflictReport | None = None
    justification: str

    @property
    @implements("COM-108")
    def rationale(self) -> StrategyRationale:
        """The applied condition and its arguments, ready to be serialised."""
        return StrategyRationale(
            action=self.action,
            condition=self.condition,
            role=self.role,
            gap_size=self.gap.size,
            gap_share=self.gap.share,
            missing=self.gap.missing,
            role_size=self.gap.role_size,
            max_missing_skills=self.config.max_missing_skills,
            max_missing_share=self.config.max_missing_share,
            proximity=self.proximity,
            proximity_metric=self.proximity_metric,
            conflicts=(
                ()
                if self.conflict is None
                else tuple(item.justification for item in self.conflict.conflicts)
            ),
            justification=self.justification,
        )


@implements("COM-108")
def decide_role_strategy(
    task_skills: SkillVector,
    nearest_role: RoleVector,
    *,
    config: RoleComposerConfig = DEFAULT_ROLE_COMPOSER_CONFIG,
    conflict: ConflictReport | None = None,
    proximity: float | None = None,
) -> CompositionDecision:
    """Decide whether ``nearest_role`` gains the missing skills or a new role does.

    COM-108's rule in full. A new role is created when *at least one* condition
    holds — the missing subset is over either threshold, or the required skills
    conflict with the role — and in every other case the skills are added to
    the nearest existing role, which is the default branch.

    ``nearest_role`` is the closest role the vector search found; the gap
    against it is what the thresholds of ``config`` are applied to. The
    absolute size is checked before the share, so a gap over both bounds is
    recorded under :attr:`CompositionCondition.GAP_SIZE`.

    ``conflict`` is the detector's result
    (:func:`~src.delegation.role_conflict.detect_skill_conflicts`) and is read
    before either threshold: a conflict is not a quantity to be weighed
    against a bound, so a report with anything in it makes a new role however
    small the gap is. The report is carried on the decision either way, and
    the justification names the conflicting elements it fired on.

    ``proximity`` is COM-107's distance when the caller has measured the whole
    space; left out, the rule measures the skill axis itself. Either way the
    number and the metric it came from ride on the decision, since «the metric of
    proximity» is one of the arguments the justification has to carry.

    The decision carries its own arguments twice over — as prose in
    :attr:`~CompositionDecision.justification` and as structure in
    :attr:`~CompositionDecision.rationale`.


    """
    gap = compute_missing_skills(task_skills, nearest_role)
    if proximity is None:
        metric = ProximityMetric.SKILL_JACCARD
        measured = skill_distance(
            RoleVector(name=_REQUIRED_POINT, skills=task_skills), nearest_role
        )
    else:
        metric = ProximityMetric.ROLE_SPACE
        measured = float(proximity)
    near = _render(gap, measured, metric)

    if conflict is not None and conflict.conflicted:
        action = CompositionAction.CREATE_NEW_ROLE
        condition = CompositionCondition.SKILL_CONFLICT
        justification = f"{conflict.justification}; {near}"
    elif gap.size > config.max_missing_skills:
        action = CompositionAction.CREATE_NEW_ROLE
        condition = CompositionCondition.GAP_SIZE
        justification = (
            f"{gap.size} missing skills exceed the threshold of "
            f"{config.max_missing_skills}: {near}"
        )
    elif gap.share > config.max_missing_share:
        action = CompositionAction.CREATE_NEW_ROLE
        condition = CompositionCondition.GAP_SHARE
        justification = (
            f"the missing subset is {gap.share:.2f} of the role's vector, over the "
            f"threshold of {config.max_missing_share:.2f}: {near}"
        )
    else:
        action = CompositionAction.ADD_SKILL_TO_ROLE
        condition = CompositionCondition.WITHIN_THRESHOLDS
        justification = (
            f"{gap.size} missing skills ({gap.share:.2f} of the role's vector) "
            f"stay within the thresholds of {config.max_missing_skills} and "
            f"{config.max_missing_share:.2f}: {near}"
        )

    return CompositionDecision(
        action=action,
        condition=condition,
        role=nearest_role.name,
        gap=gap,
        config=config,
        proximity=measured,
        proximity_metric=metric,
        conflict=conflict,
        justification=justification,
    )


def _render(gap: SkillGap, proximity: float, metric: ProximityMetric) -> str:
    """The gap as it reads in a justification: the role, its size, the skills."""
    missing = ", ".join(gap.missing) if gap.missing else "none"
    return (
        f"role {gap.role} holds {gap.role_size} skills, missing [{missing}], "
        f"proximity {proximity:.2f} ({metric.value})"
    )


# ── composing the role itself ──────────────────────────────────────────


@implements("ENT-007", "COM-080")
class RoleComposition(BaseModel):
    """What the composer produced: a role, or the reasons there is none.

    A composition that produced a role carries what that role may actually
    call beside it: :attr:`rights` is COM-110's formula computed over the
    record, the role it hangs under and the project
    (:func:`~src.delegation.role_permissions.effective_permissions`), so the
    caller journalling the decision does not read the rights off the record
    and get a different answer from the one the launch will.

    Never both empty and silent: a composition that produced no role carries
    the refusals that stopped it, and either way the
    :attr:`justification` is the line the ``team/composed`` journal records
    the decision with. That is ENT-007's «dangerous skills are not attached» said
    as an outcome a caller can act on: :attr:`blocked` names the skill and
    :attr:`~src.delegation.role_spec.BlockedSkill.reason` says which of the
    catalog gate's verdicts refused it, so the escalation carries the reason
    instead of only the absence of a role.



    """

    model_config = ConfigDict(frozen=True)

    #: The composed role, or ``None`` when a required skill was refused.
    role: RoleSpec | None = None
    #: What the role may actually call: COM-110's formula over the composed
    #: record, its parent and the project. ``None`` when nothing was composed.
    rights: RolePermissions | None = None
    #: The required skills the catalog gate refused, in required order.
    blocked: tuple[BlockedSkill, ...] = ()
    justification: str = ""

    @property
    def composed(self) -> bool:
        """Whether a role came out of the composition."""
        return self.role is not None

    @property
    def blocked_skills(self) -> tuple[str, ...]:
        """The names of the refused skills."""
        return tuple(item.skill for item in self.blocked)


@implements("ENT-007", "COM-080", "COM-110")
def compose_role(
    required_skills: SkillVector | Sequence[str],
    catalog: SkillCatalog,
    *,
    name: str,
    purpose: str = "",
    project_prohibitions: Sequence[str] = (),
    llm: RoleLLM | None = None,
    memory: RoleMemory | None = None,
    delegation: RoleDelegation | None = None,
    provenance: RoleProvenance | None = None,
    structural_type: RoleStructuralType = RoleStructuralType.EXECUTOR,
    parent: RoleSpec | None = None,
) -> RoleComposition:
    """Compose the role a required-skill set asks for, or say why there is none.

    This is ENT-007's ``skills`` rule as a code path rather than a promise.
    Every entry of the requested list is looked up in ``catalog`` and nowhere
    else, and every one that is found goes through
    :func:`~src.delegation.role_spec.check_skill`: it has to be in the catalog,
    scanned, out of quarantine, and not marked dangerous — a verdict no
    approval lifts. What is attached is the catalog's own entry
    (:meth:`~src.delegation.role_spec.AttachedSkill.from_catalog`), so a
    caller cannot smuggle in a skill, or a tool, the catalog does not hold.
    One refusal is enough to stop the composition, because a role missing a
    skill the work requires cannot do that work; the caller escalates with
    :attr:`RoleComposition.blocked` — each refusal naming the skill and the
    verdict that refused it — rather than being handed a half-competent role.

    The role that does come out holds exactly the tools of the skills it
    attached (:attr:`~src.delegation.role_spec.RoleSpec.permissions`), carries
    ``project_prohibitions`` inherited, and has an empty SOUL: the composer is
    an agent, and :attr:`~src.delegation.role_spec.RoleSpec.identity` is the
    human's field.

    ``structural_type`` is where the composed role will stand in the graph
    over the points of the space (COM-110); it is the caller's to say, since
    the skills the role is built from decide what it can do and never where it
    stands. An executor — the role that only does the work it is handed — is
    what a caller that says nothing gets. ``parent`` is the other end of that
    graph: the role the new one hangs under, recorded by name so the
    prohibitions above it are inherited live
    (:func:`~src.delegation.role_permissions.parent_chain`) rather than copied
    into a record a later edit could drop.

    What the composition *reports* is therefore not the record's own rights
    but the effective ones
    (:func:`~src.delegation.role_permissions.effective_permissions`): the
    skills' union less what the parent, the structural type and the project
    forbid. A tool the graph takes back is named in the justification as
    withheld, so the ``team/composed`` entry says the same thing the launch
    will (:func:`~src.delegation.role_permissions.runtime_permissions`).

    Pure: the catalog and the parent are data, nothing is written to disk, and
    no owner is asked — COM-080's operation needs no confirmation.




    """
    names = (
        required_skills.skills
        if isinstance(required_skills, SkillVector)
        else tuple(required_skills)
    )
    canonical = (normalise_skill(item) for item in names)
    required = tuple(dict.fromkeys(item for item in canonical if item))

    blocked: list[BlockedSkill] = []
    attached: list[AttachedSkill] = []
    for skill in required:
        refusal = check_skill(skill, catalog, prohibitions=project_prohibitions)
        if refusal is not None:
            blocked.append(refusal)
            continue
        entry = catalog.get(skill)
        if entry is not None:  # pragma: no branch - the gate already found it
            attached.append(AttachedSkill.from_catalog(entry))

    if blocked:
        return RoleComposition(
            role=None,
            blocked=tuple(blocked),
            justification=(
                f"role {normalise_skill(name)!r} was not composed: "
                + "; ".join(item.justification for item in blocked)
            ),
        )

    role = RoleSpec(
        name=name,
        purpose=purpose,
        skills=tuple(attached),
        llm=llm or RoleLLM(),
        memory=memory or RoleMemory(),
        delegation=delegation or RoleDelegation(),
        provenance=provenance or RoleProvenance(),
        structural_type=structural_type,
        parent=parent.name if parent is not None else "",
    ).inherit(project_prohibitions)

    rights = effective_permissions(
        role,
        parents=(parent,) if parent is not None else (),
        project_prohibitions=project_prohibitions,
    )
    return RoleComposition(
        role=role,
        rights=rights,
        justification=_composed_justification(role, rights, required),
    )


@implements("COM-110")
def _composed_justification(
    role: RoleSpec,
    rights: RolePermissions,
    required: tuple[str, ...],
) -> str:
    """Why the role exists, with the skills and effective rights it came out with."""
    skills = ", ".join(role.skill_names) if role.skill_names else "none"
    allowed = ", ".join(rights.allowed) if rights.allowed else "none"
    line = (
        f"composed role {role.name!r} for required skills "
        f"[{', '.join(required) if required else 'none'}]: "
        f"attached [{skills}], rights [{allowed}]"
    )
    if rights.prohibited:
        line += f", inherited prohibitions [{', '.join(rights.prohibited)}]"
    if rights.withheld:
        line += f", withheld by prohibition [{', '.join(rights.withheld)}]"
    return line
