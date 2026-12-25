"""Tests for the append-only journal writer/reader (src/journal)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

pytestmark = pytest.mark.usefixtures("bound_project")
from pydantic import ValidationError

from src.config.project_runtime_paths import project_runtime_dir
from src.journal import store
from src.journal.models import (
    JournalEvent,
    JournalPrivacyError,
    check_privacy,
    is_known_kind,
)
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter


class TestJournalEventValidation:
    """Kind pattern, payload JSON-serializability, and basic defaults."""

    def test_valid_kind_accepted(self) -> None:
        event = JournalEvent(seq=1, ts="2026-09-18T10:00:00.000Z", kind="run/start")
        assert event.kind == "run/start"

    def test_known_kind_helper(self) -> None:
        assert is_known_kind("run/start") is True
        assert is_known_kind("bogus/kind") is False

    def test_unknown_but_well_formed_kind_accepted_by_model(self) -> None:
        # Unknown kinds are accepted as long as they match the pattern (extensibility).
        event = JournalEvent(seq=1, ts="2026-09-18T10:00:00.000Z", kind="custom/thing")
        assert event.kind == "custom/thing"
        assert is_known_kind("custom/thing") is False

    @pytest.mark.parametrize(
        "bad_kind",
        [
            "Run/Start",
            "run",
            "run/",
            "/start",
            "run/start/extra",
            "run_start",
            "1un/start",
        ],
    )
    def test_invalid_kind_rejected(self, bad_kind: str) -> None:
        with pytest.raises(ValidationError):
            JournalEvent(seq=1, ts="2026-09-18T10:00:00.000Z", kind=bad_kind)

    def test_payload_must_be_json_serializable(self) -> None:
        with pytest.raises(ValidationError):
            JournalEvent(
                seq=1,
                ts="2026-09-18T10:00:00.000Z",
                kind="run/start",
                payload={"bad": {1, 2, 3}},  # a set is not JSON-serializable
            )

    def test_payload_json_serializable_ok(self) -> None:
        event = JournalEvent(
            seq=1,
            ts="2026-09-18T10:00:00.000Z",
            kind="run/start",
            payload={"label": "root", "count": 3, "nested": {"a": [1, 2]}},
        )
        assert event.payload["label"] == "root"

    def test_seq_must_be_at_least_one(self) -> None:
        with pytest.raises(ValidationError):
            JournalEvent(seq=0, ts="2026-09-18T10:00:00.000Z", kind="run/start")

    def test_defaults(self) -> None:
        event = JournalEvent(seq=1, ts="2026-09-18T10:00:00.000Z", kind="run/start")
        assert event.run_id is None
        assert event.parent_run_id is None
        assert event.agent is None
        assert event.elements == []
        assert event.env is None
        assert event.payload == {}


class TestPrivacyGuard:
    """check_privacy scope and forbidden-key detection."""

    def test_llm_call_finished_with_messages_raises(self) -> None:
        with pytest.raises(JournalPrivacyError):
            check_privacy(
                "llm/call-finished", {"messages": [{"role": "user", "content": "hi"}]}
            )

    def test_llm_call_finished_case_insensitive_key(self) -> None:
        with pytest.raises(JournalPrivacyError):
            check_privacy("llm/call-finished", {"Messages": ["x"]})

    def test_prompt_assembled_with_prompt_raises(self) -> None:
        with pytest.raises(JournalPrivacyError):
            check_privacy("prompt/assembled", {"prompt": "do the thing"})

    def test_llm_call_finished_with_metrics_ok(self) -> None:
        # No error: only allowed metrics keys are present.
        check_privacy(
            "llm/call-finished",
            {
                "prompt_tokens": 10,
                "completion_tokens": 20,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "cost_usd": 0.01,
                "duration_ms": 120,
                "model": "x",
                "profile": "y",
                "attempt": 1,
                "status": "ok",
            },
        )

    def test_non_llm_kind_with_forbidden_key_ok(self) -> None:
        # The guard is scoped to llm/* and prompt/assembled only.
        check_privacy("tool/call", {"content": "not covered by the guard here"})

    def test_writer_append_raises_privacy_error_and_writes_nothing(
        self, tmp_path: Path
    ) -> None:
        writer = JournalWriter(tmp_path)
        with pytest.raises(JournalPrivacyError):
            writer.append("llm/call-finished", {"response": "leaked text"})
        journal_dir = tmp_path / "journal"
        month_files = list(journal_dir.glob("*.jsonl")) if journal_dir.exists() else []
        assert month_files == []


class TestJournalWriterBasics:
    """Store creation and seq assignment (COM-556: the store is the only write path)."""

    @verifies("COM-377", note="#AC-5")
    def test_creates_store_lazily_and_writes_no_jsonl(self, tmp_path: Path) -> None:
        """"""
        db = store.db_path(tmp_path)
        writer = JournalWriter(tmp_path)
        assert not db.exists()

        writer.append("run/start", {"label": "root"}, run_id="R1")

        assert db.is_file()
        assert list(tmp_path.glob("journal/*.jsonl")) == []
        [record] = store.load_events(tmp_path)
        assert record.kind == "run/start"
        assert record.seq == 1
        assert record.run_id == "R1"

    def test_seq_increments(self, tmp_path: Path) -> None:
        writer = JournalWriter(tmp_path)
        e1 = writer.append("run/start", run_id="R1")
        e2 = writer.append("agent/start", run_id="R1", agent="pm")
        e3 = writer.append("agent/end", run_id="R1", agent="pm")
        assert [e1.seq, e2.seq, e3.seq] == [1, 2, 3]

    def test_context_manager_and_close_are_safe(self, tmp_path: Path) -> None:
        with JournalWriter(tmp_path) as writer:
            writer.append("run/start", run_id="R1")
        writer.close()  # no-op, must not raise

    def test_seq_continues_across_month_rollover(self, tmp_path: Path) -> None:
        writer = JournalWriter(tmp_path)
        e1 = writer.append("run/start", run_id="R1", ts="2026-01-31T23:59:59.000Z")
        e2 = writer.append("run/end", run_id="R1", ts="2026-02-01T00:00:01.000Z")

        assert e1.seq == 1
        assert e2.seq == 2
        assert [(e.seq, e.ts[:10]) for e in JournalReader(tmp_path).iter_events()] == [
            (1, "2026-01-31"),
            (2, "2026-02-01"),
        ]


class TestJournalRecovery:
    """Seq resumes from the store; a truncated jsonl line is skipped by the migration reader."""

    @verifies("COM-377", note="#AC-5")
    def test_truncated_trailing_line_is_skipped_and_seq_resumes(
        self, tmp_path: Path
    ) -> None:
        """"""
        writer = JournalWriter(tmp_path)
        for i in range(4):
            writer.append("agent/start", run_id="R1", agent=f"a{i}")

        # A fresh writer instance (no in-memory state) resumes seq from the store.
        e5 = JournalWriter(tmp_path).append("agent/end", run_id="R1", agent="a0")
        assert e5.seq == 5
        assert [e.seq for e in JournalReader(tmp_path).iter_events()] == [1, 2, 3, 4, 5]

        # jsonl is only the migration source and the reader no longer scans it,
        # so a crash-truncated trailing line never reaches the events read.
        journal_dir = tmp_path / "journal"
        journal_dir.mkdir()
        lines = [
            json.dumps(e.model_dump(mode="json")) for e in store.load_events(tmp_path)
        ]
        (journal_dir / f"{e5.ts[:10]}.jsonl").write_text(
            "\n".join(lines) + '\n{"seq": 6, "kind":\n', encoding="utf-8"
        )
        reader = JournalReader(tmp_path)
        assert [e.seq for e in reader.iter_events()] == [1, 2, 3, 4, 5]
        assert JournalWriter(tmp_path).append("agent/end", run_id="R1").seq == 6


class TestJournalConcurrency:
    """Two writer instances alternating appends must never collide or go backwards."""

    def test_two_writers_interleaved_strictly_increasing_seq(
        self, tmp_path: Path
    ) -> None:
        w1 = JournalWriter(tmp_path)
        w2 = JournalWriter(tmp_path)
        seqs = []
        for i in range(10):
            writer = w1 if i % 2 == 0 else w2
            event = writer.append("tool/call", {"i": i}, run_id="R1")
            seqs.append(event.seq)

        assert seqs == list(range(1, 11))
        assert len(set(seqs)) == 10  # no duplicates

        reader = JournalReader(tmp_path)
        events = list(reader.iter_events())
        assert [e.seq for e in events] == list(range(1, 11))


class TestJournalReaderFilters:
    """kind/run_id/agent/element/since/until/min_seq filters, tail(), last_seq()."""

    @staticmethod
    def _seed(tmp_path: Path) -> None:
        writer = JournalWriter(tmp_path)
        writer.append(
            "run/start",
            {"label": "root"},
            run_id="R1",
            agent="pm",
            ts="2026-01-01T00:00:00.000Z",
        )
        writer.append(
            "agent/start",
            run_id="R1",
            agent="analyst",
            elements=["MOD-001"],
            ts="2026-01-01T00:00:01.000Z",
        )
        writer.append(
            "status/transition",
            {
                "element_id": "MOD-001",
                "old_status": "draft",
                "new_status": "reviewed",
                "by": "analyst",
            },
            run_id="R1",
            agent="analyst",
            elements=["MOD-001"],
            ts="2026-01-01T00:00:02.000Z",
        )
        writer.append(
            "run/end",
            {"status": "ok"},
            run_id="R1",
            ts="2026-01-02T00:00:00.000Z",
        )
        writer.append(
            "run/start",
            {"label": "root2"},
            run_id="R2",
            agent="pm",
            ts="2026-01-03T00:00:00.000Z",
        )

    def test_filter_by_kinds(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        # The seed predates the hot window, which a kinds-only read is limited
        # to (COM-1228); since_ts reads the store's kind filter directly.
        events = list(
            reader.iter_events(kinds=["run/start"], since_ts="2026-01-01T00:00:00.000Z")
        )
        assert [e.kind for e in events] == ["run/start", "run/start"]

    def test_filter_by_run_id(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(run_id="R2"))
        assert len(events) == 1
        assert events[0].run_id == "R2"

    def test_filter_by_agent(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(agent="analyst"))
        assert len(events) == 2
        assert all(e.agent == "analyst" for e in events)

    def test_filter_by_element(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(element="MOD-001"))
        assert len(events) == 2

    def test_filter_by_since_and_until_ts(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        since = list(reader.iter_events(since_ts="2026-01-02T00:00:00.000Z"))
        assert len(since) == 2  # run/end + second run/start

        until = list(reader.iter_events(until_ts="2026-01-01T00:00:01.000Z"))
        assert len(until) == 2  # first run/start + agent/start

    def test_filter_by_min_seq(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(min_seq=4))
        assert [e.seq for e in events] == [4, 5]

    def test_tail(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        last_two = reader.tail(2)
        assert [e.seq for e in last_two] == [4, 5]

    def test_tail_more_than_available_returns_all(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        assert len(reader.tail(100)) == 5

    def test_tail_zero_or_negative_is_empty(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        assert reader.tail(0) == []
        assert reader.tail(-3) == []

    def test_last_seq(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        assert reader.last_seq() == 5

    def test_last_seq_empty_journal(self, tmp_path: Path) -> None:
        reader = JournalReader(tmp_path)
        assert reader.last_seq() == 0

    def test_iter_events_empty_journal(self, tmp_path: Path) -> None:
        reader = JournalReader(tmp_path)
        assert list(reader.iter_events()) == []


@verifies("COM-377")
class TestIncrementalProjectionRefresh:
    """"""

    @pytest.fixture(autouse=True)
    def _bound(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src import tracing
        from src.journal.projections.element_versions import ElementVersionsProjection

        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
        # owner versions with a blob, so the fold journals no foreign-write (COM-1596)
        monkeypatch.setattr(
            ElementVersionsProjection, "_has_blob", lambda self, sha: True
        )
        monkeypatch.setattr(store, "_blob_stored", lambda project, sha: True)

    @staticmethod
    def _append(project: Path, n: int) -> int:
        writer = JournalWriter(project)
        event = None
        for i in range(n):
            event = writer.append(
                "element/changed",
                {
                    "element_id": f"COM-{i}",
                    "action": "update",
                    "copy": "blue",
                    "after_hash": f"h{i}",
                },
            )
        return event.seq

    @staticmethod
    def _spy(monkeypatch, project_path: Path):
        calls: list[int | None] = []
        target = project_path.resolve()
        original = JournalReader.iter_events

        def _iter_events(reader, **kwargs):
            if Path(reader._project_path).resolve() == target:
                calls.append(kwargs.get("min_seq"))
            yield from original(reader, **kwargs)

        monkeypatch.setattr(JournalReader, "iter_events", _iter_events)
        return calls

    @verifies("COM-377", note="#AC-3")
    def test_projection_refresh_reads_only_tail(self, tmp_path: Path, monkeypatch):
        """"""
        from src.journal.projections import (
            PROJECTIONS,
            apply,
            get_projection,
            save_projection,
        )

        self._append(tmp_path, 20)
        cached_seq = save_projection(tmp_path, "element_versions")["last_seq"]
        calls = self._spy(monkeypatch, tmp_path)
        last_seq = self._append(tmp_path, 3)
        state = get_projection(tmp_path, "element_versions")
        assert calls and all(m == cached_seq + 1 for m in calls)
        projection = PROJECTIONS["element_versions"]
        full = apply(
            projection,
            (
                e
                for e in JournalReader(tmp_path).iter_events()
                if e.seq <= state["last_seq"]
            ),
            projection.initial(),
        )
        assert state["last_seq"] == last_seq
        assert json.loads(json.dumps(state)) == json.loads(json.dumps(full))

    @verifies("COM-1046", note="#AC-1")
    def test_rebuild_projection_from_scratch(self, tmp_path: Path, monkeypatch):
        """"""
        from src.journal.projections import cache as cache_mod
        from src.journal.projections import save_projection

        monkeypatch.setattr(cache_mod, "FOLD_CHUNK", 2)
        # the first save's missing-slot incident (COM-2734) would add a sixth event
        monkeypatch.setattr(
            cache_mod.ProjectionCache, "_report_missing_slot", lambda *a: None
        )
        self._append(tmp_path, 5)
        # Spy on this project only: a rebuild left running by an earlier test in
        # the serial run reports through the same module functions (REQ-216).
        own = tmp_path.resolve()
        phases: list[str] = []

        def _report(project, _key, phase, _folded):
            if Path(project).resolve() == own:
                phases.append(phase)

        monkeypatch.setattr(cache_mod, "_report_rebuild", _report)
        since: list[str | None] = []
        original = JournalReader.iter_events

        def _iter_events(reader, **kwargs):
            if reader._project_path.resolve() == own:
                since.append(kwargs.get("since_ts"))
            yield from original(reader, **kwargs)

        monkeypatch.setattr(JournalReader, "iter_events", _iter_events)
        save_projection(tmp_path, "element_versions")  # a read reports no rebuild
        assert phases == ["progress", "progress", "done"]
        assert since and all(s is not None for s in since)

    @verifies("COM-2133", note="#AC-1")
    def test_rebuild_equals_incremental(self, tmp_path: Path):
        """"""
        from src.journal.projections import (
            get_projection,
            rebuild_projection_tables,
            save_projection,
        )
        from src.tracing import drain_op_events

        self._append(tmp_path, 3)
        save_projection(tmp_path, "element_versions")
        self._append(tmp_path, 4)
        save_projection(tmp_path, "element_versions")
        # a first save journals a report event; a later save settles it
        drain_op_events()
        kept = save_projection(tmp_path, "element_versions")
        rebuilt = rebuild_projection_tables(tmp_path, "element_versions")
        assert kept["last_seq"] > 0
        assert json.loads(json.dumps(rebuilt)) == json.loads(json.dumps(kept))
        assert get_projection(tmp_path, "element_versions") == rebuilt

    @verifies("COM-377", note="#AC-4")
    def test_projection_refresh_skips_read_when_seq_unchanged(
        self, tmp_path: Path, monkeypatch
    ):
        """"""
        from src.journal.projections import get_projection, save_projection
        from src.tracing import drain_op_events

        self._append(tmp_path, 10)
        save_projection(tmp_path, "element_versions")
        drain_op_events()  # the first save journals a report event
        save_projection(tmp_path, "element_versions")
        first = get_projection(tmp_path, "element_versions")
        calls = self._spy(monkeypatch, tmp_path)
        second = get_projection(tmp_path, "element_versions")
        assert calls == []
        assert second == first


@verifies("COM-377", note="events fold in seq order, never in ts order.")
class TestProjectionFoldKey:
    """"""

    @pytest.fixture(autouse=True)
    def _bound(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src import tracing
        from src.journal.projections.element_versions import ElementVersionsProjection

        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
        # owner versions with a blob, so the fold journals no foreign-write (COM-1596)
        monkeypatch.setattr(
            ElementVersionsProjection, "_has_blob", lambda self, sha: True
        )
        monkeypatch.setattr(store, "_blob_stored", lambda project, sha: True)

    @staticmethod
    def _out_of_order(project: Path, early_ts: str | None = None) -> None:
        writer = JournalWriter(project)
        writer.append(
            "element/changed",
            {"element_id": "A", "action": "update", "copy": "blue", "after_hash": "h"},
        )
        writer.append(
            "element/changed",
            {"element_id": "B", "action": "update", "copy": "blue", "after_hash": "h"},
            ts=early_ts or "2000-01-01T00:00:00.000Z",
        )

    def test_projection_fold_key_is_seq(self, tmp_path: Path) -> None:
        self._out_of_order(tmp_path)
        events = store.load_events(tmp_path, since_ts="1999-01-01T00:00:00.000Z")
        assert [e.seq for e in events] == sorted(e.seq for e in events)

    def test_projection_ts_out_of_order_cold_equals_full(self, tmp_path: Path) -> None:
        from src.journal.projections import PROJECTIONS, apply, get_projection
        from src.journal.reader import hot_window_since

        self._out_of_order(
            tmp_path, early_ts=hot_window_since()[:10] + "T00:00:01.000Z"
        )
        cold = get_projection(tmp_path, "element_versions")
        projection = PROJECTIONS["element_versions"]
        full = apply(
            projection,
            (
                e
                for e in JournalReader(tmp_path).iter_events()
                if e.seq <= cold["last_seq"]
            ),
            projection.initial(),
        )
        assert json.loads(json.dumps(cold)) == json.loads(json.dumps(full))

    def test_projection_after_appends_live_copy(self, tmp_path: Path) -> None:
        """Tail path: a late-written early-ts record folds last, same as a cold fold."""
        from src.journal.projections import (
            PROJECTIONS,
            apply,
            get_projection,
            save_projection,
        )

        writer = JournalWriter(tmp_path)
        writer.append(
            "element/changed",
            {"element_id": "A", "action": "update", "copy": "blue", "after_hash": "h"},
        )
        save_projection(tmp_path, "element_versions")
        writer.append(
            "element/changed",
            {"element_id": "B", "action": "update", "copy": "blue", "after_hash": "h"},
            ts="2000-01-01T00:00:00.000Z",
        )
        writer.append(
            "element/changed",
            {"element_id": "A", "action": "update", "copy": "blue", "after_hash": "h"},
        )
        tail = get_projection(tmp_path, "element_versions")
        projection = PROJECTIONS["element_versions"]
        full = apply(
            projection,
            (
                e
                for e in JournalReader(tmp_path).iter_events()
                if e.seq <= tail["last_seq"]
            ),
            projection.initial(),
        )
        assert json.loads(json.dumps(tail)) == json.loads(json.dumps(full))


@verifies("COM-1553", note="fold validates touched records, one table per batch.")
class TestRunMetricsFold:
    """"""

    @staticmethod
    def _events(n: int) -> list[JournalEvent]:
        return [
            JournalEvent(
                seq=i + 1,
                ts="2026-10-19T10:00:00.000Z",
                kind="run/start",
                payload={"task_id": f"T{i % 5}", "attempt": 1},
            )
            for i in range(n)
        ]

    def test_run_metrics_fold_builds_table_once_per_batch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.journal.projections import run_metrics as mod
        from src.journal.projections.base import apply

        calls: list[int] = []
        real = mod.run_metrics
        monkeypatch.setattr(
            mod, "run_metrics", lambda recs: (calls.append(len(recs)), real(recs))[1]
        )
        proj = mod.RunMetricsProjection()
        state = apply(proj, self._events(20))
        assert len(calls) <= 1
        assert "table_stale" not in state

    def test_run_metrics_fold_byte_identical(self) -> None:
        from src.journal.projections import run_metrics as mod
        from src.journal.projections.base import apply

        proj = mod.RunMetricsProjection()
        events = self._events(30)
        whole = apply(proj, events)
        split = apply(proj, events[15:], apply(proj, events[:15]))
        assert json.dumps(whole, sort_keys=True) == json.dumps(split, sort_keys=True)

    def test_run_metrics_fold_validates_touched_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.journal.projections import run_metrics as mod
        from src.journal.projections.base import apply
        from src.task_data.task_record import TaskRecord

        proj = mod.RunMetricsProjection()
        state = apply(proj, self._events(50))
        calls: list[int] = []
        real = TaskRecord.model_validate.__func__
        monkeypatch.setattr(
            TaskRecord,
            "model_validate",
            classmethod(lambda cls, *a, **k: (calls.append(1), real(cls, *a, **k))[1]),
        )
        proj.fold(state, self._events(1)[0].model_copy(update={"seq": 99}))
        # constant per event, independent of the 5 accumulated records
        assert 1 <= len(calls) < 5

    @pytest.mark.perf
    def test_run_metrics_fold_tail_time(self) -> None:
        import time

        from src.journal.projections import run_metrics as mod
        from src.journal.projections.base import apply

        proj = mod.RunMetricsProjection()
        state = apply(proj, self._events(2000))
        tail = [
            e.model_copy(update={"seq": 5000 + i})
            for i, e in enumerate(self._events(6000))
        ]
        start = time.monotonic()
        apply(proj, tail, state)
        assert time.monotonic() - start < 5.0

    @pytest.mark.perf
    def test_run_metrics_startup_journal_fold_time(self) -> None:
        import time

        from src.journal.projections import run_metrics as mod
        from src.journal.projections.base import apply

        start = time.monotonic()
        apply(mod.RunMetricsProjection(), self._events(6000))
        assert time.monotonic() - start < 10.0


@verifies("COM-377", note="divergence guard over seq-ordered folds.")
class TestProjectionFoldGuard:
    """"""

    @pytest.fixture(autouse=True)
    def _bound(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src import tracing

        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())

    def test_projection_after_appends_live_copy(self, tmp_path: Path) -> None:
        from src.journal.projections import PROJECTIONS
        from src.journal.projections.cache import compare_projection_folds

        TestProjectionFoldKey._out_of_order(tmp_path)
        events = list(JournalReader(tmp_path).iter_events())
        assert compare_projection_folds(PROJECTIONS["element_versions"], events)

    def test_ts_out_of_order_journaled_once(self, tmp_path: Path) -> None:
        from src.journal.projections import PROJECTIONS
        from src.journal.projections.cache import compare_projection_folds

        TestProjectionFoldKey._out_of_order(tmp_path)
        events = list(JournalReader(tmp_path).iter_events())
        for _ in range(2):
            compare_projection_folds(PROJECTIONS["element_versions"], events, tmp_path)
        found = [
            e
            for e in JournalReader(tmp_path).iter_events()
            if e.kind == "journal/ts-out-of-order"
        ]
        assert len(found) == 1
        assert found[0].payload["seq"] == 2


@verifies("COM-1596", note="MOD-004.count_owner_versions over a fixture journal.")
class TestForeignWriteFold:
    """"""

    @pytest.fixture(autouse=True)
    def _bound(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src import tracing

        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())

    @staticmethod
    def _changed(writer: JournalWriter, element_id: str, after_hash: str) -> None:
        writer.append(
            "element/changed",
            {
                "element_id": element_id,
                "action": "updated",
                "copy": "blue",
                "after_hash": after_hash,
            },
        )

    def _fold(self, project: Path) -> tuple[dict, list[JournalEvent]]:
        from src.journal.projections import save_projection

        state = save_projection(project, "element_versions")  # a read journals nothing
        records = [
            e
            for e in JournalReader(project).iter_events()
            if e.kind == "journal/foreign-write"
        ]
        return state, records

    @verifies(
        "COM-1595",
        note="AC-20: 100 blob-less element/changed fold to 0 versions, one record.",
    )
    def test_foreign_write_fold_blobless_events_are_metadata(
        self, tmp_path: Path
    ) -> None:
        """"""
        writer = JournalWriter(tmp_path)
        for i in range(100):
            self._changed(writer, f"COM-{i}", f"{i:064x}")
        state, records = self._fold(tmp_path)
        assert state["elements"] == {}
        assert [(r.payload["writer"], r.payload["count"]) for r in records] == [
            ("blue", 100)
        ]

    def test_foreign_write_fold_100_owner_blob_counts(self, tmp_path: Path) -> None:
        from src.storage.content_store import ContentStore

        writer = JournalWriter(tmp_path)
        for i in range(100):
            self._changed(writer, "COM-1", f"{i:064x}")
        sha = ContentStore(tmp_path, subdir="blobs").put("# COM-1\n")
        self._changed(writer, "COM-1", sha)
        state, records = self._fold(tmp_path)
        assert [v["after_hash"] for v in state["elements"]["COM-1"]["versions"]] == [
            sha
        ]
        assert [(r.payload["writer"], r.payload["count"]) for r in records] == [
            ("blue", 100)
        ]
        # a refold with no new events journals nothing again
        _state, again = self._fold(tmp_path)
        assert len(again) == 1


@verifies("COM-1595")
def test_guard_journal_owner_stamps_writer_and_marks_foreign(tmp_path):
    """"""
    from src.journal.models import JournalEvent, now_ts
    from src.journal.store import guard_journal_owner

    event = JournalEvent(
        seq=1,
        ts=now_ts(),
        kind="element/changed",
        payload={"element_id": "REQ-1", "after_hash": "0" * 64, "copy": "green:abc"},
    )
    guarded = guard_journal_owner(tmp_path, event)
    assert guarded is not None
    assert guarded.payload["foreign"] is True
    assert {"project", "copy", "pid", "revision"} <= set(guarded.payload["writer_id"])
    again = guard_journal_owner(tmp_path, guarded)
    assert again.payload["writer_id"] == guarded.payload["writer_id"]


@verifies("COM-1595", note="MOD-004.guard_journal_owner.")
class TestGuardJournalOwnerAcceptance:
    """"""

    @pytest.fixture(autouse=True)
    def _bound(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src import tracing

        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())

    @staticmethod
    def _event(**payload):
        from src.journal.models import JournalEvent, now_ts

        return JournalEvent(seq=1, ts=now_ts(), kind="element/changed", payload=payload)

    def test_foreign_writer_dropped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-21: a non-owner append adds 0 live records; owner records carry the writer identity."""
        from src.journal.store import append_event, guard_journal_owner, load_events

        foreign = {"project": "other", "copy": "blue", "pid": 1, "revision": "r"}
        event = self._event(element_id="REQ-1", project="t", writer_id=foreign)
        assert guard_journal_owner(tmp_path, event) is None
        append_event(tmp_path, event)
        assert load_events(tmp_path) == []
        # another live process owns the store: this process's append never reaches events.db
        monkeypatch.setattr(store, "journal_owner_pid", lambda _p: os.getpid() + 1)
        append_event(tmp_path, self._event(element_id="REQ-2", copy="blue"))
        assert load_events(tmp_path) == []
        monkeypatch.undo()
        monkeypatch.setenv("SPEC_EDITOR_REVISION", "rev123")
        stored = append_event(tmp_path, self._event(element_id="REQ-3", copy="blue"))
        writer = stored.payload["writer_id"]
        assert {"project", "copy", "pid", "revision"} <= set(writer)
        assert (writer["copy"], writer["pid"], writer["revision"]) == (
            "blue",
            os.getpid(),
            "rev123",
        )
        # the spilled REQ-2 reaches events.db only through the owner's drain, after REQ-3's guard
        assert load_events(tmp_path)[-1].payload["element_id"] == "REQ-3"

    def test_green_startup_no_foreign_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-18: a green candidate start-up appends 0 element/changed to the blue store."""
        from src.journal.store import guard_journal_owner, load_events

        blue = tmp_path
        green = tmp_path / "green-copy"
        green.mkdir()
        (green / "project.yaml").write_text("key: t\n", encoding="utf-8")
        monkeypatch.setenv("SPEC_EDITOR_COPY", "green")
        monkeypatch.setenv("SPEC_EDITOR_REVISION", "abcdef1234567890")
        JournalWriter(green).append(
            "element/changed", {"element_id": "REQ-1", "after_hash": "0" * 64}
        )
        assert [e for e in load_events(blue) if e.kind == "element/changed"] == []
        (own,) = [e for e in load_events(green) if e.kind == "element/changed"]
        assert own.payload["foreign"] is True
        assert own.payload["writer_id"]["copy"] == "green:abcdef123456"
        guarded = guard_journal_owner(
            blue, self._event(element_id="REQ-1", after_hash="0" * 64, copy="green:abc")
        )
        assert guarded is not None and guarded.payload["foreign"] is True

    def test_spill_drain_foreign_dropped(self, tmp_path: Path) -> None:
        """AC-22: a spilled record keeps its writer identity; non-owner records are dropped on drain."""
        from src.journal.store import (
            append_event,
            drain_journal_spill,
            load_events,
            spill_event,
        )

        green = {"project": "t", "copy": "green:abc", "pid": 2, "revision": "r"}
        other = {"project": "other", "copy": "blue", "pid": 3, "revision": "r"}
        owner = {"project": "t", "copy": "blue", "pid": 4, "revision": "r0"}
        spill_event(tmp_path, self._event(element_id="A-1", writer_id=green))
        spill_event(tmp_path, self._event(element_id="B-1", writer_id=other))
        spill_event(
            tmp_path, self._event(element_id="C-1", copy="blue", writer_id=owner)
        )
        append_event(tmp_path, self._event(element_id="D-1", copy="blue"))
        drain_journal_spill(tmp_path)
        events = {e.payload.get("element_id"): e for e in load_events(tmp_path)}
        assert "A-1" not in events and "B-1" not in events
        assert events["C-1"].payload["writer_id"] == owner


@verifies("COM-1407")
def test_iter_events_element_indexed(tmp_path: Path) -> None:
    """"""
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "a"}, run_id="R1", elements=["REQ-1", "COM-2"])
    writer.append("run/start", {"label": "b"}, run_id="R1", elements=["COM-2"])
    writer.append("run/start", {"label": "c"}, run_id="R1")
    reader = JournalReader(tmp_path)
    assert [e.payload["label"] for e in reader.iter_events(element="COM-2")] == [
        "a",
        "b",
    ]
    assert [e.payload["label"] for e in reader.iter_events(element="REQ-1")] == ["a"]
    conn = store.connect(tmp_path, create=False)
    try:
        plan = " ".join(
            r[3]
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT seq FROM journal_event_elements WHERE element_id = ?",
                ("COM-2",),
            )
        )
    finally:
        conn.close()
    assert "PRIMARY KEY" in plan


@verifies("COM-2136", note="#AC-1 — MOD-004.consolidate_journal_store")
def test_consolidate_journal_store_one_database(tmp_path: Path) -> None:
    """"""
    import sqlite3

    from src.journal.projections import save_projection
    from src.tracing import drain_op_events

    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "a"}, run_id="R1", elements=["COM-1"])
    save_projection(tmp_path, "element_versions")
    drain_op_events()  # the save journals its missing-slot incident (COM-2734)
    kinds = [e.kind for e in JournalReader(tmp_path).iter_events(min_seq=1)]
    assert kinds[0] == "run/start"

    live = store.db_path(tmp_path)
    conn = sqlite3.connect(live)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert {"journal_events", "journal_projections"} <= tables
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        # large projections keep their state in projection_rows (COM-2221)
        assert conn.execute(
            "SELECT (SELECT COUNT(*) FROM journal_projections)"
            " + (SELECT COUNT(*) FROM projection_rows)"
        ).fetchone()[0]
    finally:
        conn.close()
    # no JSON projection files, no day-files beside the database
    assert not (tmp_path / "journal" / ".projections").exists()
    assert list(tmp_path.glob("journal/*.jsonl")) == []

    # the same reader attaches the one archive file
    archive = live.with_name("journal_archive.db")
    conn = store.connect(tmp_path)
    conn.execute("ATTACH DATABASE ? AS jarch", [str(archive)])
    conn.execute(
        "CREATE TABLE jarch.journal_events "
        "(seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, data TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO jarch.journal_events SELECT seq, ts, data FROM journal_events"
    )
    conn.execute("DELETE FROM journal_events")
    conn.commit()
    conn.execute("DETACH DATABASE jarch")
    assert archive.is_file()
    assert [e.kind for e in JournalReader(tmp_path).iter_events(min_seq=1)] == kinds


@verifies("COM-2137", note="#AC-1 — MOD-004.read_journal")
def test_read_journal_no_jsonl(tmp_path: Path, monkeypatch) -> None:
    """"""
    import builtins

    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "a"}, run_id="R1", elements=["COM-1"])
    writer.append("run/end", run_id="R1")

    opened: list[str] = []
    real_open = builtins.open

    def _spy(file, *args, **kwargs):
        if str(file).endswith(".jsonl"):
            opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _spy)
    monkeypatch.setattr(
        Path,
        "open",
        lambda self, *a, **k: (
            (opened.append(str(self)) if self.suffix == ".jsonl" else None)
            or real_open(self, *a, **k)
        ),
    )
    reader = JournalReader(tmp_path)
    assert len(list(reader.iter_events())) == 2
    assert [e.kind for e in reader.tail(1)] == ["run/end"]
    assert reader.last_seq() == 2
    assert [e.seq for e in reader.iter_events(element="COM-1")] == [1]
    assert not [p for p in opened if "/journal/" in p], opened


@verifies("COM-2136", "COM-2138", note="#AC-1 — MOD-004.report_fts_size")
def test_report_fts_size_next_to_store_size(tmp_path: Path) -> None:
    """ """
    with JournalWriter(tmp_path) as writer:
        writer.append("run/start")
    report = store.report_store_size(tmp_path)
    assert report["store_bytes"] > 0
    assert report["fts_bytes"] >= 0


@verifies("COM-2168")
def test_migrate_duplicate_seq_imported_under_new_seq_and_reported(
    bound_project,
) -> None:
    """Two day files share one seq (SRC-BUG-1292): both events import, the
    second under a new seq, the renumbering is reported and the store enables.


    """
    journal = bound_project / "journal"
    journal.mkdir(exist_ok=True)
    first = JournalEvent(seq=7, ts="2026-10-02T10:00:00.000Z", kind="delivery/note")
    second = JournalEvent(seq=7, ts="2026-10-03T10:00:00.000Z", kind="agent/heartbeat")
    for event in (first, second):
        (journal / f"{event.ts[:10]}.jsonl").write_text(
            json.dumps(event.model_dump(mode="json")) + "\n"
        )

    result = store.migrate_journal_store(bound_project)

    assert result["enabled"]
    assert result["renumbered_seqs"] == [{"from": 7, "to": 8}]
    assert store.is_enabled(bound_project)
    imported = {
        e.seq: e.kind
        for e in store.load_events(bound_project)
        if e.kind in {"delivery/note", "agent/heartbeat"}
    }
    assert imported == {7: "delivery/note", 8: "agent/heartbeat"}


def _write_day_file(journal: Path, event: JournalEvent) -> None:
    journal.mkdir(exist_ok=True)
    (journal / f"{event.ts[:10]}.jsonl").write_text(
        json.dumps(event.model_dump(mode="json")) + "\n"
    )


@verifies("COM-2171", note="#AC-1 — import_missing_events")
def test_consolidate_enabled_store_imports_missing(bound_project) -> None:
    """"""
    from src.journal.consolidation import _verify_inputs

    with JournalWriter(bound_project) as writer:
        writer.append("run/start")
    conn = store.connect(bound_project)
    conn.execute("INSERT OR REPLACE INTO journal_meta VALUES ('store_enabled', '1')")
    conn.commit()
    conn.close()
    assert store.is_enabled(bound_project)
    taken = store.load_events(bound_project)[0].seq
    late = JournalEvent(seq=taken, ts="2026-09-02T10:00:00.000Z", kind="delivery/note")
    _write_day_file(bound_project / "journal", late)
    with pytest.raises(ValueError):
        _verify_inputs(bound_project)

    renumbered = store.import_missing_events(bound_project)

    assert renumbered and renumbered[0]["from"] == taken
    assert "delivery/note" in {e.kind for e in store.load_events(bound_project)}
    _verify_inputs(bound_project)
    assert store.import_missing_events(bound_project) == []


@verifies("COM-2172", note="#AC-1 — report_unimported_events")
def test_migrate_dry_run_unimported_per_file(bound_project) -> None:
    """"""
    with JournalWriter(bound_project) as writer:
        writer.append("run/start")
    event = JournalEvent(seq=99, ts="2026-09-03T10:00:00.000Z", kind="delivery/note")
    _write_day_file(bound_project / "journal", event)
    assert store.unimported_per_file(bound_project) == {"2026-09-03.jsonl": 1}
    store.import_missing_events(bound_project)
    assert store.unimported_per_file(bound_project) == {"2026-09-03.jsonl": 0}


@verifies("COM-2172", note="#AC-2 — expected duration of every step")
def test_dry_run_reports_step_durations(bound_project) -> None:
    """"""
    from src.journal.consolidation import _STEP_RATES, expected_step_durations

    with JournalWriter(bound_project) as writer:
        writer.append("run/start")
    durations = expected_step_durations(bound_project)
    assert set(durations) == set(_STEP_RATES)
    assert all(seconds >= 0 for seconds in durations.values())


@verifies("COM-2177", note="fold_projections_once")
def test_consolidate_folds_projections_once(bound_project) -> None:
    """"""
    from src.journal import reader as reader_mod
    from src.journal.projections import cache as cache_mod
    from src.journal.projections import get_merged_projections
    from src.journal.projections.cache import ProjectionCache

    with JournalWriter(bound_project) as writer:
        writer.append("run/start")
    projections = list(get_merged_projections().values())
    calls = []
    real = cache_mod._native_journal_iter
    cache_mod._native_journal_iter = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
    try:
        result = ProjectionCache(bound_project).rebuild_all(
            projections, reader_mod.JournalReader(bound_project)
        )
    finally:
        cache_mod._native_journal_iter = real
    assert set(result) == {p.key for p in projections}
    assert len(calls) <= 1


@verifies(
    "COM-2176", note="#AC-1 — rebuild_episodic_index stays within the page budget"
)
def test_episodic_rebuild_within_page_budget(bound_project) -> None:
    """"""
    import yaml

    from src.memory.episodic_index import index_bytes, project_indexer
    from src.memory.episodic_policy import EpisodicPolicy

    budget = 262144
    (bound_project / "local.yaml").write_text(
        yaml.safe_dump(
            {"memory": {"episodic": True, "episodic_limits": {"max_bytes": budget}}}
        )
    )
    with JournalWriter(bound_project) as writer:
        for i in range(400):
            writer.append("run/start", {"text": f"token{i} " * 300})
    indexer = project_indexer(bound_project)
    policy = EpisodicPolicy.load(bound_project)
    with indexer.exclusive(), indexer.connection(policy) as conn:
        indexer.rebuild_retained(policy, conn)
        assert index_bytes(conn) <= budget
    rows = (
        store.connect(bound_project)
        .execute("SELECT COUNT(*) FROM journal_events")
        .fetchone()[0]
    )
    assert rows >= 400


@verifies("COM-2176", note="#AC-2 — rebuild_episodic_index indexes newest first, stops")
def test_episodic_rebuild_newest_first_no_trim(bound_project) -> None:
    """
    when the page budget is full, runs no optimize or trim, indexes no deleted row"""
    import yaml

    from src.memory.episodic_index import index_bytes, project_indexer
    from src.memory.episodic_policy import EpisodicPolicy

    budget = 262144
    (bound_project / "local.yaml").write_text(
        yaml.safe_dump(
            {"memory": {"episodic": True, "episodic_limits": {"max_bytes": budget}}}
        )
    )
    total = 1200
    with JournalWriter(bound_project) as writer:
        for i in range(total):
            writer.append("run/start", {"text": f"token{i} " * 300})
    indexer = project_indexer(bound_project)
    policy = EpisodicPolicy.load(bound_project)
    statements: list[str] = []
    with indexer.exclusive(), indexer.connection(policy) as conn:
        conn.set_trace_callback(statements.append)
        indexer.rebuild_retained(policy, conn)
        conn.set_trace_callback(None)
        seqs = sorted(r[0] for r in conn.execute("SELECT seq FROM events"))
        assert index_bytes(conn) <= budget
    # history is larger than the budget: the newest events are indexed, the oldest not
    assert 0 < len(seqs) < total
    assert seqs[-1] == total
    assert seqs == list(range(seqs[0], total + 1))
    # no optimize, no trim, so no row indexed is later deleted
    assert not [s for s in statements if "optimize" in s.lower()]
    assert not [s for s in statements if s.lstrip().upper().startswith("DELETE")]
    inserted = [s for s in statements if s.upper().startswith("INSERT INTO EVENTS ")]
    assert len(inserted) >= len(seqs)


@pytest.mark.perf
@verifies(
    "COM-2172", note="#AC-3 — index step estimate within a factor of two of real time"
)
def test_dry_run_index_step_estimate_factor_two(bound_project) -> None:
    """"""
    import statistics
    import time

    import yaml

    from src.journal.consolidation import expected_step_durations
    from src.memory.episodic_index import project_indexer
    from src.memory.episodic_policy import EpisodicPolicy

    (bound_project / "local.yaml").write_text(
        yaml.safe_dump(
            {"memory": {"episodic": True, "episodic_limits": {"max_bytes": 1048576}}}
        )
    )
    with JournalWriter(bound_project) as writer:
        for i in range(1200):
            writer.append("run/start", {"text": f"token{i} " * 300})
    estimates: list[float] = []
    reals: list[float] = []
    for _ in range(3):
        estimates.append(
            expected_step_durations(bound_project)["rebuild_episodic_index"]
        )
        indexer = project_indexer(bound_project)
        policy = EpisodicPolicy.load(bound_project)
        with indexer.exclusive(), indexer.connection(policy) as conn:
            started = time.perf_counter()
            rows = indexer.rebuild_retained(policy, conn)
            reals.append(time.perf_counter() - started)
        assert rows
    estimate = statistics.median(estimates)
    real = statistics.median(reals)
    assert real / 2 <= estimate <= real * 2


@verifies(
    "COM-2180", note="every connection waits the configured busy timeout, never 0."
)
def test_busy_timeout_all_connections(tmp_path):
    """"""
    path = project_runtime_dir(tmp_path) / "events.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = store.open_journal_connection(path)
    expected = int(store._BUSY_TIMEOUT_S * 1000)
    assert expected >= 5000
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == expected
    token = store.busy_deadline.set(store.time.monotonic() + 0.05)
    try:
        store._rearm_busy(conn)
    finally:
        store.busy_deadline.reset(token)
    again = store.open_journal_connection(path)
    assert again.execute("PRAGMA busy_timeout").fetchone()[0] == expected
    conn.really_close()


@verifies("COM-2180", note="a reader and a writer opening the store while another")
def test_busy_timeout_startup_lock(tmp_path):
    """
    connection briefly holds the write lock both succeed, no «database is locked»."""
    import sqlite3
    import threading
    import time

    path = project_runtime_dir(tmp_path) / "events.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    setup = store.open_journal_connection(path)
    setup.execute("CREATE TABLE t (x INTEGER)")
    setup.execute("PRAGMA journal_mode = WAL")
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    errors: list[BaseException] = []

    def reader():
        try:
            c = store.open_journal_connection(path)
            c.execute("SELECT count(*) FROM t").fetchone()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def writer():
        try:
            c = store.open_journal_connection(path)
            c.execute("INSERT INTO t VALUES (1)")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=f) for f in (reader, writer)]
    for t in threads:
        t.start()
    time.sleep(0.5)
    holder.execute("COMMIT")
    holder.close()
    for t in threads:
        t.join(timeout=20)
    assert not errors, errors
    assert (
        store.open_journal_connection(path)
        .execute("SELECT count(*) FROM t")
        .fetchone()[0]
        == 1
    )


@verifies("COM-2139")
def test_migrate_to_single_store(bound_project) -> None:
    """Migration reports before/after disk use and read times, and rolls back."""
    from src.journal.consolidation import (
        consolidate_journal_store,
        rollback_journal_store,
    )

    journal = bound_project / "journal"
    _write_day_file(
        journal,
        JournalEvent(seq=1, ts="2026-10-02T10:00:00.000Z", kind="delivery/note"),
    )
    report = consolidate_journal_store(bound_project)

    for side in ("before", "after"):
        assert report[side]["disk_bytes"] > 0
        assert set(report[side]["read_ms"]) == {
            "load_card",
            "list_all_elements",
            "delivery_board",
        }
    assert list(journal.glob("*.jsonl")) == []

    rollback_journal_store(bound_project)
    assert (journal / "2026-10-02.jsonl").is_file()


@verifies(
    "COM-732",
    note="one parsed projection copy per process, shared by every thread and call.",
)
def test_single_parsed_copy(tmp_path: Path) -> None:
    """"""
    import threading

    from src.journal.projections import load_projection

    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    JournalWriter(tmp_path).append(
        "element/changed",
        {"element_id": "A", "action": "update", "copy": "blue", "after_hash": "h"},
    )
    first = load_projection(tmp_path, "element_versions")
    seen: list[object] = []
    threads = [
        threading.Thread(
            target=lambda: seen.append(load_projection(tmp_path, "element_versions"))
        )
        for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert load_projection(tmp_path, "element_versions") is first
    assert all(copy is first for copy in seen)


@verifies("COM-1758", "COM-2221", note="#AC-2")
def test_rule_reads_rows_only(bound_project, monkeypatch):
    """drop_superseded_projection_versions leaves current row tables; on a
    project-sized seeded journal, stalled_plan, _rule_plan_needs_deploy and
    _rule_blocked_element read rows through read_projection_rows, no slower
    than before COM-2221."""
    import asyncio
    import shutil
    import statistics
    import time

    from src.extensions.symbols import PluginUnavailableError, plugin_symbol
    from src.journal import projections as projections_mod
    from src.journal import seq_cache
    from src.journal.projections import cache as cache_mod
    from src.journal.projections import (
        drop_superseded_projection_versions,
        get_merged_projections,
        get_projection,
        migrate_projection_tables,
        read_projection_rows,
        save_projection,
    )
    from src.journal.projections.cache import ProjectionCache
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    (bound_project / "aspects").mkdir(parents=True, exist_ok=True)
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        bound_project / "methodology.yaml",
    )
    (bound_project / "local.yaml").write_text(
        "delivery:\n  engine:\n    auto: false\n  workers:\n    auto_start: false\n",
        encoding="utf-8",
    )
    storage = FilesystemStorage(bound_project)
    for eid, status in (
        ("MOD-001", ElementStatus.REVIEWED),
        ("MOD-002", ElementStatus.REVIEWED),
        ("MOD-003", ElementStatus.BLOCKED),
    ):
        storage.write_element(
            Element(
                id=eid,
                aspect="modules",
                element_type="module",
                title=f"Module {eid}",
                content=f"Spec for {eid}",
                status=status,
            )
        )

    writer = JournalWriter(bound_project)
    # Seed a project-sized journal: hundreds of historical elements, tasks and
    # closed plans alongside one stalled plan, one plan needing deploy and one
    # blocked element.
    for n in range(400):
        writer.append(
            "run/start",
            {
                "task_id": f"T{n}",
                "attempt": 1,
                "role": "coder",
                "plan_id": f"P-{n}",
                "coding_mode": "shared_session",
            },
        )
        writer.append(
            "element/changed",
            {"element_id": f"E{n}", "action": "update", "after_hash": f"h{n}"},
            elements=[f"E{n}"],
        )
    writer.append(
        "plan/applied",
        {
            "plan_id": "PLAN-STALLED",
            "revision": 0,
            "element_ids": ["MOD-001"],
            "tasks": [
                {
                    "id": "T1",
                    "role": "coder",
                    "element_ids": ["MOD-001"],
                    "goal": "Implement MOD-001",
                    "ac_ref": "MOD-001#AC-1",
                    "path": "src/mod_001.py",
                }
            ],
        },
        elements=["MOD-001"],
    )
    writer.append(
        "gate/decision",
        {"gate": "plan", "plan_id": "PLAN-STALLED", "decision": "approved"},
        elements=["MOD-001"],
    )
    writer.append(
        "plan/applied",
        {
            "plan_id": "PLAN-DEPLOY",
            "revision": 0,
            "element_ids": ["MOD-002"],
            "tasks": [
                {
                    "id": "T1",
                    "role": "coder",
                    "element_ids": ["MOD-002"],
                    "goal": "Implement MOD-002",
                    "ac_ref": "MOD-002#AC-1",
                    "path": "src/mod_002.py",
                }
            ],
        },
        elements=["MOD-002"],
    )
    writer.append(
        "task/done",
        {
            "task_id": "PLAN-DEPLOY::T1",
            "plan_id": "PLAN-DEPLOY",
            "attempt": 1,
            "role": "coder",
        },
        elements=["MOD-002"],
    )
    writer.append(
        "plan/applied",
        {
            "plan_id": "PLAN-BLOCKED",
            "revision": 0,
            "element_ids": ["MOD-003"],
            "tasks": [
                {
                    "id": "T1",
                    "role": "coder",
                    "element_ids": ["MOD-003"],
                    "goal": "Implement MOD-003",
                    "ac_ref": "MOD-003#AC-1",
                    "path": "src/mod_003.py",
                }
            ],
        },
        elements=["MOD-003"],
    )
    writer.append(
        "element/changed",
        {"element_id": "MOD-003", "status": "blocked", "action": "updated"},
        elements=["MOD-003"],
    )

    # A reader never writes (COM-2690): the projection writer stores the rows.
    # Save all three and sync task_records to the journal head after any
    # first-save missing-slot events have been journalled.
    from src.tracing import drain_op_events

    for key in ("run_metrics", "element_versions", "task_records"):
        save_projection(bound_project, key)
    drain_op_events(60)
    state = save_projection(bound_project, "task_records")
    assert {"T1", "T2", "T3"} <= set(state["task_records"])

    # drop_superseded_projection_versions removes superseded version slots and
    # leaves only the current indexed row tables.
    conn = store.connect(bound_project)
    assert conn is not None
    conn.executemany(
        "INSERT OR REPLACE INTO journal_projections VALUES (?, '{}')",
        [
            ("task_records.v0",),
            ("run_metrics.vNone",),
            ("element_versions.v0",),
        ],
    )
    conn.commit()
    assert drop_superseded_projection_versions(bound_project) == 3
    remaining_slots = {
        r[0] for r in conn.execute("SELECT slot FROM journal_projections")
    }
    converted = cache_mod.LARGE_PROJECTION_KEYS - cache_mod.JSON_SLOT_KEPT_KEYS
    assert not {s for s in remaining_slots if s.split(".v")[0] in converted}

    # Bounded read_projection_rows / get_projection(row_keys=...) never decodes
    # an unrelated broken row or loads the whole projection.
    saved_t2 = conn.execute(
        "SELECT data FROM projection_rows "
        "WHERE key = 'task_records' AND section = 'task_records' AND row_key = 'T2'"
    ).fetchone()[0]
    conn.execute(
        "UPDATE projection_rows SET data = ? "
        "WHERE key = 'task_records' AND section = 'task_records' AND row_key = 'T2'",
        ("invalid JSON",),
    )
    conn.commit()
    try:
        with pytest.MonkeyPatch.context() as scoped:

            def forbid_full_read(*args, **kwargs):
                pytest.fail("a row query loaded the full projection or journal")

            scoped.setattr(ProjectionCache, "get", forbid_full_read)
            scoped.setattr(ProjectionCache, "_slot_text", forbid_full_read)
            scoped.setattr(JournalReader, "iter_events", forbid_full_read)
            expected_rows = {key: state["task_records"][key] for key in ("T1", "T3")}
            assert (
                read_projection_rows(
                    bound_project,
                    "task_records",
                    "task_records",
                    ["T1", "T3", "missing"],
                )
                == expected_rows
            )
            assert get_projection(
                bound_project,
                "task_records",
                section="task_records",
                row_keys=["T1", "T3", "missing"],
            ) == {"task_records": expected_rows}
            assert get_projection(
                bound_project, "task_records", section="task_records", row_keys=[]
            ) == {"task_records": {}}
    finally:
        conn.execute(
            "UPDATE projection_rows SET data = ? "
            "WHERE key = 'task_records' AND section = 'task_records' AND row_key = 'T2'",
            (saved_t2,),
        )
        conn.commit()

    # Exercise the three engine rules when the delivery engine extension is present.
    try:
        DeliveryEngine = plugin_symbol("pipeline.engine", "DeliveryEngine")
    except PluginUnavailableError:
        return
    if "delivery_state" not in get_merged_projections():
        return

    def _clear_live() -> None:
        cache_mod._LIVE.clear()
        cache_mod._READ_VIEWS.clear()
        with cache_mod._ROW_SNAPSHOTS_LOCK:
            cache_mod._ROW_SNAPSHOTS.clear()
            cache_mod._ROW_VALUES.clear()
            cache_mod._ROW_PENDING.clear()
        seq_cache.invalidate(bound_project)

    engine = DeliveryEngine(bound_project, storage)
    engine.cycle = 1
    # Avoid background/queue pushes mutating the journal mid-measurement.
    monkeypatch.setattr(engine, "_push_task", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(engine, "_journal_rule", lambda *a, **k: None)

    async def _run_three_rules(sync_between: bool) -> float:
        total = 0.0
        for rule in (
            engine.stalled_plan,
            engine._rule_plan_needs_deploy,
            engine._rule_blocked_element,
        ):
            if sync_between:
                save_projection(bound_project, "delivery_state")
            _clear_live()
            started = time.perf_counter()
            await rule({}, [])
            total += time.perf_counter() - started
        return total

    # Before COM-2221 baseline: single JSON slot per projection.
    with pytest.MonkeyPatch.context() as blue:
        blue.setattr(cache_mod, "LARGE_PROJECTION_KEYS", frozenset())
        blue.setattr(projections_mod, "LARGE_PROJECTION_KEYS", frozenset())
        save_projection(bound_project, "delivery_state")
        asyncio.run(_run_three_rules(sync_between=False))  # warm imports/page cache
        blue_samples = [
            asyncio.run(_run_three_rules(sync_between=False)) for _ in range(3)
        ]

    # With COM-2221: indexed projection_rows tables, superseded versions dropped.
    save_projection(bound_project, "delivery_state")
    migrate_projection_tables(bound_project)
    drop_superseded_projection_versions(bound_project)
    asyncio.run(_run_three_rules(sync_between=True))  # warm

    rule_row_calls: dict[str, list[tuple[str, str, list[str]]]] = {}
    real_read_rows = cache_mod.read_projection_rows
    real_assemble = ProjectionCache._assemble_rows

    def _forbid_delivery_assemble(c, key, *, snapshot=None):
        if key == "delivery_state":
            pytest.fail("engine rule assembled the full delivery_state projection")
        return real_assemble(c, key, snapshot=snapshot)

    green_samples: list[float] = []
    for round_idx in range(3):
        round_total = 0.0
        for rule_name, rule in (
            ("stalled_plan", engine.stalled_plan),
            ("_rule_plan_needs_deploy", engine._rule_plan_needs_deploy),
            ("_rule_blocked_element", engine._rule_blocked_element),
        ):
            drain_op_events(60)
            save_projection(bound_project, "delivery_state")
            drain_op_events(60)
            save_projection(bound_project, "delivery_state")
            _clear_live()
            calls: list[tuple[str, str, list[str]]] = []

            def spy_rows(
                project_path,
                key,
                section,
                row_keys,
                *,
                _calls=calls,
            ):
                wanted = list(row_keys)
                _calls.append((key, section, wanted))
                return real_read_rows(project_path, key, section, wanted)

            with pytest.MonkeyPatch.context() as scoped:
                scoped.setattr(
                    ProjectionCache,
                    "_assemble_rows",
                    staticmethod(_forbid_delivery_assemble),
                )
                scoped.setattr(projections_mod, "read_projection_rows", spy_rows)
                scoped.setattr(cache_mod, "read_projection_rows", spy_rows)
                started = time.perf_counter()
                asyncio.run(rule({}, []))
                round_total += time.perf_counter() - started
            if round_idx == 0:
                rule_row_calls[rule_name] = calls
        green_samples.append(round_total)

    for rule_name in (
        "stalled_plan",
        "_rule_plan_needs_deploy",
        "_rule_blocked_element",
    ):
        assert rule_row_calls.get(rule_name), (
            f"{rule_name} did not read rows through read_projection_rows: "
            f"{rule_row_calls}"
        )

    assert statistics.median(green_samples) <= statistics.median(blue_samples) + 0.15, (
        green_samples,
        blue_samples,
    )


@verifies("COM-2225", "COM-2221")
def test_migrate_projection_tables_outside_sweep(bound_project, monkeypatch):
    """The row tables are built and superseded versions dropped by the migration.

    The blue keeps each large projection as one JSON slot beside kept
    superseded versions; the migration converts and drops them before the
    first sweep, which then builds and drops nothing and stays within 3x the
    blue's CPU (run_metrics median within 2x).



    """
    import statistics
    import time

    from src.journal.projections import cache as cache_mod
    from src.journal.projections import (
        get_merged_projections,
        get_projection,
        migrate_projection_tables,
        save_projection,
    )
    from src.tracing import drain_op_events

    writer = JournalWriter(bound_project)
    for n in range(300):
        writer.append("run/start", {"task_id": f"T{n}", "attempt": 1, "role": "coder"})
        writer.append(
            "element/changed",
            {"element_id": f"E{n}", "action": "update", "after_hash": f"h{n}"},
        )
    keys = sorted(cache_mod.LARGE_PROJECTION_KEYS & set(get_merged_projections()))
    conn = store.connect(bound_project)

    def first_sweep() -> tuple[float, list[float]]:
        """A fresh process's reads: CPU of all large keys, run_metrics wall times.

        The op-event writer's backlog is drained before the CPU is measured
        and the reads' own span events after, as in the sweep test below.
        """
        drain_op_events(60)
        cache_mod._LIVE.clear()
        started = time.process_time()
        for key in keys:
            get_projection(bound_project, key)
        drain_op_events(60)
        cpu = time.process_time() - started
        walls = []
        for _ in range(5):
            cache_mod._LIVE.clear()
            t0 = time.perf_counter()
            get_projection(bound_project, "run_metrics")
            walls.append(time.perf_counter() - t0)
        return cpu, walls

    # The blue: one JSON slot per projection, superseded versions kept.
    with pytest.MonkeyPatch.context() as blue:
        blue.setattr(cache_mod, "LARGE_PROJECTION_KEYS", frozenset())
        blue.setattr("src.journal.projections.LARGE_PROJECTION_KEYS", frozenset())
        for key in keys:
            save_projection(bound_project, key)
        first_sweep()  # warm imports and the page cache
        blue_cpu, blue_walls = first_sweep()
    conn.executemany(
        "INSERT INTO journal_projections VALUES (?, '{}')",
        [("task_records.v0",), ("run_metrics.vNone",)],
    )
    conn.commit()
    slots = {r[0] for r in conn.execute("SELECT slot FROM journal_projections")}
    assert set(keys) <= slots

    assert migrate_projection_tables(bound_project) == {
        "built": len(keys),
        "dropped": 2,
    }
    slots = {r[0] for r in conn.execute("SELECT slot FROM journal_projections")}
    # the slots the pinned build still reads are kept (COM-2733)
    converted = cache_mod.LARGE_PROJECTION_KEYS - cache_mod.JSON_SLOT_KEPT_KEYS
    assert not {s for s in slots if s.split(".v")[0] in converted}
    for key in keys:
        assert cache_mod.ProjectionCache(bound_project).stored_last_seq(key) > 0
    assert migrate_projection_tables(bound_project) == {"built": 0, "dropped": 0}

    # The first sweep after the migration builds and drops nothing.
    writes: list[str] = []
    monkeypatch.setattr(
        cache_mod.ProjectionCache,
        "_save_rows",
        lambda self, conn, key, *a: writes.append(key),
    )
    monkeypatch.setattr(
        cache_mod,
        "drop_superseded_projection_versions",
        lambda *a: writes.append("drop") or 0,
    )
    green_cpu, green_walls = first_sweep()
    assert writes == []
    assert green_cpu <= 3 * blue_cpu + 0.05, (green_cpu, blue_cpu)
    assert statistics.median(green_walls) <= 2 * statistics.median(blue_walls) + 0.01


@verifies("COM-2225", "COM-2221", "REQ-099")
def test_candidate_screen_calls_within_2x_blue(bound_project, monkeypatch):
    """Ten consecutive screen-call reads stay under 2 s with no rebuild and no sweep wait.

    Seeded journal of a project's size. After one warm read the projections
    behind economy_get, pool_records_get, run_metrics and agent_health are
    up to date: ten rounds never fold, re-parse or save, and never wait on
    the fold lock a sweep holds while writing an unrelated projection.




    """
    import threading
    import time

    from src.journal.projections import cache as cache_mod
    from src.journal.projections import (
        get_projection,
        load_projection,
        migrate_projection_tables,
        restore_to_journal_head,
    )
    from src.mcp.registry_tools import agent_health
    from src.tracing import drain_op_events

    writer = JournalWriter(bound_project)
    for n in range(400):
        writer.append("run/start", {"task_id": f"T{n}", "attempt": 1, "role": "coder"})
        writer.append(
            "element/changed",
            {"element_id": f"E{n}", "action": "update", "after_hash": f"h{n}"},
        )
    screen_keys = ("task_records", "run_metrics", "element_versions")

    def screen_round() -> None:
        for key in screen_keys:
            get_projection(bound_project, key)
            load_projection(bound_project, key)
        get_projection(
            bound_project, "task_records", section="task_records", row_keys=["T1", "T2"]
        )
        agent_health(bound_project)

    migrate_projection_tables(bound_project)
    screen_round()  # warm, as on the live server
    screen_round()  # absorbs the one-time startup events the first round journals
    drain_op_events(60)
    restore_to_journal_head(bound_project)  # the writer's save: reads write nothing
    screen_round()

    def forbidden(*args, **kwargs):
        keys = [getattr(a, "key", a) for a in args]
        pytest.fail(f"an up-to-date screen read folded, rebuilt or saved {keys[1:3]}")

    monkeypatch.setattr(cache_mod.ProjectionCache, "_get_locked", forbidden)
    monkeypatch.setattr(cache_mod.ProjectionCache, "_save_rows", forbidden)
    monkeypatch.setattr(cache_mod.ProjectionCache, "_save", forbidden)

    # A sweep mid-write of an unrelated projection holds that projection's lock.
    held = threading.Event()
    release = threading.Event()
    sweep_key = (str(Path(bound_project).resolve()), "task_attribution")

    def sweep_write() -> None:
        with cache_mod._key_lock(sweep_key):
            held.set()
            release.wait(15)

    sweep = threading.Thread(target=sweep_write, daemon=True)
    sweep.start()
    try:
        assert held.wait(2.0)
        samples = []
        for _ in range(10):
            t0 = time.perf_counter()
            screen_round()
            samples.append(time.perf_counter() - t0)
    finally:
        release.set()
        sweep.join(5)
    assert max(samples) < 2.0, samples


@verifies("COM-2225", "COM-2221")
def test_first_sweep_cpu_within_3x_blue(bound_project, monkeypatch):
    """A migrated candidate's first sweep reads indexed rows within 3x the blue's CPU.

    Seeded journal of a project's size; the row reads the engine rules make
    (``row_keys``) hit the tables, build nothing and never load a full state.



    """
    import time

    from src.journal.projections import cache as cache_mod
    from src.journal.projections import (
        get_merged_projections,
        get_projection,
        migrate_projection_tables,
    )
    from src.tracing import drain_op_events

    writer = JournalWriter(bound_project)
    for n in range(600):
        writer.append("run/start", {"task_id": f"T{n}", "attempt": 1, "role": "coder"})
        writer.append(
            "element/changed",
            {"element_id": f"E{n}", "action": "update", "after_hash": f"h{n}"},
        )
    keys = sorted(cache_mod.LARGE_PROJECTION_KEYS & set(get_merged_projections()))

    def sweep() -> float:
        """CPU of one cold pass over every large projection's row reads.

        The op-event writer is drained before the pass, so a backlog it is
        still writing (its one-time index build of the product model) is not
        counted, and after it, so the pass's own span events are.
        """
        drain_op_events(60)
        cache_mod._LIVE.clear()
        started = time.process_time()
        for key in keys:
            full = get_projection(bound_project, key)
            for section, rows in full.items():
                if isinstance(rows, dict):
                    get_projection(
                        bound_project, key, section=section, row_keys=list(rows)[:50]
                    )
        drain_op_events(60)
        return time.process_time() - started

    with pytest.MonkeyPatch.context() as blue:
        blue.setattr(cache_mod, "LARGE_PROJECTION_KEYS", frozenset())
        blue.setattr("src.journal.projections.LARGE_PROJECTION_KEYS", frozenset())
        sweep()  # build the single-slot state and warm the page cache
        blue_cpu = sweep()

    migrate_projection_tables(bound_project)
    writes: list[str] = []
    monkeypatch.setattr(
        cache_mod.ProjectionCache,
        "_save_rows",
        lambda self, conn, key, *a: writes.append(key),
    )
    sweep()  # warm
    green_cpu = sweep()
    assert writes == []
    assert green_cpu <= 3 * blue_cpu + 0.05, (green_cpu, blue_cpu)


@verifies("COM-2221")
def test_projection_read_no_rebuild_no_sweep_wait(bound_project, monkeypatch):
    """Up-to-date large projections are read without a rebuild, re-parse or sweep wait.

    drop_superseded_projection_versions leaves only the row tables; then ten
    consecutive rounds of the screen reads (the projections behind
    economy_get, pool_records_get and run_metrics, and agent_health) on a
    seeded journal never fold, load or save a state, never wait while a sweep
    writes an unrelated projection, and every call answers under 2 s.



    """
    import threading
    import time

    from src.journal.projections import cache as cache_mod
    from src.journal.projections import (
        drop_superseded_projection_versions,
        get_projection,
        load_projection,
        migrate_projection_tables,
        save_projection,
    )
    from src.mcp.registry_tools import agent_health

    writer = JournalWriter(bound_project)
    for n in range(400):
        writer.append("run/start", {"task_id": f"T{n}", "attempt": 1, "role": "coder"})
        writer.append(
            "element/changed",
            {"element_id": f"E{n}", "action": "update", "after_hash": f"h{n}"},
        )
    keys = ("task_records", "run_metrics", "element_versions")
    for key in keys:
        # A reader never writes (COM-2690): the projection writer stores them.
        save_projection(bound_project, key)
    migrate_projection_tables(bound_project)

    # Superseded versions are removed; the current state stays as rows.
    conn = store.connect(bound_project)
    conn.executemany(
        "INSERT OR REPLACE INTO journal_projections VALUES (?, '{}')",
        [("task_records.v0",), ("run_metrics.vNone",)],
    )
    conn.commit()
    assert drop_superseded_projection_versions(bound_project) == 2
    slots = {r[0] for r in conn.execute("SELECT slot FROM journal_projections")}
    assert not {s for s in slots if s.split(".v")[0] in cache_mod.LARGE_PROJECTION_KEYS}
    for key in ("task_records", "run_metrics"):
        assert cache_mod.ProjectionCache(bound_project).stored_last_seq(key) > 0

    calls = {
        **{
            f"get_projection:{key}": (lambda k=key: get_projection(bound_project, k))
            for key in keys
        },
        **{
            f"load_projection:{key}": (lambda k=key: load_projection(bound_project, k))
            for key in keys
        },
        "task_records rows": lambda: get_projection(
            bound_project, "task_records", section="task_records", row_keys=["T1", "T2"]
        ),
        "agent_health": lambda: agent_health(bound_project),
    }
    for _ in range(2):  # warm, absorbing the one-time startup events
        for call in calls.values():
            call()
    # Readers never save (COM-2690): the projection writer brings each one up to
    # date past the startup events before the measured reads.
    for key in keys:
        save_projection(bound_project, key)

    def forbidden(*args, **kwargs):
        pytest.fail("an up-to-date projection read rebuilt, re-parsed or saved a state")

    for name in (
        "_get_locked",
        "rebuild",
        "_load",
        "_slot_text",
        "_save",
        "_save_rows",
    ):
        monkeypatch.setattr(cache_mod.ProjectionCache, name, forbidden)

    # A sweep mid-write of an unrelated projection: its fold lock and an open
    # SQLite write transaction are held for the whole measurement.
    held = threading.Event()
    release = threading.Event()
    sweep_key = (str(Path(bound_project).resolve()), "task_attribution")

    def sweep_write() -> None:
        with cache_mod._key_lock(sweep_key):
            sweep_conn = store.connect(bound_project)
            sweep_conn.execute("BEGIN IMMEDIATE")
            try:
                sweep_conn.execute(
                    "INSERT OR REPLACE INTO journal_projections VALUES (?, '{}')",
                    ("task_attribution",),
                )
                held.set()
                release.wait(30)
            finally:
                sweep_conn.rollback()

    sweep = threading.Thread(target=sweep_write, daemon=True)
    sweep.start()
    samples: dict[str, list[float]] = {name: [] for name in calls}
    try:
        assert held.wait(5.0)
        for _ in range(10):
            for name, call in calls.items():
                t0 = time.perf_counter()
                call()
                samples[name].append(time.perf_counter() - t0)
    finally:
        release.set()
        sweep.join(5)
    slow = {name: max(times) for name, times in samples.items() if max(times) >= 2.0}
    assert not slow, slow


@verifies(
    "COM-2180",
    note="a store call blocked by a held lock journals the holder and fails, no retry.",
)
def test_guarded_retry_held_lock(tmp_path: Path, monkeypatch) -> None:
    """"""
    import sqlite3
    import threading

    from src import tracing

    JournalWriter(tmp_path).append(
        "run/start", {"label": "root"}, run_id="P", agent="pm"
    )
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 0.05)
    emitted: list = []
    monkeypatch.setattr(tracing, "emit_op_event", lambda *a, **kw: emitted.append(a))
    held, release = threading.Event(), threading.Event()

    def _hold() -> None:
        other = sqlite3.connect(store.db_path(tmp_path), isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        held.set()
        release.wait(5)
        other.rollback()
        other.close()

    t = threading.Thread(target=_hold)
    t.start()
    held.wait(5)
    try:
        conn = store.open_journal_connection(store.db_path(tmp_path))
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            conn.execute("BEGIN IMMEDIATE")
    finally:
        release.set()
        t.join()
    assert any(e[0] == "journal/lock-holder" for e in emitted)


@verifies(
    "COM-2749",
    note="ten writers: an arriving write commits after at most as many other transactions as writers.",
)
def test_journal_write_lock_fifo(tmp_path: Path) -> None:
    """COM-2749.serve_journal_writers_in_order: first come, first served."""
    import threading
    import time

    JournalWriter(tmp_path).append(
        "run/start", {"label": "root"}, run_id="P", agent="pm"
    )
    path = store.db_path(tmp_path)
    writers = 10
    commits = 0  # advanced under the write lock only
    stop = threading.Event()
    ready = threading.Barrier(writers + 1)
    errors: list[BaseException] = []

    def _write_forever() -> None:
        nonlocal commits
        conn = store.open_journal_connection(path)
        ready.wait(10)
        try:
            while not stop.is_set():
                conn.execute("BEGIN IMMEDIATE")
                time.sleep(0.001)
                commits += 1
                conn.execute("COMMIT")
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=_write_forever) for _ in range(writers)]
    for t in threads:
        t.start()
    ready.wait(10)
    worst = 0
    try:
        conn = store.open_journal_connection(path)
        for _ in range(30):
            time.sleep(0.003)
            asked = commits
            conn.execute("BEGIN IMMEDIATE")
            others = commits - asked  # commits that went ahead of this write
            conn.execute("COMMIT")
            worst = max(worst, others)
    finally:
        stop.set()
        for t in threads:
            t.join(10)
    assert not errors, errors
    assert worst <= writers, worst


def test_journal_read_waits_own_events_only():
    """@implements python -m pytest -q tests/test_journal.py -k journal_read_waits_own_events_only -- stub: fill it, do not rename it."""
    import threading
    import time

    import src.journal.store as st
    from src.journal.models import JournalEvent

    project = Path("/tmp/wait-own-events-project")

    def _ev(seq: int) -> JournalEvent:
        return JournalEvent(seq=seq, ts="2026-01-01T00:00:00.000Z", kind="run/start")

    # an event queued by ANOTHER thread never delays this thread's read
    other = _ev(1)
    t = threading.Thread(target=st.add_pending, args=(project, other))
    t.start()
    t.join()
    start = time.monotonic()
    st.wait_for_own_events(project, timeout=5)
    assert time.monotonic() - start < 1.0
    st.discard_pending(project, other)

    # own queued event: the wait ends as soon as the writer stores it (signal, not a timer)
    mine = _ev(2)
    st.add_pending(project, mine)
    threading.Timer(0.2, st.discard_pending, args=(project, mine)).start()
    start = time.monotonic()
    st.wait_for_own_events(project, timeout=5)
    elapsed = time.monotonic() - start
    assert 0.1 < elapsed < 2.0
    assert not st._pending.get(st._pending_key(project))

    # load_events uses wait_for_own_events, not the drain_op_events drain
    import inspect

    src_text = inspect.getsource(st.load_events)
    assert "wait_for_own_events(" in src_text
    assert "drain_op_events" not in src_text


@verifies(
    "COM-2690",
    note="a stale projection is folded in memory on read, with no journal DB write; saving is refused in a sweep/duty pass.",
)
def test_stale_projection_read_no_write(tmp_path: Path) -> None:
    """"""
    from src.journal.projections import get_projection, save_projection
    from src.journal.projections.cache import (
        ProjectionCache,
        projection_saves_forbidden,
    )

    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "root"}, run_id="P", agent="pm")
    save_projection(tmp_path, "task_records")  # kept state at the current seq
    stored_before = ProjectionCache(tmp_path).stored_last_seq("task_records")

    writer.append("run/start", {"label": "child"}, run_id="Q", agent="pm")
    db = store.db_path(tmp_path)
    mtime_before = db.stat().st_mtime_ns

    state = get_projection(tmp_path, "task_records")
    assert state["last_seq"] > stored_before  # the missing event is folded in
    assert ProjectionCache(tmp_path).stored_last_seq("task_records") == stored_before
    assert db.stat().st_mtime_ns == mtime_before  # no journal DB write

    with projection_saves_forbidden():
        with pytest.raises(RuntimeError, match="projection writer"):
            save_projection(tmp_path, "task_records")
        get_projection(tmp_path, "task_records")  # a read is still allowed

    save_projection(tmp_path, "task_records")
    assert (
        ProjectionCache(tmp_path).stored_last_seq("task_records") == state["last_seq"]
    )


@verifies(
    "COM-2721",
    note="A1: card rows of a store with 1000 events are built from stored projections in short batches, then follow each event.",
)
def test_card_rows_build_existing_store(tmp_path: Path, monkeypatch) -> None:
    """"""
    from src.journal.models import JournalEvent
    from src.journal.projections import (
        card_rows,
        run_projection_writer,
        save_projection,
    )
    from src.journal.projections.element_versions import ElementVersionsProjection
    from src.tracing import drain_op_events

    monkeypatch.setattr(
        ElementVersionsProjection, "count_owner_versions", lambda *a: None
    )

    def make_event(seq: int, kind: str, elements: list[str], **payload) -> JournalEvent:
        return JournalEvent(
            seq=seq,
            ts="2030-01-01T00:00:00Z",
            kind=kind,
            elements=elements,
            payload={"project": tmp_path.name, **payload},
        )

    def change(after: str, element_id: str = "E-1", seq: int = 1) -> JournalEvent:
        return make_event(
            seq,
            "element/changed",
            [element_id],
            element_id=element_id,
            action="update",
            before_hash="a",
            after_hash=after,
        )

    # Seed 1000 existing events directly into journal_events (card tables empty,
    # no card_rows_seq in journal_meta — a store predating the card tables).
    seeded: list[JournalEvent] = [
        make_event(
            1,
            "plan/applied",
            [],
            plan_id="P",
            tasks=[{"id": "P::1", "goal": "do it"}],
        ),
        make_event(
            2,
            "task/done",
            ["E-1"],
            task_id="P::1",
            attempt=1,
            status="ok",
        ),
    ]
    for seq in range(3, 1001):
        eid = "E-1" if seq == 3 else f"E-{seq % 50}"
        seeded.append(change(f"h-{seq}", element_id=eid, seq=seq))

    conn = store.connect(tmp_path)
    assert conn is not None
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            [(e.seq, e.ts, e.model_dump_json()) for e in seeded],
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    for key in ("element_versions", "task_records", "card_details"):
        save_projection(tmp_path, key)
    drain_op_events()  # the saves journal their missing-slot incidents (COM-2734)

    # Card tables are still empty and card_rows_seq is absent.
    conn = store.connect(tmp_path, create=False)
    try:
        assert card_rows.applied_seq(conn) == 0
        for table in ("card_task_rows", "card_element_rows", "card_plan_rows"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    finally:
        conn.close()

    # One event newer than the stored projections so both copy and follow run.
    store.append_event(tmp_path, change("c"))
    head = JournalReader(tmp_path).last_seq()
    assert head >= 1000

    assert card_rows.build_card_rows(tmp_path, batch=100) == head
    conn = store.connect(tmp_path, create=False)
    try:
        assert card_rows.applied_seq(conn) == head
        assert (
            conn.execute("SELECT COUNT(*) FROM card_element_rows").fetchone()[0] == 999
        )
        assert conn.execute("SELECT COUNT(*) FROM card_plan_rows").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM card_task_rows").fetchone()[0] == 1
        rows = card_rows.read_slice(conn, "E-1", "P")
        assert rows["versions"][0]["after_hash"] == "h-3"
        assert rows["versions"][-1]["after_hash"] == "c"
        assert rows["facts"] == {"P::1": {"goal": "do it", "fix_rounds": 0}}
        assert len(rows["tasks"]) == 1
    finally:
        conn.close()

    # Next event is applied in its own transaction by card_rows.apply_in_transaction.
    last = store.append_event(tmp_path, change("d"))
    conn = store.connect(tmp_path, create=False)
    try:
        assert card_rows.applied_seq(conn) == last.seq
        versions = card_rows.read_slice(conn, "E-1", "P")["versions"]
        assert versions[-1]["after_hash"] == "d"
    finally:
        conn.close()

    # Projection writer also builds and catches up a lagging store.
    conn = store.connect(tmp_path, create=False)
    try:
        for table in ("card_task_rows", "card_element_rows", "card_plan_rows"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM journal_meta WHERE key = ?", (card_rows.SEQ_KEY,))
    finally:
        conn.close()

    run_projection_writer(tmp_path, once=True)
    head_after_writer = JournalReader(tmp_path).last_seq()
    conn = store.connect(tmp_path, create=False)
    try:
        assert card_rows.applied_seq(conn) == head_after_writer
        assert (
            conn.execute("SELECT COUNT(*) FROM card_element_rows").fetchone()[0] == 1000
        )
        assert conn.execute("SELECT COUNT(*) FROM card_plan_rows").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM card_task_rows").fetchone()[0] == 1
    finally:
        conn.close()


@verifies(
    "COM-2723",
    note="E4: a lag over one minute raises one finding; none below; catch-up closes it.",
)
def test_card_rows_lag_finding(tmp_path: Path, monkeypatch) -> None:
    """"""
    import src.tracing as tracing
    from src.agents.questions import QuestionList
    from src.journal.models import JournalEvent
    from src.journal.projections import card_rows

    emitted: list[tuple] = []
    monkeypatch.setattr(
        tracing, "emit_op_event", lambda *a, **k: emitted.append((a, k))
    )
    card_rows._lag_since.clear()
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:00Z",
            kind="element/changed",
            elements=["E-1"],
            payload={
                "project": tmp_path.name,
                "element_id": "E-1",
                "action": "update",
                "before_hash": "a",
                "after_hash": "b",
            },
        ),
    )
    conn = store.connect(tmp_path, create=False)
    try:
        conn.execute("DELETE FROM journal_meta WHERE key = ?", (card_rows.SEQ_KEY,))
    finally:
        conn.close()

    assert card_rows.report_card_rows_lag(tmp_path, now=1000.0) is None
    assert card_rows.report_card_rows_lag(tmp_path, now=1059.0) is None
    assert card_rows.report_card_rows_lag(tmp_path, now=1060.0) is None
    assert [a for a, _ in emitted if a[0] == "duty/finding"] == []
    assert QuestionList(tmp_path).list_open() == []

    finding = card_rows.report_card_rows_lag(tmp_path, now=1061.0)
    assert finding
    assert card_rows.report_card_rows_lag(tmp_path, now=1200.0) == finding
    finding_events = [a for a, _ in emitted if a[0] == "duty/finding"]
    assert len(finding_events) == 1
    evidence = finding_events[0][3]["evidence"]
    assert evidence["card_rows_seq"] == 0
    assert evidence["journal_head"] == 1
    assert evidence["lag_seconds"] == 61.0
    open_questions = QuestionList(tmp_path).list_open()
    assert [q.id for q in open_questions] == [finding]
    assert open_questions[0].context["card_rows_seq"] == 0
    assert open_questions[0].context["journal_head"] == 1
    assert open_questions[0].context["lag_seconds"] == 61.0

    card_rows.build_card_rows(tmp_path)
    assert card_rows.report_card_rows_lag(tmp_path, now=1300.0) is None
    assert QuestionList(tmp_path).list_open() == []


@verifies(
    "COM-2690",
    "COM-2724",
    note="the writer saves a stale projection with no read; restore_to_journal_head saves at the head.",
)
def test_projection_writer_advances_without_read(tmp_path: Path) -> None:
    """"""
    from src.journal.projections import (
        restore_to_journal_head,
        run_projection_writer,
        save_projection,
    )
    from src.journal.projections.cache import ProjectionCache

    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"label": "root"}, run_id="P", agent="pm")
    save_projection(tmp_path, "task_records")
    writer.append("run/start", {"label": "child"}, run_id="Q", agent="pm")
    stored = ProjectionCache(tmp_path).stored_last_seq("task_records")

    run_projection_writer(tmp_path, once=True)
    assert ProjectionCache(tmp_path).stored_last_seq("task_records") > stored

    writer.append("run/start", {"label": "third"}, run_id="R", agent="pm")
    assert restore_to_journal_head(tmp_path) >= 1
    head = JournalReader(tmp_path).last_seq()
    assert ProjectionCache(tmp_path).stored_last_seq("task_records") == head


@verifies(
    "COM-2690", note="the writer's save is refused inside the sweep and the duty pass."
)
def test_projection_writer_no_save_in_sweep(tmp_path: Path) -> None:
    """"""
    from src.journal.projections import save_projection
    from src.journal.projections.cache import projection_saves_forbidden

    JournalWriter(tmp_path).append(
        "run/start", {"label": "root"}, run_id="P", agent="pm"
    )
    with (
        projection_saves_forbidden(),
        pytest.raises(RuntimeError, match="projection writer"),
    ):
        save_projection(tmp_path, "task_records")


@verifies(
    "COM-2690",
    note="a read folding a tail longer than the writer period allows journals one event.",
)
def test_slow_projection_read_reported(tmp_path: Path, monkeypatch) -> None:
    """"""
    import src.tracing as tracing
    from src.journal import projections

    seen: list[tuple] = []
    monkeypatch.setattr(tracing, "emit_op_event", lambda *a, **k: seen.append((a, k)))

    assert not projections.report_slow_projection_read(
        tmp_path, "task_records", 10, 1.0
    )
    assert not projections.report_slow_projection_read(tmp_path, "task_records", 0, 1e9)
    assert not seen
    slow_ms = projections.projection_writer_period_s() * 1000 + 1
    assert projections.report_slow_projection_read(
        tmp_path, "task_records", 10, slow_ms
    )
    assert len(seen) == 1
    assert seen[0][0][3] == {
        "projection": "task_records",
        "tail_events": 10,
        "fold_ms": slow_ms,
        "role": store.process_role(),
        "pid": os.getpid(),
    }


def test_lagging_projections_incident():
    """@implements python -m pytest -q tests/test_journal.py -k lagging_projections_incident -- stub: fill it, do not rename it."""
    from src.agents.operator_on_duty import detect_lagging_projections

    got: list[str] = []
    # period 10 s: limit is 20 s. "a" behind 25 s, "b" behind 15 s, "c" behind 30 s.
    assert detect_lagging_projections(
        {"a": 75.0, "b": 85.0, "c": 70.0}, 100.0, 10.0, got.append
    )
    assert len(got) == 1
    assert (
        "a" in got[0] and "c" in got[0] and "b," not in got[0] and ", b" not in got[0]
    )
    # exactly two periods or less: nothing raised.
    assert not detect_lagging_projections(
        {"a": 80.0, "b": 95.0}, 100.0, 10.0, got.append
    )
    assert not detect_lagging_projections({}, 100.0, 10.0, got.append)
    assert len(got) == 1


@verifies("COM-2735", note="a second archive fold within an hour raises one finding.")
def test_archive_fold_signature():
    """"""
    from src.agents.operator_on_duty import flag_repeated_archive_fold

    got: list[str] = []
    now = 10000.0
    # "a" folded twice within the hour, "b" once, "c" twice but the first over an hour ago.
    folds = {"a": [now - 3000, now - 10], "b": [now - 10], "c": [now - 5000, now - 10]}
    assert flag_repeated_archive_fold(folds, now, got.append) == ["a"]
    assert len(got) == 1
    assert "a" in got[0] and "b" not in got[0] and "projection c" not in got[0]
    # a single fold raises nothing.
    assert flag_repeated_archive_fold({"a": [now - 10]}, now, got.append) == []
    assert flag_repeated_archive_fold({}, now, got.append) == []
    assert len(got) == 1


@verifies("COM-2733", note="migration and version drop leave the pinned build's slots.")
def test_pinned_slot_survives_candidate_migration(bound_project):
    """"""
    import json as _json

    from src.journal import store
    from src.journal.projections import (
        drop_superseded_projection_versions,
        migrate_projection_tables,
    )

    JournalWriter(bound_project).append(
        "run/start", {"task_id": "T1", "attempt": 1, "role": "coder"}
    )
    conn = store.connect(bound_project, create=False)
    record = _json.dumps(
        {"key": "delivery_state", "last_seq": 10**6, "state": {"plans": {}}}
    )
    slots = {
        "delivery_state": record,
        "delivery_state.v3": record,
        "card_details": record.replace("delivery_state", "card_details"),
        "card_details.v2": record.replace("delivery_state", "card_details"),
        "task_records.v1": "{}",
    }
    for slot, data in slots.items():
        conn.execute(
            "INSERT OR REPLACE INTO journal_projections (slot, data) VALUES (?, ?)",
            (slot, data),
        )
    conn.commit()

    migrate_projection_tables(bound_project)
    drop_superseded_projection_versions(bound_project)

    left = {r[0] for r in conn.execute("SELECT slot FROM journal_projections")}
    for slot in (
        "delivery_state",
        "delivery_state.v3",
        "card_details",
        "card_details.v2",
    ):
        assert slot in left, slot
    assert "task_records.v1" not in left
    stored = conn.execute(
        "SELECT data FROM journal_projections WHERE slot = 'delivery_state'"
    ).fetchone()[0]
    assert stored == record


class _PlanReasons:
    """The plugin's ``delivery_state`` as far as a rebuild needs it: plans by id."""

    key = "delivery_state"

    def initial(self) -> dict:
        return {"version": 1, "plans": {}, "last_seq": 0}

    def fold(self, state: dict, event: JournalEvent) -> dict:
        if event.kind == "reconcile/plan_unmoved":
            plan = state["plans"].setdefault(event.payload["plan_id"], {})
            plan["stall_reason"] = event.payload["reason"]
        state["last_seq"] = event.seq
        return state


