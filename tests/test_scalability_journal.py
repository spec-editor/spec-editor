"""Load test for the journal at the design-target size.

Product/v1-design-and-plan.md (Phase 5, "hardening and the 1.0 release") calls for
load-testing "1,000 elements and 100,000 journal events" before the 1.0 release. This module generates a
synthetic journal of that size — spread over the hot journal window, with a
realistic mix of event kinds, 20 agents, 5000 elements, and 2000 runs with
delegations — in the current journal store, then
measures and asserts scalability-critical paths across
``src/journal/**``, ``src/mcp/journal_tools.py``, and
``src/memory/episodic.py``:

  - writer throughput and completeness in the journal store
  - :meth:`~src.journal.reader.JournalReader.tail` latency
  - :meth:`~src.journal.reader.JournalReader.iter_events` latency for
    ``min_seq`` near the tail, and for a full ``kinds``-filtered scan
  - cold vs. incremental projection fold time via
    :class:`~src.journal.projections.cache.ProjectionCache`, and that the
    cache file is left untouched when nothing new was folded
  - :class:`~src.memory.episodic.EpisodicProvider` indexing + search

Reader thresholds include a margin for slower CI hardware; every measured
value is printed (run with ``-s`` to see them). The 100k-event reader fixtures
are inserted in one transaction; a separate 1000-event writer measurement
exercises real appends and continuity markers. This keeps the isolated serial
run inside REQ-216's budget without reducing the reader datasets. Write
throughput is diagnostic: COM-556 requires complete, ordered history in that
one store, with no JSONL history beside it. The heavier
episodic indexing measurement can be skipped with ``SPEC_EDITOR_FAST_TESTS=1``.
"""

from __future__ import annotations

import os
import random
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.config.project_identity import load_project_identity
from src.journal import continuity, store
from src.journal.models import JournalEvent, check_privacy
from src.journal.projections import PROJECTIONS, get_projection, save_projection
from src.journal.projections.cache import ProjectionCache
from src.journal.reader import HOT_WINDOW_DAYS, JournalReader
from src.journal.writer import JournalWriter
from src.mcp.journal_tools import journal_query
from src.tracing import verifies

# ── Synthetic journal generation ──

_TOTAL_EVENTS = 100_000
_N_AGENTS = 20
_N_ELEMENTS = 5_000
_N_RUNS = 2_000

_FAST_TESTS = os.environ.get("SPEC_EDITOR_FAST_TESTS") == "1"


def _window_ts(start: datetime, i: int, total: int) -> str:
    """The ``i``-th of ``total`` timestamps spread evenly from ``start`` to now.

    Kind-filtered reads and projection folds serve the hot journal window
    only (COM-736, COM-1228), so the synthetic events must fall inside it.
    """
    span = datetime.now(UTC) - start
    ts = start + span * (i / max(total, 1))
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def _synthetic_events(project_path: Path, total: int) -> Iterator[JournalEvent]:
    """Build the same deterministic event mix for writer and reader checks.

    Kind mix: llm/call-finished 40%, status/transition 20%,
    delegation/start|end 10%, run/start|end 10%, element/changed 20%.
    """
    rng = random.Random(1234)
    agents = [f"agent-{i:02d}" for i in range(_N_AGENTS)]
    elements = [f"EL-{i:04d}" for i in range(_N_ELEMENTS)]
    runs = [f"RUN-{i:04d}" for i in range(_N_RUNS)]
    window_start = datetime.now(UTC) - timedelta(days=HOT_WINDOW_DAYS - 1)
    project_key = load_project_identity(project_path).key

    for i in range(total):
        ts = _window_ts(window_start, i, total)
        agent = agents[i % _N_AGENTS]
        run_id = runs[i % _N_RUNS]
        r = rng.random()
        subjects = []
        if r < 0.40:
            kind = "llm/call-finished"
            payload = {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "cost_usd": 0.01,
                "duration_ms": 200,
            }
        elif r < 0.60:
            el = elements[i % _N_ELEMENTS]
            kind = "status/transition"
            payload = {
                "element_id": el,
                "old_status": "draft",
                "new_status": "reviewed",
                "by": agent,
            }
            subjects = [el]
        elif r < 0.70:
            kind = "delegation/start" if i % 2 == 0 else "delegation/end"
            payload = {
                "child_run_id": runs[(i + 1) % _N_RUNS],
                "task": "do work",
                "assignee": agent,
                "status": "ok",
                "calls": 1,
                "cost_usd": 0.1,
            }
        elif r < 0.80:
            kind = "run/start" if i % 2 == 0 else "run/end"
            payload = {"label": "root", "status": "ok"}
        else:
            el = elements[i % _N_ELEMENTS]
            kind = "element/changed"
            payload = {"field": "content"}
            subjects = [el]
        payload["project"] = project_key
        check_privacy(kind, payload)
        event = store.guard_journal_owner(
            project_path,
            JournalEvent(
                seq=i + 1,
                ts=ts,
                kind=kind,
                payload=payload,
                run_id=run_id,
                agent=agent,
                elements=subjects,
            ),
        )
        assert event is not None
        yield event


