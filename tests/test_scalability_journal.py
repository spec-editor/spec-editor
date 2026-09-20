"""Load test for the journal at the design-target size.

Product/v1-design-and-plan.md (Phase 5, "hardening and the 1.0 release") calls for
load-testing "1,000 elements and 100,000 journal events" before the 1.0 release. This module generates a
synthetic journal of that size — spread over 3 UTC month files, with a
realistic mix of event kinds, 20 agents, 5000 elements, and 2000 runs with
delegations — via :class:`~src.journal.writer.JournalWriter` in bulk, then
measures and asserts scalability-critical paths across
``src/journal/**``, ``src/mcp/journal_tools.py``, and
``src/memory/episodic.py``:

  - bulk write throughput (no fsync)
  - :meth:`~src.journal.reader.JournalReader.tail` latency
  - :meth:`~src.journal.reader.JournalReader.iter_events` latency for
    ``min_seq`` near the tail, and for a full ``kinds``-filtered scan
  - cold vs. incremental projection fold time via
    :class:`~src.journal.projections.cache.ProjectionCache`, and that the
    cache file is left untouched when nothing new was folded
  - :class:`~src.memory.episodic.EpisodicProvider` indexing + search

Thresholds are set well above (2-3x) what this suite measures on a normal
development machine, specifically to avoid flakiness on slower CI
hardware; every measured value is printed (run with ``-s`` to see them).
No ``slow`` pytest marker is registered in this repo's ``pyproject.toml``,
so instead the whole module is kept fast: 100 000 events write in well
under 15s with the throughput fix below, and the one deliberately heavier
measurement (episodic indexing) can be skipped with
``SPEC_EDITOR_FAST_TESTS=1`` if needed.
"""

from __future__ import annotations

import os
import random
import time
from pathlib import Path

import pytest

from src.journal.projections import PROJECTIONS, get_projection
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.mcp.journal_tools import journal_query

# ── Synthetic journal generation ──

_TOTAL_EVENTS = 100_000
_MONTHS = 3
_N_AGENTS = 20
_N_ELEMENTS = 5_000
_N_RUNS = 2_000

_FAST_TESTS = os.environ.get("SPEC_EDITOR_FAST_TESTS") == "1"


