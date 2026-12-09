"""Tests for src/journal/projections/task_attribution.py (COM-095)."""

from __future__ import annotations

import json
from pathlib import Path

from src.journal.models import JournalEvent
from src.journal.projections import PROJECTIONS, get_projection
from src.journal.projections.base import apply
from src.journal.projections.task_attribution import TaskAttributionProjection
from src.journal.writer import JournalWriter


def _ev(seq: int, kind: str, **kwargs) -> JournalEvent:
    kwargs.setdefault("ts", f"2026-01-01T00:00:{seq:02d}.000Z")
    kwargs.setdefault("payload", {})
    return JournalEvent(seq=seq, kind=kind, **kwargs)


def _attributed_payload(**overrides) -> dict:
    payload = {
        "task_id": "TASK-1",
        "attempt": 1,
        "category": "infrastructure",
        "evidence": ["429 rate limit"],
        "recommended_action": "wait_for_reset",
        "model": "sonnet",
        "stage": "E1",
        "matched_signal": "429 rate limit",
        "attempt_counted": False,
        "action": "wait_for_reset",
        "timestamp": "2026-01-01T00:00:01.000Z",
    }
    payload.update(overrides)
    return payload


def _norm(state: dict) -> str:
    return json.dumps(state, sort_keys=True)


class TestRegistration:
    def test_registered_under_task_attribution_key(self) -> None:
        assert "task_attribution" in PROJECTIONS
        assert PROJECTIONS["task_attribution"].key == "task_attribution"


class TestBasicFold:
    def test_single_event_indexed_by_task_and_attempt(self) -> None:
        events = [
            _ev(
                1,
                "task/attributed",
                run_id="R1",
                agent="coding",
                elements=["TASK-1"],
                payload=_attributed_payload(),
            )
        ]
        state = apply(TaskAttributionProjection(), events)

        record = state["tasks"]["TASK-1"]["attempts"]["1"]
        assert record["category"] == "infrastructure"
        assert record["attempt"] == 1
        assert record["run_id"] == "R1"
        assert record["agent"] == "coding"
        assert record["seq"] == 1
        assert state["by_category"] == {"infrastructure": 1}
        assert state["last_seq"] == 1

    def test_ignores_non_attributed_events(self) -> None:
        events = [_ev(1, "run/start", run_id="R1"), _ev(2, "run/end", run_id="R1")]
        state = apply(TaskAttributionProjection(), events)
        assert state["tasks"] == {}
        assert state["by_category"] == {}
        assert state["last_seq"] == 2

    def test_ignores_attributed_event_missing_required_fields(self) -> None:
        events = [
            _ev(1, "task/attributed", payload={"task_id": "TASK-1"}),
            _ev(2, "task/attributed", payload={"attempt": 1, "category": "unknown"}),
        ]
        state = apply(TaskAttributionProjection(), events)
        assert state["tasks"] == {}
        assert state["by_category"] == {}
        assert state["last_seq"] == 2


class TestMultipleAttemptsAndCategories:
    def test_multiple_attempts_for_one_task_are_indexed_separately(self) -> None:
        events = [
            _ev(
                1,
                "task/attributed",
                payload=_attributed_payload(attempt=1, category="infrastructure"),
            ),
            _ev(
                2,
                "task/attributed",
                payload=_attributed_payload(attempt=2, category="model_capability"),
            ),
        ]
        state = apply(TaskAttributionProjection(), events)

        attempts = state["tasks"]["TASK-1"]["attempts"]
        assert set(attempts.keys()) == {"1", "2"}
        assert attempts["1"]["category"] == "infrastructure"
        assert attempts["2"]["category"] == "model_capability"
        assert state["by_category"] == {"infrastructure": 1, "model_capability": 1}

    def test_aggregated_category_counts_across_tasks(self) -> None:
        events = [
            _ev(
                1,
                "task/attributed",
                payload=_attributed_payload(
                    task_id="TASK-1", attempt=1, category="prompt_skill"
                ),
            ),
            _ev(
                2,
                "task/attributed",
                payload=_attributed_payload(
                    task_id="TASK-2", attempt=1, category="prompt_skill"
                ),
            ),
            _ev(
                3,
                "task/attributed",
                payload=_attributed_payload(
                    task_id="TASK-3", attempt=1, category="brief_spec"
                ),
            ),
        ]
        state = apply(TaskAttributionProjection(), events)
        assert state["by_category"] == {"prompt_skill": 2, "brief_spec": 1}

    def test_re_attribution_of_same_task_attempt_updates_category_count(self) -> None:
        # Should not happen in practice (attribute_and_publish is idempotent
        # per task_id/attempt), but the fold must stay correct if it does.
        events = [
            _ev(
                1,
                "task/attributed",
                payload=_attributed_payload(attempt=1, category="infrastructure"),
            ),
            _ev(
                2,
                "task/attributed",
                payload=_attributed_payload(attempt=1, category="unknown"),
            ),
        ]
        state = apply(TaskAttributionProjection(), events)
        assert state["tasks"]["TASK-1"]["attempts"]["1"]["category"] == "unknown"
        assert state["by_category"] == {"infrastructure": 0, "unknown": 1}


class TestDeterminismAndCache:
    def test_folding_the_same_events_twice_yields_identical_state(self) -> None:
        events = [
            _ev(
                1,
                "task/attributed",
                payload=_attributed_payload(attempt=1, category="infrastructure"),
            ),
            _ev(
                2,
                "task/attributed",
                payload=_attributed_payload(
                    task_id="TASK-2", attempt=1, category="unknown"
                ),
            ),
        ]
        state1 = apply(TaskAttributionProjection(), events)
        state2 = apply(TaskAttributionProjection(), events)
        assert _norm(state1) == _norm(state2)

    def test_incremental_fold_via_cache_matches_full_fold(self, tmp_path: Path) -> None:
        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        writer = JournalWriter(tmp_path)
        writer.append(
            "task/attributed",
            _attributed_payload(attempt=1, category="infrastructure"),
            run_id="R1",
            agent="coding",
        )

        state_via_cache = get_projection(tmp_path, "task_attribution")

        from src.journal.reader import JournalReader

        full_state = apply(
            TaskAttributionProjection(), JournalReader(tmp_path).iter_events()
        )
        assert _norm(state_via_cache) == _norm(full_state)

        writer.append(
            "task/attributed",
            _attributed_payload(attempt=2, category="model_capability"),
            run_id="R1",
            agent="coding",
        )

        state_via_cache_2 = get_projection(tmp_path, "task_attribution")
        full_state_2 = apply(
            TaskAttributionProjection(), JournalReader(tmp_path).iter_events()
        )
        assert _norm(state_via_cache_2) == _norm(full_state_2)
        assert state_via_cache_2["by_category"] == {
            "infrastructure": 1,
            "model_capability": 1,
        }
