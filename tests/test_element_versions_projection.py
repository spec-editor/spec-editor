"""Tests for src/journal/projections/element_versions.py (Phase 6.1c)."""

from __future__ import annotations

import json
from pathlib import Path

from src.journal.models import JournalEvent
from src.journal.projections import PROJECTIONS, get_projection
from src.journal.projections.base import apply
from src.journal.projections.element_versions import ElementVersionsProjection
from src.journal.writer import JournalWriter
from src.tracing import verifies


def _ev(seq: int, kind: str, **kwargs) -> JournalEvent:
    kwargs.setdefault("ts", f"2026-01-01T00:00:{seq:02d}.000Z")
    kwargs.setdefault("payload", {})
    if kind == "element/changed":
        kwargs["payload"].setdefault("copy", "blue")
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
        state = apply(ElementVersionsProjection(blob_exists=lambda _h: True), events)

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
        state = apply(ElementVersionsProjection(blob_exists=lambda _h: True), events)
        assert state["elements"] == {}
        assert state["last_seq"] == 2

    def test_ignores_element_changed_without_element_id(self) -> None:
        events = [_ev(1, "element/changed", payload={"action": "created"})]
        state = apply(ElementVersionsProjection(blob_exists=lambda _h: True), events)
        assert state["elements"] == {}
        assert state["last_seq"] == 1


class TestMultipleVersions:
    def test_versions_accumulate_in_seq_order(self) -> None:
        events = [
            _ev(
                1,
                "element/changed",
                run_id="R1",
                agent="pm",
                payload={
                    "element_id": "MOD-001",
                    "action": "created",
                    "before_hash": None,
                    "after_hash": "h1",
                },
            ),
            _ev(
                2,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-001",
                    "action": "updated",
                    "before_hash": "h1",
                    "after_hash": "h2",
                },
            ),
            _ev(
                3,
                "element/changed",
                run_id="R2",
                agent="coding",
                payload={
                    "element_id": "MOD-001",
                    "action": "deleted",
                    "before_hash": "h2",
                    "after_hash": None,
                },
            ),
        ]
        proj = ElementVersionsProjection(
            blob_exists=lambda _h: True, on_foreign_write=lambda _k, _p: None
        )
        state = apply(proj, events)

        entry = state["elements"]["MOD-001"]
        # the blob-less delete is metadata (COM-1596), never a version
        assert [v["seq"] for v in entry["versions"]] == [1, 2]
        assert entry["current_hash"] == "h2"
        assert state["foreign_writes"] == {"blue": 1}

    def test_run_entry_tracks_first_before_and_last_after(self) -> None:
        events = [
            _ev(
                1,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-001",
                    "action": "created",
                    "before_hash": None,
                    "after_hash": "h1",
                },
            ),
            _ev(
                2,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-001",
                    "action": "updated",
                    "before_hash": "h1",
                    "after_hash": "h2",
                },
            ),
            _ev(
                3,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-001",
                    "action": "updated",
                    "before_hash": "h2",
                    "after_hash": "h3",
                },
            ),
        ]
        state = apply(ElementVersionsProjection(blob_exists=lambda _h: True), events)

        run_el = state["runs"]["R1"]["elements"]["MOD-001"]
        assert run_el["first_before_hash"] is None
        assert run_el["last_after_hash"] == "h3"
        assert run_el["actions"] == ["created", "updated", "updated"]

    def test_multiple_elements_in_one_run(self) -> None:
        events = [
            _ev(
                1,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-001",
                    "action": "created",
                    "before_hash": None,
                    "after_hash": "h1",
                },
            ),
            _ev(
                2,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-002",
                    "action": "created",
                    "before_hash": None,
                    "after_hash": "h2",
                },
            ),
        ]
        state = apply(ElementVersionsProjection(blob_exists=lambda _h: True), events)
        assert set(state["runs"]["R1"]["elements"].keys()) == {"MOD-001", "MOD-002"}