def _generate_journal(project_path: Path, total: int = _TOTAL_EVENTS) -> float:
    """Seed reader benchmarks in one transaction, using the real store schema.

    COM-556: the store's element-index triggers and all reader paths stay real.
    Per-event writer behavior is exercised separately below, so fixture creation
    does not spend REQ-216's acceptance budget updating 200k continuity markers.
    """
    start = time.perf_counter()
    conn = store.connect(project_path)
    assert conn is not None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
                (
                    (event.seq, event.ts, event.model_dump_json())
                    for event in _synthetic_events(project_path, total)
                ),
            )
            conn.execute(
                "INSERT OR REPLACE INTO journal_meta (key, value) "
                "VALUES ('store_enabled', '1')"
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()
    continuity.save_marker(project_path)
    return time.perf_counter() - start


@pytest.fixture(scope="module")
def journal_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, float]:
    """A shared, module-scoped 100k-event synthetic journal (generated once)."""
    project_path = tmp_path_factory.mktemp("journal_scale")
    (project_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    elapsed = _generate_journal(project_path, total=_TOTAL_EVENTS)
    return project_path, elapsed


# ── Write throughput ──


class TestWriteThroughput:
    @verifies("COM-556", note="complete fixtures and real appends use one store.")
    def test_bulk_append_throughput_without_fsync(
        self, journal_project: tuple[Path, float], tmp_path: Path
    ) -> None:
        """"""
        project_path, elapsed = journal_project
        print(f"\n[scalability] seed: {_TOTAL_EVENTS} events in {elapsed:.2f}s")
        conn = store.connect(project_path, create=False)
        assert conn is not None
        try:
            assert conn.execute(
                "SELECT COUNT(*), MIN(seq), MAX(seq) FROM journal_events"
            ).fetchone() == (_TOTAL_EVENTS, 1, _TOTAL_EVENTS)
        finally:
            conn.close()
        assert list((project_path / "journal").glob("*.jsonl")) == []
        assert continuity.read_marker(project_path) == {
            "count": _TOTAL_EVENTS,
            "last_seq": _TOTAL_EVENTS,
        }

        # Exercise every generated event kind through the real writer too.
        # Its per-write continuity cost is measured on a bounded fresh project,
        # apart from the bound test project other emitters may write to (REQ-216).
        count = 1000
        writer_project = tmp_path / "writer"
        writer_project.mkdir()
        (writer_project / "project.yaml").write_text("key: t\n", encoding="utf-8")
        writer = JournalWriter(writer_project, fsync=False)
        start = time.perf_counter()
        for event in _synthetic_events(writer_project, count):
            written = writer.append(
                event.kind,
                event.payload,
                run_id=event.run_id,
                agent=event.agent,
                elements=event.elements,
                ts=event.ts,
            )
            assert written.seq == event.seq
        elapsed = time.perf_counter() - start
        print(
            f"[scalability] write: {count} events in {elapsed:.2f}s "
            f"=> {count / elapsed:.0f} events/s (no fsync)"
        )
        assert [
            event.seq for event in JournalReader(writer_project).iter_events()
        ] == list(range(1, count + 1))
        assert continuity.read_marker(writer_project) == {
            "count": count,
            "last_seq": count,
        }
        assert list((writer_project / "journal").glob("*.jsonl")) == []


# ── Reader: tail() ──


class TestTailLatency:
    def test_tail_50_is_fast_and_correct(
        self, journal_project: tuple[Path, float]
    ) -> None:
        project_path, _elapsed = journal_project
        reader = JournalReader(project_path)
        last_seq = reader.last_seq()
        assert last_seq == _TOTAL_EVENTS

        start = time.perf_counter()
        events = reader.tail(50)
        elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] tail(50): {elapsed_ms:.2f} ms")

        assert [e.seq for e in events] == list(range(last_seq - 49, last_seq + 1))
        # Generous: measured well under 1ms; design target is < 50ms.
        assert elapsed_ms < 150, f"tail(50) took {elapsed_ms:.2f} ms (limit 150 ms)"


# ── Reader: iter_events(min_seq=...) near the tail ──


