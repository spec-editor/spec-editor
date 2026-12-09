"""Every move of the ``delegate`` cycle, written down before it is handed back.

:mod:`src.delegation.cycle` is the machine and appends exactly one
:class:`~src.delegation.types.CycleTransition` per move; it writes nothing,
because it is pure. This module is the other half of «all cycle
transitions are journalled»: it drives that machine and puts one journal record under
:data:`~src.delegation.cycle.DELEGATION_TRANSITION_KIND` on disk *before* the
caller receives the state the move produced.

Two things make the «no transition without a record» part true rather than
merely intended:

:class:`CycleJournal` is the only door
    Its five methods — :meth:`~CycleJournal.decompose`,
    :meth:`~CycleJournal.select`, :meth:`~CycleJournal.delegate`,
    :meth:`~CycleJournal.accept` and :meth:`~CycleJournal.escalate` — call the
    machine's own step functions and then write every transition the call
    appended. A step may append two (``accept`` checks the result *and*
    returns the subtask for rework, or *and* escalates), and each gets its own
    record, since the requirement counts transitions and not calls.

A bypass is caught, not tolerated
    The journal remembers how many transitions of the cycle it has written. A
    state handed to it that carries more — one that went through
    :func:`src.delegation.cycle.select` directly, say — raises
    :class:`UnjournalledTransitionError` instead of quietly continuing from a
    move nobody recorded. :func:`unrecorded_transitions` is the same check as
    a pure function, for a caller (or a test) that wants to audit a finished
    cycle against what was written.

The record (:class:`TransitionRecord`) holds what the requirement names: the
step left and the step entered, the role the subtask came from and the role it
went to, the subtask with its readiness criteria, the acceptance result of the
attempt that was checked, the reason and justification of an escalation, and
the moment. The «from» role is read off the preceding transitions rather than
asked for: on ``accept`` → ``delegate`` it is the same role getting its
subtask back, on ``accept`` → ``select`` it is the role that finished the
previous subtask, and on the first ``select`` of a cycle it is empty — the
manager's own hand.

A write that fails fails the step: the sink raises, the caller never receives
the advanced cycle and the cycle stays where it was. That is the same order
:func:`src.delegation.role_switch.set_composed_role_state` keeps for
``team/composed`` — journal first, state after — and it is why a disabled
journal (:data:`SPEC_EDITOR_JOURNAL=0`) stops the cycle instead of running it
unrecorded. The file is append-only, so a step retried after a failed write
can leave a record of a move that was thrown away; a duplicate line is the
price of never losing one.

Composed roles are journalled elsewhere and on purpose: their creation,
change, switch-off and archiving are decisions about a *role* rather than
moves of a cycle, and :mod:`src.delegation.composed_journal` keeps them in
``team/composed`` beside ``agents.composed.yaml``, with
:func:`src.delegation.role_switch.set_composed_role_state` as the archiving
door and :func:`src.delegation.role_store.selectable_roles` the reason an
archived role never reaches ``select`` again.


"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.delegation.cycle import (
    DEFAULT_REWORK_LIMIT,
    DELEGATION_TRANSITION_KIND,
    DelegationCycle,
)
from src.delegation.cycle import accept as _accept
from src.delegation.cycle import decompose as _decompose
from src.delegation.cycle import delegate as _delegate
from src.delegation.cycle import escalate as _escalate
from src.delegation.cycle import select as _select
from src.delegation.types import (
    AcceptanceResult,
    CycleTransition,
    DelegationStep,
    EscalationReason,
    Subtask,
)
from src.journal.models import now_ts
from src.tracing import implements, implements_module

implements_module("MOD-015")


__all__ = [
    "DELEGATION_TRANSITION_KIND",
    "CycleJournal",
    "CycleJournalError",
    "TransitionRecord",
    "TransitionSink",
    "UnjournalledTransitionError",
    "journal_sink",
    "records_for",
    "unrecorded_transitions",
]

#: What a journal is written through: one call per transition, and a raise
#: rather than a silent miss — a sink that swallowed its errors would hand
#: back a cycle whose move left nothing behind.
TransitionSink = Callable[["TransitionRecord"], object]


@implements("MOD-015")
class CycleJournalError(RuntimeError):
    """A transition of the cycle could not be journalled."""


@implements("MOD-015")
class UnjournalledTransitionError(CycleJournalError):
    """A cycle was handed in carrying transitions the journal never wrote.

    Raised when the machine was stepped around the journal — the pure step
    functions called directly — and the result was then brought back here. The
    missing move cannot be written after the fact with any honesty about when
    it happened, so the next step is refused instead.


    """


@implements("MOD-015")
class TransitionRecord(BaseModel):
    """One move of the cycle, as the journal holds it.

    Frozen, like everything the cycle is made of: a record is written once and
    a later move is a later record.


    """

    model_config = ConfigDict(frozen=True)

    #: When the move was made, ISO-8601 UTC.
    ts: str = ""
    #: The goal the cycle runs over, so one cycle's records read together.
    goal: str = ""
    #: The step left behind; ``None`` on the move that starts a cycle.
    from_step: DelegationStep | None = None
    to_step: DelegationStep
    #: The role the subtask came from — empty when the manager itself moved.
    from_role: str = ""
    #: The role the subtask went to.
    to_role: str = ""
    subtask_id: str = ""
    subtask_goal: str = ""
    #: The subtask's readiness criteria — what the result is accepted against.
    criteria: tuple[str, ...] = ()
    #: Which attempt of the subtask this move concerns; 0 when none is in hand.
    attempt: int = 0
    #: The acceptance verdict, on the moves that checked one; ``None`` on the rest.
    accepted: bool | None = None
    #: The criteria the checked result left unmet, in subtask order.
    unmet_criteria: tuple[str, ...] = ()
    #: Why the cycle went to the owner, on the move that took it there.
    escalation_reason: EscalationReason | None = None
    escalation_justification: str = ""
    #: The rule that fired, in the machine's own words.
    reason: str

    @property
    def kind(self) -> str:
        """The journal kind this record is written under."""
        return DELEGATION_TRANSITION_KIND

    def to_payload(self) -> dict[str, Any]:
        """The record as the journal event's payload — plain JSON values."""
        return {
            "goal": self.goal,
            "from_step": None if self.from_step is None else self.from_step.value,
            "to_step": self.to_step.value,
            "from_role": self.from_role,
            "to_role": self.to_role,
            "subtask_id": self.subtask_id,
            "subtask_goal": self.subtask_goal,
            "criteria": list(self.criteria),
            "attempt": self.attempt,
            "accepted": self.accepted,
            "unmet_criteria": list(self.unmet_criteria),
            "escalation_reason": (
                None if self.escalation_reason is None else self.escalation_reason.value
            ),
            "escalation_justification": self.escalation_justification,
            "reason": self.reason,
        }