@verifies("COM-2736", note="a rebuild of delivery_state reads the archive as well as")
def test_delivery_state_rebuild_keeps_archived_plans(bound_project):
    """
    the hot window, keeps the stored plans and reports the difference."""
    import sqlite3
    from datetime import UTC, datetime, timedelta

    from src import tracing
    from src.journal.projections.cache import ProjectionCache

    projection = _PlanReasons()
    # PLAN-OLD is planned 10 days ago, older than the hot window; PLAN-NEW now.
    store.append_event(
        bound_project,
        JournalEvent(
            seq=1,
            ts=(datetime.now(UTC) - timedelta(days=10)).isoformat(),
            kind="reconcile/plan_unmoved",
            payload={"plan_id": "PLAN-OLD", "reason": "old"},
        ),
    )
    JournalWriter(bound_project).append(
        "reconcile/plan_unmoved", {"plan_id": "PLAN-NEW", "reason": "new"}
    )
    store.archive_hot_events(bound_project)
    live_db = store.db_path(bound_project)
    archive_db = live_db.with_name("journal_archive.db")
    with sqlite3.connect(live_db) as live:
        assert not any(
            "PLAN-OLD" in str(row)
            for row in live.execute("SELECT * FROM journal_events")
        )
    with sqlite3.connect(archive_db) as arch:
        assert any(
            "PLAN-OLD" in str(row)
            for row in arch.execute("SELECT * FROM journal_events")
        )

    reader = JournalReader(bound_project)
    cache = ProjectionCache(bound_project)
    # The stored state held PLAN-OLD and PLAN-GONE, whose events no journal
    # store holds any longer.
    stored = projection.initial()
    stored["plans"] = {"PLAN-OLD": {}, "PLAN-GONE": {"stall_reason": "gone"}}
    stored["last_seq"] = reader.last_seq()
    cache._save(projection, stored, stored["last_seq"])
    tracing.drain_op_events()
    before = reader.last_seq()

    rebuilt = cache.rebuild(projection, reader)

    # The archive is read: PLAN-OLD is folded from its archived event.
    assert rebuilt["plans"]["PLAN-OLD"]["stall_reason"] == "old"
    assert rebuilt["plans"]["PLAN-NEW"]["stall_reason"] == "new"
    # What the stored state held is kept, and it is what is saved.
    assert rebuilt["plans"]["PLAN-GONE"]["stall_reason"] == "gone"
    saved = ProjectionCache(bound_project).committed(projection)
    assert set(saved["plans"]) >= {"PLAN-OLD", "PLAN-NEW", "PLAN-GONE"}
    # The difference between the rebuilt fold and the stored state is reported.
    tracing.drain_op_events()
    reports = [
        e
        for e in JournalReader(bound_project).iter_events(min_seq=before + 1)
        if e.kind == "projection/rebuild-difference"
    ]
    assert len(reports) == 1
    assert reports[0].payload["projection"] == "delivery_state"
    assert reports[0].payload["kept"] == {"plans": 1}