class TestMinSeqNearTail:
    def test_iter_events_min_seq_near_tail_is_fast_and_correct(
        self, journal_project: tuple[Path, float]
    ) -> None:
        project_path, _elapsed = journal_project
        last_seq = JournalReader(project_path).last_seq()
        min_seq = last_seq - 1500  # spans at least one 1000-line index block

        # Cold: first call for this project builds the per-file index.
        cold_reader = JournalReader(project_path)
        start = time.perf_counter()
        cold_events = list(cold_reader.iter_events(min_seq=min_seq))
        cold_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] iter_events(min_seq near tail) cold: {cold_ms:.2f} ms")

        # Correctness: must be exactly seq in [min_seq, last_seq], no gaps,
        # no misses — guards the approximate offset-seek in src/journal/index.py.
        assert [e.seq for e in cold_events] == list(range(min_seq, last_seq + 1))

        # Warm: a fresh JournalReader instance reusing the now-cached index.
        warm_reader = JournalReader(project_path)
        start = time.perf_counter()
        warm_events = list(warm_reader.iter_events(min_seq=min_seq))
        warm_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] iter_events(min_seq near tail) warm: {warm_ms:.2f} ms")

        assert [e.seq for e in warm_events] == [e.seq for e in cold_events]
        # Design target (warm): < 100ms. Generous margin for slower CI boxes.
        assert warm_ms < 250, f"warm min_seq query took {warm_ms:.2f} ms (limit 250 ms)"

    def test_journal_query_min_seq_near_tail_is_fast(
        self, journal_project: tuple[Path, float]
    ) -> None:
        project_path, _elapsed = journal_project
        last_seq = JournalReader(project_path).last_seq()
        min_seq = last_seq - 100

        # Warm up (builds/reuses the per-file index) before timing, matching
        # the steady-state polling pattern journal_query is actually used for.
        journal_query(project_path, min_seq=min_seq, limit=200, order="asc")

        start = time.perf_counter()
        result = journal_query(project_path, min_seq=min_seq, limit=200, order="asc")
        elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] journal_query(min_seq near tail): {elapsed_ms:.2f} ms")

        assert result["count"] == 101
        assert result["last_seq"] == last_seq
        # Design target: < 100ms.
        assert elapsed_ms < 250, f"journal_query took {elapsed_ms:.2f} ms (limit 250)"


# ── journal_query(elements=[...]) via the element -> seq index (COM-463/464) ──


