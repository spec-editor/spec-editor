"""COM-111's second clause: the skill a confirmed trial run leaves on the role.

The ladder half of COM-111 is already elsewhere: a newly picked skill is tried
out as an ordinary attempt of the escalation ladder, which spends the attempt
budget and is written into the task's attempt history like every other
(:meth:`model_router.ladder.LadderExecutor.next_slot`,
:meth:`delivery.run_budget.RunBudgetGate.before_run`). What that half hands
back is a name and nothing more —
:attr:`~model_router.ladder.LadderOutcome.confirmed_skill`, the skill of the
attempt that was confirmed — and this module is what makes it a fact about the
role: :func:`pin_trial_skill` writes the skill into the role's stored vector so
the role keeps it, which is the adaptive memory of roles COM-111 asks for.

The condition is the whole point, so it is stated as the shape of the call
rather than left to a caller's discipline. The confirmation is a separate
argument from the skill, and an unconfirmed trial is refused *before the store
is read*: nothing is loaded, nothing is journalled and nothing is written, so
"on failure the role vector stays unchanged" is a property of the code path
and not of a comparison the caller is trusted to make. The climb then goes on
from the next slot the ladder grants — this module neither knows nor decides
that, because a skill that did not prove itself simply leaves no trace here.

Three guarantees on the write, in the order they matter:

* **Atomic.** The record is rewritten through
  :func:`~src.delegation.role_store.save_composed_roles`, whose whole-document
  :func:`~src.delegation.role_store.write_atomic` leaves either the previous
  file or the new one. A pin interrupted mid-write is a role without the
  skill, never a half-written ``agents.composed.yaml``.
* **Idempotent.** A role that already holds the skill is the post-condition
  the call wants, so the second pin of the same skill writes nothing at all
  and journals nothing: it comes back with :attr:`SkillPinning.already_held`
  and the record as it stands. A trial re-reported — by a retried queue entry,
  by an engine restarted mid-task — therefore cannot attach the skill twice or
  fill the journal with decisions nobody took.
* **Rolled back.** The ``team/composed`` line is appended *before* the record
  is stored, the ordering every other writer of that file uses
  (:mod:`src.delegation.role_switch`, :mod:`src.delegation.role_merge`), and
  that ordering is the rollback: a journal that refuses the line
  (:class:`~src.delegation.composed_journal.ComposedJournalError`) raises with
  the composed file untouched, so the skill is never pinned unrecorded. The
  record is computed in full before either write, so a refused record — a
  role whose name is unknown, a skill without a name — also fails with nothing
  written.

The pinned skill grants only what the catalog entry it was taken from grants:
``catalog`` is read for the entry's tools, and a skill the catalog does not
hold — one an external search found, one written for the task — is attached by
name alone and therefore widens the role's rights by nothing
(:attr:`~src.delegation.role_spec.RoleSpec.permissions` is derived from the
attached skills' tools). Approving such a skill into the catalog is COM-052's
path (:mod:`src.delegation.gap_closure`) and stays there.

A pin that happened is also emitted as ``skill_pinned_to_role``
(:mod:`delivery.skill_telemetry`), the third of COM-111's four lifecycle
events — written from here, after the record was stored, so the counter of
roles that gained a skill cannot drift from the records that did.

The stored point is emptied rather than recomputed, exactly as a merge empties
it: a role whose skills just changed stands somewhere else in the SOUL × skills
space, and COM-107 rebuilds the vector from the record
(:func:`~src.delegation.role_index.recompute_role_vector`) instead of believing
a copy this module would have to guess an embedding for.



"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.delegation.composed_journal import (
    ComposedAction,
    DecisionAuthor,
    ManagerRole,
    append_entry,
    entry_for_role,
)
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    RoleSpec,
    SkillCatalog,
    StoredRoleVector,
    normalise_skill,
)
from src.delegation.role_store import (
    load_composed_roles,
    resolve_role_name,
    save_composed_roles,
)
from src.delegation.role_switch import UnknownComposedRoleError
from src.extensions.registry import get_extension
from src.task_data.task_record import SkillSource
from src.tracing import implements, implements_module

implements_module("COM-111", "MOD-013")


__all__ = [
    "TRIAL_DECISION",
    "SkillPinning",
    "pin_trial_skill",
]

logger = logging.getLogger(__name__)

#: Who a pin is recorded under: the trial ran on one task, and the manager that
#: composes a role for one task is COM-082's Project Manager.
TRIAL_DECISION = DecisionAuthor(role=ManagerRole.PROJECT_MANAGER, name="skill-trial")


@implements("COM-111")
class SkillPinning(BaseModel):
    """What one trial run left on the role — the skill, or deliberately nothing.

    :attr:`pinned` answers the only question a caller has: whether the skill is
    in the role's vector now. It is true for a pin this call made *and* for a
    skill the role already held, because both leave the role holding it;
    :attr:`already_held` is what tells the two apart, and it is also what says
    that this call wrote nothing.

    :attr:`record` is the role as it now stands, and ``None`` only when the
    store was never read — an unconfirmed trial, or an attempt that tried no
    newly picked skill at all.


    """

    model_config = ConfigDict(frozen=True)

    #: The role the trial ran as, canonical; the surviving name when the role
    #: it was started under has since been merged into another point.
    role: str
    #: The skill that was tried, canonical; empty when none was.
    skill: str = ""
    #: Where that skill was picked from.
    source: SkillSource | None = None
    #: Whether the role's vector holds the skill now.
    pinned: bool
    #: The role was already carrying it, so this call wrote nothing.
    already_held: bool = False
    #: The record as it stands after the call, when the store was read.
    record: RoleSpec | None = None
    #: The role's skill vector after the call, in attachment order.
    skills: tuple[str, ...] = ()
    #: Why it came out this way, in one line a caller can log or journal.
    reason: str


@implements("COM-111")
def pin_trial_skill(
    project_path: str | Path,
    role_name: str,
    skill: Any | None,  # the budget router's ``PickedSkill``
    *,
    confirmed: bool,
    catalog: SkillCatalog | None = None,
    author: Author = Author.AGENT,
    decided_by: DecisionAuthor = TRIAL_DECISION,
    justification: str = "",
    decided_at: str = "",
    task_id: str = "",
    attempt_no: int = 0,
    budget_left: float | None = None,
) -> SkillPinning:
    """Keep ``skill`` on ``role_name`` if its trial run was confirmed, else nothing.

    Args:
        project_path: the project whose ``agents.composed.yaml`` holds the role.
        role_name: the role the trial ran as. A name that was merged away
            resolves through its tombstone
            (:func:`~src.delegation.role_store.resolve_role_name`), so the skill
            lands on the surviving point rather than on a record nothing
            selects.
        skill: the newly picked skill the attempt was granted
            (:attr:`model_router.ladder.AttemptSlot.skill`), or ``None`` for
            an attempt that picked none.
        confirmed: whether *that attempt* produced a confirmed result. Passing
            the confirmation separately is deliberate: the unconfirmed case
            returns before the store is read.
        catalog: the skills catalog, read only for the tools of the entry being
            pinned. A skill it does not hold is attached by name alone.
        author: on whose behalf the record is written; the default is the agent
            side, which the SOUL rule allows here because no ``identity`` moves.
        decided_by: who the ``team/composed`` line is recorded under.
        justification: why, for the journal; the default names the trial.
        decided_at: the moment, for a caller (or a test) that knows it.
        task_id: the task whose trial run proved the skill, for the
            ``skill_pinned_to_role`` telemetry
            (:mod:`delivery.skill_telemetry`); the pin is recorded
            without it when the caller does not know it.
        attempt_no: that trial's task-wide attempt number, for the same event.
        budget_left: what was left of the task's budget, for the same event.

    Returns:
        The :class:`SkillPinning` — whether the role holds the skill now, the
        record as it stands and the reason, which is the same value whether the
        skill was pinned, was already held, or was never a candidate.

    Raises:
        UnknownComposedRoleError: the project holds no such composed role.
            Nothing is written: a pin aimed at nothing must not create a record.
        ValueError: ``skill`` carries no usable name.
        ComposedJournalError: the decision could not be recorded — and then the
            composed file is untouched and the skill is not pinned.


    """
    role = normalise_skill(role_name)
    if skill is None:
        return SkillPinning(
            role=role,
            pinned=False,
            reason=(
                f"the attempt of role {role!r} tried no newly picked skill; its "
                f"vector is left as it was"
            ),
        )

    picked = normalise_skill(skill.name)
    if not picked:
        raise ValueError(
            f"the skill tried out by role {role!r} has no name, so there is "
            f"nothing to pin to it and nothing to record"
        )

    if not confirmed:
        # The store is not read at all: an unpinned skill is the absence of a
        # write, not a write that puts the record back the way it was.
        return SkillPinning(
            role=role,
            skill=picked,
            source=skill.source,
            pinned=False,
            reason=(
                f"the trial run of {picked!r} ({skill.source.value}) by role "
                f"{role!r} was not confirmed: the skill is not pinned, the role's "
                f"vector is unchanged and the ladder continues with its next rung"
            ),
        )

    roles = load_composed_roles(project_path)
    if role not in roles:
        raise UnknownComposedRoleError(
            f"{project_path} holds no composed role {role!r}; "
            f"known roles: {', '.join(sorted(roles)) or 'none'}"
        )
    role = resolve_role_name(roles, role)
    stored = roles[role]

    if picked in stored.skill_names:
        return SkillPinning(
            role=role,
            skill=picked,
            source=skill.source,
            pinned=True,
            already_held=True,
            record=stored,
            skills=stored.skill_names,
            reason=(
                f"role {role!r} already holds {picked!r}: the confirmed trial run "
                f"changes nothing, so neither the record nor the journal is written"
            ),
        )

    entry = catalog.get(picked) if catalog is not None else None
    attached = (
        AttachedSkill.from_catalog(entry)
        if entry is not None
        else AttachedSkill(name=picked)
    )
    updated = stored.model_copy(
        update={
            "skills": (*stored.skills, attached),
            # The point moved; COM-107 recomputes it from the record.
            "vector": StoredRoleVector(),
        }
    )

    append_entry(
        project_path,
        entry_for_role(
            updated,
            action=ComposedAction.UPDATED,
            author=decided_by,
            justification=(
                justification.strip() or _default_justification(role, picked, skill)
            ),
            ts=decided_at,
            previous_skills=stored.skill_names,
        ),
    )
    save_composed_roles(project_path, [updated], author=author)

    reason = (
        f"the trial run of {picked!r} ({skill.source.value}) by role {role!r} was "
        f"confirmed: the skill is pinned and stays in the role's vector "
        f"[{', '.join(updated.skill_names)}]"
    )
    logger.info("%s.", reason)
    # COM-111's third moment, emitted where the record actually changed: an
    # unconfirmed trial returns above without writing anything, and a role
    # that already held the skill returns above too, so the event counts
    # roles gaining skills rather than pins attempted.
    get_extension("delivery").record_skill_pinned(
        role_id=role,
        skill_id=picked,
        source=skill.source.value,
        task_id=task_id,
        attempt_no=attempt_no,
        budget_left=budget_left,
        skills=updated.skill_names,
        project_path=project_path,
    )
    return SkillPinning(
        role=role,
        skill=picked,
        source=skill.source,
        pinned=True,
        record=updated,
        skills=updated.skill_names,
        reason=reason,
    )


@implements("COM-111")
def _default_justification(role: str, skill: str, picked: Any) -> str:
    """Why the role gained a skill, for the record that outlives the task."""
    return (
        f"pinned {skill!r} to {role!r}: the skill was picked from "
        f"{picked.source.value} and its trial run — an ordinary attempt of the "
        f"escalation ladder, which spent an attempt of the task's budget and is "
        f"in the task's attempt history — produced a confirmed result, so the "
        f"role keeps it"
    )