@verifies("COM-2734", note="a missing slot is folded once, saved and reported once.")
def test_missing_slot_folds_once(bound_project):
    """"""
    from src import tracing
    from src.journal.projections import PROJECTIONS
    from src.journal.projections import cache as cache_mod
    from src.journal.projections.cache import ProjectionCache

    JournalWriter(bound_project).append(
        "run/start", {"task_id": "T1", "attempt": 1, "role": "coder"}
    )
    reader = JournalReader(bound_project)
    projection = PROJECTIONS["task_records"]
    cache = ProjectionCache(bound_project)
    assert not cache.slot_exists(projection.key)

    first = cache.get(projection, reader)
    assert cache.last_restore["full_fold"] is True
    assert cache.last_restore["tail_events"] >= 1
    assert cache.slot_exists(projection.key)

    # A new process: only the saved slot remains, and nothing remembers the report.
    cache_mod._LIVE.clear()
    cache_mod._MISSING_REPORTED.discard((str(bound_project.resolve()), projection.key))
    second = ProjectionCache(bound_project)
    state = second.get(projection, reader)
    assert second.last_restore["full_fold"] is False
    # only the events after the saved fold are folded
    assert second.last_restore["restored_from_seq"] == first["last_seq"]
    assert second.last_restore["tail_events"] == reader.last_seq() - first["last_seq"]
    assert state["task_records"] == first["task_records"]

    tracing.drain_op_events()
    incidents = [
        e
        for e in JournalReader(bound_project).iter_events()
        if e.kind == "projection/missing-slot"
    ]
    assert len(incidents) == 1
    assert incidents[0].payload["projection"] == "task_records"


