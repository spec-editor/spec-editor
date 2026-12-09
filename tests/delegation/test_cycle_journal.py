"""No move of the delegate cycle passes without a journal record.

Covers MOD-015's journalling half: every transition of the machine — the start,
each selection, each handover, each acceptance, the return for rework and the
escalation — leaves exactly one record carrying the step left and entered, the
role the subtask came from and the one it went to, the subtask with its
criteria, the acceptance result, the escalation reason and the moment; a write
that fails fails the step; and a cycle stepped around the journal is refused.


"""

from __future__ import annotations

import json

import pytest

from src.delegation import (
    AcceptanceResult,
    CycleJournal,
    CycleJournalError,
    DelegationOutcome,
    DelegationStep,
    EscalationReason,
    Subtask,
    TransitionRecord,
    UnjournalledTransitionError,
    journal_sink,
    select,
    unrecorded_transitions,
)
from src.delegation.cycle import DELEGATION_TRANSITION_KIND
from src.journal.store import export_jsonl
from src.tracing import implements_module

implements_module("MOD-015")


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
FAILED = AcceptanceResult(
    subtask_id="ST-1", unmet_criteria=("both managers are named",), note="missing"
)


def collecting() -> tuple[CycleJournal, list[TransitionRecord]]:
    """A journal writing into a list, with a fixed clock."""
    written: list[TransitionRecord] = []
    journal = CycleJournal(written.append, clock=lambda: "2026-09-24T10:00:00Z")
    return journal, written


def moves(records: list[TransitionRecord]) -> list[tuple[str | None, str]]:
    return [
        (None if item.from_step is None else item.from_step.value, item.to_step.value)
        for item in records
    ]


def test_every_move_of_a_full_cycle_is_recorded_once() -> None:
    journal, written = collecting()
    cycle = journal.decompose("release the release", (FIRST, SECOND))
    cycle = journal.delegate(journal.select(cycle, "analyst"), materials=("MOD-015",))
    cycle = journal.accept(cycle, AcceptanceResult(subtask_id="ST-1"))
    cycle = journal.delegate(journal.select(cycle, "coder"))
    cycle = journal.accept(cycle, AcceptanceResult(subtask_id="ST-2"))

    assert cycle.outcome is DelegationOutcome.ACCEPTED
    assert len(written) == len(cycle.transitions)
    assert moves(written) == [
        (None, "decompose"),
        ("decompose", "select"),
        ("select", "delegate"),
        ("delegate", "accept"),
        ("accept", "select"),
        ("select", "delegate"),
        ("delegate", "accept"),
    ]
    assert unrecorded_transitions(cycle, journal.records) == ()
    assert all(item.ts == "2026-09-24T10:00:00Z" for item in written)


def test_a_record_carries_the_roles_the_subtask_moved_between() -> None:
    journal, written = collecting()
    cycle = journal.decompose("release the release", (FIRST, SECOND))
    cycle = journal.accept(
        journal.delegate(journal.select(cycle, "analyst")),
        AcceptanceResult(subtask_id="ST-1"),
    )
    journal.select(cycle, "coder")

    first_select, handover = written[1], written[2]
    # The first selection comes from the manager's own hand: no role before it.
    assert (first_select.from_role, first_select.to_role) == ("", "analyst")
    assert (handover.from_role, handover.to_role) == ("analyst", "analyst")
    # The next subtask goes from the role that finished the previous one.
    assert (written[-1].from_role, written[-1].to_role) == ("analyst", "coder")


def test_a_record_carries_the_subtask_its_criteria_and_the_verdict() -> None:
    journal, written = collecting()
    cycle = journal.decompose("release the release", (FIRST,))
    cycle = journal.delegate(journal.select(cycle, "analyst"))
    journal.accept(cycle, FAILED)

    handover = written[2]
    assert handover.subtask_id == "ST-1"
    assert handover.subtask_goal == FIRST.goal
    assert handover.criteria == FIRST.readiness_criteria
    assert handover.attempt == 1
    # Only the acceptance check carries a verdict; the handover carries none.
    assert handover.accepted is None

    checked = written[3]
    assert checked.to_step is DelegationStep.ACCEPT
    assert checked.accepted is False
    assert checked.unmet_criteria == ("both managers are named",)
    assert checked.attempt == 1


