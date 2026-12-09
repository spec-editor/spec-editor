"""The delegate cycle runs its five steps in order and never asks the owner.

Covers MOD-015's domain core: the strict step order, subtasks that cannot
exist without readiness criteria, the ``accept`` → ``delegate`` return for
rework, and the three ways into ``escalate`` — a repeated failure, a
permission conflict and an inherited prohibition. Every move leaves exactly
one journallable transition behind.


"""

from __future__ import annotations

import pytest

from src.delegation import (
    DELEGATION_TRANSITION_KIND,
    AcceptanceResult,
    DelegationOutcome,
    DelegationStep,
    DelegationTransitionError,
    EscalationReason,
    Subtask,
    accept,
    can_advance,
    decompose,
    delegate,
    escalate,
    select,
)
from src.journal.models import KNOWN_KINDS
from src.tracing import implements_module

implements_module("MOD-015")


#: The rework brief prefix; the delivery plugin owns it and the core's own
#: fallback is this same text.
BRIEF_PREFIX = "rework: "

FIRST = Subtask(
    id="ST-1",
    goal="describe the delegation module",
    readiness_criteria=("all five steps are listed", "both managers are named"),
)
SECOND = Subtask(
    id="ST-2",
    goal="describe the escalation",
    readiness_criteria=("three escalation reasons are listed",),
)


def steps(cycle) -> list[tuple[DelegationStep | None, DelegationStep]]:
    return [(item.from_step, item.to_step) for item in cycle.transitions]


def test_subtask_requires_explicit_readiness_criteria() -> None:
    with pytest.raises(ValueError, match="readiness criterion"):
        Subtask(id="ST-9", goal="do something", readiness_criteria=("  ",))


def test_full_cycle_runs_every_subtask_without_owner_confirmation() -> None:
    cycle = decompose("release the release", (FIRST, SECOND))
    assert cycle.step is DelegationStep.DECOMPOSE
    assert cycle.pending == (FIRST, SECOND)

    cycle = delegate(select(cycle, "analyst"), materials=("MOD-015",))
    assert cycle.current is not None
    assert cycle.current.acceptance_criteria == FIRST.readiness_criteria
    assert cycle.current.materials == ("MOD-015",)

    cycle = accept(cycle, AcceptanceResult(subtask_id="ST-1"))
    assert cycle.accepted == ("ST-1",)
    # One subtask left, so the cycle is not over and goes back to select.
    assert cycle.outcome is DelegationOutcome.IN_PROGRESS

    cycle = accept(
        delegate(select(cycle, "analyst")), AcceptanceResult(subtask_id="ST-2")
    )
    assert cycle.outcome is DelegationOutcome.ACCEPTED
    assert cycle.escalation is None
    assert steps(cycle) == [
        (None, DelegationStep.DECOMPOSE),
        (DelegationStep.DECOMPOSE, DelegationStep.SELECT),
        (DelegationStep.SELECT, DelegationStep.DELEGATE),
        (DelegationStep.DELEGATE, DelegationStep.ACCEPT),
        (DelegationStep.ACCEPT, DelegationStep.SELECT),
        (DelegationStep.SELECT, DelegationStep.DELEGATE),
        (DelegationStep.DELEGATE, DelegationStep.ACCEPT),
    ]
    # No step of the loop waits for the owner: the only non-running outcome
    # besides "accepted" is the escalation.
    assert set(DelegationOutcome) == {
        DelegationOutcome.IN_PROGRESS,
        DelegationOutcome.ACCEPTED,
        DelegationOutcome.ESCALATED,
    }


def test_steps_may_not_be_skipped_or_reordered() -> None:
    cycle = decompose("release the release", (FIRST,))
    with pytest.raises(DelegationTransitionError):
        delegate(cycle)  # decompose → delegate skips select
    selected = select(cycle, "analyst")
    with pytest.raises(DelegationTransitionError):
        accept(selected, AcceptanceResult(subtask_id="ST-1"))  # select → accept
    assert not can_advance(DelegationStep.DECOMPOSE, DelegationStep.ACCEPT)
    assert can_advance(DelegationStep.ACCEPT, DelegationStep.DELEGATE)