@verifies("COM-2690", note="a real stored task projection for writer regressions.")
def _seed_writer_rows(project: Path, rows: int = 200_000):
    """"""
    from src.journal.projections import PROJECTIONS
    from src.journal.projections.cache import ProjectionCache

    JournalWriter(project).append("server/starting", {})
    projection = PROJECTIONS["task_records"]
    state = projection.initial()
    state["task_records"] = {f"T-{i}": {"attempts": {}} for i in range(rows)}
    state["last_seq"] = JournalReader(project).last_seq()
    ProjectionCache(project)._save(projection, state, state["last_seq"])
    return projection


@pytest.mark.parametrize("restored", [False, True])
@verifies("COM-2690", note="one changed task of 200,000 encodes one task row,")
def test_save_serializes_changed_rows_only(
    tmp_path: Path, monkeypatch, restored
) -> None:
    """
    including the first save after a restart; unrelated events encode no task row."""
    from src.journal import projections
    from src.journal.projections import cache as cache_module

    projection = _seed_writer_rows(tmp_path)
    monkeypatch.setattr(
        projections, "get_merged_projections", lambda: {projection.key: projection}
    )
    if restored:
        snap_key = (str(tmp_path.resolve()), projection.key)
        cache_module._LIVE.pop(snap_key, None)
        cache_module._ROW_SNAPSHOTS.pop(snap_key, None)
        cache_module._ROW_VALUES.pop(snap_key, None)
    writer = JournalWriter(tmp_path)
    writer.append("run/start", {"task_id": "T-0", "attempt": 1, "role": "coder"})
    calls: list[dict] = []
    real_dumps = cache_module.json.dumps

    def counting(value, *args, **kwargs):
        if isinstance(value, dict) and "attempts" in value:
            calls.append(value)
        return real_dumps(value, *args, **kwargs)

    monkeypatch.setattr(cache_module.json, "dumps", counting)
    projections.run_projection_writer(tmp_path, once=True)
    last = cache_module.take_last_save(tmp_path, "task_records")
    assert last and not last["full_rewrite"]
    assert len(calls) == 1
    assert calls[0]["attempts"]["1"]["task_id"] == "T-0"
    assert last["rows_written"] == 3  # task record and its two timestamp indexes
    writer.append("server/starting", {})
    calls.clear()
    projections.run_projection_writer(tmp_path, once=True)
    assert calls == []
    assert cache_module.take_last_save(tmp_path, "task_records")["meta_only"]


