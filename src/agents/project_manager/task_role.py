"""The specialised role a task gets — COM-081, from the gap to the handover.

COM-080 gives the Product Manager the team for the *domain*; COM-081 gives the
Project Manager one role for *one task*: «Given a task that requires
a competence no active role has, Project Manager
the Project Manager automatically assembles a specialised role for the task's subject-matter specifics
… and delegates the task to it». The pieces it is assembled from are all pure and all
already here — the catalog service picks the skills the task's own wording
points at (:mod:`src.delegation.skill_catalog_service`), the composer builds the
role out of them (:func:`src.delegation.role_composer.compose_role`), the store
keeps it in ``agents.composed.yaml``
(:mod:`src.delegation.role_store`) and the journal says why
(:mod:`src.delegation.composed_journal`). This module is the one place where
they meet a project on disk, in COM-081's own order:

1. **Is the competence missing at all?** The Agents tree is read as it stands —
   the declared roles the caller passes in and every record in
   ``agents.composed.yaml`` — and a *selectable* role that already holds the
   required competences takes the task as it is
   (:attr:`TaskRoleOutcome.COVERED`). Nothing is composed for work an active
   role can already do.
2. **Has this competence been composed for before?** A composed role is reused
   when its provenance names this task, when — the idempotence the requirement
   asks for — its competence signature (:func:`competence_signature`, the
   role's skills canonical and ordered) equals the one this task needs, or
   when it simply covers that competence with the wider one it was composed
   under. «A repeated occurrence of a similar task reuses the role
   already created» holds for a task worded differently the second time, because the
   signature is over the competences and not over the wording, and for one
   needing less than the role holds, because covering is enough.
3. **Compose.** ``purpose`` is derived from the task's own statement
   (:func:`derive_purpose`), the skills come from the catalog and only from it,
   and ``llm``/``memory``/``delegation`` are set here rather than left to the
   record's defaults: a role composed for one task is an executor
   (:data:`TASK_ROLE_DELEGATION` — it delegates nothing further), keeps its own
   memory and reads the customer's (:data:`TASK_ROLE_MEMORY`), and takes the
   project's model unless a caller pins one (:data:`TASK_ROLE_LLM`). The
   ``team/composed`` line is appended *before* the record is stored, so the
   record can point at it and an interruption leaves a justified decision
   rather than an unjustified role. The line carries the same structured
   rationale the Product Manager's decisions do — the trigger (a coverage gap:
   no active role held the competence), the skills the task required and the
   diff, which for a role composed from nothing is everything it holds — so a
   reader does not have to parse the prose to see what the decision changed.
4. **Delegate.** :func:`delegate_to_task_role` hands the pending subtask to
   whichever role step 1–3 produced, through the ``delegate`` cycle's own
   ``select`` and ``delegate`` steps, so the handover is recorded like any
   other.

The refusal is the same operation seen from the other side: «If the required
skill is missing from the catalog or is blocked as dangerous, the role is not created and
the task is escalated to the owner with the reason». A selection the catalog
gate refused — or one the catalog cannot fill at all — returns
:attr:`TaskRoleOutcome.ESCALATED` with an
:class:`~src.delegation.types.Escalation` carrying the reason and the
justification, and *no role is created*: nothing reaches
``agents.composed.yaml``. The owner is not asked anywhere else either — the
composition itself needs no confirmation.

What each of those three outcomes does leave is a ``team/composed`` line, with
its reason and the task it was taken over
(:mod:`src.delegation.composed_journal`): the composition
(:attr:`~src.delegation.composed_journal.ComposedAction.CREATED`), the reuse
(:attr:`~src.delegation.composed_journal.ComposedAction.REUSED`) and the
escalation (:attr:`~src.delegation.composed_journal.ComposedAction.ESCALATED`,
the record that names no role). Without the last two the journal would answer
«why this role exists» and not «what became of this task» — a role
reused a hundred times would look composed once and never used, and a task
the catalog refused would leave no trace at all, which is exactly the decision
an owner asked to unblock it has to review. A task a *declared* role of the
tree covers writes nothing: no composed role was decided about.

What is stored is a whole ENT-007 record — ``name``, ``purpose``, ``identity``,
``skills``, ``llm``, ``memory``, ``delegation`` — in the format
:mod:`src.delegation.role_spec` fixes; this module decides the values, it does
not invent a shape for them.



"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.delegation.composed_journal import (
    ComposedAction,
    ComposedJournalEntry,
    ComposedTrigger,
    DecisionAuthor,
    ManagerRole,
    append_entry,
    entry_for_escalation,
    entry_for_role,
)
from src.delegation.cycle import DelegationCycle, delegate, escalate, select
from src.delegation.role_composer import compose_role
from src.delegation.role_curator import record_delegation
from src.delegation.role_merge import RoleMergeResult, deduplicate_role
from src.delegation.role_selection import AgentsTree, find_covering_role
from src.delegation.role_spec import (
    Author,
    BlockedSkill,
    RoleDelegation,
    RoleJournalRef,
    RoleLLM,
    RoleMemory,
    RoleOrigin,
    RoleProvenance,
    RoleSpec,
    SkillBlockReason,
    normalise_skill,
    task_key,
)
from src.delegation.role_store import (
    load_composed_roles,
    save_composed_roles,
    selectable_roles,
)
from src.delegation.role_vector import SkillVector
from src.delegation.skill_catalog_service import SkillCatalogService, SkillSelection
from src.delegation.types import Escalation, EscalationReason, Subtask
from src.journal.models import now_ts
from src.tracing import implements, implements_module

implements_module("COM-081", "ENT-007")


logger = logging.getLogger(__name__)

__all__ = [
    "COMPOSED_ROLE_PREFIX",
    "PROJECT_MANAGER",
    "PURPOSE_LIMIT",
    "SUGGESTED_SKILL_LIMIT",
    "TASK_ROLE_DELEGATION",
    "TASK_ROLE_LLM",
    "TASK_ROLE_MEMORY",
    "TaskRoleComposition",
    "TaskRoleOutcome",
    "competence_signature",
    "compose_role_for_task",
    "delegate_to_task_role",
    "derive_purpose",
    "find_role_by_competence",
]

#: Whose decision a composed task role is — COM-082 allows two managers, and a
#: role for one task is the Project Manager's.
PROJECT_MANAGER = DecisionAuthor(role=ManagerRole.PROJECT_MANAGER)

#: Composed role names are derived from the competences they hold and marked,
#: so a reader of ``agents.composed.yaml`` can tell them from a declared role.
COMPOSED_ROLE_PREFIX = "composed"

#: How many catalog skills the task's wording may add on its own. A role built
#: for one task is specialised: the competences the caller requires are always
#: attached, the ones merely suggested by the wording are the closest few.
SUGGESTED_SKILL_LIMIT = 3

#: How much of the task statement the derived purpose carries.
PURPOSE_LIMIT = 120

#: The delegation settings of a role composed for one task: an executor, which
#: does the work it is handed and passes none of it on.
TASK_ROLE_DELEGATION = RoleDelegation(may_delegate_to=(), max_depth=0, max_children=0)

#: Its memory: its own, plus read access to the customer's, plus the episodes
#: of the work — the specialised role has to remember the task it was built for.
TASK_ROLE_MEMORY = RoleMemory(personal=True, customer="read", episodic=True)

#: Its model: unpinned, so the project's router chooses per run. A caller that
#: knows which model the domain needs passes its own.
TASK_ROLE_LLM = RoleLLM()

#: Which of MOD-015's escalation reasons an empty catalog answer escalates
#: under when no skill was refused by name: the competence cannot be granted at
#: all, which is a conflict of rights rather than a ban.
_NO_SKILL_REASON = EscalationReason.PERMISSION_CONFLICT

#: A ban decides the whole escalation — a task holding one prohibited
#: competence goes to the owner as a prohibition even when another of its
#: competences is merely absent from the catalog.
_BAN_REASONS = frozenset(
    {
        SkillBlockReason.DANGEROUS,
        SkillBlockReason.QUARANTINED,
        SkillBlockReason.PROHIBITED_TOOLS,
    }
)


@implements("COM-081")
def competence_signature(skills: Sequence[str]) -> str:
    """The canonical signature of a competence set — the reuse key of COM-081.

    The skills canonicalised (:func:`~src.delegation.role_spec.normalise_skill`),
    de-duplicated and sorted, joined by ``+``. Order and spelling are therefore
    not part of it: two tasks that need the same competences have the same
    signature however each of them was worded, which is what makes «repeated
    occurrence of a similar task» find the role composed the first time
    instead of writing a second record for it.


    """
    canonical = {normalise_skill(skill) for skill in skills}
    return "+".join(sorted(name for name in canonical if name))


@implements("COM-081")
def derive_purpose(task: str) -> str:
    """The ``purpose`` of the role, derived from the task's own statement.

    One line — the statement with its whitespace collapsed and cut to
    :data:`PURPOSE_LIMIT` — because ``purpose`` is what a reader of
    ``agents.composed.yaml`` sees the role by, and a role composed for a task
    is explained by that task and by nothing else.


    """
    statement = " ".join(task.split())
    if len(statement) > PURPOSE_LIMIT:
        statement = statement[: PURPOSE_LIMIT - 1].rstrip() + "…"
    return f"composed for the task: {statement}" if statement else ""


@implements("COM-081", "WID-042")
def find_role_by_competence(
    roles: dict[str, RoleSpec],
    signature: str,
    *,
    task: str = "",
) -> RoleSpec | None:
    """The composed role already holding this competence, or ``None``.

    Two questions in the order COM-081 asks them: a role whose provenance names
    this very task, then a role whose competence signature equals ``signature``.
    Only selectable records answer either of them — a role the owner switched
    off, archived or had merged away is not handed the work it was composed
    for (WID-042, COM-109), or the switch would be worked around by the next
    task that matched it.



    """
    live = selectable_roles(roles)
    if task:
        for role in live.values():
            if role.composed_for(task):
                return role
    if not signature:
        return None
    for role in live.values():
        if competence_signature(role.skill_names) == signature:
            return role
    return None


@implements("COM-081")
class TaskRoleOutcome(StrEnum):
    """How the task was staffed."""

    #: A declared role of the Agents tree already holds the competence, so
    #: nothing was composed: the task goes to it as it is.
    COVERED = "covered"
    #: A role composed earlier for this task — for this very competence
    #: signature, or for a wider one covering it — took it again; no second
    #: record was written.
    REUSED = "reused"
    #: A specialised role was composed for the task, stored and justified.
    COMPOSED = "composed"
    #: A required skill is absent from the catalog or blocked: no role was
    #: created and the task goes to the owner with the reason.
    ESCALATED = "escalated"


@implements("COM-081")
class TaskRoleComposition(BaseModel):
    """What staffing the task came to, with the reasons for all of it.

    :attr:`role` is the record — composed now or reused — and is ``None`` both
    for a task an already-declared role covers (there is no record to show, only
    :attr:`role_name`) and for an escalation. :attr:`entry` is the
    ``team/composed`` line, set only when something was actually written.


    """

    model_config = ConfigDict(frozen=True)

    outcome: TaskRoleOutcome
    #: The task as it was worded, and its canonical key.
    task: str = ""
    task_id: str = ""
    #: The competence signature the role was reused or composed under.
    signature: str = ""
    #: The role the task goes to; empty only on an escalation.
    role_name: str = ""
    #: The composed record, when the outcome is about one.
    role: RoleSpec | None = None
    #: The catalog's answer: what was selected, what was refused, and why.
    selection: SkillSelection = SkillSelection()
    #: The ``team/composed`` record justifying a composition, as stored.
    entry: ComposedJournalEntry | None = None
    #: What deduplication did with the composed point (COM-109): set on a
    #: composition, and :attr:`~src.delegation.role_merge.RoleMergeResult.
    #: performed` only when another role was closer than the merge threshold,
    #: in which case :attr:`role` is the surviving union and not the record
    #: that was written a moment earlier.
    merge: RoleMergeResult | None = None
    #: The required skills the catalog gate refused, in required order.
    blocked: tuple[BlockedSkill, ...] = ()
    #: The owner-facing exit, set only when the outcome is ``escalated``.
    escalation: Escalation | None = None
    justification: str = ""

    @property
    def assigned(self) -> bool:
        """Whether the task found a performer at all."""
        return bool(self.role_name)

    @property
    def composed(self) -> bool:
        """Whether a new record was written for this task."""
        return self.outcome is TaskRoleOutcome.COMPOSED

    @property
    def skills(self) -> tuple[str, ...]:
        """The competences the task was staffed with."""
        if self.role is not None:
            return self.role.skill_names
        return self.selection.selected

    @implements("COM-081")
    def blocked_skills_named(self, skill: str) -> BlockedSkill | None:
        """The gate's refusal of ``skill``, or ``None`` when it refused no such skill.

        The competence the owner is being escalated *about*, by name: «the role is not
        created, and the task is escalated to the owner with the reason» is
        answered per skill, so a caller telling the owner why can name the
        reason for the competence they asked for. Matched canonically
        (:func:`~src.delegation.role_spec.normalise_skill`), like everything
        else keyed by a skill name, and at most one refusal can match.


        """
        canonical = normalise_skill(skill)
        if not canonical:
            return None
        return next(
            (item for item in self.blocked if normalise_skill(item.skill) == canonical),
            None,
        )


@implements("COM-081")
def _escalation_reason(blocked: Sequence[BlockedSkill]) -> EscalationReason:
    """Which of MOD-015's reasons a refusal escalates under.

    A ban — the ``dangerous`` verdict, quarantine, a prohibition that takes
    every tool the skill grants — is the requirement's «blocked as
    dangerous» and goes up as a prohibition; a competence the catalog simply
    does not hold is «missing from the catalog» and goes up as a conflict of
    rights.


    """
    if any(item.reason in _BAN_REASONS for item in blocked):
        return EscalationReason.PROHIBITION
    return _NO_SKILL_REASON


@implements("COM-081")
def _journal_escalation(
    project_path: str | Path,
    task: str,
    *,
    author: DecisionAuthor,
    justification: str,
    ts: str,
    required: Sequence[str],
    blocked: Sequence[BlockedSkill],
) -> ComposedJournalEntry:
    """Write the ``team/composed`` line an escalation leaves, and return it.

    The competences the decision had to cover are what the caller required
    together with what the gate refused, so the record names the skill the
    owner is being escalated about even when the caller required nothing by
    name and the task's own wording found it. The record names no role —
    none was composed — which is what keeps it out of every role's history.


    """
    return append_entry(
        project_path,
        entry_for_escalation(
            task,
            author=author,
            justification=justification,
            ts=ts,
            required_skills=(*required, *(item.skill for item in blocked)),
        ),
    )


def _role_name(signature: str, tree: AgentsTree) -> str:
    """A name for the role holding ``signature``, free in ``tree``.

    Derived from the competences themselves, so the same competence set always
    proposes the same name, and suffixed when that name is taken, so composing
    never proposes to overwrite a role that already exists.
    """
    parts = signature.split("+")[:3] if signature else ()
    stem = normalise_skill("_".join((COMPOSED_ROLE_PREFIX, *parts)))
    name = stem
    ordinal = 2
    while tree.get(name) is not None:
        name = f"{stem}_{ordinal}"
        ordinal += 1
    return name


@implements("COM-081")
def _reuse(
    project_path: str | Path,
    role: RoleSpec,
    *,
    task: str,
    signature: str,
    selection: SkillSelection,
    author: DecisionAuthor,
    ts: str,
    justification: str,
) -> TaskRoleComposition:
    """Hand ``task`` to the composed ``role`` that already holds its competence.

    The one path «reuses the role already created, rather than creating a duplicate»
    takes, whichever question found the role — the competence signature or the
    coverage search over the Agents tree. The role is untouched, so no record
    is written and the ``team/composed`` line claims no diff; what the line
    adds is that this task went to a role composed for an earlier one, which
    nothing else records.


    """
    entry = append_entry(
        project_path,
        entry_for_role(
            role,
            action=ComposedAction.REUSED,
            author=author,
            justification=justification,
            ts=ts,
            task=task,
            required_skills=selection.selected,
        ),
    )
    return TaskRoleComposition(
        outcome=TaskRoleOutcome.REUSED,
        task=task,
        task_id=task_key(task),
        signature=signature,
        role_name=role.name,
        role=role,
        selection=selection,
        entry=entry,
        justification=justification,
    )


@implements("COM-081", "COM-109", "ENT-007")
def compose_role_for_task(
    project_path: str | Path,
    task: str,
    *,
    required: Sequence[str] = (),
    declared: dict[str, Sequence[str]] | None = None,
    service: SkillCatalogService | None = None,
    project_prohibitions: Sequence[str] | None = None,
    llm: RoleLLM = TASK_ROLE_LLM,
    memory: RoleMemory = TASK_ROLE_MEMORY,
    delegation: RoleDelegation = TASK_ROLE_DELEGATION,
    limit: int = SUGGESTED_SKILL_LIMIT,
    composed_at: str = "",
    author: DecisionAuthor = PROJECT_MANAGER,
) -> TaskRoleComposition:
    """Staff ``task``: reuse a role, use an active one, or compose a new one.

    COM-081 in full. ``required`` is what the caller knows the work needs; the
    task's own wording is what the catalog is searched by for the rest, and
    ``limit`` bounds how many skills that search may add. ``declared`` is the
    declared half of the Agents tree (role name → skills) — the methodology's
    roles, ``agents.yaml``'s — whose coverage is what makes a composition
    unnecessary; the composed half is read from the project itself.

    Nothing is written unless a role is actually composed, and then two things
    are: the ``team/composed`` line justifying it and the record in
    ``agents.composed.yaml``, in that order. The owner is asked nothing at any
    point; a refused competence reaches them as
    :attr:`TaskRoleComposition.escalation` instead, and leaves the project
    untouched.

    The record is a whole ENT-007 ``RoleSpec``: ``name`` derived from the
    competences, ``purpose`` from the task's own statement, ``identity`` left
    empty because the SOUL is the human's to write, ``skills`` taken from the
    catalog and only from it, and ``llm``/``memory``/``delegation`` set here
    rather than defaulted.

    ``service`` defaults to the project's own catalog with its marks applied
    and ``composed_at`` to now, both so a caller replaying a decision — or a
    test — can pin them.

    A composed role is deduplicated before it is handed back
    (:func:`~src.delegation.role_merge.deduplicate_role`): COM-109 keeps the
    role space sparse, so a point the composition placed closer than the merge
    threshold to an existing role is collapsed into it — the union of their
    skills, the references redirected — and the task is staffed from the
    surviving role. :attr:`TaskRoleComposition.merge` says whether that
    happened.




    """
    statement = " ".join(task.split())
    if not statement:
        raise ValueError(
            "a specialised role is composed for a task: the task's statement is "
            "what its purpose and its reuse key are derived from"
        )

    catalog_service = (
        service if service is not None else SkillCatalogService.load(project_path)
    )
    prohibitions = (
        tuple(project_prohibitions)
        if project_prohibitions is not None
        else catalog_service.prohibitions
    )
    stamp = composed_at or now_ts()

    selection = catalog_service.select(statement, required=required, limit=limit)
    if not selection.may_compose:
        reason = _escalation_reason(selection.blocked)
        justification = (
            f"no specialised role for task {statement!r}: {selection.justification}"
        )
        return TaskRoleComposition(
            outcome=TaskRoleOutcome.ESCALATED,
            task=statement,
            task_id=task_key(statement),
            selection=selection,
            blocked=selection.blocked,
            escalation=Escalation(reason=reason, justification=justification),
            entry=_journal_escalation(
                project_path,
                statement,
                author=author,
                justification=justification,
                ts=stamp,
                required=required,
                blocked=selection.blocked,
            ),
            justification=justification,
        )

    signature = competence_signature(selection.selected)
    roles = load_composed_roles(project_path, project_prohibitions=prohibitions)

    reused = find_role_by_competence(roles, signature, task=statement)
    if reused is not None:
        return _reuse(
            project_path,
            reused,
            task=statement,
            signature=signature,
            selection=selection,
            author=author,
            ts=stamp,
            justification=(
                f"role {reused.name!r} already holds the competence "
                f"[{signature or 'none'}] this task requires: reused instead of "
                "composing a second record"
            ),
        )

    tree = AgentsTree.from_roles(declared=declared or {}, composed=roles)
    vector = SkillVector(skills=selection.selected)
    covering = find_covering_role(tree, vector, task=statement)
    if covering is not None and covering.origin is RoleOrigin.COMPOSED:
        # The signature did not match exactly — this role was composed for a
        # wider competence than the task needs — but it is still a role a
        # manager composed, so the task goes back to it rather than to a
        # duplicate of it, and the reuse is on record like every other one.
        composed_role = roles.get(covering.name)
        if composed_role is not None:
            return _reuse(
                project_path,
                composed_role,
                task=statement,
                signature=signature,
                selection=selection,
                author=author,
                ts=stamp,
                justification=(
                    f"composed role {covering.name!r} covers "
                    f"[{', '.join(vector.skills)}] this task requires: reused "
                    "instead of composing a second record"
                ),
            )
    if covering is not None:
        return TaskRoleComposition(
            outcome=TaskRoleOutcome.COVERED,
            task=statement,
            task_id=task_key(statement),
            signature=signature,
            role_name=covering.name,
            role=roles.get(covering.name),
            selection=selection,
            justification=(
                f"{covering.origin} role {covering.name!r} is active and covers "
                f"[{', '.join(vector.skills)}]: no specialised role is needed"
            ),
        )

    composition = compose_role(
        vector,
        catalog_service.catalog,
        name=_role_name(signature, tree),
        purpose=derive_purpose(statement),
        project_prohibitions=prohibitions,
        llm=llm,
        memory=memory,
        delegation=delegation,
        provenance=RoleProvenance(
            composed_by=author.role.value, task=statement, composed_at=stamp
        ),
    )
    if composition.role is None:
        # The catalog gate refused a competence the selection had passed — a
        # skill marked between the two reads. No role is created either way;
        # the escalation itself is journalled, like the one above.
        justification = (
            f"no specialised role for task {statement!r}: {composition.justification}"
        )
        return TaskRoleComposition(
            outcome=TaskRoleOutcome.ESCALATED,
            task=statement,
            task_id=task_key(statement),
            signature=signature,
            selection=selection,
            blocked=composition.blocked,
            escalation=Escalation(
                reason=_escalation_reason(composition.blocked),
                justification=justification,
            ),
            entry=_journal_escalation(
                project_path,
                statement,
                author=author,
                justification=justification,
                ts=stamp,
                required=required,
                blocked=composition.blocked,
            ),
            justification=justification,
        )

    justification = (
        f"composed for task {statement!r}: no active role holds "
        f"[{signature or 'none'}]; {composition.justification}"
    )
    # The journal first, so the record can point at the line that justifies it.
    entry = append_entry(
        project_path,
        entry_for_role(
            composition.role,
            action=ComposedAction.CREATED,
            author=author,
            justification=justification,
            ts=stamp,
            task=statement,
            # The rationale as structure, not only as prose: the role exists
            # because no active role covered the competence the task requires,
            # which is COM-080's coverage gap seen from one task; the skills
            # the task required are what the decision had to cover; and the
            # role was composed from nothing, so the diff is everything it
            # holds.
            trigger=ComposedTrigger.COVERAGE_GAP,
            required_skills=vector.skills,
            previous_skills=(),
        ),
    )
    role = composition.role.model_copy(
        update={"journal": RoleJournalRef(seq=entry.seq)}
    )
    # The Project Manager is an agent: the save carries no SOUL description,
    # and one slipped into a composed record is refused there (ENT-007).
    save_composed_roles(project_path, [role], author=Author.AGENT)

    # COM-109: the new point is measured against the space it has just entered.
    # A role closer than the merge threshold is not a second role but the same
    # point, so the two become one holding the union of their skills, the
    # references to the collapsed record are redirected, and the task goes to
    # the surviving role rather than to a duplicate of it. A point with nothing
    # within the threshold — the usual case — is left exactly as it was stored.
    merge = deduplicate_role(project_path, role.name, decided_by=author)
    if merge.performed and merge.role is not None:
        role = merge.role
        justification = f"{justification}; {merge.reason}"

    return TaskRoleComposition(
        outcome=TaskRoleOutcome.COMPOSED,
        task=statement,
        task_id=task_key(statement),
        signature=signature,
        role_name=role.name,
        role=role,
        selection=selection,
        entry=entry,
        merge=merge,
        justification=justification,
    )


def _pending_subtask(cycle: DelegationCycle, subtask_id: str | None) -> Subtask:
    """The subtask the handover is about — the first pending one, or the named one."""
    pending = cycle.pending
    chosen = (
        next((item for item in pending if item.id == subtask_id), None)
        if subtask_id is not None
        else (pending[0] if pending else None)
    )
    if chosen is None:
        named = f"subtask {subtask_id!r}" if subtask_id else "a subtask"
        raise ValueError(
            f"cycle over goal {cycle.goal!r} has no {named} pending to delegate"
        )
    return chosen


@implements("COM-081", "COM-082")
def delegate_to_task_role(
    cycle: DelegationCycle,
    project_path: str | Path,
    *,
    task: str = "",
    subtask_id: str | None = None,
    materials: tuple[str, ...] = (),
    **options: Any,
) -> tuple[DelegationCycle, TaskRoleComposition]:
    """Staff the pending subtask and hand it over — COM-081's «delegates it to it».

    The other half of the requirement: the role :func:`compose_role_for_task`
    produced is the one the cycle's ``select`` step records and the ``delegate``
    step hands the subtask to, so a role composed for a task is never composed
    without the task going to it. The selection note says which of
    :class:`TaskRoleOutcome`'s paths staffed it, so the journalled transition
    tells a reused role from one composed on the spot.

    A task whose competence the catalog cannot supply takes the cycle to the
    owner instead, under the reason the composition escalated with; nothing was
    written, so the escalation is the whole of what happened.

    ``task`` defaults to the subtask's goal, which is what the composed role's
    provenance is keyed by. Every other keyword goes on to
    :func:`compose_role_for_task`.

    A handover that happened is stamped on the role it went to
    (:func:`~src.delegation.role_curator.record_delegation`), which is what
    COM-082's curator measures disuse against — a role receiving work never
    reads as unused. The stamp is written after the cycle moved and never
    instead of it: a role that could not be stamped is logged and keeps the
    subtask it was just handed, since failing a delivered handover over its
    bookkeeping would be the worse of the two outcomes.



    """
    subtask = _pending_subtask(cycle, subtask_id)
    composition = compose_role_for_task(project_path, task or subtask.goal, **options)
    if not composition.assigned:
        escalation = composition.escalation
        reason = escalation.reason if escalation is not None else _NO_SKILL_REASON
        return (
            escalate(
                cycle, reason, f"subtask {subtask.id}: {composition.justification}"
            ),
            composition,
        )

    chosen = select(
        cycle,
        composition.role_name,
        subtask_id=subtask.id,
        note=f"{composition.outcome}: {composition.justification}",
    )
    handed = delegate(chosen, materials=materials)
    try:
        record_delegation(project_path, composition.role_name)
    except Exception:
        logger.warning(
            "Subtask %s went to composed role %r, but the delegation stamp could "
            "not be written; the curator will measure the role's disuse from its "
            "previous activity.",
            subtask.id,
            composition.role_name,
            exc_info=True,
        )
    return handed, composition
