"""Delegation: the ``delegate`` skill's domain core — MOD-015's cycle.

The skill both managers carry by default (Product Manager and Project Manager)
is one fully automatic loop, and this package is that loop as data plus pure
transitions: decompose → select → delegate → accept → escalate, in that order,
with no step skipped and no owner confirmation anywhere along it.

:mod:`src.delegation.types` holds the values — :class:`Subtask` (which refuses
to exist without explicit readiness criteria), :class:`DelegationContext` (the
handover: subtask, role, context, acceptance criteria, attempt),
:class:`AcceptanceResult` (acceptance as the absence of unmet criteria),
:class:`EscalationReason` / :class:`Escalation` (the three reasons and the
justification that must come with them) and :class:`CycleTransition`, the
record of one move.

:mod:`src.delegation.cycle` holds the machine.
:data:`~src.delegation.cycle.ALLOWED_STEP_TRANSITIONS` is all of it, and
:func:`~src.delegation.cycle.decompose`,
:func:`~src.delegation.cycle.select`,
:func:`~src.delegation.cycle.delegate`,
:func:`~src.delegation.cycle.accept` and
:func:`~src.delegation.cycle.escalate` are its only doors. Two edges are the
point: ``accept`` → ``delegate`` returns a subtask whose criteria were not met
to the same role with a «rework: …» brief, and ``accept``/``select``/
``delegate`` → ``escalate`` takes the cycle to the owner on a repeated
failure, a permission conflict or an inherited prohibition. Every door appends
exactly one :class:`~src.delegation.types.CycleTransition`, which is how «all
cycle transitions are journalled» is kept honest; the kind they are written as is
:data:`~src.delegation.cycle.DELEGATION_TRANSITION_KIND`.

Writing them is :mod:`src.delegation.cycle_journal`, the machine's only
journalled door: :class:`~src.delegation.cycle_journal.CycleJournal` runs the
five steps and puts one :class:`~src.delegation.cycle_journal.TransitionRecord`
on disk — step left and step entered, the role the subtask came from and the
one it went to, the subtask with its criteria, the acceptance result, the
escalation's reason and the moment — *before* the caller receives the state
the move produced, so a refused write is a move the cycle did not make. A
cycle stepped around it carries transitions the journal never wrote and is
refused at the next step
(:class:`~src.delegation.cycle_journal.UnjournalledTransitionError`);
:func:`~src.delegation.cycle_journal.unrecorded_transitions` is the same check
over a finished cycle.

Selecting a role only records the choice: nothing in the cycle creates or
edits one. How the choice is made is :mod:`src.delegation.role_selection` —
the ``select`` step's search over the Agents tree
(:class:`~src.delegation.role_selection.AgentsTree`, built from the registry),
which reuses a role already composed for the task, otherwise takes an existing
role that covers the required competences, and otherwise starts a composition
through the composer; it reads the tree and writes nothing.

The role side of MOD-015 lives beside it —
:mod:`src.delegation.role_spec` holds ENT-007's ``RoleSpec`` and the rules it
is kept under, :mod:`src.delegation.role_composer` composes one from a
required-skill set and decides whether the missing skills go onto the nearest
role or into a new one, :mod:`src.delegation.role_conflict` detects the other
half of that decision — the required skills clashing with the role's tools,
its prohibitions or the methodological position of its SOUL core —
:mod:`src.delegation.role_space` measures the distance
between two roles over the SOUL, model and skill axes and holds COM-109's
merge and independence thresholds,
:mod:`src.delegation.validator_assignment` acts on the independence half —
the verifier of a task is measured against its performer before it is
assigned, and a verifier that is too close, or that shares both deciding axes
with it, is refused with a code the API, the journal and the UI all carry,
:mod:`src.delegation.role_merge` acts on the merge half of them — the roles
closer than the threshold become one point holding the union of their skills,
the records they were become tombstones pointing at it, and the references the
registry holds move to it in the same atomic write,
:mod:`src.delegation.skill_pinning` is COM-111's other half — a newly picked
skill whose trial run (an ordinary attempt of the escalation ladder) came back
confirmed is written into the role's vector and stays there, and one whose
trial failed is not pinned at all, which is the adaptive memory of roles,
:mod:`src.delegation.performer_match` is the arithmetic the ``select`` step
chooses on (COM-107): the coverage of the required vector a role holds, its
distance from the requirement in the SOUL × skills space, and the rule those
two decide — of the roles above the configured coverage threshold, the nearest
is reused,
:mod:`src.delegation.role_index` builds the stored vector of a role — its
skills concatenated with the embedding of its SOUL core (COM-107) — rebuilds
it when either of them moves and indexes every role's vector for the search
for the nearest one,
:mod:`src.delegation.role_store` keeps the result in
``agents.composed.yaml``, :mod:`src.delegation.composed_journal` records in
``team/composed`` why each role was composed, switched off or archived,
:mod:`src.delegation.role_curator` is what archives the roles nothing
delegates to any more — the ``delegate`` step stamps the role it hands work
to, a periodic sweep archives whatever has been idle past the configured
threshold, and the owner takes a role back out of the archive (COM-082) —
and
:mod:`src.delegation.skill_catalog_service` is where the skills a role may be
built from come from at all — the catalog read off the project, the marks
(``dangerous``, quarantine, approval) kept over it in ``skills.security.yaml``,
the search that picks skills out of it by the task's own wording, and the
project prohibitions every composed role inherits.
Being new code with a single shape for every value, the package carries no
compatibility path of its own (REQ-010).


"""

