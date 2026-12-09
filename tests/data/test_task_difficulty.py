"""The deterministic pre-start difficulty estimate (COM-337)."""

from __future__ import annotations

import socket
import tempfile
from pathlib import Path

import pytest

from data.difficulty_policy import load_difficulty_policy
from data.task_class import class_key, classify
from data.task_collector import TaskRecordCollector, record_from_event
from data.task_difficulty import (
    DIFFICULTY_FEATURES,
    NONE,
    STATED,
    difficulty_features,
    estimate_difficulty,
    unknown_features,
)
from data.task_record import (
    UNKNOWN,
    DifficultyBand,
    Neighbour,
    Outcome,
    TaskRecord,
    TaskRecordStore,
)
from src.journal.models import JournalEvent
from src.journal.projections import apply
from src.journal.projections.task_records import TaskRecordsProjection, stored_records
from src.tracing import verifies

#: The weights and boundaries the project actually ships, read from the policy
#: file itself (COM-340): the numbers below are the committed ones, not a copy
#: of them kept alive in a test.
POLICY = load_difficulty_policy(Path(__file__).resolve().parents[2])

PLAN_TASK = {
    "aspect": "modules",
    "element_type": "component",
    "domain": "Backend",
    "approach": "extend the collector, add the estimator beside the classifier",
    "acceptance": [
        {"kind": "judge", "expected": "reads well"},
        {"kind": "deterministic", "command": "pytest -q -k difficulty"},
    ],
}
ESTIMATE = {"size": "M", "novelty": "new", "risk": "low"}
FINGERPRINT = {"modules": ["delivery", "attribution", "delivery"]}
FAILED_NEIGHBOUR = Neighbour(
    task_id="T-1", attempt=2, outcome=Outcome.FAILED, failure_class="stall_no_edits"
)


def _estimate(**overrides):
    fields = {
        "policy": POLICY,
        "plan_task": PLAN_TASK,
        "analyst_estimate": ESTIMATE,
        "fingerprint": FINGERPRINT,
        "neighbours": [],
    }
    fields.update(overrides)
    return estimate_difficulty(**fields)


@verifies("COM-337")
def test_the_features_are_deterministic_whatever_order_the_fields_arrived_in():
    shuffled = _estimate(
        plan_task=dict(reversed(list(PLAN_TASK.items()))),
        analyst_estimate=dict(reversed(list(ESTIMATE.items()))),
        fingerprint={"modules": ["attribution", "delivery"]},
    )
    plain = _estimate()

    assert shuffled == plain
    # Asked twice, at two different moments, with no state in between.
    assert _estimate() == plain
    assert list(plain.features) == list(DIFFICULTY_FEATURES)
    assert plain.features == {
        "size": "m",
        "modules": "2",
        "path": STATED,
        "tests": STATED,
        "past_failures": UNKNOWN,
        "risk_level": UNKNOWN,
        "verification_method": UNKNOWN,
    }
    assert plain.score == 2
    assert plain.band is DifficultyBand.MEDIUM
    # One feature stayed unknown: the estimate is partial, and still an estimate.
    assert plain.incomplete


@verifies("COM-337")
def test_the_features_of_a_neighbour_list_do_not_depend_on_its_order():
    other = Neighbour(
        task_id="T-2", attempt=1, outcome=Outcome.FAILED, failure_class="bad_patch"
    )
    forwards = _estimate(neighbours=[FAILED_NEIGHBOUR, other])
    backwards = _estimate(neighbours=[other, FAILED_NEIGHBOUR])

    assert forwards == backwards
    assert forwards.features["past_failures"] == "bad_patch,stall_no_edits"
    # A neighbour given as its own dump reads the same as the model.
    assert (
        _estimate(neighbours=[FAILED_NEIGHBOUR.model_dump()]).features["past_failures"]
        == "stall_no_edits"
    )


