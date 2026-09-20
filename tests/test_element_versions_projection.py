"""Tests for src/journal/projections/element_versions.py (Phase 6.1c)."""

from __future__ import annotations

import json
from pathlib import Path

from src.journal.models import JournalEvent
from src.journal.projections import PROJECTIONS, get_projection
from src.journal.projections.base import apply
from src.journal.projections.element_versions import ElementVersionsProjection
from src.journal.writer import JournalWriter


def _ev(seq: int, kind: str, **kwargs) -> JournalEvent:
    kwargs.setdefault("ts", f"2026-01-01T00:00:{seq:02d}.000Z")
    kwargs.setdefault("payload", {})
    return JournalEvent(seq=seq, kind=kind, **kwargs)


def _norm(state: dict) -> str:
    return json.dumps(state, sort_keys=True)


class TestRegistration:
    def test_registered_under_element_versions_key(self) -> None:
        assert "element_versions" in PROJECTIONS
        assert PROJECTIONS["element_versions"].key == "element_versions"


class TestBasicFold:
    def test_single_created_event(self) -> None:
        events = [
            _ev(
                1,
                "element/changed",
                run_id="R1",
                agent="pm",
                elements=["MOD-001"],
                payload={
                    "element_id": "MOD-001",
                    "action": "created",
                    "before_hash": None,
                    "after_hash": "hash-1",
                },
            ),
        ]
        state = apply(ElementVersionsProjection(), events)

        entry = state["elements"]["MOD-001"]
        assert entry["current_hash"] == "hash-1"
        assert len(entry["versions"]) == 1
        version = entry["versions"][0]
        assert version["seq"] == 1
        assert version["run_id"] == "R1"
        assert version["agent"] == "pm"
        assert version["action"] == "created"
        assert version["before_hash"] is None
        assert version["after_hash"] == "hash-1"
        assert "unknown" not in version
        assert state["last_seq"] == 1

    def test_ignores_non_element_changed_events(self) -> None:
        events = [
            _ev(1, "run/start", run_id="R1"),
            _ev(2, "task/done", run_id="R1"),
        ]
        state = apply(ElementVersionsProjection(), events)
        assert state["elements"] == {}
        assert state["last_seq"] == 2

    def test_ignores_element_changed_without_element_id(self) -> None:
        events = [_ev(1, "element/changed", payload={"action": "created"})]
        state = apply(ElementVersionsProjection(), events)
        assert state["elements"] == {}
        assert state["last_seq"] == 1


class TestMultipleVersions:
    def test_versions_accumulate_in_seq_order(self) -> None:
        events = [
            _ev(1, "element/changed", run_id="R1", agent="pm", payload={
                "element_id": "MOD-001", "action": "created",
                "before_hash": None, "after_hash": "h1",
            }),
            _ev(2, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-001", "action": "updated",
                "before_hash": "h1", "after_hash": "h2",
            }),
            _ev(3, "element/changed", run_id="R2", agent="coding", payload={
                "element_id": "MOD-001", "action": "deleted",
                "before_hash": "h2", "after_hash": None,
            }),
        ]
        state = apply(ElementVersionsProjection(), events)

        entry = state["elements"]["MOD-001"]
        assert [v["seq"] for v in entry["versions"]] == [1, 2, 3]
        assert entry["current_hash"] is None  # deleted -> current_hash cleared

    def test_run_entry_tracks_first_before_and_last_after(self) -> None:
        events = [
            _ev(1, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-001", "action": "created",
                "before_hash": None, "after_hash": "h1",
            }),
            _ev(2, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-001", "action": "updated",
                "before_hash": "h1", "after_hash": "h2",
            }),
            _ev(3, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-001", "action": "updated",
                "before_hash": "h2", "after_hash": "h3",
            }),
        ]
        state = apply(ElementVersionsProjection(), events)

        run_el = state["runs"]["R1"]["elements"]["MOD-001"]
        assert run_el["first_before_hash"] is None
        assert run_el["last_after_hash"] == "h3"
        assert run_el["actions"] == ["created", "updated", "updated"]

    def test_multiple_elements_in_one_run(self) -> None:
        events = [
            _ev(1, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-001", "action": "created",
                "before_hash": None, "after_hash": "h1",
            }),
            _ev(2, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-002", "action": "created",
                "before_hash": None, "after_hash": "h2",
            }),
        ]
        state = apply(ElementVersionsProjection(), events)
        assert set(state["runs"]["R1"]["elements"].keys()) == {"MOD-001", "MOD-002"}


