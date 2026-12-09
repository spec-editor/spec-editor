"""Contrastive reflection over one task class: samples, review, ops set (COM-103)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from data.contrastive_reflection import (
    MIN_FAILURES,
    CandidateEdit,
    ContrastiveSamples,
    EditOperation,
    FailureAttribution,
    ReflectionDraft,
    ReflectionProposal,
    ReflectionStatus,
    collect_contrastive_samples,
    failure_feedback,
    reflect,
    reflect_in_background,
    review_draft,
    with_protected_instances,
)
from data.minibatch import (
    Minibatch,
    MinibatchInput,
    MinibatchProvenance,
    MinibatchStatus,
)
from data.rejected_adaptations import (
    AdaptationKind,
    RejectedAdaptation,
    RejectedAdaptationStore,
    RejectionReason,
)
from data.task_class import class_key
from data.task_record import (
    Outcome,
    TaskClass,
    TaskRecord,
    TaskRecordStore,
    VerifyResult,
)
from src.tracing import verifies

ROLE = "analyst"
CLASS = TaskClass(size="m", novelty="known", risk="low", domain="requirements")
OTHER_CLASS = TaskClass(size="xl", novelty="new", risk="high", domain="delivery")
RULE = "State the acceptance criteria before writing the requirement text."


def _record(
    task_id: str,
    outcome: Outcome,
    *,
    attempt: int = 1,
    task_class: TaskClass = CLASS,
    role: str = ROLE,
    **fields: object,
) -> TaskRecord:
    return TaskRecord(
        task_id=task_id,
        plan_id="P1",
        role=role,
        attempt=attempt,
        outcome=outcome,
        goal=f"goal of {task_id}",
        **{"class": task_class},  # type: ignore[arg-type]
        **fields,  # type: ignore[arg-type]
    )


def _failures(count: int = MIN_FAILURES) -> list[TaskRecord]:
    return [
        _record(
            f"F{index}",
            Outcome.FAILED,
            verify=VerifyResult(verdict="output format wrong", failed_ac=["AC-1"]),
        )
        for index in range(1, count + 1)
    ]


def _successes(count: int = 2) -> list[TaskRecord]:
    return [_record(f"S{index}", Outcome.SUCCESS) for index in range(1, count + 1)]


def _edit(**overrides: object) -> CandidateEdit:
    fields: dict[str, object] = {
        "operation": EditOperation.ADD,
        "kind": AdaptationKind.LEARNED_RULE,
        "target": ROLE,
        "text": RULE,
    }
    fields.update(overrides)
    return CandidateEdit(**fields)  # type: ignore[arg-type]


def _samples(
    failures: int = MIN_FAILURES,
    successes: int = 2,
    **kwargs: object,
) -> ContrastiveSamples:
    return collect_contrastive_samples(
        ROLE,
        CLASS,
        [*_failures(failures), *_successes(successes)],
        **kwargs,  # type: ignore[arg-type]
    )


def _draft(**overrides: object) -> ReflectionDraft:
    fields: dict[str, object] = {
        "recurring_error": "the requirement is written before its acceptance criteria",
        "attributions": {
            "F1#1": FailureAttribution.PROMPT,
            "F2#1": FailureAttribution.PROMPT,
            "F3#1": FailureAttribution.SKILL,
        },
        "edit": _edit(),
        "protected_log_ids": ("S1#1", "S2#1"),
    }
    fields.update(overrides)
    return ReflectionDraft(**fields)  # type: ignore[arg-type]


# ── the two trace sets ──


def test_samples_split_failures_and_successes_of_the_same_class() -> None:
    samples = _samples()

    assert samples.class_key == class_key(ROLE, CLASS)
    assert samples.failure_log_ids == ("F1#1", "F2#1", "F3#1")
    assert samples.success_log_ids == ("S1#1", "S2#1")
    assert not set(samples.failure_log_ids) & set(samples.success_log_ids)


def test_samples_ignore_other_classes_and_half_results() -> None:
    records = [
        *_failures(),
        *_successes(),
        _record("O1", Outcome.FAILED, task_class=OTHER_CLASS),
        _record("O2", Outcome.SUCCESS, role="coder"),
        _record("P1", Outcome.PARTIAL),
        _record("E1", Outcome.EXHAUSTED),
        _record("N1", None),  # type: ignore[arg-type]
    ]

    samples = collect_contrastive_samples(ROLE, CLASS, records)

    assert samples.failure_log_ids == ("F1#1", "F2#1", "F3#1")
    assert samples.success_log_ids == ("S1#1", "S2#1")


def test_samples_are_ordered_deterministically_from_a_store(tmp_path) -> None:
    store = TaskRecordStore(tmp_path / "records.jsonl")
    for record in reversed([*_failures(), *_successes()]):
        store.upsert(record)

    first = collect_contrastive_samples(ROLE, CLASS, store)
    second = collect_contrastive_samples(ROLE, CLASS, TaskRecordStore(store._path))

    assert first == second
    assert first.failure_log_ids == ("F1#1", "F2#1", "F3#1")


def test_failure_traces_carry_textual_feedback_and_successes_do_not() -> None:
    failure = _record(
        "F9",
        Outcome.FAILED,
        verify=VerifyResult(verdict="misses AC-2", failed_ac=["AC-2", "AC-3"]),
        stop_reason="max_turns",
        failure_class="stall_no_edits",
    )

    assert failure_feedback(failure, ["user: the wording is still ambiguous"]) == (
        "judge: misses AC-2",
        "validators: failed acceptance criteria AC-2, AC-3",
        "stop_reason: max_turns",
        "failure_class: stall_no_edits",
        "user: the wording is still ambiguous",
    )

    samples = collect_contrastive_samples(
        ROLE,
        CLASS,
        [failure, *_failures(), *_successes()],
        feedback={"F9#1": ["user: the wording is still ambiguous"]},
    )

    read = {trace.log_id: trace.feedback for trace in samples.failures}
    assert "user: the wording is still ambiguous" in read["F9#1"]
    assert all(not trace.feedback for trace in samples.successes)


def test_samples_carry_only_the_targets_own_refusals(tmp_path) -> None:
    store = RejectedAdaptationStore(tmp_path / "rejected.jsonl")
    store.reject(_edit().candidate)
    store.reject(_edit(target="coder").candidate)

    samples = _samples(denylist=store)

    assert [entry.target for entry in samples.banned_edits] == [ROLE]


# ── the threshold: below it reflection does not run ──


@pytest.mark.parametrize("failures", [0, 1, MIN_FAILURES - 1])
def test_reflection_does_not_start_below_three_failures(failures: int) -> None:
    calls: list[ContrastiveSamples] = []

    proposal = reflect(
        _samples(failures=failures), lambda samples: calls.append(samples)
    )

    assert proposal.status is ReflectionStatus.AWAITING_FAILURES
    assert proposal.edit is None
    assert calls == []
    assert str(MIN_FAILURES) in proposal.reason


def test_reflection_runs_once_at_three_failures() -> None:
    calls: list[ContrastiveSamples] = []

    def port(samples: ContrastiveSamples) -> ReflectionDraft:
        calls.append(samples)
        return _draft()

    proposal = reflect(_samples(), port)

    assert len(calls) == 1
    assert calls[0].enough_failures
    assert proposal.ready


# ── the one candidate and its obligations ──


def test_ready_proposal_carries_candidate_attributions_and_protected() -> None:
    proposal = reflect(_samples(), lambda samples: _draft())

    assert proposal.status is ReflectionStatus.READY
    assert proposal.recurring_error
    assert proposal.edit == _edit()
    assert proposal.attributions == {
        "F1#1": FailureAttribution.PROMPT,
        "F2#1": FailureAttribution.PROMPT,
        "F3#1": FailureAttribution.SKILL,
    }
    assert proposal.protected_log_ids == ("S1#1", "S2#1")


def test_a_failure_the_draft_left_out_is_attributed_unknown() -> None:
    draft = _draft(attributions={"F1#1": FailureAttribution.SKILL, "nope#7": "prompt"})

    proposal = review_draft(_samples(), draft)

    assert proposal.attributions == {
        "F1#1": FailureAttribution.SKILL,
        "F2#1": FailureAttribution.UNKNOWN,
        "F3#1": FailureAttribution.UNKNOWN,
    }


def test_protected_ids_are_narrowed_to_the_positive_sample() -> None:
    proposal = review_draft(
        _samples(), _draft(protected_log_ids=("S2#1", "F1#1", "X#1"))
    )

    assert proposal.protected_log_ids == ("S2#1",)


def test_nothing_is_proposed_without_a_named_recurring_error() -> None:
    proposal = review_draft(_samples(), _draft(recurring_error="  "))

    assert proposal.status is ReflectionStatus.NO_PROPOSAL
    assert proposal.edit is None
    assert "recurring error" in proposal.reason


def test_nothing_is_proposed_when_no_successful_instance_is_protected() -> None:
    proposal = review_draft(_samples(), _draft(protected_log_ids=()))

    assert proposal.status is ReflectionStatus.NO_PROPOSAL
    assert proposal.edit is None
    assert "must not worsen" in proposal.reason


def test_a_class_without_successes_yet_still_gets_its_candidate() -> None:
    proposal = review_draft(_samples(successes=0), _draft(protected_log_ids=()))

    assert proposal.status is ReflectionStatus.READY


def test_an_already_refused_edit_is_not_proposed_again(tmp_path) -> None:
    store = RejectedAdaptationStore(tmp_path / "rejected.jsonl")
    store.roll_back(_edit().candidate)

    proposal = review_draft(_samples(denylist=store), _draft())

    assert proposal.status is ReflectionStatus.NO_PROPOSAL
    assert proposal.edit is None
    assert RejectionReason.ROLLED_BACK.value in proposal.reason


def test_an_edit_refused_for_another_target_is_still_proposable() -> None:
    banned = RejectedAdaptation(
        kind=AdaptationKind.LEARNED_RULE,
        target="coder",
        text=RULE,
        reason=RejectionReason.REJECTED,
    )
    samples = _samples().model_copy(update={"banned_edits": (banned,)})

    assert review_draft(samples, _draft()).ready


def test_no_draft_at_all_is_a_refusal_not_a_crash() -> None:
    proposal = reflect(_samples(), lambda samples: None)

    assert proposal.status is ReflectionStatus.NO_PROPOSAL
    assert proposal.edit is None


def test_a_reflection_call_that_fails_never_reaches_the_caller() -> None:
    def port(samples: ContrastiveSamples) -> ReflectionDraft:
        raise TimeoutError("the cheap model did not answer in time")

    proposal = reflect(_samples(), port)

    assert proposal.status is ReflectionStatus.NO_PROPOSAL
    assert "did not come back" in proposal.reason
    assert set(proposal.attributions) == {"F1#1", "F2#1", "F3#1"}


# ── the closed set of edit operations ──


def test_the_operation_set_is_closed() -> None:
    assert [operation.value for operation in EditOperation] == [
        "add",
        "remove",
        "replace",
    ]
    with pytest.raises(ValidationError):
        _edit(operation="rewrite")


def test_add_writes_a_fragment_and_addresses_none() -> None:
    assert _edit().anchor == ""
    with pytest.raises(ValidationError, match="leave 'anchor' empty"):
        _edit(anchor="an old rule")
    with pytest.raises(ValidationError, match="text to add"):
        _edit(text="")


def test_remove_addresses_a_fragment_and_writes_none() -> None:
    assert _edit(operation=EditOperation.REMOVE, text="", anchor="an old rule").anchor
    with pytest.raises(ValidationError, match="in 'anchor'"):
        _edit(operation=EditOperation.REMOVE, text="")
    with pytest.raises(ValidationError, match="leave 'text' empty"):
        _edit(operation=EditOperation.REMOVE, anchor="an old rule")


def test_replace_carries_both_sides_and_must_change_them() -> None:
    assert _edit(operation=EditOperation.REPLACE, anchor="an old rule").text == RULE
    with pytest.raises(ValidationError, match="'anchor'"):
        _edit(operation=EditOperation.REPLACE)
    with pytest.raises(ValidationError, match="must change"):
        _edit(operation=EditOperation.REPLACE, anchor=RULE)


def test_an_edit_is_matched_against_the_denylist_by_the_text_it_decides_on() -> None:
    assert _edit().candidate.text == RULE
    assert (
        _edit(operation=EditOperation.REMOVE, text="", anchor=RULE).candidate.text
        == RULE
    )


def test_a_candidate_edit_takes_no_extra_fields() -> None:
    with pytest.raises(ValidationError):
        _edit(budget=4)


def test_only_a_ready_proposal_carries_an_edit() -> None:
    with pytest.raises(ValidationError, match="must carry no edit"):
        ReflectionProposal(
            class_key="k",
            status=ReflectionStatus.NO_PROPOSAL,
            edit=_edit(),
        )
    with pytest.raises(ValidationError, match="one candidate edit"):
        ReflectionProposal(class_key="k", status=ReflectionStatus.READY)


# ── background ──


def test_reflection_runs_off_the_callers_thread() -> None:
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = reflect_in_background(
            _samples(), lambda samples: _draft(), executor=pool
        )
        assert future.result(timeout=5).ready


def test_below_the_threshold_no_background_work_is_submitted() -> None:
    submitted: list[object] = []

    class RefusingExecutor(ThreadPoolExecutor):
        def submit(self, *args: object, **kwargs: object):  # type: ignore[override]
            submitted.append(args)
            raise AssertionError("reflection must not be submitted below the threshold")

    with RefusingExecutor(max_workers=1) as pool:
        future = reflect_in_background(
            _samples(failures=1), lambda samples: _draft(), executor=pool
        )

    assert submitted == []
    assert future.result().status is ReflectionStatus.AWAITING_FAILURES


# ── hand-off to the acceptance mini-batch (COM-104) ──


def _minibatch(*log_ids: str) -> Minibatch:
    inputs = [
        MinibatchInput(task_id=log_id.split("#")[0], attempt=1, role=ROLE)
        for log_id in log_ids
    ]
    return Minibatch(
        status=MinibatchStatus.READY,
        selection=inputs,
        holdout=[],
        provenance=MinibatchProvenance(
            role=ROLE,
            class_key=class_key(ROLE, CLASS),
            task_class=CLASS,
            log_ids=list(log_ids),
        ),
    )


def test_protected_successes_enter_the_acceptance_batchs_holdout() -> None:
    records = [*_failures(), *_successes()]
    proposal = review_draft(collect_contrastive_samples(ROLE, CLASS, records), _draft())

    extended = with_protected_instances(_minibatch("F1#1"), proposal, records)

    assert [item.log_id for item in extended.holdout] == ["S1#1", "S2#1"]
    assert extended.provenance.log_ids == ["F1#1", "S1#1", "S2#1"]
    assert [item.log_id for item in extended.selection] == ["F1#1"]


def test_an_instance_already_in_the_batch_is_not_added_twice() -> None:
    records = [*_failures(), *_successes()]
    proposal = review_draft(collect_contrastive_samples(ROLE, CLASS, records), _draft())

    extended = with_protected_instances(_minibatch("S1#1"), proposal, records)

    assert [item.log_id for item in extended.holdout] == ["S2#1"]


def test_a_protected_instance_with_no_record_is_skipped() -> None:
    proposal = review_draft(_samples(), _draft())

    extended = with_protected_instances(_minibatch("F1#1"), proposal, [])

    assert extended.holdout == []
    assert extended == _minibatch("F1#1")


# ── the proposal is not applied (COM-103.propose_candidate) ──


@verifies("COM-103", note="a proposal only reports; it changes nothing.")
def test_reflection_propose_does_not_apply(tmp_path) -> None:
    """"""

    store = TaskRecordStore(tmp_path / "records.jsonl")
    for record in [*_failures(), *_successes()]:
        store.upsert(record)
    before_files = {
        path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    }
    records = [*_failures(), *_successes()]
    snapshot = [record.model_copy(deep=True) for record in records]
    samples = collect_contrastive_samples(ROLE, CLASS, records)
    samples_before = samples.model_copy(deep=True)
    calls: list[ContrastiveSamples] = []

    def port(seen: ContrastiveSamples) -> ReflectionDraft:
        calls.append(seen)
        return _draft()

    proposal = reflect(samples, port)

    assert proposal.ready
    assert proposal.edit == _edit()
    assert len(calls) == 1
    # Neither the journal, the files beside it, nor the samples moved.
    assert records == snapshot
    assert samples == samples_before
    after_files = {
        path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    }
    assert after_files == before_files
    # Exactly one candidate, held as data: nothing was rolled back or handed on.
    assert proposal.edit is not None
    assert not hasattr(proposal, "applied")