def _previous_role(transitions: tuple[CycleTransition, ...], index: int) -> str:
    """The role in play before transition ``index`` — the move's «from» role."""
    for earlier in reversed(transitions[:index]):
        if earlier.role:
            return earlier.role
    return ""


def _attempt_for(
    transition: CycleTransition,
    before: DelegationCycle | None,
    after: DelegationCycle,
) -> int:
    """Which attempt of the subtask the move concerns.

    Read off whichever state holds it: an acceptance check is about the
    attempt that was delegated (``before``), a handover and a selection are
    about the one now in flight (``after``), and an escalation carries its own
    count on :class:`~src.delegation.types.Escalation`.
    """
    if transition.to_step is DelegationStep.ESCALATE:
        return after.escalation.attempts if after.escalation else 0
    if transition.to_step is DelegationStep.ACCEPT:
        context = before.current if before else None
    else:
        context = after.current
    if context is not None and context.subtask.id == transition.subtask_id:
        return context.attempt
    return 0


def _subtask(after: DelegationCycle, subtask_id: str) -> Subtask | None:
    return next((item for item in after.subtasks if item.id == subtask_id), None)


@implements("MOD-015")
def records_for(
    before: DelegationCycle | None,
    after: DelegationCycle,
    *,
    result: AcceptanceResult | None = None,
    ts: str = "",
) -> tuple[TransitionRecord, ...]:
    """The records one step of the machine produced — one per transition.

    ``before`` is the state the step was called on (``None`` for
    :func:`~src.delegation.cycle.decompose`, which starts a cycle) and
    ``after`` is what it returned, so the transitions between them are exactly
    the moves that step made: one usually, two when ``accept`` both checked a
    result and acted on it. ``result`` is the acceptance verdict of that call,
    recorded on the ``accept`` move it belongs to and nowhere else.

    Pure — it reads the two states and writes nothing.


    """
    already = len(before.transitions) if before is not None else 0
    stamp = ts.strip() or now_ts()

    records: list[TransitionRecord] = []
    for index in range(already, len(after.transitions)):
        transition = after.transitions[index]
        subtask = _subtask(after, transition.subtask_id)
        checked = transition.to_step is DelegationStep.ACCEPT and result is not None
        escalation = (
            after.escalation if transition.to_step is DelegationStep.ESCALATE else None
        )
        records.append(
            TransitionRecord(
                ts=stamp,
                goal=after.goal,
                from_step=transition.from_step,
                to_step=transition.to_step,
                from_role=_previous_role(after.transitions, index),
                to_role=transition.role,
                subtask_id=transition.subtask_id,
                subtask_goal=subtask.goal if subtask else "",
                criteria=subtask.readiness_criteria if subtask else (),
                attempt=_attempt_for(transition, before, after),
                accepted=result.accepted if checked and result is not None else None,
                unmet_criteria=(
                    result.unmet_criteria if checked and result is not None else ()
                ),
                escalation_reason=escalation.reason if escalation else None,
                escalation_justification=(
                    escalation.justification if escalation else ""
                ),
                reason=transition.reason,
            )
        )
    return tuple(records)