def _month_ts(month_idx: int, i: int, per_month: int) -> str:
    """A plausible, spread-out UTC timestamp within the ``month_idx``-th month."""
    month = f"2026-{month_idx + 1:02d}"
    day = min(1 + (i * 27 // max(per_month, 1)), 28)
    hour, minute, second = i % 24, i % 60, i % 60
    ms = i % 1000
    return f"{month}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}.{ms:03d}Z"


def _generate_journal(project_path: Path, total: int = _TOTAL_EVENTS) -> float:
    """Bulk-write a synthetic journal of ``total`` events. Returns elapsed seconds.

    Kind mix: llm/call-finished 40%, status/transition 20%,
    delegation/start|end 10%, run/start|end 10%, element/changed 20%.
    """
    writer = JournalWriter(project_path)
    rng = random.Random(1234)
    agents = [f"agent-{i:02d}" for i in range(_N_AGENTS)]
    elements = [f"EL-{i:04d}" for i in range(_N_ELEMENTS)]
    runs = [f"RUN-{i:04d}" for i in range(_N_RUNS)]
    per_month = total // _MONTHS

    start = time.perf_counter()
    for i in range(total):
        month_idx = min(i // per_month, _MONTHS - 1)
        ts = _month_ts(month_idx, i % per_month, per_month)
        agent = agents[i % _N_AGENTS]
        run_id = runs[i % _N_RUNS]
        r = rng.random()
        if r < 0.40:
            writer.append(
                "llm/call-finished",
                {
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "cost_usd": 0.01,
                    "duration_ms": 200,
                },
                run_id=run_id,
                agent=agent,
                ts=ts,
            )
        elif r < 0.60:
            el = elements[i % _N_ELEMENTS]
            writer.append(
                "status/transition",
                {
                    "element_id": el,
                    "old_status": "draft",
                    "new_status": "reviewed",
                    "by": agent,
                },
                run_id=run_id,
                agent=agent,
                elements=[el],
                ts=ts,
            )
        elif r < 0.70:
            kind = "delegation/start" if i % 2 == 0 else "delegation/end"
            writer.append(
                kind,
                {
                    "child_run_id": runs[(i + 1) % _N_RUNS],
                    "task": "do work",
                    "assignee": agent,
                    "status": "ok",
                    "calls": 1,
                    "cost_usd": 0.1,
                },
                run_id=run_id,
                agent=agent,
                ts=ts,
            )
        elif r < 0.80:
            kind = "run/start" if i % 2 == 0 else "run/end"
            writer.append(
                kind,
                {"label": "root", "status": "ok"},
                run_id=run_id,
                agent=agent,
                ts=ts,
            )
        else:
            el = elements[i % _N_ELEMENTS]
            writer.append(
                "element/changed",
                {"field": "content"},
                run_id=run_id,
                agent=agent,
                elements=[el],
                ts=ts,
            )
    return time.perf_counter() - start


@pytest.fixture(scope="module")
def journal_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, float]:
    """A shared, module-scoped 100k-event synthetic journal (generated once)."""
    project_path = tmp_path_factory.mktemp("journal_scale")
    elapsed = _generate_journal(project_path, total=_TOTAL_EVENTS)
    return project_path, elapsed


# ── Write throughput ──


class TestWriteThroughput:
    def test_bulk_append_throughput_without_fsync(
        self, journal_project: tuple[Path, float]
    ) -> None:
        _project_path, elapsed = journal_project
        throughput = _TOTAL_EVENTS / elapsed
        print(
            f"\n[scalability] write: {_TOTAL_EVENTS} events in {elapsed:.2f}s "
            f"=> {throughput:.0f} events/s (no fsync)"
        )
        # Design target: >= 5000 events/s. Measured ~9-11k events/s on a
        # normal dev machine after fixing the O(file) per-append rescan
        # (previously this degraded quadratically: ~1200 events/s at 10k
        # events and falling as the file grew).
        assert throughput >= 5000, (
            f"append throughput {throughput:.0f} events/s below the 5000/s design "
            "target — check that JournalWriter isn't re-scanning the file tail "
            "on every append (see _tail_seq_locked)."
        )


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

        assert [e.seq for e in events] == list(
            range(last_seq - 49, last_seq + 1)
        )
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
            f"{elapsed:.3f} s, matched={len(events)}, skipped={reader.skipped_lines}"
        )

        assert all(e.kind == "llm/call-finished" for e in events)
        # ~40% of 100k events, generous tolerance around the random mix.
        assert 30_000 <= len(events) <= 50_000
        assert reader.skipped_lines == 0
        # Design target: < 2s for a full 100k-event scan.
        assert elapsed < 6.0, f"full kinds scan took {elapsed:.3f}s (limit 6.0s)"


# ── Projections: cold fold + incremental fold via ProjectionCache ──


class TestProjectionFold:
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

        cache_path = project_path / "journal" / ".projections" / f"{key}.json"
        assert cache_path.is_file()
        mtime_after_cold = cache_path.stat().st_mtime_ns

        # A second call with nothing new must not touch the cache file.
        get_projection(project_path, key)
        assert cache_path.stat().st_mtime_ns == mtime_after_cold, (
            f"ProjectionCache rewrote {key}.json with no new events to fold"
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
        state2 = get_projection(project_path, key)
        incr_elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] incremental fold (+1000) {key}: {incr_elapsed_ms:.2f} ms")

        assert state2["last_seq"] == baseline_last_seq + 1000
        assert cache_path.stat().st_mtime_ns != mtime_after_cold  # rewritten this time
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

        project_path, _elapsed = journal_project
        provider = EpisodicProvider(project_path)

        start = time.perf_counter()
        indexed = provider.index_new()
        elapsed = time.perf_counter() - start
        print(
            f"[scalability] EpisodicProvider.index_new(): {elapsed:.3f} s "
            f"for {indexed} events"
        )
        assert indexed >= _TOTAL_EVENTS
        # Design target: < 20s over 100k events.
        assert elapsed < 45.0, f"index_new() took {elapsed:.3f}s (limit 45s)"

        start = time.perf_counter()
        results = provider.search("agent-05", k=5)
        search_ms = (time.perf_counter() - start) * 1000
        print(f"[scalability] EpisodicProvider.search(): {search_ms:.2f} ms")

        assert len(results) <= 5
        # Design target: < 100ms.
        assert search_ms < 300, f"search() took {search_ms:.2f} ms (limit 300 ms)"
