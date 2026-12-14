"""The ``select`` step: the search over the Agents tree and the composition it starts.

MOD-015's second step is «pick a performer — an existing role from the tree
Agents or (if there is no coverage) initiate composing a new role». The
machine of :mod:`src.delegation.cycle` only records *which* role was chosen;
this module is how the choice is made, and it is the one place where the
delegate cycle and the Agents tree meet.

The tree is read, never written. :class:`AgentsTree` is the search's view of
it: one :class:`RoleCandidate` per role, declared (the methodology's, a
plugin's, ``agents.yaml``'s — :meth:`AgentsTree.from_registry` reads them off
:class:`src.agents.registry.AgentRegistry`) or composed (ENT-007's records in
``agents.composed.yaml``). A composed record wins over a declared role of the
same name, since the record *is* that role as it stands now. Only selectable
candidates are ever offered: a role the owner switched off (WID-042) or one
the curator archived for disuse (COM-082) is skipped, so neither the switch
nor the archive can be worked around by the next task that happens to match it.

Archived roles are filtered out of the *search*, not out of the tree:
:attr:`RoleCandidate.archived` is carried on the candidate and
:attr:`AgentsTree.selectable` drops it, while :meth:`AgentsTree.get` still
answers under the role's own name. That is COM-082's «remains visible in
the journal and can be restored»: the record is never deleted, so an
archived role stays readable by its direct identifier — here and, on the
stored side, through :func:`src.delegation.role_store.load_composed_roles`
and the ``team/composed`` journal — which is what a restoration reads it back
from.

:func:`select_role` is the step, and it answers in one of five ways
(:class:`SelectionOutcome`):

``reused``
    A role already composed for this very task — COM-081's reuse rule, asked
    first, so the same work never gets a second record.
``matched``
    An existing role of the tree holds every required competence.
``extend_role``
    Nothing covers the requirement, but the gap to the nearest role is within
    COM-108's thresholds: that role gains the missing skills. The decision is
    returned, not applied — see below. *Which* role that is comes from
    COM-107's rule (:func:`src.delegation.performer_match.select_performer`):
    every selectable candidate is measured against the requirement on two
    numbers — coverage, the share of the requirement it holds, and distance,
    how far it sits in the SOUL × skills space — and the nearest role whose
    coverage reaches the configured threshold is the one reused. Both numbers
    come back on :attr:`RoleSelection.match`, so the record of the choice
    carries them; only when nothing reaches the threshold does the step fall
    back to the smallest gap on the skill axis
    (:func:`nearest_candidate`).
``composed``
    The gap is too large, so a new role was composed through
    :func:`src.delegation.role_composer.compose_role`: the skills come from
    the catalog and only from it, quarantined, unscanned and ``dangerous``
    skills are refused, the project's prohibitions are inherited, and the SOUL
    field is left empty for the human.
``blocked``
    The catalog gate refused a required skill, so there is no performer at all.
    This is an escalation, and :attr:`RoleSelection.escalation_reason` says
    which of MOD-015's reasons it is — a ban (``dangerous``, quarantine, a
    prohibition that takes every tool of the skill) escalates as
    :attr:`~src.delegation.types.EscalationReason.PROHIBITION`, a competence
    the catalog cannot grant at all as
    :attr:`~src.delegation.types.EscalationReason.PERMISSION_CONFLICT`.

Nothing here creates or edits a role outside the rules of MOD-015's child
components, and that is enforced rather than promised:

* the only role this module ever produces comes back from ``compose_role``,
  whose gate, prohibition inheritance and empty SOUL are checked again here
  (:func:`_assert_composed_under_the_rules`) before the role is handed on;
* an ``extend_role`` decision is *reported*, never carried out — adding a skill
  to an existing role changes that role's record, which belongs to the
  component that owns it;
* no record is written and no journal line appended: persisting belongs to
  :mod:`src.delegation.role_store` and justifying to
  :mod:`src.delegation.composed_journal`.

:func:`select_step` ties the search to the machine: it selects the performer
for the next pending subtask and records why on the transition, or escalates to
the owner when the requirement cannot be staffed at all. It reads the tree and
the catalog and touches no file either.





"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from src.delegation.cycle import DelegationCycle, escalate, select
from src.delegation.performer_match import (
    DEFAULT_PERFORMER_MATCH_CONFIG,
    PerformerMatchConfig,
    PerformerSelection,
    RoleMatch,
    measure_match,
    select_performer,
)
from src.delegation.required_vector import RequiredSkillVector
from src.delegation.role_composer import (
    DEFAULT_ROLE_COMPOSER_CONFIG,
    CompositionAction,
    CompositionDecision,
    ProximityMetric,
    RoleComposerConfig,
    StrategyRationale,
    compose_role,
    decide_role_strategy,
)
from src.delegation.role_spec import (
    Author,
    BlockedSkill,
    RoleOrigin,
    RoleProvenance,
    RoleSpec,
    SkillBlockReason,
    SkillCatalog,
    assert_soul_write_allowed,
    normalise_skill,
    task_key,
)
from src.delegation.role_vector import (
    RoleVector,
    SkillGap,
    SkillVector,
    compute_missing_skills,
)
from src.delegation.types import EscalationReason, Subtask
from src.tracing import implements, implements_module

implements_module("MOD-015", "WID-042", "COM-082", "COM-107")


__all__ = [
    "AgentsTree",
    "RoleCandidate",
    "RoleSelection",
    "SelectionOutcome",
    "find_covering_role",
    "nearest_candidate",
    "required_skills",
    "select_role",
    "select_step",
]


@implements("MOD-015")
def required_skills(
    required: SkillVector | RequiredSkillVector | Sequence[str],
) -> SkillVector:
    """The required competences as one canonical, unweighted vector.

    The step is given the requirement in whichever shape its caller holds it —
    COM-107's weighted :class:`~src.delegation.required_vector.RequiredSkillVector`,
    a plain :class:`~src.delegation.role_vector.SkillVector`, or just the skill
    names — and compares it against roles by skill id, so every name goes
    through :func:`~src.delegation.role_spec.normalise_skill` first.


    """
    if isinstance(required, RequiredSkillVector):
        names: Sequence[str] = required.skills
    elif isinstance(required, SkillVector):
        names = required.skills
    else:
        names = tuple(required)
    canonical = (normalise_skill(name) for name in names)
    return SkillVector(skills=tuple(name for name in canonical if name))


@implements("MOD-015")
class RoleCandidate(BaseModel):
    """One role of the Agents tree, as the search sees it.

    A candidate is the three things the search reads: the name it is delegated
    to, the competences it holds, and whether ``select`` may choose it at all.
    :attr:`origin` keeps the tree's own distinction — a role the methodology or
    ``agents.yaml`` declared against one a manager composed — and :attr:`task`
    carries a composed role's provenance, which is what COM-081's reuse rule is
    matched on.


    """

    model_config = ConfigDict(frozen=True)

    name: str
    skills: SkillVector = SkillVector()
    origin: RoleOrigin = RoleOrigin.DECLARED
    #: Whether the owner's switch and the archive flag leave the role choosable.
    selectable: bool = True
    #: Whether the curator (or the owner) archived the role for disuse. Kept
    #: beside :attr:`selectable` rather than folded into it, because the two
    #: answer different questions: the archive is what the search filters on
    #: (COM-082) and what the Agents tree marks «archived», and a role whose
    #: only bar is the archive is the one a restoration puts back.
    archived: bool = False
    #: The task a composed role was composed for, canonical; empty otherwise.
    task: str = ""

    @field_validator("name")
    @classmethod
    def _canonical(cls, value: str) -> str:
        canonical = normalise_skill(value)
        if not canonical:
            raise ValueError("a candidate role needs a name")
        return canonical

    @field_validator("task")
    @classmethod
    def _canonical_task(cls, value: str) -> str:
        return task_key(value)

    @classmethod
    @implements("MOD-015")
    def declared(cls, name: str, skills: Sequence[str] = ()) -> RoleCandidate:
        """A role the methodology, a plugin or ``agents.yaml`` declares.

        Declared roles are always selectable: the owner's switch of WID-042 is
        a field of a *composed* record, and a declared role is taken out of the
        tree by editing the file that declares it.


        """
        return cls(
            name=name,
            skills=required_skills(skills),
            origin=RoleOrigin.DECLARED,
        )

    @classmethod
    @implements("MOD-015", "WID-042", "COM-082")
    def from_composed(cls, role: RoleSpec) -> RoleCandidate:
        """A composed role of ``agents.composed.yaml`` as a candidate.

        :attr:`~src.delegation.role_spec.RoleSpec.selectable` comes along as it
        is, so a role the owner switched off or archived is carried into the
        search already excluded rather than being filtered somewhere later, and
        :attr:`~src.delegation.role_spec.RoleSpec.archived` comes along beside
        it so the search can say *why* (COM-082). Nothing else of the record is
        read differently for an off or archived role, which is what lets the
        owner switch it back on — or restore it out of the archive — and have
        it selectable again without the RoleSpec being composed a second time.




        """
        return cls(
            name=role.name,
            skills=SkillVector(skills=role.skill_names),
            origin=role.origin,
            selectable=role.selectable,
            archived=role.archived,
            task=role.provenance.task,
        )

    @property
    def point(self) -> RoleVector:
        """The candidate as a point of the SOUL × skills space (COM-108)."""
        return RoleVector(name=self.name, skills=self.skills)

    def gap(self, required: SkillVector) -> SkillGap:
        """The competences ``required`` asks for and this role does not hold."""
        return compute_missing_skills(required, self.point)

    def covers(self, required: SkillVector) -> bool:
        """Whether the role holds every required competence."""
        return self.gap(required).covered

    def composed_for(self, task: str) -> bool:
        """Whether this role was composed for ``task`` (COM-081's reuse test)."""
        key = task_key(task)
        return bool(key) and self.task == key


@implements("MOD-015")
class AgentsTree(BaseModel):
    """The Agents tree the ``select`` step searches — read-only, by construction.

    One candidate per role name. Declared roles and composed records are loaded
    together and a composed record wins the name, because that record is the
    role as it stands now; the order of :attr:`candidates` is the order they
    were given in, which is what makes the search's tie-breaking reproducible.


    """

    model_config = ConfigDict(frozen=True)

    candidates: tuple[RoleCandidate, ...] = ()

    @field_validator("candidates")
    @classmethod
    def _unique(cls, value: tuple[RoleCandidate, ...]) -> tuple[RoleCandidate, ...]:
        seen: dict[str, RoleCandidate] = {}
        for candidate in value:
            seen[candidate.name] = candidate
        return tuple(seen.values())

    @classmethod
    def of(cls, *candidates: RoleCandidate) -> AgentsTree:
        """The tree of ``candidates`` — the shorthand callers read better with."""
        return cls(candidates=candidates)

    @classmethod
    @implements("MOD-015")
    def from_roles(
        cls,
        *,
        declared: Mapping[str, Sequence[str]] | None = None,
        composed: Mapping[str, RoleSpec] | None = None,
    ) -> AgentsTree:
        """The tree from declared roles (name → skills) and composed records."""
        items = [
            RoleCandidate.declared(name, skills)
            for name, skills in (declared or {}).items()
        ]
        items += [
            RoleCandidate.from_composed(role) for role in (composed or {}).values()
        ]
        return cls(candidates=tuple(items))

    @classmethod
    @implements("MOD-015")
    def from_registry(cls, registry: Any) -> AgentsTree:
        """The tree of a loaded :class:`src.agents.registry.AgentRegistry`.

        The integration point of the step: ``registry.list_roles()`` is the
        declared side of the Agents tree and ``registry.composed_roles`` the
        ENT-007 records it read out of ``agents.composed.yaml`` at load time,
        so the search runs against the same tree the Agents screen shows.

        Taken by duck typing rather than by importing the registry: the
        registry already imports this package to load those records, and a
        manager can hand the search any object that answers the two names.


        """
        declared = {role.name: tuple(role.skills) for role in registry.list_roles()}
        composed: Mapping[str, RoleSpec] = getattr(registry, "composed_roles", {}) or {}
        return cls.from_roles(declared=declared, composed=composed)

    @property
    @implements("WID-042", "COM-082")
    def selectable(self) -> tuple[RoleCandidate, ...]:
        """The candidates ``select`` may choose, in the tree's own order.

        WID-042's switch and COM-082's archive read at the one place the search
        reads roles from: a composed role the owner turned off, or one archived
        for disuse, is not among them and therefore receives no delegated
        subtask, while it stays in :attr:`candidates` — its record is untouched
        and comes back into this tuple the moment the owner turns it on or
        restores it.

        The archive is filtered on explicitly rather than left to
        :attr:`RoleCandidate.selectable` alone: «drops out of active selection»
        is COM-082's own clause, and a later reading of ``selectable`` must not
        be able to let an archived role back into delegation by accident.



        """
        return tuple(
            item for item in self.candidates if item.selectable and not item.archived
        )

    @property
    @implements("COM-082")
    def archived(self) -> tuple[RoleCandidate, ...]:
        """The archived candidates — out of the search, still in the tree.

        The other half of COM-082's reversibility: nothing was deleted, so the
        roles the search passes over are still here to be listed, read in the
        ``team/composed`` journal and restored.


        """
        return tuple(item for item in self.candidates if item.archived)

    @implements("COM-082")
    def get(self, name: str) -> RoleCandidate | None:
        """The candidate under ``name``, matched canonically; ``None`` if absent.

        Reaches every candidate, archived ones included: a role is hidden from
        the *search*, never from a reader that asks for it by its own name —
        which is what a restoration (COM-082) looks it up by.


        """
        canonical = normalise_skill(name)
        for candidate in self.candidates:
            if candidate.name == canonical:
                return candidate
        return None


@implements("MOD-015", "WID-042", "COM-082")
def find_covering_role(
    tree: AgentsTree,
    required: SkillVector,
    *,
    task: str = "",
) -> RoleCandidate | None:
    """The existing role that staffs ``required``, or ``None`` when none does.

    Two questions in the order they have to be asked. A role already composed
    for ``task`` is taken first even if another role would also cover the
    requirement — COM-081: the same work goes back to the role built for it.
    Otherwise the covering candidates are ranked by how tightly they fit, the
    smallest skill vector first and the name breaking ties, so the requirement
    goes to the most specific role rather than to whichever generalist was
    loaded first.

    Only selectable candidates take part, the reuse question included: a role
    the owner switched off is not handed back the task it was composed for
    either (WID-042), or the switch would be worked around by the next task
    with the same statement — and neither is an archived one (COM-082), which
    would otherwise come back into delegation through the very reuse rule.




    """
    if not required.skills:
        return None
    candidates = tree.selectable
    for candidate in candidates:
        if candidate.composed_for(task) and candidate.covers(required):
            return candidate
    covering = sorted(
        (item for item in candidates if item.covers(required)),
        key=lambda item: (item.skills.size, item.name),
    )
    return covering[0] if covering else None


@implements("MOD-015", "WID-042", "COM-082")
def nearest_candidate(
    tree: AgentsTree,
    required: SkillVector,
) -> RoleCandidate | None:
    """The selectable role closest to ``required`` on the skill axis.

    COM-108's «nearest role»: the candidate whose missing subset is the
    smallest, then the one the subset is the smallest *share* of, then the
    first name alphabetically. It is what the "new role or one more skill"
    decision is taken against, so an empty tree has no nearest role and the
    decision is skipped entirely.

    A role the owner switched off (WID-042) or archived (COM-082) is not the
    nearest role either: it may not gain skills through an ``extend_role``
    decision any more than it may be delegated to.




    """
    ranked = sorted(
        tree.selectable,
        key=lambda item: (
            item.gap(required).size,
            item.gap(required).share,
            item.name,
        ),
    )
    return ranked[0] if ranked else None


@implements("MOD-015")
class SelectionOutcome(StrEnum):
    """How the ``select`` step staffed the requirement."""

    #: A role already composed for this task was reused (COM-081).
    REUSED = "reused"
    #: An existing role of the Agents tree covers every required competence.
    MATCHED = "matched"
    #: The gap to the nearest role is within COM-108's thresholds, so that role
    #: gains the missing skills — the decision is reported, never applied here.
    EXTEND_ROLE = "extend_role"
    #: A new role was composed for the requirement (COM-080).
    COMPOSED = "composed"
    #: A required competence was refused, so there is no performer: escalate.
    BLOCKED = "blocked"


#: Which of MOD-015's escalation reasons a refused skill escalates under. A ban
#: — the ``dangerous`` verdict, quarantine, a prohibition that takes every tool
#: the skill grants — is the requirement's «prohibition»; a competence the catalog
#: cannot grant at all is its «permission conflict».
_ESCALATION_REASONS: dict[SkillBlockReason, EscalationReason] = {
    SkillBlockReason.DANGEROUS: EscalationReason.PROHIBITION,
    SkillBlockReason.QUARANTINED: EscalationReason.PROHIBITION,
    SkillBlockReason.PROHIBITED_TOOLS: EscalationReason.PROHIBITION,
    SkillBlockReason.NOT_IN_CATALOG: EscalationReason.PERMISSION_CONFLICT,
    SkillBlockReason.UNSCANNED: EscalationReason.PERMISSION_CONFLICT,
}


@implements("MOD-015", "COM-107")
class RoleSelection(BaseModel):
    """What the ``select`` step decided, with the numbers it decided on.

    The performer is :attr:`role` — empty only when the requirement could not
    be staffed at all. :attr:`composed` carries the role when one was composed,
    so the caller can persist it
    (:func:`src.delegation.role_store.save_composed_roles`) and journal it
    (:mod:`src.delegation.composed_journal`); :attr:`decision` carries
    COM-108's verdict when a gap had to be decided about, and
    :attr:`blocked` the refusals when there was nothing to choose.

    :attr:`match` is COM-107's half of the record: the coverage and the
    distance the chosen role was measured at, kept on the selection so «numeric
    values of coverage and proximity are written to the selection record» is a field
    rather than a sentence to parse.

    :attr:`justification` is the line the transition is recorded with, and it
    always names the gap or the reuse it rests on rather than only the verdict.

    :attr:`task` is the task the selection was taken over, as
    :func:`select_role` was given it — carried on the selection itself (rather
    than left to the caller to remember) so
    :mod:`src.delegation.selection_record` can build a persisted record of the
    choice without threading the task string through a second parameter.



    """

    model_config = ConfigDict(frozen=True)

    outcome: SelectionOutcome
    #: The role the subtask goes to; empty when the outcome is ``blocked``.
    role: str = ""
    #: The task this selection was taken over, as it was worded; empty when
    #: the caller gave none.
    task: str = ""
    #: The competences the work asked for, canonical.
    required: SkillVector = SkillVector()
    #: The missing subset against the role the outcome is about.
    gap: SkillGap | None = None
    #: COM-107's two numbers for the role the outcome is about — its coverage
    #: of the requirement and its distance from it; ``None`` when no role was
    #: measured at all.
    match: RoleMatch | None = None
    #: COM-108's decision, when a gap had to be decided about.
    decision: CompositionDecision | None = None
    #: The composed role, only ever set by the ``composed`` outcome.
    composed: RoleSpec | None = None
    #: The required competences the catalog gate refused, in required order.
    blocked: tuple[BlockedSkill, ...] = ()
    justification: str

    @field_validator("justification")
    @classmethod
    def _justified(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a selection must say what it rests on: it is journalled")
        return stripped

    @property
    def has_performer(self) -> bool:
        """Whether the step found somebody to hand the subtask to."""
        return bool(self.role)

    @property
    @implements("MOD-015")
    def escalation_reason(self) -> EscalationReason | None:
        """The reason a blocked selection escalates under; ``None`` otherwise.

        A ban among the refusals decides the whole selection: a requirement
        holding one prohibited competence is escalated as a prohibition even
        when another of its competences is merely absent from the catalog.


        """
        reasons = {_ESCALATION_REASONS[item.reason] for item in self.blocked}
        if not reasons:
            return None
        if EscalationReason.PROHIBITION in reasons:
            return EscalationReason.PROHIBITION
        return EscalationReason.PERMISSION_CONFLICT

    @property
    @implements("COM-108")
    def rationale(self) -> StrategyRationale | None:
        """COM-108's decision as structure, for the journal and the API.

        ``None`` when no gap had to be decided about — a requirement an
        existing role already covered has no condition to record.


        """
        return None if self.decision is None else self.decision.rationale

    @property
    @implements("MOD-015")
    def needs_skill_added(self) -> bool:
        """Whether the chosen role still has to gain the missing skills.

        True for ``extend_role`` only. The step does not add them — changing an
        existing role's record is the owning component's operation — so a
        caller that delegates on this outcome hands the subtask to a role whose
        skills are still being extended.


        """
        return self.outcome is SelectionOutcome.EXTEND_ROLE


@implements("MOD-015")
def _assert_composed_under_the_rules(
    role: RoleSpec,
    project_prohibitions: Sequence[str],
) -> None:
    """Re-check the composer's two invariants before the role leaves this module.

    The composer holds them already; they are checked again here because this
    is where a composed role crosses into the cycle, and MOD-015's «the module does not
    create or change roles outside the rules of its descendant components» is only worth
    stating if something enforces it: the SOUL field stays the human's
    (:func:`src.delegation.role_spec.set_identity` is the only way in) and the
    project's prohibitions came down onto the record.


    """
    assert_soul_write_allowed(role, stored_identity=None, author=Author.AGENT)
    role.assert_inherits(project_prohibitions)


def _composed_role_name(required: SkillVector, tree: AgentsTree) -> str:
    """A name for a role composed from ``required``, free in ``tree``.

    Derived from the competences themselves — ``composed_physics_thermal`` —
    so the same requirement always proposes the same name, and suffixed when
    that name is taken, so composing never proposes to overwrite a role that
    already exists.
    """
    stem = normalise_skill("_".join(("composed", *required.skills[:3])))
    name = stem
    ordinal = 2
    while tree.get(name) is not None:
        name = f"{stem}_{ordinal}"
        ordinal += 1
    return name


@implements("COM-107")
def _measured(
    required: SkillVector | RequiredSkillVector | Sequence[str],
    candidate: RoleCandidate,
    distances: Mapping[str, float] | None,
) -> RoleMatch:
    """COM-107's two numbers for one candidate, as the record keeps them.

    The requirement is measured as the caller stated it rather than as the
    canonical unweighted vector: a weighted
    :class:`~src.delegation.required_vector.RequiredSkillVector` covers by
    weight, so a role missing the skill the acceptance criteria asked for is
    recorded further from the requirement than one missing the skill the
    domain suggested.


    """
    measured = distances or {}
    return measure_match(
        required, candidate.point, distance=measured.get(candidate.name)
    )


@implements("COM-107")
def _role_to_extend(
    tree: AgentsTree,
    vector: SkillVector,
    performer: PerformerSelection,
) -> RoleCandidate | None:
    """The role the gap is decided about: COM-107's, or the nearest by gap.

    The rule's own answer when it found one — the role above the coverage
    threshold at the smallest distance — and :func:`nearest_candidate`
    otherwise, since a requirement no role covers well enough still has to be
    decided about somewhere before a new point is created.


    """
    if performer.match is not None:
        chosen = tree.get(performer.role)
        if chosen is not None:
            return chosen
    return nearest_candidate(tree, vector)


@implements("MOD-015", "COM-107", "COM-082")
def select_role(
    required: SkillVector | RequiredSkillVector | Sequence[str],
    tree: AgentsTree,
    *,
    catalog: SkillCatalog | None = None,
    task: str = "",
    name: str = "",
    purpose: str = "",
    project_prohibitions: Sequence[str] = (),
    composed_by: str = "",
    composed_at: str = "",
    config: RoleComposerConfig = DEFAULT_ROLE_COMPOSER_CONFIG,
    match_config: PerformerMatchConfig = DEFAULT_PERFORMER_MATCH_CONFIG,
    distances: Mapping[str, float] | None = None,
) -> RoleSelection:
    """Staff ``required`` from ``tree``, composing a role when nothing covers it.

    The step in full: the reuse question of COM-081, then coverage over the
    tree, then — when nothing covers the requirement — COM-107's reuse rule
    over the two measured numbers, then COM-108's decision between one more
    skill on the role that rule picked and a new point in the role space, and
    then, for a new point only, the composer of COM-080.

    COM-107's rule is what decides *which* role the gap is decided about: of
    the roles whose coverage reaches ``match_config``'s threshold, the one at
    the smallest distance. Only when no role reaches the threshold does the
    step fall back to :func:`nearest_candidate`, the smallest gap on the skill
    axis. ``distances`` are the distances the caller measured over the whole
    SOUL × skills space (:meth:`src.delegation.role_index.RoleIndex.nearest`),
    by role name; a role it does not name is measured on the skill axis alone.
    Either way both numbers come back on :attr:`RoleSelection.match`.

    ``catalog`` is needed only if it comes to composing: a requirement staffed
    from the tree never looks at it, and a composition without one is a
    :class:`ValueError` rather than a role built from nothing. ``task``,
    ``composed_by`` and ``composed_at`` become the composed role's provenance,
    which is what the *next* task with the same statement reuses it by.

    Pure: the tree and the catalog are data, no record is written, no journal
    line is appended, and no existing role is touched.



    """
    vector = required_skills(required)
    if not vector.skills:
        raise ValueError(
            "select needs the competences the work requires: a performer cannot "
            "be chosen against an empty required vector"
        )

    held = ", ".join(vector.skills)

    existing = find_covering_role(tree, vector, task=task)
    if existing is not None:
        reused = existing.composed_for(task)
        return RoleSelection(
            outcome=(SelectionOutcome.REUSED if reused else SelectionOutcome.MATCHED),
            role=existing.name,
            task=task,
            required=vector,
            gap=existing.gap(vector),
            match=_measured(required, existing, distances),
            justification=(
                f"role {existing.name!r} was composed for this task and holds "
                f"[{held}]: reused instead of composing a second record"
                if reused
                else (
                    f"{existing.origin} role {existing.name!r} of the Agents tree "
                    f"covers the required competences [{held}]"
                )
            ),
        )

    performer = select_performer(
        required,
        tuple(candidate.point for candidate in tree.selectable),
        distances=distances,
        config=match_config,
    )
    nearest = _role_to_extend(tree, vector, performer)
    match = None if nearest is None else _measured(required, nearest, distances)
    decision: CompositionDecision | None = None
    if nearest is not None:
        decision = decide_role_strategy(
            vector,
            nearest.point,
            config=config,
            # COM-108 measures the skill axis itself; only a distance taken
            # over the whole space is worth handing it.
            proximity=(
                match.distance
                if match is not None and match.metric is ProximityMetric.ROLE_SPACE
                else None
            ),
        )
        if decision.action is CompositionAction.ADD_SKILL_TO_ROLE:
            return RoleSelection(
                outcome=SelectionOutcome.EXTEND_ROLE,
                role=nearest.name,
                task=task,
                required=vector,
                gap=decision.gap,
                match=match,
                decision=decision,
                justification=(
                    f"no role of the Agents tree covers [{held}]; "
                    f"{performer.reason}; {decision.justification} — the missing "
                    f"skills are added to role {nearest.name!r} rather than a new "
                    "role composed"
                ),
            )

    if catalog is None:
        raise ValueError(
            "no role of the Agents tree covers the requirement and a new one has "
            "to be composed: select needs the skills catalog to compose from"
        )

    stated = f"composed for: {task}" if task else f"composed for [{held}]"
    composition = compose_role(
        vector,
        catalog,
        name=name or _composed_role_name(vector, tree),
        purpose=purpose or stated,
        project_prohibitions=project_prohibitions,
        provenance=RoleProvenance(
            composed_by=composed_by, task=task, composed_at=composed_at
        ),
    )
    coverage = (
        decision.justification
        if decision is not None
        else f"the Agents tree holds no role to staff [{held}] from"
    )
    if composition.role is None:
        return RoleSelection(
            outcome=SelectionOutcome.BLOCKED,
            task=task,
            required=vector,
            gap=decision.gap if decision is not None else None,
            match=match,
            decision=decision,
            blocked=composition.blocked,
            justification=f"{coverage}; {composition.justification}",
        )

    _assert_composed_under_the_rules(composition.role, project_prohibitions)
    return RoleSelection(
        outcome=SelectionOutcome.COMPOSED,
        role=composition.role.name,
        task=task,
        required=vector,
        gap=decision.gap if decision is not None else None,
        match=match,
        decision=decision,
        composed=composition.role,
        justification=f"{coverage}; {composition.justification}",
    )


def _pending_subtask(cycle: DelegationCycle, subtask_id: str | None) -> Subtask | None:
    """The subtask the step is about — the first pending one, or the named one."""
    pending = cycle.pending
    if not pending:
        return None
    if subtask_id is None:
        return pending[0]
    return next((item for item in pending if item.id == subtask_id), None)


@implements("MOD-015")
def select_step(
    cycle: DelegationCycle,
    tree: AgentsTree,
    required: SkillVector | RequiredSkillVector | Sequence[str],
    *,
    subtask_id: str | None = None,
    task: str = "",
    **options: Any,
) -> tuple[DelegationCycle, RoleSelection]:
    """Run the ``select`` step of ``cycle`` against ``tree``, and record why.

    The cycle moves to ``select`` with the role the search chose and the
    search's own justification on the transition, so the journalled record says
    not only which role took the subtask but whether it was reused, matched,
    extended or composed for it. A requirement that cannot be staffed at all —
    a refused competence — takes the cycle to the owner instead, under the
    reason :attr:`RoleSelection.escalation_reason` gives.

    ``task`` defaults to the subtask's goal, which is what the composed role's
    provenance is keyed by and therefore what a later identical subtask reuses
    it by. Every other keyword goes on to :func:`select_role`.

    The composed role comes back on the selection rather than being written
    here: this step neither persists a record nor appends a journal line.


    """
    subtask = _pending_subtask(cycle, subtask_id)
    if subtask is None:
        named = f"subtask {subtask_id!r}" if subtask_id else "a subtask"
        raise ValueError(
            f"cycle over goal {cycle.goal!r} has no {named} pending to select for"
        )

    selection = select_role(required, tree, task=task or subtask.goal, **options)
    if not selection.has_performer:
        # A blocked selection always carries the refusals its reason is read
        # off; the fallback only keeps the step from having no reason at all.
        reason = selection.escalation_reason or EscalationReason.PERMISSION_CONFLICT
        return (
            escalate(
                cycle,
                reason,
                f"subtask {subtask.id}: {selection.justification}",
            ),
            selection,
        )
    return (
        select(
            cycle,
            selection.role,
            subtask_id=subtask.id,
            note=f"{selection.outcome}: {selection.justification}",
        ),
        selection,
    )