def test_a_failed_acceptance_records_both_the_check_and_the_rework() -> None:
    journal, written = collecting()
    cycle = journal.decompose("release the release", (FIRST,))
    cycle = journal.delegate(journal.select(cycle, "analyst"))
    cycle = journal.accept(cycle, FAILED)

    assert cycle.step is DelegationStep.DELEGATE
    # One call, two moves, two records — the requirement counts transitions.
    assert moves(written)[-2:] == [("delegate", "accept"), ("accept", "delegate")]
    rework = written[-1]
    assert (rework.from_role, rework.to_role) == ("analyst", "analyst")
    assert rework.attempt == 2
    assert rework.accepted is None
    assert unrecorded_transitions(cycle, journal.records) == ()


def test_an_escalation_records_its_reason_and_justification() -> None:
    journal, written = collecting()
    cycle = journal.decompose("release the release", (FIRST,))
    cycle = journal.delegate(journal.select(cycle, "analyst"))
    cycle = journal.accept(cycle, FAILED)  # back to the role
    cycle = journal.accept(cycle, FAILED)  # the same failure again: to the owner

    assert cycle.outcome is DelegationOutcome.ESCALATED
    escalated = written[-1]
    assert escalated.to_step is DelegationStep.ESCALATE
    assert escalated.escalation_reason is EscalationReason.REPEATED_FAILURE
    assert "both managers are named" in escalated.escalation_justification
    assert escalated.attempt == 2
    assert unrecorded_transitions(cycle, journal.records) == ()


def test_an_escalation_from_select_is_recorded_with_its_reason() -> None:
    journal, written = collecting()
    cycle = journal.decompose("release the release", (FIRST,))
    cycle = journal.select(cycle, "coder")
    journal.escalate(
        cycle,
        EscalationReason.PROHIBITION,
        "the project prohibition covers the subtask",
    )

    assert written[-1].escalation_reason is EscalationReason.PROHIBITION
    assert written[-1].from_role == "coder"


def test_a_step_taken_around_the_journal_is_refused() -> None:
    journal, written = collecting()
    cycle = journal.decompose("release the release", (FIRST,))
    behind_its_back = select(cycle, "analyst")  # the pure function, unrecorded

    with pytest.raises(UnjournalledTransitionError, match="around it"):
        journal.delegate(behind_its_back)
    assert len(written) == 1
    assert unrecorded_transitions(behind_its_back, journal.records) == (
        behind_its_back.transitions[-1],
    )


def test_a_failed_write_fails_the_step() -> None:
    def refusing(record: TransitionRecord) -> None:
        raise CycleJournalError("the journal is not available")

    journal = CycleJournal(refusing)
    with pytest.raises(CycleJournalError):
        journal.decompose("release the release", (FIRST,))
    assert journal.records == ()


def test_the_sink_writes_one_journal_event_per_move(tmp_path) -> None:
    journal = CycleJournal(journal_sink(tmp_path, agent="product-mgr"))
    cycle = journal.decompose("release the release", (FIRST,))
    cycle = journal.delegate(journal.select(cycle, "analyst"))
    journal.accept(cycle, AcceptanceResult(subtask_id="ST-1"))

    files = export_jsonl(tmp_path)
    lines = [
        json.loads(line)
        for path in files
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    events = [item for item in lines if item["kind"] == DELEGATION_TRANSITION_KIND]
    assert len(events) == 4
    assert [item["payload"]["to_step"] for item in events] == [
        "decompose",
        "select",
        "delegate",
        "accept",
    ]
    handover = events[2]["payload"]
    assert handover["to_role"] == "analyst"
    assert handover["criteria"] == list(FIRST.readiness_criteria)
    assert events[3]["payload"]["accepted"] is True
    assert events[0]["agent"] == "product-mgr"


def test_a_disabled_journal_stops_the_cycle_rather_than_losing_a_move(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    journal = CycleJournal(journal_sink(tmp_path))
    with pytest.raises(CycleJournalError, match="no journal"):
        journal.decompose("release the release", (FIRST,))
    assert not (tmp_path / "journal").exists()