def test_neighbours_that_did_not_fail_are_a_known_none_not_an_unknown():
    passed = Neighbour(task_id="T-3", attempt=1, outcome=Outcome.SUCCESS)

    assert _estimate(neighbours=[passed]).features["past_failures"] == NONE
    assert _estimate(neighbours=[]).features["past_failures"] == UNKNOWN
    # A failure nobody classified is still a failure.
    unclassified = Neighbour(task_id="T-4", attempt=1, outcome=Outcome.FAILED)
    assert _estimate(neighbours=[unclassified]).features["past_failures"] == UNKNOWN


def test_a_small_task_with_a_path_and_tests_is_easier_than_a_cross_module_one():
    easy = _estimate(
        analyst_estimate={
            "size": "s",
            "risk_level": "low",
            "verification_method": "test",
        },
        fingerprint={"modules": ["delivery"]},
        neighbours=[Neighbour(task_id="T-0", attempt=1, outcome=Outcome.SUCCESS)],
    )
    hard = _estimate(
        analyst_estimate={
            "size": "xl",
            "risk_level": "critical",
            "verification_method": "demonstration",
        },
        fingerprint={"modules": ["a", "b", "c", "d", "e"]},
        plan_task={"approach": "", "acceptance": [{"kind": "judge"}]},
        neighbours=[FAILED_NEIGHBOUR],
    )

    assert easy.score < hard.score
    assert easy.band is DifficultyBand.LOW
    assert hard.band is DifficultyBand.HIGH
    assert hard.features == {
        "size": "xl",
        "modules": "5",
        "path": NONE,
        "tests": NONE,
        "past_failures": "stall_no_edits",
        "risk_level": "critical",
        "verification_method": "demonstration",
    }
    assert not easy.incomplete and not hard.incomplete
    # The bands come from the policy file, and only from there.
    assert POLICY.band_of(0) is DifficultyBand.LOW
    assert POLICY.band_of(3) is DifficultyBand.MEDIUM
    assert POLICY.band_of(99) is DifficultyBand.HIGH


def test_a_missing_feature_is_unknown_and_the_estimate_stays_usable():
    nothing_known = estimate_difficulty(policy=POLICY)

    assert unknown_features(nothing_known) == DIFFICULTY_FEATURES
    assert nothing_known.incomplete
    assert nothing_known.score == 0
    assert nothing_known.band is DifficultyBand.LOW
    # Nothing raised and nothing refused: the record takes it as it is.
    record = TaskRecord(
        task_id="T-5", plan_id="P-1", role="coder", attempt=1, difficulty=nothing_known
    )
    assert record.difficulty is not None and record.difficulty.incomplete

    partial = _estimate(analyst_estimate={}, fingerprint={})
    assert unknown_features(partial) == (
        "size",
        "modules",
        "past_failures",
        "risk_level",
        "verification_method",
    )
    assert partial.incomplete


def test_no_llm_and_no_network_call_is_made():
    """The estimate is arithmetic on the record's own fields — nothing else."""

    def forbidden(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("the difficulty estimate must not reach the network")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket, "socket", forbidden)
        patch.setattr(socket, "create_connection", forbidden)
        patch.setattr(socket, "getaddrinfo", forbidden)
        offline = _estimate(neighbours=[FAILED_NEIGHBOUR])

    assert offline == _estimate(neighbours=[FAILED_NEIGHBOUR])
    assert (
        difficulty_features(
            plan_task=PLAN_TASK,
            analyst_estimate=ESTIMATE,
            fingerprint=FINGERPRINT,
            neighbours=[FAILED_NEIGHBOUR],
        )
        == offline.features
    )


def test_the_estimate_complements_the_class_key_and_does_not_replace_it():
    task_class = classify(
        role="coder",
        plan_task=PLAN_TASK,
        analyst_estimate=ESTIMATE,
        fingerprint=FINGERPRINT,
    )
    key = class_key("coder", task_class)
    record = TaskRecord(
        task_id="T-6",
        plan_id="P-1",
        role="coder",
        attempt=1,
        **{"class": task_class},
        difficulty=_estimate(),
    )

    assert class_key(record.role, record.task_class) == key
    assert record.difficulty is not None
    assert record.difficulty.features["size"] == task_class.size
    # The key is the key; the difficulty is the extra reading beside it.
    assert record.difficulty.band is DifficultyBand.MEDIUM