@verifies("COM-1596")
class TestForeignWrites:
    """"""

    def test_only_owner_event_with_blob_is_a_version(self) -> None:
        def payload(h, **extra):
            return {
                "element_id": "MOD-001",
                "action": "updated",
                "after_hash": h,
                **extra,
            }

        events = [
            _ev(1, "element/changed", payload=payload("h1")),
            _ev(2, "element/changed", payload=payload("h2", copy="green")),
            _ev(3, "element/changed", payload=payload("missing")),
            _ev(4, "element/changed", payload=payload("h4", foreign=True)),
        ]
        sent: list = []
        proj = ElementVersionsProjection(
            blob_exists=lambda h: h != "missing",
            on_foreign_write=lambda kind, p: sent.append((kind, p)),
        )
        state = apply(proj, events)
        assert [v["seq"] for v in state["elements"]["MOD-001"]["versions"]] == [1]
        assert state["foreign_writes"] == {"green": 1, "blue": 2}
        assert sorted(p["writer"] for _k, p in sent) == ["blue", "green"]
        assert {k for k, _p in sent} == {"journal/foreign-write"}
        apply(proj, [], state)  # refold: nothing is journalled twice
        assert len(sent) == 2


class TestDeterminism:
    def test_folding_the_same_events_twice_yields_identical_state(self) -> None:
        events = [
            _ev(
                1,
                "element/changed",
                run_id="R1",
                agent="pm",
                payload={
                    "element_id": "MOD-001",
                    "action": "created",
                    "before_hash": None,
                    "after_hash": "h1",
                },
            ),
            _ev(
                2,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-002",
                    "action": "created",
                    "before_hash": None,
                    "after_hash": "h2",
                },
            ),
            _ev(
                3,
                "element/changed",
                run_id="R1",
                agent="coding",
                payload={
                    "element_id": "MOD-001",
                    "action": "updated",
                    "before_hash": "h1",
                    "after_hash": "h3",
                },
            ),
        ]
        state1 = apply(ElementVersionsProjection(blob_exists=lambda _h: True), events)
        state2 = apply(ElementVersionsProjection(blob_exists=lambda _h: True), events)
        assert _norm(state1) == _norm(state2)

    def test_incremental_fold_via_cache_matches_full_fold(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # COM-1596: owner versions need a blob; deletion is metadata. Keep
        # reporting outside this cache-equivalence check so the fold's own
        # diagnostics do not append events between the two reads.
        projection = ElementVersionsProjection(on_foreign_write=lambda *_: None)
        monkeypatch.setitem(PROJECTIONS, "element_versions", projection)
        from src.storage.content_store import ContentStore

        blobs = ContentStore(tmp_path)
        h1, h2 = blobs.put("first"), blobs.put("second")
        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        writer = JournalWriter(tmp_path)
        writer.append(
            "element/changed",
            {
                "element_id": "MOD-001",
                "copy": "blue",
                "action": "created",
                "before_hash": None,
                "after_hash": h1,
            },
            run_id="R1",
            agent="pm",
        )
        writer.append(
            "element/changed",
            {
                "element_id": "MOD-001",
                "copy": "blue",
                "action": "updated",
                "before_hash": h1,
                "after_hash": h2,
            },
            run_id="R1",
            agent="pm",
        )

        state_via_cache = get_projection(tmp_path, "element_versions")

        from src.journal.reader import JournalReader

        full_state = apply(projection, JournalReader(tmp_path).iter_events())
        assert _norm(state_via_cache) == _norm(full_state)

        writer.append(
            "element/changed",
            {
                "element_id": "MOD-001",
                "copy": "blue",
                "action": "deleted",
                "before_hash": h2,
                "after_hash": None,
            },
            run_id="R1",
            agent="pm",
        )

        state_via_cache_2 = get_projection(tmp_path, "element_versions")
        full_state_2 = apply(projection, JournalReader(tmp_path).iter_events())
        assert _norm(state_via_cache_2) == _norm(full_state_2)
        assert state_via_cache_2["elements"]["MOD-001"]["current_hash"] == h2
        assert state_via_cache_2["foreign_writes"] == {"blue": 1}
