"""The ``delegate`` cycle as a state machine: the only door between its steps.

The skill is one automatic loop — decompose → select → delegate → accept →
escalate — and this module is that loop's domain core. :data:`ALLOWED_STEP_TRANSITIONS`
is the whole machine and :func:`decompose`, :func:`select`, :func:`delegate`,
:func:`accept` and :func:`escalate` are its only doors; each returns a new
:class:`DelegationCycle` and appends exactly one :class:`CycleTransition`, so
the requirement's «all cycle transitions are journalled» has one record per move
whatever writes them out.

Two edges carry the behaviour the requirement is about:

``accept`` → ``delegate``
    A result that left readiness criteria unmet is not accepted and not
    escalated either: the subtask goes back to the same role as a new attempt
    with a «rework: …» brief naming exactly the unmet criteria.

``accept``/``select``/``delegate``/``decompose`` → ``escalate``
    The three reasons of :class:`EscalationReason`. A repeated failure —
    acceptance failing again once :attr:`DelegationCycle.rework_limit`
    reworks are spent — escalates by itself inside :func:`accept`; a
    permission conflict or an inherited prohibition escalates through
    :func:`escalate` from whichever step found it, ``decompose`` included,
    since a requirement whose competences are prohibited outright leaves the
    ``select`` step with no role to select and none to compose.

Nothing here waits for the owner. There is no confirm step, no pending state
and no approval flag: the cycle runs to ``accepted`` on its own, and the owner
is reached only by ``escalate``, always with a justification. Nothing here
creates or edits a role either — ``select`` records the role it chose and
leaves composing one to the child components of MOD-015.

Pure: no clock, no queue, no provider, no IO.


"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, model_validator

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
from src.tracing import implements, implements_module

implements_module("MOD-015")


__all__ = [
    "ALLOWED_STEP_TRANSITIONS",
    "DEFAULT_REWORK_LIMIT",
    "DELEGATION_TRANSITION_KIND",
    "DelegationCycle",
    "DelegationTransitionError",
    "accept",
    "can_advance",
    "decompose",
    "delegate",
    "escalate",
    "rework_brief",
    "select",
]

#: The journal kind one :class:`CycleTransition` is written as.
DELEGATION_TRANSITION_KIND = "delegation/transition"

#: How many reworks one subtask gets before a failed acceptance counts as the
#: requirement's «repeated failure». One: the first failure returns the
#: subtask to the role, the next one escalates.
DEFAULT_REWORK_LIMIT = 1

#: The cycle's state machine: for every step, the steps that may follow it.
#:
#: ``decompose`` runs once and leads into ``select`` — no step may be skipped
#: and none may run out of order — or straight to ``escalate``, for the one
#: case that has no role to select: the search of
#: :func:`src.delegation.role_selection.select_step` finding the requirement
#: prohibited, so that no existing role covers it and none may be composed
#: for it either. ``accept`` has three ways out: back to ``delegate`` for a
#: rework, on to ``select`` for the next subtask of the decomposition, or to
#: ``escalate``. ``escalate`` is terminal: the owner holds the cycle, and a new
#: cycle is what continues the work.
#:
#:
ALLOWED_STEP_TRANSITIONS: dict[DelegationStep, frozenset[DelegationStep]] = {
    DelegationStep.DECOMPOSE: frozenset(
        {DelegationStep.SELECT, DelegationStep.ESCALATE}
    ),
    DelegationStep.SELECT: frozenset(
        {DelegationStep.DELEGATE, DelegationStep.ESCALATE}
    ),
    DelegationStep.DELEGATE: frozenset(
        {DelegationStep.ACCEPT, DelegationStep.ESCALATE}
    ),
    DelegationStep.ACCEPT: frozenset(
        {DelegationStep.DELEGATE, DelegationStep.SELECT, DelegationStep.ESCALATE}
    ),
    DelegationStep.ESCALATE: frozenset(),
}


class DelegationTransitionError(RuntimeError):
    """A step was asked for that the machine does not allow from where it is."""


@implements("MOD-015")
def can_advance(current: DelegationStep, target: DelegationStep) -> bool:
    """Whether a cycle on ``current`` may move to ``target``.

    Only :data:`ALLOWED_STEP_TRANSITIONS` decides. Staying on the same step is
    not a move and is not allowed either — every call of a step function is a
    transition that gets recorded.


    """
    return target in ALLOWED_STEP_TRANSITIONS[current]


@implements("MOD-015")
def rework_brief(result: AcceptanceResult) -> str:
    """The brief of a return for rework: «rework: 1) … 2) …».

    Numbered in the result's order, so the next attempt is asked for exactly
    the criteria that stayed unmet and for nothing else.


    """
    from src.extensions.registry import get_extension

    # The delivery plugin owns the prefix (partial_verdict); the same text
    # stands in when it is not installed.
    brief_prefix = get_extension("delivery").rework_brief_prefix() or "rework: "

    listed = "; ".join(
        f"{number}) {criterion}"
        for number, criterion in enumerate(result.unmet_criteria, start=1)
    )
    return f"{brief_prefix}{listed}"


@implements("MOD-015")
class DelegationCycle(BaseModel):
    """One run of the cycle over one goal, as the manager holds it.

    Immutable: every step function returns the next state. The state is the
    goal, the decomposition, which subtasks are accepted, the handover in
    flight, every transition made so far and — once there is one — the
    escalation the cycle ended on.


    """

    model_config = ConfigDict(frozen=True)

    #: The goal or task the cycle was started from.
    goal: str
    step: DelegationStep
    outcome: DelegationOutcome = DelegationOutcome.IN_PROGRESS
    #: The decomposition, in the order it was written.
    subtasks: tuple[Subtask, ...]
    #: Ids of the subtasks accepted against their readiness criteria.
    accepted: tuple[str, ...] = ()
    #: The subtask in flight, with its role, context and attempt number.
    current: DelegationContext | None = None
    #: One record per move, oldest first — what gets journalled.
    transitions: tuple[CycleTransition, ...] = ()
    escalation: Escalation | None = None
    rework_limit: int = DEFAULT_REWORK_LIMIT

    @model_validator(mode="after")
    def _consistent(self) -> DelegationCycle:
        if not self.subtasks:
            raise ValueError("a cycle needs a decomposition of at least one subtask")
        ids = [subtask.id for subtask in self.subtasks]
        if len(set(ids)) != len(ids):
            raise ValueError("subtask ids must be unique within one decomposition")
        if self.rework_limit < 0:
            raise ValueError("the rework limit cannot be negative")
        escalated = self.outcome is DelegationOutcome.ESCALATED
        if escalated != (self.escalation is not None):
            raise ValueError("an escalated cycle carries its escalation, and only it")
        if escalated and self.step is not DelegationStep.ESCALATE:
            raise ValueError("an escalated cycle stands on the escalate step")
        return self

    @property
    def pending(self) -> tuple[Subtask, ...]:
        """The subtasks not yet accepted, in decomposition order."""
        return tuple(
            subtask for subtask in self.subtasks if subtask.id not in self.accepted
        )

    @property
    def finished(self) -> bool:
        """Whether the cycle is over — accepted whole, or with the owner."""
        return self.outcome is not DelegationOutcome.IN_PROGRESS

    def _advance(
        self,
        target: DelegationStep,
        reason: str,
        *,
        subtask_id: str = "",
        role: str = "",
        **updates: object,
    ) -> DelegationCycle:
        """Move to ``target``, recording the transition. The only mutator."""
        if self.finished:
            raise DelegationTransitionError(
                f"cycle over goal {self.goal!r} is {self.outcome}: no step follows it"
            )
        if not can_advance(self.step, target):
            raise DelegationTransitionError(
                f"{self.step} → {target} is not a step of the delegate cycle"
            )
        transition = CycleTransition(
            from_step=self.step,
            to_step=target,
            reason=reason,
            subtask_id=subtask_id,
            role=role,
        )
        return self.model_copy(
            update={
                "step": target,
                "transitions": (*self.transitions, transition),
                **updates,
            }
        )


@implements("MOD-015")
def decompose(
    goal: str,
    subtasks: tuple[Subtask, ...],
    *,
    rework_limit: int = DEFAULT_REWORK_LIMIT,
) -> DelegationCycle:
    """Start a cycle: the goal split into subtasks with readiness criteria.

    The first step of the loop and the only way in. Every subtask carries its
    own criteria — :class:`Subtask` refuses one that does not — so the steps
    after this one always have something to hand over and something to check.


    """
    cycle = DelegationCycle(
        goal=goal,
        step=DelegationStep.DECOMPOSE,
        subtasks=subtasks,
        rework_limit=rework_limit,
    )
    start = CycleTransition(
        from_step=None,
        to_step=DelegationStep.DECOMPOSE,
        reason=(
            f"goal split into {len(cycle.subtasks)} subtask(s) with readiness criteria"
        ),
    )
    return cycle.model_copy(update={"transitions": (start,)})


@implements("MOD-015")
def select(
    cycle: DelegationCycle,
    role: str,
    *,
    subtask_id: str | None = None,
    note: str = "",
) -> DelegationCycle:
    """Choose the role the next pending subtask goes to.

    Without ``subtask_id`` the first pending subtask is taken, which is the
    decomposition's order. The role is recorded as chosen — whether it already
    stood in the Agents tree or was composed for this subtask is the composer's
    business, not the machine's.

    ``note`` is how the search that chose the role says so on the transition:
    :func:`src.delegation.role_selection.select_step` passes its justification
    through, so the journalled record names the reuse, the coverage or the
    composition the choice rests on and not only the role's name.


    """
    pending = cycle.pending
    if not pending:
        raise DelegationTransitionError(
            f"cycle over goal {cycle.goal!r} has no pending subtask to select for"
        )
    if subtask_id is None:
        subtask = pending[0]
    else:
        by_id = {item.id: item for item in pending}
        if subtask_id not in by_id:
            raise DelegationTransitionError(
                f"subtask {subtask_id!r} is not pending in this cycle"
            )
        subtask = by_id[subtask_id]
    context = DelegationContext(subtask=subtask, role=role)
    reason = f"role {context.role!r} selected for subtask {subtask.id}"
    if note.strip():
        reason = f"{reason}; {note.strip()}"
    return cycle._advance(
        DelegationStep.SELECT,
        reason,
        subtask_id=subtask.id,
        role=context.role,
        current=context,
    )


@implements("MOD-015")
def delegate(
    cycle: DelegationCycle,
    *,
    materials: tuple[str, ...] = (),
) -> DelegationCycle:
    """Hand the selected subtask over with its context and criteria.

    The first handover of a subtask; a rework is handed over by :func:`accept`
    itself, since returning the subtask to its role *is* the ``accept`` →
    ``delegate`` transition.


    """
    context = cycle.current
    if context is None:
        raise DelegationTransitionError("nothing was selected to delegate")
    if materials:
        context = context.model_copy(update={"materials": materials})
    criteria = len(context.acceptance_criteria)
    reason = (
        f"subtask {context.subtask.id} handed to {context.role!r} with "
        f"{criteria} acceptance criteria, attempt {context.attempt}"
    )
    if context.rework_brief:
        reason = f"{reason}; rework: {context.rework_brief}"
    return cycle._advance(
        DelegationStep.DELEGATE,
        reason,
        subtask_id=context.subtask.id,
        role=context.role,
        current=context,
    )


@implements("MOD-015")
def accept(cycle: DelegationCycle, result: AcceptanceResult) -> DelegationCycle:
    """Check the delivered result against the subtask's readiness criteria.

    Three ways out, and the machine picks between them rather than a caller:

    * every criterion met — the subtask is accepted; the cycle's outcome is
      ``accepted`` once the last pending subtask is;
    * criteria unmet with reworks left — ``accept`` → ``delegate``: the same
      role gets the subtask back with a «rework: …» brief;
    * criteria unmet with the reworks spent — ``accept`` → ``escalate`` on
      :attr:`~src.delegation.types.EscalationReason.REPEATED_FAILURE`.


    """
    context = cycle.current
    if context is None:
        raise DelegationTransitionError("no delegated subtask to accept")
    if result.subtask_id != context.subtask.id:
        raise DelegationTransitionError(
            f"result is for subtask {result.subtask_id!r}, "
            f"delegated was {context.subtask.id!r}"
        )
    unknown = set(result.unmet_criteria) - set(context.acceptance_criteria)
    if unknown:
        raise DelegationTransitionError(
            f"subtask {context.subtask.id}: unmet criteria not among its own: "
            f"{sorted(unknown)}"
        )

    if result.accepted:
        accepted = (*cycle.accepted, context.subtask.id)
        remaining = len(cycle.subtasks) - len(accepted)
        outcome = (
            DelegationOutcome.IN_PROGRESS if remaining else DelegationOutcome.ACCEPTED
        )
        return cycle._advance(
            DelegationStep.ACCEPT,
            f"subtask {context.subtask.id} accepted on all "
            f"{len(context.acceptance_criteria)} criteria, {remaining} left",
            subtask_id=context.subtask.id,
            role=context.role,
            accepted=accepted,
            outcome=outcome,
            current=None,
        )

    # The failed check is itself the accept step, and it is recorded as one
    # before anything follows it: both the rework and the escalation are
    # transitions *out of* accept, never out of delegate.
    checked = cycle._advance(
        DelegationStep.ACCEPT,
        f"subtask {context.subtask.id} not accepted on attempt {context.attempt}: "
        f"{len(result.unmet_criteria)} criteria unmet",
        subtask_id=context.subtask.id,
        role=context.role,
    )

    reworks_spent = context.attempt - 1
    if reworks_spent >= cycle.rework_limit:
        return escalate(
            checked,
            EscalationReason.REPEATED_FAILURE,
            f"subtask {context.subtask.id} failed acceptance {context.attempt} times "
            f"with role {context.role!r}; unmet: "
            f"{'; '.join(result.unmet_criteria)}",
        )

    brief = rework_brief(result)
    returned = context.model_copy(
        update={"attempt": context.attempt + 1, "rework_brief": brief}
    )
    return checked._advance(
        DelegationStep.DELEGATE,
        f"subtask {context.subtask.id} returned to {context.role!r} for rework "
        f"({len(result.unmet_criteria)} criteria unmet), attempt {returned.attempt}",
        subtask_id=context.subtask.id,
        role=context.role,
        current=returned,
    )


@implements("MOD-015")
def escalate(
    cycle: DelegationCycle,
    reason: EscalationReason,
    justification: str,
) -> DelegationCycle:
    """Hand the cycle to the owner, with the reason and its justification.

    The cycle's only owner-facing exit, and its terminal step. Reached from
    ``select`` (no role may hold the rights the subtask needs), ``delegate``
    (a prohibition covers it) or ``accept`` (the repeated failure above).


    """
    context = cycle.current
    escalation = Escalation(
        reason=reason,
        justification=justification,
        subtask_id=context.subtask.id if context else "",
        role=context.role if context else "",
        attempts=context.attempt if context else 0,
    )
    return cycle._advance(
        DelegationStep.ESCALATE,
        f"escalated to the owner: {reason} — {escalation.justification}",
        subtask_id=escalation.subtask_id,
        role=escalation.role,
        outcome=DelegationOutcome.ESCALATED,
        escalation=escalation,
    )