def _run_event(kind: str, seq: int = 1, **payload) -> JournalEvent:
    return JournalEvent(
        seq=seq,
        ts=f"2026-01-01T00:00:{seq:02d}.000Z",
        kind=kind,
        payload={"task_id": "T-7", "attempt": 1, "role": "coder", **payload},
    )


def test_the_estimate_is_written_before_the_start_and_never_rewritten_after():
    start = record_from_event(
        _run_event(
            "run/start",
            plan_id="P-1",
            plan_task=PLAN_TASK,
            analyst_estimate=ESTIMATE,
            fingerprint=FINGERPRINT,
        ),
        difficulty_policy=POLICY,
    )
    assert start is not None and start.difficulty is not None
    assert start.difficulty == _estimate()

    store = TaskRecordStore()
    store.upsert(start)

    # A later event about the same attempt — with facts that would have given
    # another estimate — fills in the metrics and leaves the estimate alone.
    later = record_from_event(
        _run_event(
            "run/end",
            plan_task={"approach": "", "acceptance": [{"kind": "judge"}]},
            analyst_estimate={"size": "xl"},
            fingerprint={"modules": ["a", "b", "c", "d"]},
            outcome="success",
            run_log={"total_cost_usd": 0.5},
        ),
        difficulty_policy=POLICY,
    )
    assert later is not None
    stored = store.upsert(later)

    assert stored.difficulty == start.difficulty
    assert stored.outcome is Outcome.SUCCESS
    assert stored.cost_usd == 0.5


def test_an_event_that_carries_no_sources_makes_no_estimate():
    bare = record_from_event(
        _run_event("run/start", plan_id="P-1"), difficulty_policy=POLICY
    )

    assert bare is not None
    assert bare.difficulty is None


def test_without_the_policy_the_sources_are_left_unscored():
    """No thresholds in force, no estimate — there are none in the code (COM-340)."""

    sources = _run_event(
        "run/start",
        plan_id="P-1",
        plan_task=PLAN_TASK,
        analyst_estimate=ESTIMATE,
        fingerprint=FINGERPRINT,
    )

    unscored = record_from_event(sources)
    assert unscored is not None and unscored.difficulty is None

    # An estimate the launcher already computed is stored whatever this reader
    # was given: it was made before the start and is frozen there.
    ready = record_from_event(
        _run_event("run/start", plan_id="P-1", difficulty=_estimate().model_dump())
    )
    assert ready is not None and ready.difficulty == _estimate()