@verifies("COM-2690", note="measured save cost and the release bound drive")
def test_projection_writer_period_tracks_save_cost_and_release_bound(
    tmp_path, monkeypatch
):
    """
    an uncapped period; no operator configuration is needed."""
    from src.journal import projections

    monkeypatch.setattr(projections, "_measured_save_s", 0.0)
    monkeypatch.setattr(projections, "_sweep_backoff_s", 0.0)
    monkeypatch.setattr(projections, "_warm_sweep_bound_s", 0.0)
    floor = projections.projection_writer_period_s()
    assert floor == projections.WRITER_PERIOD_MIN_S
    periods = []
    for cost in (floor, floor * 2, floor * 3, 10**6):
        monkeypatch.setattr(projections, "_measured_save_s", cost)
        periods.append(projections.projection_writer_period_s())
    assert periods == sorted(set(periods)) and periods[0] > floor

    monkeypatch.setattr(projections, "_measured_save_s", 0.0)
    JournalWriter(tmp_path).append(
        "delivery/server-release-checked", {"bound": {"warm_sweep_s": 0.1}}
    )
    JournalWriter(tmp_path).append(
        "run/start", {"label": "root"}, run_id="P", agent="pm"
    )
    assert projections._write_stale_projections(tmp_path) >= 1
    assert projections._measured_save_s > 0.0
    assert projections._warm_sweep_bound_s == 0.1
    period = projections.projection_writer_period_s()
    projections.report_projection_writer_wait(0.05)
    assert projections.projection_writer_period_s() == period
    projections.report_projection_writer_wait(0.2)
    assert projections.projection_writer_period_s() > period