@implements("MOD-015")
def unrecorded_transitions(
    cycle: DelegationCycle,
    records: tuple[TransitionRecord, ...],
) -> tuple[CycleTransition, ...]:
    """The cycle's moves that ``records`` does not account for, in order.

    The audit behind the requirement: a finished cycle whose answer here is
    empty went through the journal on every single move. Matching is by
    position and by what the move was — the step left, the step entered and
    the subtask — so a record written for a different move does not cover one
    that was never written at all.


    """
    missing: list[CycleTransition] = []
    for index, transition in enumerate(cycle.transitions):
        if index >= len(records):
            missing.append(transition)
            continue
        record = records[index]
        if (
            record.from_step != transition.from_step
            or record.to_step != transition.to_step
            or record.subtask_id != transition.subtask_id
        ):
            missing.append(transition)
    return tuple(missing)


@implements("MOD-015")
def journal_sink(
    project_path: str | Path,
    *,
    agent: str | None = None,
    run_id: str | None = None,
) -> TransitionSink:
    """A sink appending each record to the project's journal.

    Strict where :func:`src.journal.context.emit` is best-effort: a journal
    that cannot be resolved — the kill switch, an unwritable project — raises
    :class:`CycleJournalError` rather than returning ``None``, because a
    producer that may drop its events is exactly what «no transition without
    a record» rules out. The writer is resolved per record, so a journal
    switched off halfway through a cycle stops it at the next move.


    """

    def write(record: TransitionRecord) -> object:
        from src.journal import get_journal

        writer = get_journal(project_path)
        if writer is None:
            raise CycleJournalError(
                f"the delegate cycle over {record.goal!r} cannot journal its "
                f"{record.from_step or 'start'} → {record.to_step} move: no journal "
                f"is available for {project_path}; the step is refused rather than "
                "taken unrecorded"
            )
        return writer.append(
            DELEGATION_TRANSITION_KIND,
            record.to_payload(),
            agent=agent,
            run_id=run_id,
            ts=record.ts or None,
        )

    return write