@verifies("COM-337")
def test_deterministic_difficulty_features_computed_before_first_attempt_written_to_record_without_llm():
    """For one feature set, difficulty is reproducible, computed before the first
    attempt, written to and frozen in the task record, with no LLM invocation."""

    def forbidden(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("difficulty assessment must not invoke an LLM or network")

    full_estimate = {
        "size": "M",
        "novelty": "new",
        "risk": "low",
        "risk_level": "low",
        "verification_method": "test",
    }
    reordered_plan = dict(reversed(list(PLAN_TASK.items())))
    reordered_estimate = dict(reversed(list(full_estimate.items())))
    reordered_fingerprint = {"modules": ["attribution", "delivery"]}

    with tempfile.TemporaryDirectory() as tmpdir:
        record_path = Path(tmpdir) / "task_records.jsonl"

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(socket, "socket", forbidden)
            patch.setattr(socket, "create_connection", forbidden)
            patch.setattr(socket, "getaddrinfo", forbidden)

            # 1. Reproducible and order-independent over the feature set without LLM/network.
            first_assessment = estimate_difficulty(
                policy=POLICY,
                plan_task=PLAN_TASK,
                analyst_estimate=full_estimate,
                fingerprint=FINGERPRINT,
                neighbours=[FAILED_NEIGHBOUR],
            )
            second_assessment = estimate_difficulty(
                policy=POLICY,
                plan_task=reordered_plan,
                analyst_estimate=reordered_estimate,
                fingerprint=reordered_fingerprint,
                neighbours=[FAILED_NEIGHBOUR.model_dump(mode="json")],
            )
            assert first_assessment == second_assessment
            assert list(first_assessment.features) == list(DIFFICULTY_FEATURES)
            assert first_assessment.features == {
                "size": "m",
                "modules": "2",
                "path": STATED,
                "tests": STATED,
                "past_failures": "stall_no_edits",
                "risk_level": "low",
                "verification_method": "test",
            }
            assert first_assessment.score == 4
            assert first_assessment.band is DifficultyBand.MEDIUM
            assert not first_assessment.incomplete

            # 2. Computed before the first attempt starts and written to the task record.
            collector = TaskRecordCollector(
                store=TaskRecordStore(record_path),
                difficulty_policy=POLICY,
            )
            start_event = JournalEvent(
                seq=1,
                ts="2026-01-01T00:00:01.000Z",
                kind="run/start",
                payload={
                    "task_id": "T-prestart",
                    "attempt": 1,
                    "plan_id": "P-1",
                    "role": "coder",
                    "coding_mode": "fresh_session",
                    "plan_task": PLAN_TASK,
                    "analyst_estimate": full_estimate,
                    "fingerprint": FINGERPRINT,
                    "neighbours": [FAILED_NEIGHBOUR.model_dump(mode="json")],
                },
            )
            started = collector.observe(start_event)
            assert started is not None
            assert started.attempt == 1
            assert started.outcome is None
            assert started.difficulty == first_assessment
            assert (
                class_key(started.role, started.task_class)
                == "role=coder|size=m|novelty=new|risk=low|domain=backend"
            )

            # 3. Persisted to disk and frozen against later events on the same attempt.
            end_event = JournalEvent(
                seq=2,
                ts="2026-01-01T00:00:02.000Z",
                kind="run/end",
                payload={
                    "task_id": "T-prestart",
                    "attempt": 1,
                    "plan_id": "P-1",
                    "role": "coder",
                    "coding_mode": "fresh_session",
                    "plan_task": {"approach": "", "acceptance": [{"kind": "judge"}]},
                    "analyst_estimate": {"size": "xl", "risk_level": "critical"},
                    "fingerprint": {"modules": ["a", "b", "c", "d"]},
                    "outcome": "success",
                    "run_log": {"total_cost_usd": 0.5},
                },
            )
            finished = collector.observe(end_event)
            assert finished is not None
            assert finished.outcome is Outcome.SUCCESS
            assert finished.cost_usd == 0.5
            assert finished.difficulty == first_assessment

            reloaded = TaskRecordStore(record_path).get("T-prestart", 1)
            assert reloaded is not None
            assert reloaded.difficulty == first_assessment
            assert reloaded.difficulty.features == first_assessment.features

            # 4. Same pre-start computation and immutability through TaskRecordsProjection.
            projection = TaskRecordsProjection(difficulty_policy=POLICY)
            prestart_state = apply(projection, [start_event])
            prestart_records = stored_records(prestart_state)
            assert len(prestart_records) == 1
            assert prestart_records[0].attempt == 1
            assert prestart_records[0].outcome is None
            assert prestart_records[0].difficulty == first_assessment

            final_state = apply(projection, [end_event], state=prestart_state)
            final_records = stored_records(final_state)
            assert len(final_records) == 1
            assert final_records[0].outcome is Outcome.SUCCESS
            assert final_records[0].difficulty == first_assessment

            # 5. Underivable features stay unknown and leave incomplete=True without blocking.
            partial_event = JournalEvent(
                seq=3,
                ts="2026-01-01T00:00:03.000Z",
                kind="run/start",
                payload={
                    "task_id": "T-partial",
                    "attempt": 1,
                    "plan_id": "P-1",
                    "role": "coder",
                    "coding_mode": "fresh_session",
                    "plan_task": PLAN_TASK,
                    "analyst_estimate": {"size": "s"},
                },
            )
            partial_started = collector.observe(partial_event)
            assert partial_started is not None
            assert partial_started.difficulty is not None
            assert partial_started.difficulty.incomplete
            assert partial_started.difficulty.features["past_failures"] == UNKNOWN