@verifies("COM-463", "COM-464")
class TestElementSeqIndexBatch:
    """Regression for SRC-BUG-155: a board with 25+ sources must resolve in
    one ``journal_query(elements=[...])`` call served from the element ->
    seq index, not one full-journal-scanning ``journal_query(element=...)``
    call per source.



    """

    def test_elements_batch_matches_union_of_per_element_calls_and_is_fast(
        self, tmp_path_factory: pytest.TempPathFactory
    ) -> None:
        # Own project, not the shared `journal_project` fixture: this test's
        # own journal_query() calls warm that project's episodic index as a
        # side effect, which would otherwise desync
        # TestEpisodicProvider.test_index_new_and_search's "freshly indexed
        # count" assertion if the two shared one project/index.
        project_path = tmp_path_factory.mktemp("journal_scale_elements_batch")
        (project_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        _generate_journal(project_path, total=_TOTAL_EVENTS)
        # 25 elements, matching the board-source count in the bug report.
        targets = [f"EL-{i:04d}" for i in range(25)]

        # Warm the element->seq index once (mirrors steady-state polling).
        journal_query(project_path, elements=targets, limit=2000)

        start = time.perf_counter()
        batched = journal_query(project_path, elements=targets, limit=2000, order="asc")
        batch_ms = (time.perf_counter() - start) * 1000
        print(
            f"[scalability] journal_query(elements=[25 ids]) batch: {batch_ms:.2f} ms, "
            f"count={batched['count']}"
        )

        # Design target: one batched call for 25 sources stays well under
        # the 8-10s-per-call full-scan behaviour the bug reported.
        assert batch_ms < 1000, (
            f"batched elements query took {batch_ms:.2f} ms (limit 1000 ms)"
        )

        per_element_seqs: set[int] = set()
        for target in targets:
            result = journal_query(
                project_path, element=target, limit=2000, order="asc"
            )
            per_element_seqs.update(event["seq"] for event in result["events"])

        assert {event["seq"] for event in batched["events"]} == per_element_seqs
        assert per_element_seqs, "synthetic journal must actually touch these elements"


# ── Reader: iter_events(kinds=[...]) full scan ──


class TestKindsFullScan:
    def test_iter_events_kinds_full_scan_under_two_seconds(
        self, journal_project: tuple[Path, float]
    ) -> None:
        project_path, _elapsed = journal_project
        reader = JournalReader(project_path)

        start = time.perf_counter()
        events = list(reader.iter_events(kinds=["llm/call-finished"]))
        elapsed = time.perf_counter() - start
        print(
            f"[scalability] iter_events(kinds=[llm/call-finished]) full scan: "
            f"{elapsed:.3f} s, matched={len(events)}"
        )

        assert all(e.kind == "llm/call-finished" for e in events)
        # ~40% of 100k events, generous tolerance around the random mix.
        assert 30_000 <= len(events) <= 50_000
        # Design target: < 2s for a full 100k-event scan.
        assert elapsed < 6.0, f"full kinds scan took {elapsed:.3f}s (limit 6.0s)"


# ── Projections: cold read, then the writer's cold and incremental saves ──


class TestProjectionFold:
    @verifies("COM-2690", note="a read writes nothing; the writer saves the state.")
    @pytest.mark.parametrize("key", sorted(PROJECTIONS.keys()))
    def test_cold_then_incremental_fold(
        self, journal_project: tuple[Path, float], key: str
    ) -> None:
        project_path, _elapsed = journal_project
        # The journal itself is shared (module-scoped) across the parametrized
        # keys, and each invocation below appends 1000 more events to it, so
        # read the actual current watermark rather than assuming _TOTAL_EVENTS
        # — otherwise the 2nd/3rd parametrized key would see events left over
        # from the 1st's incremental-fold append and this would (correctly)
        # fail on a hardcoded expectation.
        baseline_last_seq = JournalReader(project_path).last_seq()

        # Cold: no ProjectionCache entry yet for this key on this project.
        start = time.perf_counter()
        state = get_projection(project_path, key)
        cold_elapsed = time.perf_counter() - start
        print(f"[scalability] cold fold {key}: {cold_elapsed:.3f} s")

        assert state["last_seq"] == baseline_last_seq
        # Design target: < 5s per projection, cold, over 100k events.
        assert cold_elapsed < 15.0, f"cold fold {key}: {cold_elapsed:.3f}s (limit 15)"

        # A read saves nothing; the projection writer is the one saver (COM-2690).
        cache = ProjectionCache(project_path)
        assert cache._slot_text(key) is None
        save_projection(project_path, key)
        slot_after_cold = cache._slot_text(key)
        assert slot_after_cold is not None

        # Neither a read nor a save with nothing new touches the stored state.
        get_projection(project_path, key)
        save_projection(project_path, key)
        assert cache._slot_text(key) == slot_after_cold, (
            f"ProjectionCache rewrote {key} with no new events to fold"
        )

        # Append 1000 more events, then re-fold incrementally.
        writer = JournalWriter(project_path)
        for _i in range(1000):
            writer.append(
                "llm/call-finished",
                {"cost_usd": 0.02},
                run_id="RUN-EXTRA",
                agent="agent-00",
            )

        start = time.perf_counter()
        state2 = save_projection(project_path, key)
        incr_elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] incremental fold (+1000) {key}: {incr_elapsed_ms:.2f} ms")

        assert state2["last_seq"] == baseline_last_seq + 1000
        assert cache._slot_text(key) != slot_after_cold  # rewritten this time
        # Design target: < 200ms for an incremental +1000-event fold.
        assert incr_elapsed_ms < 600, (
            f"incremental fold {key} took {incr_elapsed_ms:.2f} ms (limit 600 ms)"
        )


# ── EpisodicProvider: index_new() + search() ──


class TestEpisodicProvider:
    @pytest.mark.skipif(
        _FAST_TESTS, reason="SPEC_EDITOR_FAST_TESTS=1: skip the heavier FTS indexing"
    )
    def test_index_new_and_search(self, journal_project: tuple[Path, float]) -> None:
        from src.memory.episodic import EpisodicProvider
        from src.memory.episodic_policy import USEFUL_KINDS

        project_path, _elapsed = journal_project
        provider = EpisodicProvider(project_path)

        start = time.perf_counter()
        indexed = provider.index_new()
        elapsed = time.perf_counter() - start
        print(
            f"[scalability] EpisodicProvider.index_new(): {elapsed:.3f} s "
            f"for {indexed} events"
        )
        # Only useful kinds are indexed; llm/call-finished telemetry is not (COM-1852).
        useful = sum(
            1
            for event in JournalReader(project_path).iter_events(min_seq=1)
            if event.kind in USEFUL_KINDS
        )
        assert useful >= _TOTAL_EVENTS // 2
        assert indexed == useful
        # Design target: < 20s over 100k events.
        assert elapsed < 45.0, f"index_new() took {elapsed:.3f}s (limit 45s)"

        start = time.perf_counter()
        results = provider.search("agent-05", k=5)
        search_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] EpisodicProvider.search(): {search_ms:.2f} ms")

        assert len(results) <= 5
        # Design target: < 100ms.
        assert search_ms < 300, f"search() took {search_ms:.2f} ms (limit 300 ms)"