@pytest.mark.parametrize("layout", ["table_and_indexes", "three_tables"])
@verifies(
    "COM-2740", note="python -m pytest -q tests/test_journal.py -k op_tables_dropped"
)
def test_op_tables_dropped(tmp_path, layout):
    """

    COM-2740.drop_dead_op_tables on a real journal database runtime/events.db:
    afterwards no object named op_events, op_events_run or op_events_element is
    left, the journal itself is kept, and a second run changes nothing. Both
    layouts are covered: the stored one (op_events_run and op_events_element
    are indexes on op_events) and three tables, as the requirement names them.
    """
    import sqlite3
    from contextlib import closing

    from src.journal.store import db_path, drop_dead_op_tables

    dead = ["op_events", "op_events_element", "op_events_run"]  # literal: COM-2740
    (tmp_path / "project.yaml").write_text("key: t-proj\n")
    JournalWriter(tmp_path).append("run/start", {"label": "kept"}, run_id="P")
    path = db_path(tmp_path)
    with closing(sqlite3.connect(path)) as c, c:
        c.execute(
            "CREATE TABLE op_events (seq INTEGER PRIMARY KEY, element_id TEXT, run_id TEXT)"
        )
        c.execute("INSERT INTO op_events (element_id, run_id) VALUES ('COM-1', 'P')")
        if layout == "three_tables":
            c.execute("CREATE TABLE op_events_element (seq INTEGER, element_id TEXT)")
            c.execute("CREATE TABLE op_events_run (seq INTEGER, run_id TEXT)")
            c.execute("INSERT INTO op_events_run VALUES (1, 'P')")
        else:
            c.execute("CREATE INDEX op_events_element ON op_events (element_id, seq)")
            c.execute("CREATE INDEX op_events_run ON op_events (run_id, seq)")

    def schema() -> tuple[int, list[tuple]]:
        with closing(sqlite3.connect(path)) as c:
            version = c.execute("PRAGMA schema_version").fetchone()[0]
            rows = c.execute(
                "SELECT type, name, sql FROM sqlite_master ORDER BY name"
            ).fetchall()
        return version, rows

    def names() -> set[str]:
        return {name for _kind, name, _sql in schema()[1]}

    assert set(dead) <= names()
    assert drop_dead_op_tables(tmp_path) == dead
    assert names().isdisjoint(dead)
    assert "journal_events" in names()
    assert [
        e.payload["label"]
        for e in JournalReader(tmp_path).iter_events(kinds=["run/start"])
    ] == ["kept"]

    after_first = schema()
    assert drop_dead_op_tables(tmp_path) == []  # the second run changes nothing
    assert schema() == after_first  # same schema version, same objects


@pytest.mark.parametrize(
    "low, high, compacted",
    [(0.185, 0.195, False), (0.205, 0.215, True)],
    ids=["just_under_20_percent", "just_over_20_percent"],
)
@verifies(
    "COM-2741",
    note="python -m pytest -q tests/test_journal.py -k compact_at_start_share",
)
def test_compact_at_start_share(tmp_path, monkeypatch, low, high, compacted):
    """

    COM-2741.compact_journal_at_start through the real server start
    (``src.mcp.server._run_startup_phases``): the pages of runtime/events.db
    are read when the warm-up starts the engine (its first engine sweep). Just
    under 20 percent unused pages nothing is compacted; just over it the
    database is compacted before the engine starts and its unused share is
    then within 20 percent.
    """
    import sqlite3
    from contextlib import closing

    from src.extensions import registry
    from src.mcp import server
    from src.mcp.restart import WARMUP_FIRST_SWEEP, WARMUP_STEPS

    (tmp_path / "project.yaml").write_text("key: t-proj\n")
    path = store.db_path(tmp_path)

    def pages() -> tuple[int, int]:
        with closing(sqlite3.connect(path)) as c:
            free = c.execute("PRAGMA freelist_count").fetchone()[0]
            return free, c.execute("PRAGMA page_count").fetchone()[0]

    def share() -> float:
        free, total = pages()
        return free / total

    # A real journal database with rows of one page each, deleted one by one
    # until the unused share lies in (low, high].
    JournalWriter(tmp_path).append("run/start", {"label": "kept"}, run_id="P")
    conn = store.connect(tmp_path)
    conn.execute("CREATE TABLE filler (id INTEGER PRIMARY KEY, b BLOB)")
    conn.executemany(
        "INSERT INTO filler VALUES (?, zeroblob(4000))", [(i,) for i in range(800)]
    )
    conn.commit()
    for row in range(800):
        if low < share() <= high:
            break
        conn.execute("DELETE FROM filler WHERE id = ?", (row,))
        conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before_free, before_total = pages()
    assert low < before_free / before_total <= high

    order: list[str] = []
    at_engine_start: list[tuple[int, int]] = []
    real_compact = store.compact_journal_at_start

    def compact(project_path):
        done = real_compact(project_path)
        order.append(f"compact:{done}")
        return done

    real_extension = registry.get_extension

    class _Delivery:
        """The delivery extension; its first engine sweep is the engine start."""

        def first_engine_sweep(self, project_path):
            order.append("engine")
            at_engine_start.append(pages())

        def __getattr__(self, name):
            return getattr(real_extension("delivery"), name)

    monkeypatch.setattr(store, "compact_journal_at_start", compact)
    monkeypatch.setattr(
        registry,
        "get_extension",
        lambda point: _Delivery() if point == "delivery" else real_extension(point),
    )
    monkeypatch.setattr("src.mcp.restart._LIFECYCLES", {})
    monkeypatch.setattr("src.mcp.restart.watch_starting_overrun", lambda *a, **k: None)
    monkeypatch.setattr("src.runtime_stores.start_stand_stores", lambda *a, **k: None)
    monkeypatch.setattr("src.tracing.stamp_build_revision", lambda: "rev")
    monkeypatch.setattr("src.tracing.bind_process_project", lambda p: None)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **k: None)
    monkeypatch.setattr(
        "src.config.project_identity.ensure_project_identity", lambda *a, **k: None
    )
    monkeypatch.setattr(server, "_startup_stream_store", lambda p: None)
    monkeypatch.setattr(
        "src.mcp.validation_requests.recreate_validation_store", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "src.journal.projections.start_projection_writer", lambda *a, **k: None
    )
    real_steps = server._warmup_steps
    monkeypatch.setattr(
        server,
        "_warmup_steps",
        lambda p, h=None: {
            **{name: (lambda: None) for name in WARMUP_STEPS},
            WARMUP_FIRST_SWEEP: real_steps(p, h)[WARMUP_FIRST_SWEEP],
        },
    )

    server._run_startup_phases(tmp_path)

    assert order == [
        f"compact:{compacted}",
        "engine",
    ]  # decided before the engine starts
    [(free, total)] = at_engine_start
    if compacted:
        assert free / total <= 0.20 and total < before_total
    else:  # nothing compacted: the pages are all still there, most still unused
        assert total >= before_total and free / total > 0.15
    assert [
        e.payload["label"]
        for e in JournalReader(tmp_path).iter_events(kinds=["run/start"])
    ] == ["kept"]


@verifies("COM-2725", note="the journaled slow-read event names the role of the")
def test_slow_projection_read_names_role(bound_project, monkeypatch):
    """
    reading process, for the execution loop and for the server."""
    from src import tracing
    from src.journal import projections

    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)
    slow_ms = projections.projection_writer_period_s() * 1000 + 1
    for env_role in ("loop", None):  # the server sets no role: it is "blue"
        if env_role is None:
            monkeypatch.delenv("SPEC_EDITOR_ROLE", raising=False)
        else:
            monkeypatch.setenv("SPEC_EDITOR_ROLE", env_role)
        assert projections.report_slow_projection_read(
            bound_project, "delivery_state", 10, slow_ms
        )
        tracing.drain_op_events()

    events = JournalReader(bound_project).iter_events(kinds=["projection/slow-read"])
    payloads = [e.payload for e in events]
    assert [p["role"] for p in payloads] == ["loop", "blue"]
    assert [p["pid"] for p in payloads] == [os.getpid(), os.getpid()]


@pytest.mark.parametrize("key", ["task_records", "duty"])
@verifies(
    "COM-609", "COM-2759", "COM-2690", note="a second OS process adopts newer stored"
)
def test_second_process_takes_up_stored_state(bound_project, key):
    """
    rows or a JSON slot, folds only the later tail and makes no database write.
    Equal and older checkpoints leave its kept state in place.
    """
    import copy
    import selectors
    import sqlite3
    import subprocess
    import sys
    import textwrap

    from src import tracing
    from src.journal.projections import PROJECTIONS, save_projection
    from src.journal.projections.base import apply
    from src.journal.projections.cache import ProjectionCache

    project = bound_project
    writer = JournalWriter(project)
    writer.append("run/start", {"label": "initial"}, run_id="initial", agent="pm")
    initial = copy.deepcopy(save_projection(project, key))
    tracing.drain_op_events()
    cache = ProjectionCache(project)
    initial_seq = cache.stored_last_seq(key)
    script = textwrap.dedent("""
        import json
        import sys
        from src.journal.projections import PROJECTIONS, _WRITERS
        from src.journal.projections.cache import ProjectionCache, _LIVE
        from src.journal.reader import JournalReader

        project, key = sys.argv[1:]
        cache = ProjectionCache(project)
        reader = JournalReader(project)
        for command in sys.stdin:
            if command.strip() == "stop":
                break
            assert not _WRITERS
            state = cache.read_projection_in_memory(PROJECTIONS[key], reader)
            print(json.dumps({
                "last_seq": state["last_seq"],
                "state": state,
                "live_seq": _LIVE[(project, key)][1],
                "restore": cache.last_restore,
            }), flush=True)
    """)
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script, str(project.resolve()), key],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        with sqlite3.connect(store.db_path(project)) as observer:

            def read():
                before = observer.execute("PRAGMA data_version").fetchone()
                process.stdin.write("read\n")
                process.stdin.flush()
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    assert selector.select(timeout=30), "reader process did not respond"
                line = process.stdout.readline()
                assert line, process.communicate(timeout=10)[1]
                result = json.loads(line)
                assert observer.execute("PRAGMA data_version").fetchone() == before
                return result

            first = read()
            assert first["live_seq"] == initial_seq

            for i in range(8):
                writer.append(
                    "run/start", {"label": str(i)}, run_id=f"run-{i}", agent="pm"
                )
            saved = save_projection(project, key)
            tracing.drain_op_events()
            saved_seq = cache.stored_last_seq(key)
            assert saved_seq > initial_seq
            for i in range(3):
                writer.append(
                    "run/start", {"label": str(i)}, run_id=f"tail-{i}", agent="pm"
                )
            head = JournalReader(project).last_seq()
            later = read()
            assert later["last_seq"] == head
            assert later["live_seq"] == saved_seq
            assert later["restore"]["restored_from_seq"] == saved_seq
            assert later["restore"]["tail_events"] == head - saved_seq
            assert later["restore"]["write_ms"] == 0.0
            expected = apply(
                PROJECTIONS[key],
                JournalReader(project).iter_events(min_seq=saved_seq + 1),
                copy.deepcopy(saved),
            )
            assert later["state"] == expected
            print(f"{key}: stored checkpoint load {later['restore']['read_ms']} ms")

            # An equal checkpoint and then an older one must not replace live.
            assert read()["live_seq"] == saved_seq
            cache._save(PROJECTIONS[key], initial, initial_seq)
            older = read()
            assert older["live_seq"] == saved_seq
            assert older["restore"]["restored_from_seq"] == head
            assert older["restore"]["tail_events"] == 0
            assert older["restore"]["write_ms"] == 0.0
            assert older["last_seq"] == head
            assert older["state"] == expected
    finally:
        try:
            _, stderr = process.communicate("stop\n", timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
    assert process.returncode == 0, stderr


@verifies("COM-2756", note="a gate wait past its limit journals one event naming both")
def test_writer_gate_wait_limit_journaled(tmp_path, monkeypatch):
    """
    threads' places, and the caller returns without a save (COM-2755)."""
    import threading

    from src.journal.projections import cache as cache_module

    monkeypatch.setattr(cache_module, "GATE_WAIT_FLOOR_S", 0.2)
    monkeypatch.setattr(cache_module, "_PASS_LONGEST_S", 0.0)
    JournalWriter(tmp_path).append(
        "run/start", {"label": "root"}, run_id="P", agent="pm"
    )
    inside, release = threading.Event(), threading.Event()

    def sweep() -> None:
        with cache_module.projection_saves_forbidden():
            inside.set()
            release.wait(30)

    thread = threading.Thread(target=sweep, name="sweep-thread")
    thread.start()
    assert inside.wait(10)
    try:
        assert cache_module.writer_gate_holders()["holder"].startswith("sweep-thread")
        assert cache_module.wait_for_writer_gate(tmp_path) is False
        with pytest.raises(cache_module.WriterGateWaitExpiredError):
            with cache_module._projection_writer(tmp_path):
                pass
    finally:
        release.set()
        thread.join(10)
    expired = [
        e
        for e in JournalReader(tmp_path).iter_events()
        if "writer-gate-wait-expired" in e.kind
    ]
    assert len(expired) == 2
    payload = expired[0].payload
    assert "sweep-thread" in str(payload["holder"]) and payload["waiter"]
    # the gate is free again: a save goes through
    assert cache_module.wait_for_writer_gate(tmp_path) is True
    with cache_module._WRITER_ACTIVITY:
        cache_module._WRITING = False
        cache_module._WRITER_ACTIVITY.notify_all()


@verifies(
    "COM-2756", note="a pass that waited, through a lock, for a thread waiting for"
)
def test_gate_limit_ignores_pass_lengthened_by_gate_wait(tmp_path, monkeypatch):
    """
    the writer gate does not raise the gate wait limit; a longer pass without such a
    wait still raises it (SRC-BUG-1935)."""
    import threading
    import time

    from src.journal.projections import cache as cache_module
    from src.utils.lock_waits import NamedLock, awaited_lock

    monkeypatch.setattr(cache_module, "GATE_WAIT_FLOOR_S", 0.2)
    monkeypatch.setattr(cache_module, "_PASS_LONGEST_S", 0.0)
    JournalWriter(tmp_path).append(
        "run/start", {"label": "root"}, run_id="P", agent="pm"
    )
    shared = NamedLock("test-shared")
    limit_before = cache_module.writer_gate_wait_limit_s()

    # 1) The deadlock episode: the saver holds the shared lock and waits for the gate,
    #    the pass waits for the shared lock until the saver's gate wait expires.
    inside, saver_holds = threading.Event(), threading.Event()
    pass_ident: list[int] = []
    gate_results: list[bool] = []

    def sweep() -> None:
        with cache_module.projection_saves_forbidden():
            pass_ident.append(threading.get_ident())
            inside.set()
            assert saver_holds.wait(10)
            with shared:
                pass

    def saver() -> None:
        assert inside.wait(10)
        with shared:
            saver_holds.set()
            deadline = time.monotonic() + 10
            while (
                awaited_lock(pass_ident[0], None).get("awaited_lock") != "test-shared"
            ):
                assert time.monotonic() < deadline, "the pass never waited for the lock"
                time.sleep(0.005)
            gate_results.append(cache_module.wait_for_writer_gate(tmp_path))

    threads = [
        threading.Thread(target=sweep, name="sweep-thread"),
        threading.Thread(target=saver, name="saver-thread"),
    ]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()
    lengthened_s = time.perf_counter() - started
    assert gate_results == [False]  # the wait expired and nothing was saved
    assert lengthened_s >= limit_before
    assert not cache_module._PASS_LENGTHENED and not cache_module._PASS_THREADS
    # the lengthened pass did not count: the next limit is not larger than before
    assert cache_module.writer_gate_wait_limit_s() <= limit_before

    # 2) A longer pass whose lock wait is for a thread NOT waiting for the gate counts.
    holding, release = threading.Event(), threading.Event()

    def holder() -> None:
        with shared:
            holding.set()
            release.wait(10)

    holder_thread = threading.Thread(target=holder, name="holder-thread")
    holder_thread.start()
    assert holding.wait(10)
    timer = threading.Timer(0.3, release.set)
    timer.start()
    with cache_module.projection_saves_forbidden():
        with shared:
            pass
    holder_thread.join(10)
    timer.join(10)
    assert cache_module.writer_gate_wait_limit_s() > limit_before


@verifies(
    "COM-2723",
    note="after catch-up closes the finding, a new lag over one minute raises one new finding; repeated checks raise none.",
)
def test_card_rows_lag_finding_reopens(tmp_path: Path, monkeypatch) -> None:
    """"""
    import src.tracing as tracing
    from src.agents.questions import QuestionList
    from src.journal.models import JournalEvent
    from src.journal.projections import card_rows

    emitted: list[tuple] = []
    monkeypatch.setattr(
        tracing, "emit_op_event", lambda *a, **k: emitted.append((a, k))
    )
    card_rows._lag_since.clear()
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:00Z",
            kind="element/changed",
            elements=["E-1"],
            payload={
                "project": tmp_path.name,
                "element_id": "E-1",
                "action": "update",
                "before_hash": "a",
                "after_hash": "b",
            },
        ),
    )
    conn = store.connect(tmp_path, create=False)
    try:
        conn.execute("DELETE FROM journal_meta WHERE key = ?", (card_rows.SEQ_KEY,))
    finally:
        conn.close()

    assert card_rows.report_card_rows_lag(tmp_path, now=1000.0) is None
    first_finding = card_rows.report_card_rows_lag(tmp_path, now=1061.0)
    assert first_finding
    assert [q.id for q in QuestionList(tmp_path).list_open()] == [first_finding]
    assert len([a for a, _ in emitted if a[0] == "duty/finding"]) == 1

    card_rows.build_card_rows(tmp_path)
    assert card_rows.report_card_rows_lag(tmp_path, now=1200.0) is None
    assert QuestionList(tmp_path).list_open() == []
    assert card_rows.report_card_rows_lag(tmp_path, now=1400.0) is None
    assert QuestionList(tmp_path).list_open() == []
    assert len([a for a, _ in emitted if a[0] == "duty/finding"]) == 1

    conn = store.connect(tmp_path, create=False)
    try:
        caught_up_seq = card_rows.applied_seq(conn)
    finally:
        conn.close()
    assert caught_up_seq > 0

    store.append_event(
        tmp_path,
        JournalEvent(
            seq=caught_up_seq + 1,
            ts="2030-01-01T00:10:00Z",
            kind="element/changed",
            elements=["E-1"],
            payload={
                "project": tmp_path.name,
                "element_id": "E-1",
                "action": "update",
                "before_hash": "b",
                "after_hash": "c",
            },
        ),
    )
    conn = store.connect(tmp_path, create=False)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO journal_meta (key, value) VALUES (?, ?)",
            (card_rows.SEQ_KEY, str(caught_up_seq)),
        )
        (new_head,) = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
        ).fetchone()
    finally:
        conn.close()
    assert new_head > caught_up_seq

    assert card_rows.report_card_rows_lag(tmp_path, now=2000.0) is None
    assert card_rows.report_card_rows_lag(tmp_path, now=2059.0) is None
    assert QuestionList(tmp_path).list_open() == []
    assert len([a for a, _ in emitted if a[0] == "duty/finding"]) == 1

    second_finding = card_rows.report_card_rows_lag(tmp_path, now=2061.0)
    assert second_finding
    assert second_finding != first_finding
    assert card_rows.report_card_rows_lag(tmp_path, now=2150.0) == second_finding
    assert card_rows.report_card_rows_lag(tmp_path, now=2300.0) == second_finding

    finding_events = [a for a, _ in emitted if a[0] == "duty/finding"]
    assert len(finding_events) == 2
    evidence = finding_events[1][3]["evidence"]
    assert evidence["card_rows_seq"] == caught_up_seq
    assert evidence["journal_head"] == new_head
    assert evidence["lag_seconds"] == 61.0
    open_questions = QuestionList(tmp_path).list_open()
    assert [q.id for q in open_questions] == [second_finding]
    assert open_questions[0].context["card_rows_seq"] == caught_up_seq
    assert open_questions[0].context["journal_head"] == new_head
    assert open_questions[0].context["lag_seconds"] == 61.0