from __future__ import annotations

from src.delegation.cycle import (
    ALLOWED_STEP_TRANSITIONS,
    DEFAULT_REWORK_LIMIT,
    DELEGATION_TRANSITION_KIND,
    DelegationCycle,
    DelegationTransitionError,
    accept,
    can_advance,
    decompose,
    delegate,
    escalate,
    rework_brief,
    select,
)
from src.delegation.cycle_journal import (
    CycleJournal,
    CycleJournalError,
    TransitionRecord,
    TransitionSink,
    UnjournalledTransitionError,
    journal_sink,
    records_for,
    unrecorded_transitions,
)
from src.delegation.performer_match import (
    DEFAULT_PERFORMER_MATCH_CONFIG,
    PerformerMatchConfig,
    PerformerMatchConfigError,
    PerformerSelection,
    RoleMatch,
    load_performer_match_config,
    measure_match,
    rank_matches,
    select_performer,
    skill_coverage,
)
from src.delegation.role_curator import (
    CuratorConfig,
    CuratorConfigError,
    IdleRole,
    RoleCurator,
    inactive_roles,
    load_curator_config,
    record_delegation,
    restore_role,
    sweep,
)
from src.delegation.role_index import (
    NearestRole,
    RoleIndex,
    RoleIndexError,
    SkillSpace,
    build_role_index,
    build_role_vector,
    is_role_vector_stale,
    recompute_role_vector,
    role_vector_fingerprint,
    stale_roles,
    vector_distance,
)
from src.delegation.role_merge import (
    RoleMergePlan,
    RoleMergeResult,
    deduplicate_role,
    merge_records,
    plan_merge,
)
from src.delegation.role_selection import (
    AgentsTree,
    RoleCandidate,
    RoleSelection,
    SelectionOutcome,
    find_covering_role,
    nearest_candidate,
    required_skills,
    select_role,
    select_step,
)
from src.delegation.role_space import (
    IndependenceCode,
    IndependenceVerdict,
    IndependenceViolation,
    RoleDistance,
    RoleSpaceConfig,
    check_validator_independence,
    distance,
    load_role_space_config,
    should_merge,
)
from src.delegation.types import (
    AcceptanceResult,
    CycleTransition,
    DelegationContext,
    DelegationOutcome,
    DelegationStep,
    Escalation,
    EscalationReason,
    Subtask,
)
from src.delegation.validator_assignment import (
    VALIDATOR_ASSIGNED_KIND,
    VALIDATOR_BLOCKED_KIND,
    ValidatorAssignment,
    assign_task_validator,
)
from src.tracing import implements_module

implements_module("MOD-015")


__all__ = [
    "ALLOWED_STEP_TRANSITIONS",
    "DEFAULT_PERFORMER_MATCH_CONFIG",
    "DEFAULT_REWORK_LIMIT",
    "DELEGATION_TRANSITION_KIND",
    "VALIDATOR_ASSIGNED_KIND",
    "VALIDATOR_BLOCKED_KIND",
    "AcceptanceResult",
    "AgentsTree",
    "CuratorConfig",
    "CuratorConfigError",
    "CycleJournal",
    "CycleJournalError",
    "CycleTransition",
    "DelegationContext",
    "DelegationCycle",
    "DelegationOutcome",
    "DelegationStep",
    "DelegationTransitionError",
    "Escalation",
    "EscalationReason",
    "IdleRole",
    "IndependenceCode",
    "IndependenceVerdict",
    "IndependenceViolation",
    "NearestRole",
    "PerformerMatchConfig",
    "PerformerMatchConfigError",
    "PerformerSelection",
    "RoleCandidate",
    "RoleCurator",
    "RoleDistance",
    "RoleIndex",
    "RoleIndexError",
    "RoleMatch",
    "RoleMergePlan",
    "RoleMergeResult",
    "RoleSelection",
    "RoleSpaceConfig",
    "SelectionOutcome",
    "SkillSpace",
    "Subtask",
    "TransitionRecord",
    "TransitionSink",
    "UnjournalledTransitionError",
    "ValidatorAssignment",
    "accept",
    "assign_task_validator",
    "build_role_index",
    "build_role_vector",
    "can_advance",
    "check_validator_independence",
    "decompose",
    "deduplicate_role",
    "delegate",
    "distance",
    "escalate",
    "find_covering_role",
    "inactive_roles",
    "is_role_vector_stale",
    "journal_sink",
    "load_curator_config",
    "load_performer_match_config",
    "load_role_space_config",
    "measure_match",
    "merge_records",
    "nearest_candidate",
    "plan_merge",
    "rank_matches",
    "record_delegation",
    "recompute_role_vector",
    "records_for",
    "required_skills",
    "restore_role",
    "rework_brief",
    "role_vector_fingerprint",
    "select",
    "select_performer",
    "select_role",
    "select_step",
    "should_merge",
    "skill_coverage",
    "stale_roles",
    "sweep",
    "unrecorded_transitions",
    "vector_distance",
]