def test_unmet_criteria_return_the_subtask_to_the_same_role() -> None:
    cycle = delegate(select(decompose("release the release", (FIRST,)), "analyst"))
    cycle = accept(
        cycle,
        AcceptanceResult(
            subtask_id="ST-1", unmet_criteria=("both managers are named",)
        ),
    )

    assert cycle.step is DelegationStep.DELEGATE
    assert cycle.outcome is DelegationOutcome.IN_PROGRESS
    assert cycle.accepted == ()
    assert cycle.current is not None
    assert cycle.current.role == "analyst"
    assert cycle.current.attempt == 2
    assert cycle.current.rework_brief == f"{BRIEF_PREFIX}1) both managers are named"
    # The rework is a transition out of accept, not out of delegate.
    assert steps(cycle)[-2:] == [
        (DelegationStep.DELEGATE, DelegationStep.ACCEPT),
        (DelegationStep.ACCEPT, DelegationStep.DELEGATE),
    ]

    # The return *is* the handover, so the next move is the next acceptance.
    accepted = accept(cycle, AcceptanceResult(subtask_id="ST-1"))
    assert accepted.outcome is DelegationOutcome.ACCEPTED


def test_repeated_failure_escalates_to_the_owner() -> None:
    failed = AcceptanceResult(
        subtask_id="ST-1", unmet_criteria=("both managers are named",)
    )
    cycle = delegate(select(decompose("release the release", (FIRST,)), "analyst"))
    cycle = accept(cycle, failed)  # first failure: back to the role
    cycle = accept(cycle, failed)  # the same failure again: to the owner

    assert cycle.step is DelegationStep.ESCALATE
    assert cycle.outcome is DelegationOutcome.ESCALATED
    assert cycle.escalation is not None
    assert cycle.escalation.reason is EscalationReason.REPEATED_FAILURE
    assert cycle.escalation.attempts == 2
    assert "both managers are named" in cycle.escalation.justification
    assert steps(cycle)[-1] == (DelegationStep.ACCEPT, DelegationStep.ESCALATE)
    # Escalate is terminal: the owner holds the cycle.
    with pytest.raises(DelegationTransitionError):
        select(cycle, "analyst")


@pytest.mark.parametrize(
    "reason",
    [EscalationReason.PERMISSION_CONFLICT, EscalationReason.PROHIBITION],
)
def test_rights_conflict_and_prohibition_escalate_with_a_justification(
    reason: EscalationReason,
) -> None:
    selected = select(decompose("release the release", (FIRST,)), "coder")
    cycle = escalate(selected, reason, "the role cannot get these permissions")

    assert cycle.outcome is DelegationOutcome.ESCALATED
    assert cycle.escalation is not None
    assert cycle.escalation.reason is reason
    assert cycle.escalation.subtask_id == "ST-1"
    assert cycle.escalation.role == "coder"

    with pytest.raises(ValueError, match="justification"):
        escalate(selected, reason, "   ")


def test_acceptance_is_checked_against_the_subtasks_own_criteria() -> None:
    cycle = delegate(select(decompose("release the release", (FIRST,)), "analyst"))
    with pytest.raises(DelegationTransitionError, match="not among its own"):
        accept(
            cycle,
            AcceptanceResult(subtask_id="ST-1", unmet_criteria=("another criterion",)),
        )
    with pytest.raises(DelegationTransitionError, match="delegated was"):
        accept(cycle, AcceptanceResult(subtask_id="ST-2"))


def test_every_transition_is_journallable() -> None:
    assert DELEGATION_TRANSITION_KIND in KNOWN_KINDS
    cycle = delegate(select(decompose("release the release", (FIRST,)), "analyst"))
    assert all(item.reason for item in cycle.transitions)
    assert [item.subtask_id for item in cycle.transitions[1:]] == ["ST-1", "ST-1"]
