"""Replay mini-batch built from the attempt journal (COM-104)."""

from __future__ import annotations

from data.minibatch import (
    MAX_LOGS,
    MIN_LOGS,
    MinibatchStatus,
    build_minibatch,
    extend_with_protected_instances,
)
from data.task_record import Arm, Outcome, TaskClass, TaskRecord, TaskRecordStore

CLASS = TaskClass(size="s", novelty="known", risk="low", domain="requirements")
OTHER_CLASS = TaskClass(size="l", novelty="new", risk="high", domain="frontend")


def _record(task_id: str, task_class: TaskClass = CLASS, **overrides) -> TaskRecord:
    fields = {
        "task_id": task_id,
        "plan_id": "P-1",
        "role": "analyst",
        "attempt": 1,
        "class": task_class,
        "goal": f"analyse {task_id}",
        "element_titles": [f"element of {task_id}"],
        "arm": Arm(provider="claude-code", model="sonnet", soul_version="v3"),
        "outcome": Outcome.SUCCESS,
    }
    fields.update(overrides)
    return TaskRecord(**fields)


def _store(count: int, **overrides) -> TaskRecordStore:
    store = TaskRecordStore()
    for index in range(count):
        store.upsert(_record(f"T-{index:02d}", **overrides))
    return store


def test_fewer_than_eight_logs_awaits_data_and_builds_no_batch():
    batch = build_minibatch("analyst", CLASS, _store(MIN_LOGS - 1))

    assert batch.status is MinibatchStatus.AWAITING_DATA
    assert not batch.ready
    assert batch.selection == []
    assert batch.holdout == []
    assert batch.provenance.candidates == MIN_LOGS - 1
    assert batch.provenance.log_ids == []


def test_eight_logs_are_enough_and_the_whole_history_is_used():
    batch = build_minibatch("analyst", CLASS, _store(MIN_LOGS))

    assert batch.status is MinibatchStatus.READY
    assert len(batch) == MIN_LOGS
    assert batch.holdout, "the holdout set is never empty in a ready batch"


def test_twelve_logs_exactly_fill_the_cap_with_none_left_out():
    batch = build_minibatch("analyst", CLASS, _store(MAX_LOGS))

    assert batch.status is MinibatchStatus.READY
    assert len(batch) == MAX_LOGS
    assert batch.provenance.candidates == MAX_LOGS
    assert {item.log_id for item in batch.selection + batch.holdout} == {
        f"T-{index:02d}#1" for index in range(MAX_LOGS)
    }


def test_thirteen_logs_already_cap_to_twelve():
    batch = build_minibatch("analyst", CLASS, _store(MAX_LOGS + 1))

    assert batch.status is MinibatchStatus.READY
    assert len(batch) == MAX_LOGS
    assert batch.provenance.candidates == MAX_LOGS + 1


def test_batch_is_capped_at_twelve_even_with_a_long_history():
    batch = build_minibatch("analyst", CLASS, _store(40))

    assert len(batch) == MAX_LOGS
    assert batch.provenance.candidates == 40


def test_selection_and_holdout_never_overlap():
    batch = build_minibatch("analyst", CLASS, _store(20))

    selected = {item.log_id for item in batch.selection}
    held_out = {item.log_id for item in batch.holdout}
    assert selected and held_out
    assert selected.isdisjoint(held_out)
    assert len(selected | held_out) == MAX_LOGS


def test_the_split_is_deterministic():
    first = build_minibatch("analyst", CLASS, _store(20))
    second = build_minibatch("analyst", CLASS, _store(20))

    assert [item.log_id for item in first.selection] == [
        item.log_id for item in second.selection
    ]
    assert [item.log_id for item in first.holdout] == [
        item.log_id for item in second.holdout
    ]


def test_only_logs_of_the_same_class_and_role_are_taken():
    store = _store(MIN_LOGS)
    for index in range(MIN_LOGS):
        store.upsert(_record(f"O-{index:02d}", task_class=OTHER_CLASS))
        store.upsert(_record(f"R-{index:02d}", role="coder"))

    batch = build_minibatch("analyst", CLASS, store)

    assert batch.provenance.candidates == MIN_LOGS
    assert all(
        item.task_id.startswith("T-") for item in batch.selection + batch.holdout
    )
    assert all(item.role == "analyst" for item in batch.selection + batch.holdout)


def test_logs_without_a_replayable_input_are_not_counted():
    store = _store(MIN_LOGS - 1)
    store.upsert(_record("T-99", goal="   ", element_titles=[]))

    batch = build_minibatch("analyst", CLASS, store)

    assert batch.status is MinibatchStatus.AWAITING_DATA
    assert batch.provenance.candidates == MIN_LOGS - 1


def test_provenance_records_logs_class_role_and_soul_version():
    batch = build_minibatch("analyst", CLASS, _store(MIN_LOGS), soul_version="v3")

    provenance = batch.provenance
    assert provenance.role == "analyst"
    assert provenance.task_class == CLASS
    assert provenance.class_key == (
        "role=analyst|size=s|novelty=known|risk=low|domain=requirements"
    )
    assert provenance.soul_version == "v3"
    assert provenance.log_ids == [
        item.log_id for item in batch.selection + batch.holdout
    ]


def test_an_iterable_of_records_works_as_the_journal():
    records = [_record(f"T-{index:02d}") for index in range(MIN_LOGS)]

    batch = build_minibatch("analyst", CLASS, records)

    assert batch.status is MinibatchStatus.READY
    assert len(batch) == MIN_LOGS


def test_empty_history_awaits_data():
    batch = build_minibatch("analyst", CLASS)

    assert batch.status is MinibatchStatus.AWAITING_DATA
    assert batch.provenance.candidates == 0


# ── extend_with_protected_instances (COM-104) ──


def test_a_protected_instance_not_already_drawn_is_added_to_holdout():
    store = _store(MIN_LOGS)
    # A different role so build_minibatch's own class filter never draws it.
    store.upsert(_record("PROTECTED", role="pm"))
    batch = build_minibatch("analyst", CLASS, store)
    drawn = {item.log_id for item in batch.selection + batch.holdout}
    assert "PROTECTED#1" not in drawn

    extended = extend_with_protected_instances(batch, ["PROTECTED#1"], store)

    assert "PROTECTED#1" in {item.log_id for item in extended.holdout}
    assert "PROTECTED#1" in extended.provenance.log_ids


def test_a_protected_instance_already_in_the_batch_is_not_added_twice():
    store = _store(MIN_LOGS)
    batch = build_minibatch("analyst", CLASS, store)
    already_drawn = batch.holdout[0].log_id

    extended = extend_with_protected_instances(batch, [already_drawn], store)

    assert [item.log_id for item in extended.holdout] == [
        item.log_id for item in batch.holdout
    ]


def test_a_protected_instance_with_no_matching_record_is_skipped():
    store = _store(MIN_LOGS)
    batch = build_minibatch("analyst", CLASS, store)

    extended = extend_with_protected_instances(batch, ["NO-SUCH-TASK#1"], store)

    assert extended == batch


def test_no_protected_ids_leaves_the_batch_untouched():
    store = _store(MIN_LOGS)
    batch = build_minibatch("analyst", CLASS, store)

    assert extend_with_protected_instances(batch, [], store) == batch
