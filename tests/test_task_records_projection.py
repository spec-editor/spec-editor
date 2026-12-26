"""The task_records projection: one task_record per attempt (MOD-017).

The point of these tests is the guarantee the projection exists to give:
however often the same events are folded — a replayed journal, a thrown-away
cache, an event delivered twice — there is exactly one entry per
``(task_id, attempt)``, with the cost and the outcome of that attempt merged
into it. The second half checks that the entries reach the three readers of
the cost layer: the classifier, the neighbour search and ``run_metrics``.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from pathlib import Path

import pytest
import yaml

from src.journal.models import JournalEvent, is_known_kind
from src.journal.projections import PROJECTIONS, get_projection, save_projection
from src.journal.projections import cache as projection_cache
from src.journal.projections.base import apply
from src.journal.projections.cache import ProjectionCache, take_last_save
from src.journal.projections.task_records import (
    TaskRecordsProjection,
    records_by_class_key,
    run_metrics_table,
    stored_records,
    task_record_store,
)
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.task_data.run_metrics import EstimateLevel
from src.task_data.task_class import class_key
from src.task_data.task_neighbours import NeighbourIndex
from src.task_data.task_record import Outcome, TaskClass
from src.tracing import verifies

ARM = {"provider": "claude-code", "model": "sonnet", "effort": "medium"}


@pytest.fixture(autouse=True)
@verifies("REQ-376")
def model_registry(tmp_path: Path):
    """ENT-008: journaled model ids must resolve in this isolated project."""
    config = tmp_path / "config"
    config.mkdir()
    (config / "llm.models.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "providers": {ARM["provider"]: {}},
                "models": [
                    {
                        "id": ARM["model"],
                        "provider": ARM["provider"],
                        "model": ARM["model"],
                        "price": {"input_per_m": 1.0, "output_per_m": 1.0},
                        "efforts": {ARM["effort"]: 1.0},
                        "vision": True,
                        "max_cost_usd": 1.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _ev(seq: int, kind: str, payload: dict) -> JournalEvent:
    return JournalEvent(
        seq=seq, ts=f"2026-01-01T00:00:{seq:02d}.000Z", kind=kind, payload=payload
    )


def _start(task_id: str, attempt: int = 1, **overrides) -> dict:
    payload = {
        "task_id": task_id,
        "attempt": attempt,
        "plan_id": "P-1",
        "role": "coder",
        "element_ids": ["COM-090"],
        "element_titles": ["Deterministic class key"],
        "goal": f"Implement {task_id}",
        "analyst_estimate": {"size": "m", "novelty": "new", "risk": "low"},
        "plan_task": {"domain": "backend"},
        "fingerprint": {"modules": ["delivery"]},
        "arm": dict(ARM),
    }
    payload.update(overrides)
    return payload


def _stream() -> list[JournalEvent]:
    """One task, two attempts: the first fails, the second is confirmed."""

    return [
        _ev(1, "run/start", _start("T-1", 1)),
        _ev(
            2,
            "run/end",
            {
                "task_id": "T-1",
                "attempt": 1,
                "outcome": "failed",
                "run_log": {"total_cost_usd": 1.25, "num_turns": 7, "edits": 3},
            },
        ),
        _ev(
            3,
            "task/failed",
            {
                "task_id": "T-1",
                "attempt": 1,
                "reason": "tests red",
                "attribution": "model_capability",
            },
        ),
        _ev(4, "run/start", _start("T-1", 2)),
        _ev(
            5,
            "run/end",
            {
                "task_id": "T-1",
                "attempt": 2,
                "outcome": "success",
                "run_log": {"total_cost_usd": 0.75, "num_turns": 4},
            },
        ),
        _ev(
            6,
            "evaluation/run",
            {
                "task_id": "T-1",
                "attempt": 2,
                "verdict": "confirmed",
                "rework_cost_usd": 0.25,
            },
        ),
        _ev(
            7,
            "gate/decision",
            {"task_id": "T-1", "attempt": 2, "decision": "confirmed"},
        ),
        _ev(8, "tool/call", {"task_id": "T-1", "attempt": 2, "name": "Edit"}),
    ]


def _norm(state: dict) -> str:
    return json.dumps(state["task_records"], sort_keys=True)


class _StubEncoder:
    """A deterministic bag-of-words encoder — no model download in tests."""

    _VOCAB = ("class", "key", "wave", "planner", "implement", "t-1", "t-2")

    def __call__(self, texts: Sequence[str]) -> list[list[float]]:
        return [
            [float(word in text.lower().split()) for word in self._VOCAB]
            for text in texts
        ]


# ── registration ──


def test_registered_under_the_task_records_key():
    assert "task_records" in PROJECTIONS
    assert PROJECTIONS["task_records"].key == "task_records"
    # "delivery_state" belongs to the plugin's board projection — this
    # module must neither claim it nor fold state under it.
    assert PROJECTIONS.get("delivery_state") is not PROJECTIONS["task_records"]
    assert "delivery_state" not in TaskRecordsProjection().initial()


def test_the_same_event_processed_twice_creates_no_duplicate_record():
    event = _ev(1, "run/start", _start("T-1", 1))

    once = apply(TaskRecordsProjection(), [event])
    twice = apply(TaskRecordsProjection(), [event, event])

    assert _norm(once) == _norm(twice)
    assert list(twice["task_records"]["T-1"]["attempts"]) == ["1"]


def test_null_or_absent_manager_aggregate_folds_to_zero_without_error():
    """SRC-BUG-201 / COM-408: no manager_runs / manager_cost_usd is 0 / 0.0."""

    events = [
        _ev(
            1,
            "run/start",
            _start("T-null", 1, manager_runs=None, manager_cost_usd=None),
        ),
        _ev(2, "run/start", _start("T-absent", 1)),
    ]

    state = apply(TaskRecordsProjection(), events)
    # a stored row carrying explicit nulls (an older journal/cache) must read back too
    state["task_records"]["T-absent"]["attempts"]["1"].update(
        manager_runs=None, manager_cost_usd=None
    )
    records = {record.task_id: record for record in stored_records(state)}

    assert set(records) == {"T-null", "T-absent"}
    for record in records.values():
        assert record.manager_runs == 0
        assert record.manager_cost_usd == 0.0


def test_the_subscribed_event_kinds_are_known_kinds():
    for kind in (
        "run/start",
        "run/end",
        "task/failed",
        "evaluation/run",
        "gate/decision",
    ):
        assert is_known_kind(kind), kind


# ── folding ──


def test_one_entry_per_task_and_attempt_with_merged_cost_and_outcome():
    state = apply(TaskRecordsProjection(), _stream())

    attempts = state["task_records"]["T-1"]["attempts"]
    assert sorted(attempts) == ["1", "2"]
    assert state["last_seq"] == 8

    first, second = attempts["1"], attempts["2"]
    assert (first["outcome"], first["cost_usd"], first["turns"]) == ("failed", 1.25, 7)
    assert first["stop_reason"] == "tests red"
    assert first["attribution"] == "model_capability"
    assert (second["outcome"], second["cost_usd"]) == ("success", 0.75)
    assert second["verify"]["verdict"] == "confirmed"
    assert second["rework_cost_usd"] == 0.25
    # the class group is published under the name ENT-009 gives it
    assert second["class"]["size"] == "m"
    assert second["arm"]["model"] == "sonnet"


def test_replaying_the_same_stream_twice_adds_no_second_entry():
    once = apply(TaskRecordsProjection(), _stream())
    twice = apply(TaskRecordsProjection(), [*_stream(), *_stream()])

    assert _norm(once) == _norm(twice)
    assert [record.key for record in stored_records(twice)] == [("T-1", 1), ("T-1", 2)]


def test_resuming_the_fold_over_an_already_folded_state_is_a_no_op():
    state = apply(TaskRecordsProjection(), _stream())
    resumed = apply(TaskRecordsProjection(), _stream(), state)
    assert _norm(resumed) == _norm(state)


@verifies("MOD-023")
def test_task_attributed_event_stores_attribution_category_on_the_attempt():
    """"""

    stream = [
        *_stream(),
        _ev(
            9,
            "task/attributed",
            {"task_id": "T-1", "attempt": 1, "category": "model_capability"},
        ),
    ]

    state = apply(TaskRecordsProjection(), stream)
    first = state["task_records"]["T-1"]["attempts"]["1"]
    assert first["attribution_category"] == "model_capability"


def test_replaying_the_same_task_attributed_event_is_idempotent():
    stream = [
        *_stream(),
        _ev(
            9,
            "task/attributed",
            {"task_id": "T-1", "attempt": 1, "category": "model_capability"},
        ),
    ]

    once = apply(TaskRecordsProjection(), stream)
    twice = apply(TaskRecordsProjection(), [*stream, stream[-1]])

    assert _norm(once) == _norm(twice)


def test_events_that_say_nothing_about_an_attempt_are_skipped():
    state = apply(
        TaskRecordsProjection(),
        [
            _ev(1, "tool/call", {"task_id": "T-1", "attempt": 1}),
            _ev(2, "run/end", {"run_id": "R-1"}),
            _ev(3, "element/changed", {"element_id": "COM-090"}),
        ],
    )
    assert state["task_records"] == {}
    assert state["last_seq"] == 3


def test_incremental_fold_via_the_cache_matches_the_full_fold(tmp_path: Path):
    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    writer = JournalWriter(tmp_path)
    for event in _stream()[:3]:
        writer.append(event.kind, event.payload)

    via_cache = get_projection(tmp_path, "task_records")
    full = apply(TaskRecordsProjection(), JournalReader(tmp_path).iter_events())
    assert _norm(via_cache) == _norm(full)

    for event in _stream()[3:]:
        writer.append(event.kind, event.payload)

    via_cache_2 = get_projection(tmp_path, "task_records")
    full_2 = apply(TaskRecordsProjection(), JournalReader(tmp_path).iter_events())
    assert _norm(via_cache_2) == _norm(full_2)
    assert sorted(via_cache_2["task_records"]["T-1"]["attempts"]) == ["1", "2"]


def test_the_same_journal_read_twice_yields_one_record_per_attempt(tmp_path: Path):
    writer = JournalWriter(tmp_path)
    for event in _stream():
        writer.append(event.kind, event.payload)

    first_pass = task_record_store(tmp_path).records()
    second_pass = task_record_store(tmp_path).records()

    assert [record.key for record in first_pass] == [("T-1", 1), ("T-1", 2)]
    assert second_pass == first_pass


# ── what the readers of the projection get ──


def test_records_reach_the_classifier_grouped_by_class_key(tmp_path: Path):
    writer = JournalWriter(tmp_path)
    for event in _stream():
        writer.append(event.kind, event.payload)

    grouped = records_by_class_key(task_record_store(tmp_path).records())
    expected = class_key(
        "coder", TaskClass(size="m", novelty="new", risk="low", domain="backend")
    )
    assert list(grouped) == [expected]
    assert [record.attempt for record in grouped[expected]] == [1, 2]


def test_records_reach_the_neighbour_search(tmp_path: Path):
    writer = JournalWriter(tmp_path)
    for event in _stream():
        writer.append(event.kind, event.payload)
    writer.append(
        "run/start", _start("T-2", 1, goal="Plan the wave", element_titles=[])
    )
    writer.append(
        "run/end",
        {"task_id": "T-2", "attempt": 1, "outcome": "success", "total_cost_usd": 0.4},
    )

    store = task_record_store(tmp_path)
    index = NeighbourIndex(store, encoder=_StubEncoder())
    neighbours = index.search("Implement T-1", ["Deterministic class key"], k=2)

    assert [n.task_id for n in neighbours][0] == "T-1"
    assert neighbours[0].arm is not None and neighbours[0].arm.model == "sonnet"
    assert neighbours[0].outcome in {Outcome.FAILED, Outcome.SUCCESS}


@verifies("COM-454")
def test_attempt_records_carry_their_plans_coding_mode():
    """Attempts of two plans, one ``shared_session`` and one ``fresh_session``:
    every attempt record carries its own plan's coding_mode, with 0 records
    missing it and 0 mismatches against the plan.


    """

    plans = {"P-shared": "shared_session", "P-fresh": "fresh_session"}
    stream = [
        _ev(
            1,
            "run/start",
            _start("T-1", 1, plan_id="P-shared", coding_mode="shared_session"),
        ),
        _ev(
            2,
            "run/start",
            _start("T-2", 1, plan_id="P-fresh", coding_mode="fresh_session"),
        ),
    ]

    state = apply(TaskRecordsProjection(), stream)
    records = stored_records(state)

    missing = [r for r in records if r.coding_mode is None]
    mismatches = [
        r
        for r in records
        if r.coding_mode is not None and r.coding_mode.value != plans[r.plan_id]
    ]
    assert len(missing) == 0
    assert len(mismatches) == 0


def test_records_reach_the_run_metrics_aggregate(tmp_path: Path):
    writer = JournalWriter(tmp_path)
    for event in _stream():
        writer.append(event.kind, event.payload)

    table = run_metrics_table(tmp_path, min_observations=1)
    key = class_key(
        "coder", TaskClass(size="m", novelty="new", risk="low", domain="backend")
    )
    cell = table.get(key, table.cells[0].arm_key)

    assert cell is not None
    assert cell.arm.model == "sonnet"
    # The first attempt failed, and the task cost 1.25 + 0.75 + 0.25 up to the
    # attempt the tester confirmed.
    assert cell.first_attempt_success_rate.value == 0.0
    assert cell.first_attempt_success_rate.level is EstimateLevel.CLASS
    assert cell.cost_usd_to_confirmed.value == 2.25


@verifies("COM-2870")
def test_records_unchanged_no_deepcopy(tmp_path: Path, monkeypatch):
    writer = JournalWriter(tmp_path)
    for event in _stream():
        writer.append(event.kind, event.payload)
    writer.append("run/start", _start("T-2", 1))
    save_projection(tmp_path, "task_records")
    # A process that only reads: nothing is live, the first read loads the rows.
    live_key = (str(tmp_path.resolve()), "task_records")
    monkeypatch.delitem(projection_cache._LIVE, live_key)
    copied: list[object] = []
    real_deepcopy = copy.deepcopy

    def counting(value, memo=None):
        if memo is None:  # the outer call of a copy; its recursion passes a memo
            copied.append(value)
        return real_deepcopy(value, memo)

    monkeypatch.setattr(copy, "deepcopy", counting)

    def full_fold():
        return apply(TaskRecordsProjection(), JournalReader(tmp_path).iter_events())

    first = task_record_store(tmp_path).records()
    assert task_record_store(tmp_path).records() == first == stored_records(full_fold())
    # Unrelated events grow the journal and change no entry.
    for name in ("Edit", "Read"):
        writer.append("tool/call", {"task_id": "T-1", "attempt": 1, "name": name})
        assert get_projection(tmp_path, "task_records") == full_fold()
        assert task_record_store(tmp_path).records() == first
    assert copied == []

    # A tail that changes one entry copies that entry alone.
    kept, kept_seq = projection_cache._LIVE[live_key]
    before = real_deepcopy(kept)
    writer.append("run/end", {"task_id": "T-2", "attempt": 1, "outcome": "success"})
    state = get_projection(tmp_path, "task_records")

    assert copied == [before["task_records"]["T-2"]]
    assert state == full_fold()
    assert state["task_records"]["T-1"] is kept["task_records"]["T-1"]
    assert projection_cache._LIVE[live_key] == (kept, kept_seq)
    assert kept == before
    # The writer takes over the state the reads loaded and saves only its changes.
    take_last_save(tmp_path, "task_records")
    assert save_projection(tmp_path, "task_records") == state
    assert take_last_save(tmp_path, "task_records")["rows_written"] < sum(
        len(rows) for rows in state.values() if isinstance(rows, dict)
    )
    assert ProjectionCache(tmp_path).committed(TaskRecordsProjection()) == state


@verifies("COM-2889")
def test_arm_and_task_class_facets_populated_end_to_end(tmp_path: Path):
    """COM-2889: arm (nested or flat) and task_class facets populate and backfill cleanly."""
    (tmp_path / "config" / "llm.models.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "providers": {"sample-provider": {}, "other-provider": {}},
                "models": [
                    {
                        "id": "sample-model",
                        "provider": "sample-provider",
                        "model": "sample-model",
                        "price": {"input_per_m": 1.0, "output_per_m": 1.0},
                        "efforts": {"high": 1.0, "medium": 1.0},
                        "vision": True,
                        "max_cost_usd": 1.0,
                    },
                    {
                        "id": "sample-primary",
                        "provider": "sample-provider",
                        "model": "sample-primary",
                        "price": {"input_per_m": 1.0, "output_per_m": 1.0},
                        "efforts": {"medium": 1.0},
                        "vision": True,
                        "max_cost_usd": 1.0,
                    },
                    {
                        "id": "other-model",
                        "provider": "other-provider",
                        "model": "other-model",
                        "price": {"input_per_m": 1.0, "output_per_m": 1.0},
                        "efforts": {"medium": 1.0},
                        "vision": True,
                        "max_cost_usd": 1.0,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    writer = JournalWriter(tmp_path)

    # Attempt 1: initial run/start omits arm and classification inputs; later
    # task/done supplies flat provider/model/effort/account_id and planning
    # inputs with status="ok" and unset outcome.
    writer.append(
        "run/start",
        {
            "task_id": "P-2889::T-1",
            "attempt": 1,
            "plan_id": "P-2889",
            "role": "coder",
        },
    )
    writer.append(
        "task/done",
        {
            "task_id": "P-2889::T-1",
            "attempt": 1,
            "plan_id": "P-2889",
            "role": "coder",
            "status": "ok",
            "provider": "sample-provider",
            "model": "sample-model",
            "effort": "high",
            "account_id": "acct-flat",
            "analyst_estimate": {"size": "m", "novelty": "new", "risk": "low"},
            "plan_task": {"domain": "backend"},
            "fingerprint": {"modules": ["src/sample"]},
        },
    )

    # Attempt 2: initial run/start populates preassigned task_class and nested
    # arm; a later task/done with different values must not overwrite them.
    writer.append(
        "run/start",
        {
            "task_id": "P-2889::T-2",
            "attempt": 1,
            "plan_id": "P-2889",
            "role": "coder",
            "arm": {
                "provider": "sample-provider",
                "model": "sample-primary",
                "effort": "medium",
                "account_id": "acct-primary",
            },
            "task_class": {
                "size": "s",
                "novelty": "known",
                "risk": "low",
                "domain": "core",
                "modules": ["src/core"],
            },
        },
    )
    writer.append(
        "task/done",
        {
            "task_id": "P-2889::T-2",
            "attempt": 1,
            "plan_id": "P-2889",
            "role": "coder",
            "status": "ok",
            "provider": "other-provider",
            "model": "other-model",
            "class": {
                "size": "xl",
                "novelty": "new",
                "risk": "high",
                "domain": "other",
            },
        },
    )

    state = get_projection(tmp_path, "task_records")
    assert state["version"] >= 8
    by_task = {rec.task_id: rec for rec in stored_records(state)}

    rec1 = by_task["P-2889::T-1"]
    assert rec1.outcome is Outcome.SUCCESS
    assert rec1.arm is not None
    assert rec1.arm.provider == "sample-provider"
    assert rec1.arm.model == "sample-model"
    assert rec1.arm.effort == "high"
    assert rec1.arm.account_id == "acct-flat"
    assert rec1.task_class.size == "m"
    assert rec1.task_class.novelty == "new"
    assert rec1.task_class.risk == "low"
    assert rec1.task_class.domain == "backend"
    assert rec1.task_class.modules == ["src/sample"]

    rec2 = by_task["P-2889::T-2"]
    assert rec2.outcome is Outcome.SUCCESS
    assert rec2.arm is not None
    assert rec2.arm.provider == "sample-provider"
    assert rec2.arm.model == "sample-primary"
    assert rec2.arm.effort == "medium"
    assert rec2.arm.account_id == "acct-primary"
    assert rec2.task_class.size == "s"
    assert rec2.task_class.novelty == "known"
    assert rec2.task_class.risk == "low"
    assert rec2.task_class.domain == "core"
    assert rec2.task_class.modules == ["src/core"]