@implements("MOD-015")
class CycleJournal:
    """The machine's five steps, each writing its moves before it answers.

    Holds one cycle at a time: :meth:`decompose` starts it and the other four
    advance it, every one of them writing what it moved. The state itself
    stays with the caller, as everywhere else in the cycle — this object keeps
    only the sink and the count of transitions it has written, which is what
    lets it tell a cycle it has journalled from one that was stepped behind
    its back.


    """

    def __init__(
        self,
        sink: TransitionSink,
        *,
        clock: Callable[[], str] = now_ts,
    ) -> None:
        """
        Args:
            sink: where each record goes — :func:`journal_sink` for a project.
            clock: what stamps a move; the default is the journal's own UTC
                clock and a test passes its own.
        """
        self._sink = sink
        self._clock = clock
        self._records: list[TransitionRecord] = []
        self._journalled = 0

    @property
    def records(self) -> tuple[TransitionRecord, ...]:
        """Every record written through this journal, oldest first."""
        return tuple(self._records)

    @implements("MOD-015")
    def decompose(
        self,
        goal: str,
        subtasks: tuple[Subtask, ...],
        *,
        rework_limit: int = DEFAULT_REWORK_LIMIT,
    ) -> DelegationCycle:
        """Start a cycle, recording the move that starts it."""
        if self._journalled:
            raise CycleJournalError(
                "this journal is already driving a cycle; a new cycle takes a new "
                "journal, so the two cannot be mistaken for one in the records"
            )
        return self._write(None, _decompose(goal, subtasks, rework_limit=rework_limit))

    @implements("MOD-015")
    def select(
        self,
        cycle: DelegationCycle,
        role: str,
        *,
        subtask_id: str | None = None,
        note: str = "",
    ) -> DelegationCycle:
        """Choose the role for the next pending subtask, recording the choice."""
        return self._write(
            cycle, _select(cycle, role, subtask_id=subtask_id, note=note)
        )

    @implements("MOD-015")
    def delegate(
        self,
        cycle: DelegationCycle,
        *,
        materials: tuple[str, ...] = (),
    ) -> DelegationCycle:
        """Hand the selected subtask over, recording the handover."""
        return self._write(cycle, _delegate(cycle, materials=materials))

    @implements("MOD-015")
    def accept(
        self,
        cycle: DelegationCycle,
        result: AcceptanceResult,
    ) -> DelegationCycle:
        """Check the result, recording the check and whatever followed it.

        One call, one or two records: the acceptance always, and beside it the
        return for rework or the escalation the failed check led to.


        """
        return self._write(cycle, _accept(cycle, result), result=result)

    @implements("MOD-015")
    def escalate(
        self,
        cycle: DelegationCycle,
        reason: EscalationReason,
        justification: str,
    ) -> DelegationCycle:
        """Take the cycle to the owner, recording the reason and its justification."""
        return self._write(cycle, _escalate(cycle, reason, justification))

    def _write(
        self,
        before: DelegationCycle | None,
        after: DelegationCycle,
        *,
        result: AcceptanceResult | None = None,
    ) -> DelegationCycle:
        """Journal the moves between ``before`` and ``after``, then answer with it.

        The order is the point: the sink runs first and a raise from it leaves
        the caller without ``after``, so a move the journal refused is a move
        the cycle did not make.
        """
        self._assert_journalled(before)
        records = records_for(before, after, result=result, ts=self._clock())
        for record in records:
            self._sink(record)
            self._records.append(record)
        self._journalled = len(after.transitions)
        return after

    def _assert_journalled(self, before: DelegationCycle | None) -> None:
        """Refuse a cycle carrying moves this journal never wrote."""
        seen = len(before.transitions) if before is not None else 0
        if seen != self._journalled:
            raise UnjournalledTransitionError(
                f"the cycle carries {seen} transition(s) and this journal wrote "
                f"{self._journalled}: {seen - self._journalled} move(s) were taken "
                "around it. Every step of the delegate cycle goes through "
                f"{type(self).__name__}, so that none passes unrecorded"
            )