@verifies(
    "COM-2721",
    note="E1: build_card_rows releases the journal write lock between batches so an append_event issued mid-build commits and is folded.",
)
def test_card_rows_build_batches_release_lock(tmp_path: Path, monkeypatch) -> None:
    """"""
    import threading
    from contextlib import contextmanager

    from src.journal.models import JournalEvent
    from src.journal.projections import card_rows
    from src.journal.projections.element_versions import ElementVersionsProjection

    monkeypatch.setattr(
        ElementVersionsProjection, "count_owner_versions", lambda *a: None
    )

    def change(element_id: str, after: str, seq: int = 1) -> JournalEvent:
        return JournalEvent(
            seq=seq,
            ts="2030-01-01T00:00:00Z",
            kind="element/changed",
            elements=[element_id],
            payload={
                "project": tmp_path.name,
                "element_id": element_id,
                "action": "update",
                "before_hash": "a",
                "after_hash": after,
            },
        )

    # Seed 1000 events directly into journal_events with empty card tables.
    conn = store.connect(tmp_path)
    assert conn is not None
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            [
                (
                    seq,
                    "2030-01-01T00:00:00Z",
                    change(f"E-{seq % 200}", f"h-{seq}", seq=seq).model_dump_json(),
                )
                for seq in range(1, 1001)
            ],
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    real_short_write = card_rows._short_write
    batches_completed = 0
    concurrent_result: dict[str, object] = {}

    @contextmanager
    def observing_short_write(db_conn):
        nonlocal batches_completed
        with real_short_write(db_conn):
            yield
        batches_completed += 1
        # After batch #3 commits (1 delete + 2 event batches), the write lock
        # must be free while the build still has hundreds of events left.
        if batches_completed == 3:
            assert not db_conn.in_transaction
            mid_applied = card_rows.applied_seq(db_conn)
            concurrent_result["mid_applied"] = mid_applied
            errors: list[BaseException] = []

            def _append_from_other_thread() -> None:
                try:
                    stamped = store.append_event(
                        tmp_path, change("E-CONCURRENT", "mid-build")
                    )
                    concurrent_result["appended_seq"] = stamped.seq
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            worker = threading.Thread(target=_append_from_other_thread)
            worker.start()
            worker.join(timeout=5.0)
            assert not worker.is_alive(), "append_event blocked on build_card_rows lock"
            assert not errors, errors

    monkeypatch.setattr(card_rows, "_short_write", observing_short_write)

    built_seq = card_rows.build_card_rows(tmp_path, batch=100)
    head = JournalReader(tmp_path).last_seq()

    assert batches_completed >= 10
    assert 0 < int(concurrent_result["mid_applied"]) < 1000
    assert concurrent_result["appended_seq"] == 1001
    assert head == 1001
    assert built_seq == head

    conn = store.connect(tmp_path, create=False)
    try:
        assert card_rows.applied_seq(conn) == head
        concurrent_versions = card_rows.read_slice(conn, "E-CONCURRENT", None)[
            "versions"
        ]
        assert [v["after_hash"] for v in concurrent_versions] == ["mid-build"]
        assert concurrent_versions[0]["seq"] == 1001
    finally:
        conn.close()

    # Subsequent event after catch-up is applied in its own transaction.
    after = store.append_event(tmp_path, change("E-CONCURRENT", "post-build"))
    conn = store.connect(tmp_path, create=False)
    try:
        assert card_rows.applied_seq(conn) == after.seq
        concurrent_versions = card_rows.read_slice(conn, "E-CONCURRENT", None)[
            "versions"
        ]
        assert [v["after_hash"] for v in concurrent_versions] == [
            "mid-build",
            "post-build",
        ]
    finally:
        conn.close()


def test_card_rows_fast_path_skips_projections_for_non_card_events_and_advances_seq(
    tmp_path: Path, monkeypatch
) -> None:
    from src.journal import store
    from src.journal.models import JournalEvent
    from src.journal.projections import card_rows
    from src.journal.projections.card_details import CardDetailsProjection
    from src.journal.projections.element_versions import ElementVersionsProjection

    def _forbid_fold(*_args, **_kwargs):
        raise AssertionError("projection fold should be skipped for non-card event")

    monkeypatch.setattr(CardDetailsProjection, "fold", _forbid_fold)
    monkeypatch.setattr(ElementVersionsProjection, "fold", _forbid_fold)

    for kind in ("agent/heartbeat", "run/heartbeat", "kpi/value"):
        stored = store.append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts="2030-01-01T00:00:00Z",
                kind=kind,
                payload={"task_id": "P::T1", "value": 1},
            ),
        )
        assert stored.seq > 0

    conn = store.connect(tmp_path, create=False)
    assert conn is not None
    try:
        assert (
            card_rows.applied_seq(conn)
            == conn.execute("SELECT MAX(seq) FROM journal_events").fetchone()[0]
            == 3
        )
    finally:
        conn.close()

    monkeypatch.undo()
    monkeypatch.setattr(
        ElementVersionsProjection, "count_owner_versions", lambda *a: None
    )

    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:01Z",
            kind="element/changed",
            elements=["E-FP"],
            payload={
                "element_id": "E-FP",
                "action": "update",
                "before_hash": "h1",
                "after_hash": "h2",
                "copy": "blue",
            },
        ),
    )
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:02Z",
            kind="plan/applied",
            elements=["E-FP"],
            payload={"plan_id": "P-FP", "tasks": [{"id": "T1", "goal": "fast"}]},
        ),
    )
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:03Z",
            kind="task/failed",
            elements=["E-FP"],
            payload={
                "plan_id": "P-FP",
                "task_id": "P-FP::T1",
                "attempt": 1,
                "role": "coding",
                "outcome": "failed",
            },
        ),
    )
    conn = store.connect(tmp_path, create=False)
    assert conn is not None
    try:
        assert card_rows.applied_seq(conn) == 6
        sliced = card_rows.read_slice(conn, "E-FP", "P-FP")
        assert [v["after_hash"] for v in sliced["versions"]] == ["h2"]
        assert sliced["facts"] == {"T1": {"goal": "fast", "fix_rounds": 0}}
        assert [t[0] for t in sliced["tasks"]] == ["P-FP::T1"]
    finally:
        conn.close()


@verifies("COM-2740")
def test_op_tables_archive_and_compact(tmp_path):
    """COM-2740.drop_dead_op_tables archives unarchived dead op_events rows to
    runtime/events_archive.db, drops the dead table and its indexes, compacts
    runtime/events.db, and leaves everything unchanged on a second run."""
    import sqlite3
    from contextlib import closing

    from src.journal.store import OP_EVENT_COLUMNS, db_path, drop_dead_op_tables

    dead = ["op_events", "op_events_element", "op_events_run"]
    (tmp_path / "project.yaml").write_text("key: t-proj\n")
    JournalWriter(tmp_path).append("run/start", {"label": "kept"}, run_id="P")

    path = db_path(tmp_path)
    archive = path.with_name("events_archive.db")
    op_table_ddl = (
        "CREATE TABLE op_events (seq INTEGER PRIMARY KEY, "
        + ", ".join(f"{n} {t}" for n, t in OP_EVENT_COLUMNS)
        + ")"
    )

    # Pre-seed events_archive.db with seq=1 so we can verify existing rows are kept untouched.
    with closing(sqlite3.connect(archive)) as arch, arch:
        arch.execute(op_table_ddl)
        arch.execute(
            "INSERT INTO op_events (seq, ts, element_id, operation, event, level, message, run_id, payload, host) "
            "VALUES (1, '2026-10-08T00:00:00Z', 'COM-1', 'op/a', 'ev/a', 'info', 'already-archived', 'P1', '{}', 'h1')"
        )

    # Populate dead op_events and its two indexes in runtime/events.db with both
    # an already-archived seq=1 and many unarchived rows so compaction visibly shrinks the DB.
    bulk_payload = '{"blob":"' + ("x" * 2048) + '"}'
    with closing(sqlite3.connect(path)) as c:
        with c:
            c.execute(op_table_ddl)
            c.execute("CREATE INDEX op_events_element ON op_events (element_id, seq)")
            c.execute("CREATE INDEX op_events_run ON op_events (run_id, seq)")
            c.execute(
                "INSERT INTO op_events (seq, ts, element_id, operation, event, level, message, run_id, payload, host) "
                "VALUES (1, '2026-10-08T00:00:00Z', 'COM-1', 'op/a', 'ev/a', 'info', 'stale-duplicate', 'P1', '{}', 'h1')"
            )
            c.executemany(
                "INSERT INTO op_events (seq, ts, element_id, operation, event, level, message, run_id, payload, host) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        seq,
                        f"2026-10-09T00:{seq // 60:02d}:{seq % 60:02d}Z",
                        f"COM-{seq}",
                        "op/dead",
                        "ev/dead",
                        "info",
                        f"dead-row-{seq}",
                        "P2",
                        bulk_payload,
                        "h1",
                    )
                    for seq in range(2, 202)
                ],
            )
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def db_stats() -> tuple[int, int, int, list[tuple]]:
        with closing(sqlite3.connect(path)) as c:
            version = c.execute("PRAGMA schema_version").fetchone()[0]
            pages = c.execute("PRAGMA page_count").fetchone()[0]
            freelist = c.execute("PRAGMA freelist_count").fetchone()[0]
            objects = c.execute(
                "SELECT type, name, sql FROM sqlite_master ORDER BY name"
            ).fetchall()
        return version, pages, freelist, objects

    def archive_rows() -> list[tuple]:
        with closing(sqlite3.connect(archive)) as c:
            return c.execute(
                "SELECT seq, element_id, message, run_id FROM op_events ORDER BY seq"
            ).fetchall()

    size_before = path.stat().st_size
    _, pages_before, _, _ = db_stats()

    assert drop_dead_op_tables(tmp_path) == dead

    # All unarchived rows moved to events_archive.db; existing seq=1 left untouched.
    rows = archive_rows()
    assert len(rows) == 201
    assert rows[0] == (1, "COM-1", "already-archived", "P1")
    assert rows[1] == (2, "COM-2", "dead-row-2", "P2")
    assert rows[-1] == (201, "COM-201", "dead-row-201", "P2")

    # Dead objects are gone, journal_events is intact, and events.db is compacted.
    version_after, pages_after, freelist_after, objects_after = db_stats()
    object_names = {name for _kind, name, _sql in objects_after}
    assert object_names.isdisjoint(dead)
    assert "journal_events" in object_names
    assert [
        e.payload["label"]
        for e in JournalReader(tmp_path).iter_events(kinds=["run/start"])
    ] == ["kept"]
    assert pages_after < pages_before
    assert freelist_after == 0
    assert path.stat().st_size < size_before

    # Second run changes nothing.
    size_after = path.stat().st_size
    assert drop_dead_op_tables(tmp_path) == []
    assert db_stats() == (version_after, pages_after, freelist_after, objects_after)
    assert archive_rows() == rows
    assert path.stat().st_size == size_after


def test_journal_archive_kpis_unified_store_skips_legacy_dbs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """journal_archive_kpis uses continuity count on unified store instead of events.db."""
    (tmp_path / "runtime" / "tracestorage").mkdir(parents=True, exist_ok=True)
    (tmp_path / "runtime" / "tracestorage" / "events.sqlite").write_bytes(b"")

    def _forbid_connect(*args, **kwargs):
        raise AssertionError("connect must not be called when unified store is active")

    monkeypatch.setattr(store, "connect", _forbid_connect)

    class _FakeReceiver:
        @staticmethod
        def enabled(_project_path):
            return True

        @staticmethod
        def continuity(_project_path):
            return {"count": 42, "last_seq": 100}

    monkeypatch.setattr(store, "_native_receiver", _FakeReceiver)
    result = store.journal_archive_kpis(tmp_path)
    assert result["journal_live_rows"] == 42
    assert result["journal_archive_rows_in_hot_window"] == 0