class TestUnknownLegacyVersions:
    def test_event_without_hash_keys_marked_unknown(self) -> None:
        events = [
            _ev(1, "element/changed", run_id="R1", agent="pm", payload={
                "element_id": "MOD-001", "action": "created",
                "aspect": "modules", "element_type": "module", "status": "draft",
            }),
        ]
        state = apply(ElementVersionsProjection(), events)
        version = state["elements"]["MOD-001"]["versions"][0]
        assert version["unknown"] is True
        assert version["before_hash"] is None
        assert version["after_hash"] is None
        # current_hash stays None too — an unknown version never claims a hash.
        assert state["elements"]["MOD-001"]["current_hash"] is None

    def test_unknown_version_does_not_clobber_a_later_known_current_hash(self) -> None:
        events = [
            _ev(1, "element/changed", payload={
                "element_id": "MOD-001", "action": "created",
            }),  # legacy, no hashes
            _ev(2, "element/changed", payload={
                "element_id": "MOD-001", "action": "updated",
                "before_hash": None, "after_hash": "h2",
            }),
        ]
        state = apply(ElementVersionsProjection(), events)
        assert state["elements"]["MOD-001"]["current_hash"] == "h2"
        v1, v2 = state["elements"]["MOD-001"]["versions"]
        assert v1["unknown"] is True
        assert "unknown" not in v2


class TestDeterminism:
    def test_folding_the_same_events_twice_yields_identical_state(self) -> None:
        events = [
            _ev(1, "element/changed", run_id="R1", agent="pm", payload={
                "element_id": "MOD-001", "action": "created",
                "before_hash": None, "after_hash": "h1",
            }),
            _ev(2, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-002", "action": "created",
                "before_hash": None, "after_hash": "h2",
            }),
            _ev(3, "element/changed", run_id="R1", agent="coding", payload={
                "element_id": "MOD-001", "action": "updated",
                "before_hash": "h1", "after_hash": "h3",
            }),
        ]
        state1 = apply(ElementVersionsProjection(), events)
        state2 = apply(ElementVersionsProjection(), events)
        assert _norm(state1) == _norm(state2)

    def test_incremental_fold_via_cache_matches_full_fold(self, tmp_path: Path) -> None:
        writer = JournalWriter(tmp_path)
        writer.append("element/changed", {
            "element_id": "MOD-001", "action": "created",
            "before_hash": None, "after_hash": "h1",
        }, run_id="R1", agent="pm")
        writer.append("element/changed", {
            "element_id": "MOD-001", "action": "updated",
            "before_hash": "h1", "after_hash": "h2",
        }, run_id="R1", agent="pm")

        state_via_cache = get_projection(tmp_path, "element_versions")

        from src.journal.reader import JournalReader

        full_state = apply(
            ElementVersionsProjection(), JournalReader(tmp_path).iter_events()
        )
        assert _norm(state_via_cache) == _norm(full_state)

        writer.append("element/changed", {
            "element_id": "MOD-001", "action": "deleted",
            "before_hash": "h2", "after_hash": None,
        }, run_id="R1", agent="pm")

        state_via_cache_2 = get_projection(tmp_path, "element_versions")
        full_state_2 = apply(
            ElementVersionsProjection(), JournalReader(tmp_path).iter_events()
        )
        assert _norm(state_via_cache_2) == _norm(full_state_2)
        assert state_via_cache_2["elements"]["MOD-001"]["current_hash"] is None
