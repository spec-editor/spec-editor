"""Tests for the append-only journal writer/reader (src/journal)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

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
            "Run/Start", "run", "run/", "/start",
            "run/start/extra", "run_start", "1un/start",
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
    """Directory/file creation and seq assignment."""

    def test_creates_directory_and_month_file_lazily(self, tmp_path: Path) -> None:
        journal_dir = tmp_path / "journal"
        assert not journal_dir.exists()
        writer = JournalWriter(tmp_path)
        assert not journal_dir.exists()

        event = writer.append("run/start", {"label": "root"}, run_id="R1")

        assert journal_dir.is_dir()
        month_file = journal_dir / f"{event.ts[:7]}.jsonl"
        assert month_file.is_file()
        lines = month_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["kind"] == "run/start"
        assert record["seq"] == 1
        assert record["run_id"] == "R1"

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

        jan_file = tmp_path / "journal" / "2026-01.jsonl"
        feb_file = tmp_path / "journal" / "2026-02.jsonl"
        assert jan_file.is_file()
        assert feb_file.is_file()
        assert json.loads(jan_file.read_text().splitlines()[0])["seq"] == 1
        assert json.loads(feb_file.read_text().splitlines()[0])["seq"] == 2


class TestJournalRecovery:
    """Truncated trailing lines must not be fatal, for either writer or reader."""

    def test_truncated_trailing_line_is_skipped_and_seq_resumes(
        self, tmp_path: Path
    ) -> None:
        writer = JournalWriter(tmp_path)
        for i in range(4):
            writer.append("agent/start", run_id="R1", agent=f"a{i}")

        journal_dir = tmp_path / "journal"
        month_files = sorted(journal_dir.glob("*.jsonl"))
        assert len(month_files) == 1
        month_file = month_files[0]

        # Simulate a crash mid-write: a truncated, unparseable trailing line.
        with open(month_file, "a", encoding="utf-8") as f:
            f.write('{"seq": 5, "kind":\n')

        # A fresh writer instance (no in-memory state) must recover seq from disk.
        writer2 = JournalWriter(tmp_path)
        e5 = writer2.append("agent/end", run_id="R1", agent="a0")
        assert e5.seq == 5

        reader = JournalReader(tmp_path)
        events = list(reader.iter_events())
        assert [e.seq for e in events] == [1, 2, 3, 4, 5]
        assert reader.skipped_lines == 1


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
        assert reader.skipped_lines == 0


class TestJournalReaderFilters:
    """kind/run_id/agent/element/since/until/min_seq filters, tail(), last_seq()."""

    @staticmethod
    def _seed(tmp_path: Path) -> None:
        writer = JournalWriter(tmp_path)
        writer.append(
            "run/start", {"label": "root"}, run_id="R1", agent="pm",
            ts="2026-01-01T00:00:00.000Z",
        )
        writer.append(
            "agent/start", run_id="R1", agent="analyst", elements=["MOD-001"],
            ts="2026-01-01T00:00:01.000Z",
        )
        writer.append(
            "status/transition",
            {
                "element_id": "MOD-001", "old_status": "draft",
                "new_status": "reviewed", "by": "analyst",
            },
            run_id="R1", agent="analyst", elements=["MOD-001"],
            ts="2026-01-01T00:00:02.000Z",
        )
        writer.append(
            "run/end", {"status": "ok"}, run_id="R1", ts="2026-01-02T00:00:00.000Z",
        )
        writer.append(
            "run/start", {"label": "root2"}, run_id="R2", agent="pm",
            ts="2026-01-03T00:00:00.000Z",
        )

    def test_filter_by_kinds(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(kinds=["run/start"]))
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
        assert reader.skipped_lines == 0