def test_append_op_events_isolates_non_leaf_owner_records(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Non-leaf MOD-* and COM-* op records do not poison valid leaf records in the same batch."""
    committed: list[dict] = []

    class _FakeReceiver:
        @staticmethod
        def enabled(_project_path):
            return True

        @staticmethod
        def append_operations(_project_path, records):
            for rec in records:
                if rec["element_id"] in {"MOD-005", "COM-693"}:
                    raise RuntimeError("operation owner must be a known model leaf")
            committed.extend(records)

    monkeypatch.setattr(store, "_native_receiver", _FakeReceiver)
    monkeypatch.setattr(
        store,
        "report_error_once",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("unexpected report_error_once")
        ),
    )

    store.append_op_events(
        tmp_path,
        [
            {
                "element_id": "MOD-005",
                "operation": "split_unknown_fields",
                "event": "op/finished",
            },
            {"element_id": "COM-1000", "operation": "leaf_a", "event": "op/finished"},
            {"element_id": "COM-693", "operation": "non_leaf", "event": "op/finished"},
            {"element_id": "COM-1001", "operation": "leaf_b", "event": "op/finished"},
        ],
    )
    assert [rec["element_id"] for rec in committed] == ["COM-1000", "COM-1001"]


@verifies("COM-3153")
def test_journal_and_legacy_db_use_project_runtime_dir(tmp_path):
    from src import legacy_db

    # Fresh project defaults to consolidated .spec-editor/runtime.
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert store.db_path(fresh) == fresh / ".spec-editor" / "runtime" / "events.db"
    assert (
        store.op_db_path(fresh) == fresh / ".spec-editor" / "runtime" / "op_events.db"
    )
    assert (
        store.projection_db_path(fresh)
        == fresh / ".spec-editor" / "runtime" / "events.db"
    )
    assert legacy_db.migrated(fresh) is False

    # Legacy project with top-level runtime/ falls back when .spec-editor/runtime is absent.
    legacy = tmp_path / "legacy"
    (legacy / "runtime").mkdir(parents=True)
    assert store.db_path(legacy) == legacy / "runtime" / "events.db"
    assert store.op_db_path(legacy) == legacy / "runtime" / "op_events.db"
    assert store.projection_db_path(legacy) == legacy / "runtime" / "events.db"
    assert legacy_db.migrated(legacy) is False

    (legacy / "runtime" / "tracestorage").mkdir(parents=True)
    (legacy / "runtime" / "tracestorage" / "events.sqlite").write_bytes(b"")
    assert legacy_db.migrated(legacy) is True
    assert (
        store.projection_db_path(legacy) == legacy / "runtime" / "projections_cache.db"
    )
    assert (
        store.canonical_store_path(legacy)
        == legacy / "runtime" / "tracestorage" / "events.sqlite"
    )

    # Consolidated .spec-editor/runtime takes precedence over legacy runtime/.
    consolidated = tmp_path / "consolidated"
    (consolidated / "runtime" / "tracestorage").mkdir(parents=True)
    (consolidated / "runtime" / "tracestorage" / "events.sqlite").write_bytes(b"")
    (consolidated / ".spec-editor" / "runtime").mkdir(parents=True)
    assert (
        store.db_path(consolidated)
        == consolidated / ".spec-editor" / "runtime" / "events.db"
    )
    assert (
        store.op_db_path(consolidated)
        == consolidated / ".spec-editor" / "runtime" / "op_events.db"
    )
    assert legacy_db.migrated(consolidated) is False
    assert (
        store.projection_db_path(consolidated)
        == consolidated / ".spec-editor" / "runtime" / "events.db"
    )

    (consolidated / ".spec-editor" / "runtime" / "tracestorage").mkdir(parents=True)
    (
        consolidated / ".spec-editor" / "runtime" / "tracestorage" / "events.sqlite"
    ).write_bytes(b"")
    assert legacy_db.migrated(consolidated) is True
    assert (
        store.projection_db_path(consolidated)
        == consolidated / ".spec-editor" / "runtime" / "projections_cache.db"
    )
    assert (
        store.canonical_store_path(consolidated)
        == consolidated / ".spec-editor" / "runtime" / "tracestorage" / "events.sqlite"
    )


@verifies("COM-3235")
def test_worker_queries_se_server_without_local_tracestorage_pool(
    tmp_path: Path, monkeypatch
):
    """Worker load_events/last_seq/shared_reader route to se-server without local tracestorage pools."""
    import os
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from src.journal import store
    from src.journal.models import JournalEvent
    from src.journal.reader import shared_reader

    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "tracestorage").mkdir(parents=True)
    (runtime_dir / "tracestorage" / "events.sqlite").write_bytes(b"")

    sample_events = [
        {
            "seq": 10,
            "ts": "2026-12-24T00:00:00.000Z",
            "kind": "run/start",
            "run_id": "run-1",
            "agent": "worker",
            "elements": ["COM-1"],
            "payload": {"phase": "init"},
        },
        {
            "seq": 11,
            "ts": "2026-12-24T00:01:00.000Z",
            "kind": "run/end",
            "run_id": "run-1",
            "agent": "worker",
            "elements": ["COM-1"],
            "payload": {"status": "ok"},
        },
    ]
    recorded_commands: list[tuple[str, dict]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            arguments = body["params"]["arguments"]
            command = arguments["command"]
            args = arguments.get("args") or {}
            recorded_commands.append((command, args))
            if command == "journal_query":
                kinds = args.get("kinds")
                rows = [
                    ev for ev in sample_events if kinds is None or ev["kind"] in kinds
                ]
                payload = {"status": "ok", "value": rows}
            elif command == "journal_head":
                payload = {"status": "ok", "value": 11}
            else:
                payload = {"status": "error", "message": f"unexpected {command}"}
            response = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": payload}}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    (runtime_dir / "mcp-http.json").write_text(
        json.dumps({"port": port, "pid": os.getpid() + 100000}), encoding="utf-8"
    )

    local_calls: list[str] = []

    def _forbid_local(name: str):
        def _fail(*args, **kwargs):
            local_calls.append(name)
            raise AssertionError(f"local tracestorage pool opened via {name}")

        return _fail

    try:
        try:
            import spec_editor_core_bridge.journal as bridge_journal
        except ModuleNotFoundError:
            bridge_journal = None

        if bridge_journal is not None:
            monkeypatch.setattr(
                bridge_journal, "load_events", _forbid_local("load_events")
            )
            monkeypatch.setattr(
                bridge_journal, "store_last_seq", _forbid_local("store_last_seq")
            )
            monkeypatch.setattr(bridge_journal, "index", _forbid_local("index"))
        if store._native_receiver is not None:
            monkeypatch.setattr(
                store._native_receiver, "continuity", _forbid_local("continuity")
            )

        direct = store.query_remote_journal_events(tmp_path, kinds=["run/start"])
        assert direct is not None
        assert [ev.seq for ev in direct] == [10]

        loaded = store.load_events(tmp_path, kinds=["run/start"])
        assert [ev.seq for ev in loaded] == [10]

        loaded_dicts = store.load_events(tmp_path, kinds=["run/end"], as_dicts=True)
        assert loaded_dicts == [sample_events[1]]

        assert store.last_seq(tmp_path) == 11

        reader = shared_reader(tmp_path)
        assert [ev.seq for ev in reader.window(kinds=["run/start"])] == [10]
        assert reader.last_seq() == 11
        assert local_calls == []
        commands = [cmd for cmd, _ in recorded_commands]
        assert set(commands) == {"journal_query", "journal_head"}
        assert commands.count("journal_query") >= 4
        assert commands.count("journal_head") >= 2
    finally:
        server.shutdown()
        server.server_close()

    # Once se-server is stopped, remote query returns None and local fallback is used.
    assert store.query_remote_journal_events(tmp_path) is None

    if bridge_journal is not None:
        fallback_events = [JournalEvent.model_validate(sample_events[0])]
        monkeypatch.setattr(
            bridge_journal, "load_events", lambda *a, **kw: fallback_events
        )
        monkeypatch.setattr(bridge_journal, "store_last_seq", lambda *a, **kw: 42)
        if store._native_receiver is not None:
            monkeypatch.setattr(
                store._native_receiver,
                "continuity",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no receiver")),
            )

        assert store.load_events(tmp_path) == fallback_events
        assert store.last_seq(tmp_path) == 42


@verifies("COM-3235")
def test_resident_workers_query_se_server_over_loopback_or_socket(
    tmp_path: Path, monkeypatch
):
    """Resident workers and engine_process route shared_reader/JournalReader reads to se-server over loopback HTTP or Unix socket without local tracestorage pools."""
    import os
    import socket
    import socketserver
    import tempfile
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

    from src.journal import seq_cache, store
    from src.journal.reader import JournalReader, shared_reader

    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "tracestorage").mkdir(parents=True)
    (runtime_dir / "tracestorage" / "events.sqlite").write_bytes(b"")

    sample_events = [
        {
            "seq": 21,
            "ts": "2026-12-24T00:00:00.000Z",
            "kind": "run/start",
            "run_id": "run-worker",
            "agent": "coding",
            "elements": ["COM-3235"],
            "payload": {"role": "coding"},
        },
        {
            "seq": 22,
            "ts": "2026-12-24T00:01:00.000Z",
            "kind": "run/end",
            "run_id": "run-worker",
            "agent": "tester",
            "elements": ["COM-3235"],
            "payload": {"role": "tester"},
        },
        {
            "seq": 23,
            "ts": "2026-12-24T00:02:00.000Z",
            "kind": "llm/call-finished",
            "run_id": "run-worker",
            "agent": "devops",
            "elements": ["COM-3235"],
            "payload": {"account_id": "acct-1", "role": "devops"},
        },
    ]

    recorded_commands: list[tuple[str, str, dict]] = []

    def _make_handler(transport_label: str):
        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                arguments = body["params"]["arguments"]
                command = arguments["command"]
                args = arguments.get("args") or {}
                recorded_commands.append((transport_label, command, args))
                if command == "journal_query":
                    kinds = args.get("kinds")
                    seqs = args.get("seqs")
                    min_seq = args.get("min_seq")
                    agent = args.get("agent")
                    rows = [
                        ev
                        for ev in sample_events
                        if (kinds is None or ev["kind"] in kinds)
                        and (seqs is None or ev["seq"] in seqs)
                        and (min_seq is None or ev["seq"] >= min_seq)
                        and (agent is None or ev["agent"] == agent)
                    ]
                    tail = args.get("tail")
                    head = args.get("head")
                    if tail is not None:
                        rows = rows[-tail:]
                    elif head is not None:
                        rows = rows[:head]
                    payload = {"status": "ok", "value": rows}
                elif command == "journal_head":
                    payload = {"status": "ok", "value": 23}
                else:
                    payload = {"status": "error", "message": f"unexpected {command}"}
                response = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {"structuredContent": payload},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, format: str, *args) -> None:
                return

        return _Handler

    local_calls: list[str] = []

    def _forbid_local(name: str):
        def _fail(*args, **kwargs):
            local_calls.append(name)
            raise AssertionError(f"local tracestorage pool opened via {name}")

        return _fail

    try:
        import spec_editor_core_bridge.journal as bridge_journal
    except ModuleNotFoundError:
        bridge_journal = None
    try:
        import spec_editor_core_bridge.tracestorage as bridge_tracestorage
    except ModuleNotFoundError:
        bridge_tracestorage = None

    if bridge_journal is not None:
        monkeypatch.setattr(bridge_journal, "load_events", _forbid_local("load_events"))
        monkeypatch.setattr(
            bridge_journal, "store_last_seq", _forbid_local("store_last_seq")
        )
        monkeypatch.setattr(bridge_journal, "index", _forbid_local("index"))
    if bridge_tracestorage is not None:
        monkeypatch.setattr(
            bridge_tracestorage, "request", _forbid_local("tracestorage.request")
        )
    if store._native_receiver is not None:
        monkeypatch.setattr(
            store._native_receiver, "continuity", _forbid_local("continuity")
        )

    # 1. Loopback HTTP transport for resident workers (coding, tester, devops, reengineer) and engine_process.
    http_server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler("http"))
    http_port = http_server.server_address[1]
    http_thread = threading.Thread(target=http_server.serve_forever, daemon=True)
    http_thread.start()
    try:
        (runtime_dir / "mcp-http.json").write_text(
            json.dumps({"port": http_port, "pid": os.getpid() + 100000}),
            encoding="utf-8",
        )
        seq_cache.invalidate(tmp_path)

        for role in ("coding", "tester", "devops", "reengineer", "engine_process"):
            reader = (
                shared_reader(tmp_path)
                if role != "engine_process"
                else JournalReader(tmp_path)
            )
            assert reader.last_seq() == 23
            assert [ev.seq for ev in reader.window(kinds=["run/start"])] == [21]
            assert [ev.seq for ev in reader.events_by_seqs([22])] == [22]
            assert [ev.seq for ev in reader.tail(1)] == [23]
            assert [
                ev.seq for ev in reader.iter_events(min_seq=21, kinds=["run/end"])
            ] == [22]
            calls = reader.read_account_calls(
                ["acct-1"], since_ts="2026-12-24T00:00:00.000Z"
            )
            assert [ev.seq for ev in calls] == [23]
    finally:
        http_server.shutdown()
        http_server.server_close()

    assert local_calls == []
    http_cmds = [cmd for transport, cmd, _ in recorded_commands if transport == "http"]
    assert set(http_cmds) == {"journal_query", "journal_head"}

    # 2. Unix domain socket transport for resident workers and engine_process.
    class _UnixHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
        address_family = socket.AF_UNIX
        daemon_threads = True

        def server_bind(self) -> None:
            socketserver.UnixStreamServer.server_bind(self)
            self.server_name = "localhost"
            self.server_port = 0

    with tempfile.TemporaryDirectory(dir="/tmp") as sock_dir:
        sock_path = Path(sock_dir) / "se.sock"
        unix_server = _UnixHTTPServer(str(sock_path), _make_handler("unix"))
        unix_thread = threading.Thread(target=unix_server.serve_forever, daemon=True)
        unix_thread.start()
        try:
            (runtime_dir / "mcp-http.json").write_text(
                json.dumps({"socket": str(sock_path), "pid": os.getpid() + 100000}),
                encoding="utf-8",
            )
            seq_cache.invalidate(tmp_path)

            reader = shared_reader(tmp_path)
            assert reader.last_seq() == 23
            assert [ev.seq for ev in reader.window(kinds=["run/start"])] == [21]
            assert [ev.seq for ev in reader.events_by_seqs([21, 23])] == [21, 23]
            assert [
                ev.seq for ev in JournalReader(tmp_path).iter_events(min_seq=22)
            ] == [22, 23]
        finally:
            unix_server.shutdown()
            unix_server.server_close()

    assert local_calls == []
    unix_cmds = [
        cmd
        for transport, cmd, _ in recorded_commands
        if transport == "unix" and cmd != "append_operations"
    ]
    assert set(unix_cmds) == {"journal_query", "journal_head"}
    assert unix_cmds.count("journal_query") >= 3
    assert unix_cmds.count("journal_head") >= 1


@verifies("COM-3236")
def test_worker_queries_se_server_without_local_projection_fold(
    tmp_path: Path, monkeypatch
):
    """Worker get_projection routes to se-server projection_query without local ProjectionCache folds."""
    import os
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import src.journal.projections as proj_mod
    from src.journal.projections import get_projection, query_remote_projection
    from src.journal.projections.cache import ProjectionCache

    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True)

    duty_state = {"version": 1, "active": True}
    task_rows = {
        "T-1": {"id": "T-1", "status": "done"},
        "T-2": {"id": "T-2", "status": "open"},
    }
    task_full_state = {"version": 2, "task_records": task_rows}
    recorded_commands: list[tuple[str, dict]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            arguments = body["params"]["arguments"]
            command = arguments["command"]
            args = arguments.get("args") or {}
            recorded_commands.append((command, args))
            if command == "projection_query":
                key = args.get("key")
                section = args.get("section")
                row_keys = args.get("row_keys")
                if key == "duty":
                    val = {
                        "found": True,
                        "state": duty_state,
                        "last_seq": 7,
                        "partial": False,
                    }
                elif (
                    key == "task_records"
                    and section == "task_records"
                    and row_keys is not None
                ):
                    filtered = {k: task_rows[k] for k in row_keys if k in task_rows}
                    val = {
                        "found": True,
                        "state": {"task_records": filtered},
                        "last_seq": 12,
                        "partial": True,
                    }
                elif key == "task_records":
                    val = {
                        "found": True,
                        "state": task_full_state,
                        "last_seq": 12,
                        "partial": False,
                    }
                else:
                    val = {"found": False, "state": None, "last_seq": 0}
                payload = {"status": "ok", "value": val}
            else:
                payload = {"status": "error", "message": f"unexpected {command}"}
            response = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": payload}}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    (runtime_dir / "mcp-http.json").write_text(
        json.dumps({"port": port, "pid": os.getpid() + 100000}), encoding="utf-8"
    )

    local_calls: list[str] = []

    def _forbid_local(name: str):
        def _fail(*args, **kwargs):
            local_calls.append(name)
            raise AssertionError(f"local projection fold invoked via {name}")

        return _fail

    try:
        monkeypatch.setattr(
            ProjectionCache,
            "read_projection_in_memory",
            _forbid_local("read_projection_in_memory"),
        )
        monkeypatch.setattr(ProjectionCache, "committed", _forbid_local("committed"))
        monkeypatch.setattr(
            ProjectionCache, "stored_last_seq", _forbid_local("stored_last_seq")
        )
        monkeypatch.setattr(
            proj_mod, "read_projection_rows", _forbid_local("read_projection_rows")
        )

        assert query_remote_projection(tmp_path, "duty") == duty_state
        assert get_projection(tmp_path, "duty") == duty_state
        assert get_projection(tmp_path, "duty", committed=True) == duty_state
        assert get_projection(
            tmp_path,
            "task_records",
            section="task_records",
            row_keys=["T-1", "T-MISSING"],
        ) == {"task_records": {"T-1": task_rows["T-1"]}}
        assert get_projection(tmp_path, "task_records") == task_full_state
        assert local_calls == []
        assert [cmd for cmd, _ in recorded_commands] == ["projection_query"] * 5
        assert recorded_commands[2][1]["committed"] is True
        assert recorded_commands[3][1]["section"] == "task_records"
        assert recorded_commands[3][1]["row_keys"] == ["T-1", "T-MISSING"]
    finally:
        server.shutdown()
        server.server_close()

    # Once se-server is stopped, remote query returns None and local fallback is used.
    assert query_remote_projection(tmp_path, "duty") is None
    monkeypatch.setattr(
        ProjectionCache,
        "read_projection_in_memory",
        lambda self, proj, reader: {"version": 1, "active": False},
    )
    assert get_projection(tmp_path, "duty") == {"version": 1, "active": False}


@verifies("COM-3236")
def test_resident_workers_query_se_server_projections_over_loopback_or_socket(
    tmp_path: Path, monkeypatch
):
    """Resident workers and engine_process query se-server projection_query over loopback HTTP or Unix socket without local projection folds."""
    import os
    import socket
    import socketserver
    import tempfile
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

    import src.journal.projections as proj_mod
    from src.journal.projections import get_projection, query_remote_projection
    from src.journal.projections.cache import ProjectionCache

    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True)

    duty_state = {"version": 1, "active": True, "owner": "se-server"}
    task_rows = {
        "T-1": {"id": "T-1", "status": "done"},
        "T-2": {"id": "T-2", "status": "open"},
        "T-3": {"id": "T-3", "status": "running"},
    }
    task_full_state = {"version": 2, "task_records": task_rows}

    recorded_commands: list[tuple[str, str, dict]] = []

    def _make_handler(transport_label: str):
        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                arguments = body["params"]["arguments"]
                command = arguments["command"]
                args = arguments.get("args") or {}
                recorded_commands.append((transport_label, command, args))
                if command == "projection_query":
                    key = args.get("key")
                    section = args.get("section")
                    row_keys = args.get("row_keys")
                    if key == "duty":
                        val = {
                            "found": True,
                            "state": duty_state,
                            "last_seq": 9,
                            "partial": False,
                        }
                    elif (
                        key == "task_records"
                        and section == "task_records"
                        and row_keys is not None
                    ):
                        filtered = {k: task_rows[k] for k in row_keys if k in task_rows}
                        val = {
                            "found": True,
                            "state": {"task_records": filtered},
                            "last_seq": 15,
                            "partial": True,
                        }
                    elif key == "task_records":
                        val = {
                            "found": True,
                            "state": task_full_state,
                            "last_seq": 15,
                            "partial": False,
                        }
                    else:
                        val = {"found": False, "state": None, "last_seq": 0}
                    payload = {"status": "ok", "value": val}
                else:
                    payload = {"status": "error", "message": f"unexpected {command}"}
                response = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {"structuredContent": payload},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, format: str, *args) -> None:
                return

        return _Handler

    local_calls: list[str] = []
    target_root = tmp_path.resolve()
    real_read_in_memory = ProjectionCache.read_projection_in_memory
    real_committed = ProjectionCache.committed
    real_stored_last_seq = ProjectionCache.stored_last_seq
    real_read_rows = proj_mod.read_projection_rows

    def _forbid_cache_method(name: str, real_fn):
        def _guarded(self, *args, **kwargs):
            if Path(self._project_path).resolve() == target_root:
                local_calls.append(name)
                raise AssertionError(f"local projection fold invoked via {name}")
            return real_fn(self, *args, **kwargs)

        return _guarded

    def _forbid_read_rows(*args, **kwargs):
        if args and Path(args[0]).resolve() == target_root:
            local_calls.append("read_projection_rows")
            raise AssertionError(
                "local projection fold invoked via read_projection_rows"
            )
        return real_read_rows(*args, **kwargs)

    monkeypatch.setattr(
        ProjectionCache,
        "read_projection_in_memory",
        _forbid_cache_method("read_projection_in_memory", real_read_in_memory),
    )
    monkeypatch.setattr(
        ProjectionCache,
        "committed",
        _forbid_cache_method("committed", real_committed),
    )
    monkeypatch.setattr(
        ProjectionCache,
        "stored_last_seq",
        _forbid_cache_method("stored_last_seq", real_stored_last_seq),
    )
    monkeypatch.setattr(proj_mod, "read_projection_rows", _forbid_read_rows)

    # 1. Loopback HTTP transport for resident workers and engine_process.
    http_server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler("http"))
    http_port = http_server.server_address[1]
    http_thread = threading.Thread(target=http_server.serve_forever, daemon=True)
    http_thread.start()
    try:
        (runtime_dir / "mcp-http.json").write_text(
            json.dumps({"port": http_port, "pid": os.getpid() + 100000}),
            encoding="utf-8",
        )
        for _role in ("coding", "tester", "devops", "reengineer", "engine_process"):
            assert get_projection(tmp_path, "duty") == duty_state
            assert get_projection(tmp_path, "duty", committed=True) == duty_state
            assert get_projection(
                tmp_path,
                "task_records",
                section="task_records",
                row_keys=["T-1", "T-MISSING"],
            ) == {"task_records": {"T-1": task_rows["T-1"]}}
            assert get_projection(tmp_path, "task_records") == task_full_state
    finally:
        http_server.shutdown()
        http_server.server_close()

    assert local_calls == []
    http_cmds = [cmd for transport, cmd, _ in recorded_commands if transport == "http"]
    assert set(http_cmds) == {"projection_query"}
    assert len(http_cmds) == 20

    # 2. Unix domain socket transport for resident workers and engine_process.
    class _UnixHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
        address_family = socket.AF_UNIX
        daemon_threads = True

        def server_bind(self) -> None:
            socketserver.UnixStreamServer.server_bind(self)
            self.server_name = "localhost"
            self.server_port = 0

    with tempfile.TemporaryDirectory(dir="/tmp") as sock_dir:
        sock_path = Path(sock_dir) / "se.sock"
        unix_server = _UnixHTTPServer(str(sock_path), _make_handler("unix"))
        unix_thread = threading.Thread(target=unix_server.serve_forever, daemon=True)
        unix_thread.start()
        try:
            (runtime_dir / "mcp-http.json").write_text(
                json.dumps({"socket": str(sock_path), "pid": os.getpid() + 100000}),
                encoding="utf-8",
            )
            assert get_projection(tmp_path, "duty") == duty_state
            assert get_projection(tmp_path, "duty", committed=True) == duty_state
            assert get_projection(
                tmp_path,
                "task_records",
                section="task_records",
                row_keys=["T-1", "T-3"],
            ) == {"task_records": {"T-1": task_rows["T-1"], "T-3": task_rows["T-3"]}}
            assert get_projection(tmp_path, "task_records") == task_full_state

            # Own-process record (pid == os.getpid()) skips remote self-query.
            (runtime_dir / "mcp-http.json").write_text(
                json.dumps({"socket": str(sock_path), "pid": os.getpid()}),
                encoding="utf-8",
            )
            assert query_remote_projection(tmp_path, "duty") is None
        finally:
            unix_server.shutdown()
            unix_server.server_close()

    assert local_calls == []
    unix_cmds = [cmd for transport, cmd, _ in recorded_commands if transport == "unix"]
    assert unix_cmds == ["projection_query"] * 4


def test_post_system_command_negative_caches_unknown_command(tmp_path, monkeypatch):
    from src.config.project_runtime_paths import project_runtime_dir
    from src.journal import store as journal_store
    from src.storage import remote

    runtime_dir = project_runtime_dir(tmp_path)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    record_path = runtime_dir / "mcp-http.json"
    record_path.write_text(
        json.dumps({"port": 18080, "pid": os.getpid() + 200001}),
        encoding="utf-8",
    )

    calls = 0

    def _fake_post(port, body, *, timeout=5.0):
        nonlocal calls
        calls += 1
        return {
            "status": "error",
            "message": "Unknown command 'projection_query'",
        }

    monkeypatch.setattr(remote, "_post", _fake_post)
    monkeypatch.setattr(journal_store, "_UNKNOWN_SYSTEM_COMMANDS", set())

    # First call hits remote and caches the unknown command.
    assert journal_store._post_system_command(tmp_path, "projection_query", {}) is None
    assert calls == 1

    # Second call with same server identity short-circuits without HTTP round-trip.
    assert journal_store._post_system_command(tmp_path, "projection_query", {}) is None
    assert calls == 1

    # Changing server pid invalidates the negative cache entry.
    record_path.write_text(
        json.dumps({"port": 18080, "pid": os.getpid() + 200002}),
        encoding="utf-8",
    )
    assert journal_store._post_system_command(tmp_path, "projection_query", {}) is None
    assert calls == 2


def test_live_signals_timestamp_accepts_datetime_and_str():
    from datetime import UTC, datetime

    from src.config.live_signals import timestamp

    parsed = timestamp("2026-12-21T23:55:15.581Z")
    assert parsed.tzinfo is not None
    assert parsed == datetime(2026, 12, 21, 23, 55, 15, 581000, tzinfo=UTC)

    aware = datetime(2026, 12, 21, 23, 55, 15, tzinfo=UTC)
    assert timestamp(aware) == aware

    naive = datetime(2026, 12, 21, 23, 55, 15)
    result = timestamp(naive)
    assert result.tzinfo == UTC
    assert result == aware


def test_derive_live_evidence_accepts_datetime_tested_at(monkeypatch):
    from datetime import UTC, datetime

    import src.tracing as tracing_mod
    from src.storage.models import Element

    element = Element(
        id="COM-9999",
        aspect="modules",
        element_type="component",
        title="Test datetime tested_at",
        attributes={"tested_at": datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)},
    )
    monkeypatch.setattr(
        tracing_mod,
        "check_observable",
        lambda el, project_path=None: {"runtime": False, "verdict": "observable"},
    )
    evidence = tracing_mod.derive_live_evidence(
        element,
        promotion={"ts": "2026-12-24T02:48:53Z", "payload": {"revision": "abc123"}},
    )
    assert evidence["verdict"] == "confirmed"
