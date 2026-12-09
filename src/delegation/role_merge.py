"""Deduplication: two roles closer than the merge threshold become one point.

COM-109 states the rule in one sentence — «any two roles whose distance
is below the merge threshold are merged into one point; the merged role
inherits the union of skills, and references to the merged role are redirected» — and
:mod:`src.delegation.role_space` already answers the question in it:
:func:`~src.delegation.role_space.should_merge` says whether two points are one.
This module is what acting on that answer means for the registry of roles, and
that is three things rather than one:

the union
    :func:`merge_records` builds the surviving record. Its skills are the union
    of the group's skills (tools unioned per skill, so a skill attached twice
    keeps every tool either copy granted), and so are its prohibitions and its
    delegation targets; its memory is the widest of the group's, since a point
    that absorbed another role must be able to do what that role did. What it
    keeps of its own is everything a human wrote or a manager justified: the
    purpose, the SOUL description, the provenance, the owner, the switch. Its
    stored vector (COM-107) is emptied rather than carried over — the union
    moved the role, so the point is recomputed instead of believed.

the tombstone
    :func:`mark_merged` does *not* delete the records that were collapsed. Each
    keeps every field it had and gains
    :attr:`~src.delegation.role_spec.RoleSpec.merged_into`, which takes it out
    of ``select`` (:attr:`~src.delegation.role_spec.RoleSpec.selectable`) and
    leaves every reference ever stored against its name resolvable through
    :func:`~src.delegation.role_store.resolve_role_name`. That is what
    «references … are redirected» means for history that cannot be rewritten:
    the task assignments and the delegation transitions the engine has already
    journalled are append-only, and a role's adaptive memory is keyed by name,
    so the redirect has to live where the reader looks the name up.

the migration
    The references the registry itself holds *are* rewritten, and in the same
    write as the records: the ``may_delegate_to`` list of every stored role and
    the role each composed agent was instantiated from
    (:func:`~src.delegation.role_store.redirect_stored_references`, applied by
    :func:`~src.delegation.role_store.save_composed_roles` under its
    ``redirect`` argument). One :func:`os.replace` moves the merged record, the
    tombstones and every reference to them at once, so an interrupted merge
    leaves the file it found.

:func:`deduplicate_role` is the door, and it is what a manager calls right
after creating or updating a role: it takes the group the new point belongs to
(:func:`plan_merge` — the transitive closure of "closer than the threshold",
so a chain of near-duplicates collapses to one point and not to three), writes
the union, tombstones the rest, redirects the references and logs the result.

Idempotent, in the plain sense: a role that has nothing within the threshold is
a no-op — nothing is journalled, nothing is written, and the file is not even
rewritten — and running it again after a merge finds only the surviving point,
since neither a tombstone nor a role the owner took out of work is a point the
space deduplicates (:func:`~src.delegation.role_store.selectable_roles`).
Calling it with a name that has already been merged away resolves to the point
it became part of rather than raising.

Atomic, in the two ways the requirement needs. The journal comes first, as it
does on every other lifecycle decision (:mod:`src.delegation.role_switch`): a
``team/composed`` line that cannot be written raises before the composed file
is touched, so a merge nobody could record does not happen. The write that
follows is one atomic rewrite of the whole document, records and references
together.

Which threshold is in force is configuration, never a constant here: the
default is the project's own ``delegation.role_space`` section
(:func:`~src.delegation.role_space.load_role_space_config`).


"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from src.delegation.composed_journal import (
    ComposedAction,
    DecisionAuthor,
    ManagerRole,
    append_entry,
    entry_for_role,
)
from src.delegation.role_space import (
    RoleSpaceConfig,
    distance,
    load_role_space_config,
    role_point,
    should_merge,
)
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    RoleMemory,
    RoleSpec,
    StoredRoleVector,
    normalise_skill,
)
from src.delegation.role_store import (
    load_composed_roles,
    resolve_role_name,
    save_composed_roles,
    selectable_roles,
)
from src.delegation.role_switch import UnknownComposedRoleError
from src.tracing import implements, implements_module

implements_module("COM-109")


logger = logging.getLogger(__name__)

__all__ = [
    "MERGE_DECISION",
    "RoleMergePlan",
    "RoleMergeResult",
    "UnknownComposedRoleError",
    "choose_target",
    "deduplicate_role",
    "mark_merged",
    "merge_group",
    "merge_records",
    "plan_merge",
]

#: Who a merge is recorded under. Deduplication keeps the roster of composed
#: roles sparse, and the roster is the Product Manager's (COM-082).
MERGE_DECISION = DecisionAuthor(role=ManagerRole.PRODUCT_MANAGER, name="deduplication")

#: How much of the customer memory each setting gives, weakest first. The
#: merged role takes the widest of the group's: a point that absorbed a role
#: which could write the customer's memory can still write it.
_CUSTOMER_MEMORY_ORDER = ("none", "read", "write")

#: What a record with no ``composed_at`` sorts as when the surviving role is
#: chosen. Later than any ISO-8601 timestamp, so a record that does not say
#: when it was composed never displaces one that does.
_UNDATED = "~"


@implements("COM-109")
class RoleMergePlan(BaseModel):
    """The group of roles that are one point, and which of them survives.

    Computed before anything is written, so the decision can be inspected — or
    journalled — without performing it.


    """

    model_config = ConfigDict(frozen=True)

    #: The role the others are merged into.
    target: str
    #: The roles collapsed into it, in name order.
    duplicates: tuple[str, ...] = ()
    #: How far each duplicate was from the target when it was merged.
    distances: dict[str, float] = Field(default_factory=dict)
    #: The thresholds the group was measured under.
    config: RoleSpaceConfig

    @property
    def names(self) -> tuple[str, ...]:
        """Every role of the group, the surviving one first."""
        return (self.target, *self.duplicates)


@implements("COM-109")
class RoleMergeResult(BaseModel):
    """What one deduplication did — or why it did nothing.

    :attr:`performed` is false for the no-op: the role had nothing within the
    merge threshold, or its group had already been collapsed. Nothing is
    written in that case, and :attr:`target` is simply where the name resolves.


    """

    model_config = ConfigDict(frozen=True)

    performed: bool
    #: The surviving point — the role every reference now leads to.
    target: str
    #: The roles merged into it, in name order; empty on a no-op.
    merged: tuple[str, ...] = ()
    #: The skills the surviving role holds after the union, in its own order.
    skills: tuple[str, ...] = ()
    #: How far each merged role was from the target.
    distances: dict[str, float] = Field(default_factory=dict)
    #: The redirect the references were migrated under: merged name → target.
    redirects: dict[str, str] = Field(default_factory=dict)
    #: The stored roles whose ``may_delegate_to`` named a merged role and was
    #: rewritten with the merge.
    redirected_roles: tuple[str, ...] = ()
    #: The surviving record as it was stored; the loaded one on a no-op.
    role: RoleSpec | None = None
    #: One line saying what happened, the same one the merge logs.
    reason: str = ""


@implements("COM-109")
def merge_group(
    roles: Mapping[str, RoleSpec],
    subject: str,
    *,
    config: RoleSpaceConfig,
    soul_cores: Mapping[str, Sequence[float]] | None = None,
) -> tuple[str, ...]:
    """Every selectable role that is the same point as ``subject``, itself included.

    The closure of "closer than ``merge_threshold``" rather than a single
    sweep: a role within the threshold of the subject brings in the roles
    within the threshold of *it*, so a chain of near-duplicates ends as one
    point instead of leaving a second pair behind for the next call to find.

    Tombstones take no part — a merged record sits at the point it was merged
    into and is not a role of the space any more — and neither do names the
    store does not hold, which answer as a group of one. Nor does a role the
    owner switched off or the curator archived (WID-042, COM-082): the space
    deduplication keeps sparse is the space work is selected from, and a merge
    either way would undo the decision that took the role out of it — into the
    switched-off record, and the work would go to a role the owner stopped;
    out of it, and the owner's switch would be a tombstone pointing at an
    active role.

    Pure: the SOUL cores are the caller's, since embedding an identity belongs
    to whoever holds the embedder, and an absent core is an honest point on the
    two remaining axes.


    """
    cores = soul_cores or {}
    candidates = selectable_roles(roles)
    start = normalise_skill(subject)
    if start not in candidates:
        return (start,) if start in roles else ()

    points = {
        name: role_point(role, soul_core=tuple(cores.get(name, ())))
        for name, role in candidates.items()
    }

    group = {start}
    frontier = [start]
    while frontier:
        current = frontier.pop()
        for name, point in points.items():
            if name in group:
                continue
            if should_merge(points[current], point, config=config):
                group.add(name)
                frontier.append(name)
    return tuple(sorted(group))


@implements("COM-109")
def choose_target(roles: Mapping[str, RoleSpec], group: Sequence[str]) -> str:
    """Which role of ``group`` survives the merge: the one composed first.

    The oldest record is the one the most references were written against — a
    task assignment, a delegation, an agent instantiated from it — so merging
    into it is what leaves the fewest of them redirected. A record that does
    not say when it was composed sorts last, and equal dates are broken by
    name, so the same group always elects the same survivor.


    """
    return min(
        group,
        key=lambda name: (
            roles[name].provenance.composed_at or _UNDATED,
            name,
        ),
    )


@implements("COM-109")
def plan_merge(
    roles: Mapping[str, RoleSpec],
    subject: str,
    *,
    config: RoleSpaceConfig,
    soul_cores: Mapping[str, Sequence[float]] | None = None,
) -> RoleMergePlan | None:
    """The merge ``subject`` calls for, or ``None`` when it calls for none.

    ``None`` is the ordinary answer: a role that is a point of its own has
    nothing to merge with, and so has a role whose group has already been
    collapsed. A caller that gets it writes nothing.


    """
    group = merge_group(roles, subject, config=config, soul_cores=soul_cores)
    if len(group) < 2:
        return None

    cores = soul_cores or {}
    target = choose_target(roles, group)
    duplicates = tuple(name for name in group if name != target)
    target_point = role_point(roles[target], soul_core=tuple(cores.get(target, ())))
    distances = {
        name: distance(
            target_point,
            role_point(roles[name], soul_core=tuple(cores.get(name, ()))),
            config=config,
        ).total
        for name in duplicates
    }
    return RoleMergePlan(
        target=target,
        duplicates=duplicates,
        distances=distances,
        config=config,
    )


@implements("COM-109", "COM-107")
def merge_records(target: RoleSpec, duplicates: Sequence[RoleSpec]) -> RoleSpec:
    """The surviving record: ``target`` widened by everything it absorbed.

    The union COM-109 asks for is taken over the skills — per skill name, with
    the tools of every copy — and the fields that follow from them: the
    prohibitions (a union can only narrow the rights, never widen them, since
    a prohibition the absorbed role carried now applies to the merged one) and
    the delegation targets, less the merged roles themselves, which the point
    has become. The memory settings are widened to the group's widest and the
    delegation limits to the group's largest, because the work of both roles is
    now this one's.

    Everything that says what the role *is* stays the target's: its purpose,
    its SOUL description — merging is an agent's operation and the SOUL field
    is a human's — its provenance, its owner and the owner's switch.

    The stored vector is emptied: a point whose skills just changed is at a
    different place, and COM-107 recomputes it from the record rather than
    from a copy that would otherwise be believed.

    Pure, and idempotent in the only sense that matters here: merging a role
    with nothing gives that role back unchanged.



    """
    absorbed = tuple(duplicates)
    if not absorbed:
        return target

    merged_names = {role.name for role in absorbed}
    skills: dict[str, AttachedSkill] = {}
    for role in (target, *absorbed):
        for skill in role.skills:
            held = skills.get(skill.name)
            tools = skill.tools if held is None else (*held.tools, *skill.tools)
            skills[skill.name] = AttachedSkill(name=skill.name, tools=tools)

    prohibitions = tuple(
        item for role in (target, *absorbed) for item in role.prohibitions
    )
    delegates = tuple(
        name
        for role in (target, *absorbed)
        for name in role.delegation.may_delegate_to
        if normalise_skill(name) not in merged_names
        and normalise_skill(name) != target.name
    )

    return target.model_copy(
        update={
            "skills": tuple(skills.values()),
            "prohibitions": prohibitions,
            "delegation": target.delegation.model_copy(
                update={
                    "may_delegate_to": delegates,
                    "max_depth": max(
                        role.delegation.max_depth for role in (target, *absorbed)
                    ),
                    "max_children": max(
                        role.delegation.max_children for role in (target, *absorbed)
                    ),
                }
            ),
            "memory": _widest_memory(role.memory for role in (target, *absorbed)),
            "vector": StoredRoleVector(),
        }
    )


@implements("COM-109")
def _widest_memory(settings: Iterable[RoleMemory]) -> RoleMemory:
    """The widest memory configuration of a group of roles.

    Each flag is the union of the group's — a merged point remembers what
    either of the roles it is made of remembered — and the customer memory is
    the strongest access any of them held.


    """
    memories = list(settings)
    return RoleMemory(
        personal=any(memory.personal for memory in memories),
        episodic=any(memory.episodic for memory in memories),
        customer=max(
            (memory.customer for memory in memories),
            key=_CUSTOMER_MEMORY_ORDER.index,
        ),
    )


@implements("COM-109")
def mark_merged(role: RoleSpec, target: str) -> RoleSpec:
    """``role`` as a tombstone pointing at the point it became part of.

    Nothing is removed: the record keeps its skills, its purpose, its SOUL
    description and its provenance, so what the role was stays readable, and
    what it gains is the redirect every stored reference to it is resolved
    through.


    """
    return role.model_copy(update={"merged_into": normalise_skill(target)})


@implements("COM-109")
def deduplicate_role(
    project_path: str | Path,
    role_name: str,
    *,
    author: Author = Author.AGENT,
    config: RoleSpaceConfig | None = None,
    soul_cores: Mapping[str, Sequence[float]] | None = None,
    decided_by: DecisionAuthor = MERGE_DECISION,
    justification: str = "",
    decided_at: str = "",
) -> RoleMergeResult:
    """Collapse everything within the merge threshold of ``role_name`` into one.

    The call a manager makes straight after composing or updating a role: the
    store is read, the group the role belongs to is measured
    (:func:`plan_merge`), and if it holds more than the role itself the union
    is written, the rest of the group is tombstoned, and every reference the
    registry holds to a tombstoned name is redirected to the surviving role
    inside the same atomic write.

    A group of one changes nothing at all — no journal line, no rewrite of the
    file — and a name that has already been merged away resolves to the point
    it became part of, so the operation can be repeated safely; that is
    COM-109's idempotency. An unknown role raises
    :class:`~src.delegation.role_switch.UnknownComposedRoleError` without
    writing anything, since a merge aimed at nothing must not create a record.

    The merge is journalled before it is stored: one ``team/composed`` line per
    merged role (:attr:`~src.delegation.composed_journal.ComposedAction.MERGED`,
    naming the target and the distance the decision was taken on) and one for
    the surviving role
    (:attr:`~src.delegation.composed_journal.ComposedAction.UPDATED`, naming
    what it absorbed). A line that cannot be written raises before the composed
    file is touched, so a merge is either recorded and performed or neither.
    The result is logged as well, at ``INFO``: the group, the survivor and the
    references that moved.

    ``author`` is who the write is made on behalf of; the default is the agent
    that composed the role, which the SOUL rule of
    :func:`~src.delegation.role_store.save_composed_roles` allows here because
    no ``identity`` changes — the surviving role keeps its own.


    """
    roles = load_composed_roles(project_path)
    name = normalise_skill(role_name)
    if name not in roles:
        raise UnknownComposedRoleError(
            f"{project_path} holds no composed role {name!r}; "
            f"known roles: {', '.join(sorted(roles)) or 'none'}"
        )

    name = resolve_role_name(roles, name)
    thresholds = config or load_role_space_config(project_path)
    plan = plan_merge(roles, name, config=thresholds, soul_cores=soul_cores)
    if plan is None:
        return RoleMergeResult(
            performed=False,
            target=name,
            role=roles.get(name),
            reason=(
                f"role {name!r} has no other role within the merge threshold of "
                f"{thresholds.merge_threshold:.2f}: nothing was merged"
            ),
        )

    target = roles[plan.target]
    duplicates = [roles[dup] for dup in plan.duplicates]
    merged = merge_records(target, duplicates)
    tombstones = [mark_merged(role, plan.target) for role in duplicates]
    redirects = dict.fromkeys(plan.duplicates, plan.target)
    redirected_roles = tuple(
        stored.name
        for stored in roles.values()
        if stored.name not in redirects
        and set(map(normalise_skill, stored.delegation.may_delegate_to))
        & set(redirects)
    )

    reason = (
        f"merged {', '.join(repr(dup) for dup in plan.duplicates)} into "
        f"{plan.target!r}: every pair is closer than the merge threshold of "
        f"{thresholds.merge_threshold:.2f}"
    )
    given = justification.strip()
    for tombstone in tombstones:
        append_entry(
            project_path,
            entry_for_role(
                tombstone,
                action=ComposedAction.MERGED,
                author=decided_by,
                justification=(
                    given
                    or _merged_justification(
                        tombstone, plan, plan.distances[tombstone.name]
                    )
                ),
                ts=decided_at,
            ),
        )
    append_entry(
        project_path,
        entry_for_role(
            merged,
            action=ComposedAction.UPDATED,
            author=decided_by,
            justification=given or _target_justification(merged, plan),
            ts=decided_at,
        ),
    )

    save_composed_roles(
        project_path,
        [merged, *tombstones],
        author=author,
        redirect=redirects,
    )

    logger.info(
        "%s; the surviving role holds skills [%s] and %d reference(s) were "
        "redirected to it.",
        reason,
        ", ".join(merged.skill_names),
        len(redirected_roles),
    )

    return RoleMergeResult(
        performed=True,
        target=plan.target,
        merged=plan.duplicates,
        skills=merged.skill_names,
        distances=plan.distances,
        redirects=redirects,
        redirected_roles=redirected_roles,
        role=merged,
        reason=reason,
    )


@implements("COM-109")
def _merged_justification(role: RoleSpec, plan: RoleMergePlan, apart: float) -> str:
    """Why a role was collapsed, for the record that outlives the role."""
    return (
        f"merged into {plan.target!r}: the two roles sit {apart:.3f} apart in the "
        f"SOUL × model × skills space, under the merge threshold of "
        f"{plan.config.merge_threshold:.2f}, so they are one point; its skills "
        f"[{', '.join(role.skill_names) or 'none'}] are held by {plan.target!r} "
        f"from now on and every reference to {role.name!r} is redirected there"
    )


@implements("COM-109")
def _target_justification(role: RoleSpec, plan: RoleMergePlan) -> str:
    """Why the surviving role changed: what it absorbed, and what it now holds."""
    return (
        f"absorbed {', '.join(repr(dup) for dup in plan.duplicates)} by "
        f"deduplication: the roles were closer than the merge threshold of "
        f"{plan.config.merge_threshold:.2f}, so the point now holds the union of "
        f"their skills [{', '.join(role.skill_names) or 'none'}] and every "
        f"reference to them"
    )
