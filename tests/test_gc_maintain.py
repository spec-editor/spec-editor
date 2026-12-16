"""Tests for MCP server GC management (COM-975, COM-976)."""

import gc
import threading
import time

from src.mcp import gc_maintain
from src.tracing import verifies


def test_gc_maintain_concurrent_screen_load():
    gc_maintain.gc_maintain("freeze")
    try:
        assert gc.get_freeze_count() > 0
        before_gc = gc_maintain.gc_stats()["time_in_gc_s"]
        start = time.perf_counter()

        def screen():
            for _ in range(20):
                gc_maintain.request_started()
                data = [{"id": i, "refs": [i]} for i in range(2000)]
                del data
                gc_maintain.request_finished()

        threads = [threading.Thread(target=screen) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        wall = time.perf_counter() - start
        spent = gc_maintain.gc_stats()["time_in_gc_s"] - before_gc
        assert spent < 0.10 * wall
        assert gc.get_freeze_count() > 0
    finally:
        gc.unfreeze()


def test_gc_maintain_no_full_collection_in_request(monkeypatch):
    monkeypatch.setattr(gc_maintain, "_last_full_at", None)
    monkeypatch.setattr(gc_maintain, "_in_flight", 0)
    gc_maintain.gc_maintain("freeze")
    try:
        assert gc.get_threshold()[0] == 100_000
        gc_maintain.request_started()
        assert gc_maintain.collect_if_idle(idle_after_s=0) is False
        gc_maintain.request_finished()
        assert gc_maintain.collect_if_idle(idle_after_s=0) is True
    finally:
        gc.unfreeze()


def test_agent_health_gc_stats():
    stats = gc_maintain.gc_stats()
    assert len(stats["generations"]) == 3
    assert {"collections", "collected"} <= set(stats["generations"][0])
    assert stats["time_in_gc_s"] >= 0


def test_agent_health_gc_stats_full_collections_report_freed_objects():
    gc_maintain.install()
    before = gc_maintain.gc_stats()["full_collections"]

    class _Node:
        pass

    a, b = _Node(), _Node()
    a.other, b.other = b, a
    del a, b
    gc.collect()
    full = gc_maintain.gc_stats()["full_collections"]
    assert {"count", "total_s", "objects_freed"} <= set(full)
    assert full["count"] >= before["count"] + 1
    assert full["objects_freed"] >= before["objects_freed"] + 2


def test_gc_maintain_startup_fold():
    assert gc.get_threshold() == gc_maintain.THRESHOLDS
    seen = {}

    def fold():
        seen["enabled"] = gc.isenabled()
        return 7

    try:
        assert gc_maintain.startup_fold(fold) == 7
        assert seen["enabled"] is False  # COM-992: off during the fold
        assert gc.isenabled()
        assert gc.get_freeze_count() > 0
    finally:
        gc.unfreeze()


def test_gc_maintain_startup_phase_journals(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **k: events.append((a, k))
    )
    with gc_maintain.report_startup_phase("/tmp/p", "bind"):
        pass
    ((args, _),) = events
    assert args[0] == "server/starting"
    assert args[3]["phase"] == "bind" and args[3]["duration_s"] >= 0


def test_report_startup_phase_journals_every_phase_of_a_start(monkeypatch, tmp_path):
    """COM-981: a start journals server/starting for schema check, journal
    fold, projections and bind, each with a duration."""
    from src.mcp import server

    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **k: events.append((a, k))
    )

    class _Server:
        def __init__(self, address, *_a, **_k):
            self.server_address = address

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    class _Handler:
        _writable = False

    monkeypatch.setattr(server, "BoundedHTTPServer", _Server)
    monkeypatch.setattr(server._MCPHTTPHandler, "mcp_handler", None, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".spec-editor").mkdir()
    try:
        server._run_startup_phases(tmp_path)
        server.run_http_server(_Handler(), "127.0.0.1", 0, tmp_path)
    finally:
        gc.unfreeze()

    starting = [(a, k) for a, k in events if a and a[0] == "server/starting"]
    assert [a[3]["phase"] for a, _ in starting] == list(gc_maintain.STARTUP_PHASES)
    for args, kwargs in starting:
        assert args[3]["duration_s"] >= 0
        assert kwargs["element_id"] == "COM-981" and kwargs["delivery"] is True


@verifies("COM-975", note="the ``idle`` action runs gen-2 only outside requests.")
def test_gc_maintain_idle_action_collects_only_when_idle():
    """"""
    gc_maintain.install()
    gc_maintain.request_started()
    try:
        assert gc_maintain.gc_maintain("idle")["collected"] is False
    finally:
        gc_maintain.request_finished()
    gc_maintain._last_full_at = None
    assert gc_maintain.collect_if_idle(idle_after_s=0) is True
    # a second full collection within the interval is refused
    assert gc_maintain.collect_if_idle(idle_after_s=0) is False
    assert gc_maintain.gc_stats()["full_collections"]["count"] >= 1


@verifies("COM-975", note="a large fold triggers no collection and is frozen after.")
def test_gc_maintain_large_journal_startup_fold_runs_without_gc():
    """"""
    before = gc.get_stats()[2]["collections"]
    holder = {}

    def fold():
        holder["model"] = [{"id": i, "refs": [i]} for i in range(300_000)]
        return len(holder["model"])

    try:
        assert gc_maintain.startup_fold(fold) == 300_000
        assert gc.get_stats()[2]["collections"] == before
        assert gc.isenabled()
        assert gc.get_freeze_count() >= 300_000
    finally:
        gc.unfreeze()


class _SyntheticReader:
    """A journal reader over ``n`` synthetic in-memory events."""

    def __init__(self, n: int) -> None:
        self._n = n

    def last_seq(self) -> int:
        return self._n

    def iter_events(self, *, min_seq: int = 1, since_ts: str | None = None):
        from src.journal.models import JournalEvent

        for seq in range(min_seq, self._n + 1):
            yield JournalEvent(
                seq=seq,
                ts="2026-10-01T00:00:00Z",
                kind="element/changed",
                elements=[f"COM-{seq % 7}"],
                payload={"i": seq},
            )


class _CountingProjection:
    key = "synthetic"

    def initial(self):
        return {"count": 0, "last_seq": 0}

    def fold(self, state, event):
        state["count"] += 1
        state["last_seq"] = event.seq
        return state


@verifies("COM-992", note="the start-up fold runs ``gc.collect(0)`` between")
def test_startup_fold_chunked_gc_enabled(tmp_path, monkeypatch):
    """
    chunks of ~10 000 events while the automatic collector is disabled."""
    from src.journal.projections import ProjectionCache
    from src.journal.projections.cache import FOLD_CHUNK

    collected: list[tuple[int, bool]] = []
    real_collect = gc.collect

    def spy(generation=2):
        collected.append((generation, gc.isenabled()))
        return real_collect(generation)

    monkeypatch.setattr(gc, "collect", spy)
    n = FOLD_CHUNK * 5 + 123
    cache = ProjectionCache(tmp_path)
    try:
        state = gc_maintain.startup_fold(
            lambda: cache.get(_CountingProjection(), _SyntheticReader(n))
        )
    finally:
        gc.unfreeze()

    assert state["count"] == n
    assert collected == [(0, False)] * (n // FOLD_CHUNK)
    assert gc.isenabled()
    assert cache.last_restore["tail_events"] == n


@verifies("COM-992", note="600 000 synthetic events fold through ``startup_fold``")
def test_startup_fold_chunked_gc_enabled_600k_events(tmp_path):
    """
    in under 60 s with peak RSS under 1 GB, in chunks of ``FOLD_CHUNK``."""
    import resource
    import sys
    import time

    from src.journal.projections import ProjectionCache

    n = 600_000
    cache = ProjectionCache(tmp_path)
    t0 = time.monotonic()
    try:
        state = gc_maintain.startup_fold(
            lambda: cache.get(_CountingProjection(), _SyntheticReader(n))
        )
    finally:
        gc.unfreeze()
    assert time.monotonic() - t0 < 60
    assert state["count"] == n and state["last_seq"] == n
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_bytes = peak if sys.platform == "darwin" else peak * 1024
    assert peak_bytes < 1 << 30, peak_bytes


@verifies(
    "COM-993",
    "REQ-376",
    note="each projection journals its restore (seq, tail,; COM-2136: corrupt the persisted row, then restart.",
)
def test_report_projection_restore_and_snapshot_mismatch(tmp_path, monkeypatch):
    """
    fold time, full-fold flag); a stale snapshot version journals an explicit
    ``projection/snapshot-mismatch`` instead of falling back silently."""
    import json

    from src.journal import store
    from src.journal.models import JournalEvent, now_ts
    from src.journal.projections import (
        PROJECTIONS,
        ProjectionCache,
        restore_to_journal_head,
    )
    from src.mcp.server import restore_projections_on_start

    for i in range(5):
        store.append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts=now_ts(),
                kind="element/changed",
                elements=["COM-1"],
                payload={"i": i},
            ),
        )
    try:
        restore_projections_on_start(tmp_path)  # persists the small snapshots
    finally:
        gc.unfreeze()
    # the large ones are saved by the writer once the server runs (COM-2724)
    restore_to_journal_head(tmp_path)

    stale_key = "task_records"
    cache = ProjectionCache(tmp_path)
    raw = json.loads(cache._slot_text(stale_key))
    expected_version = PROJECTIONS[stale_key].initial()["version"]
    raw["state"]["version"] = "stale"

    conn = store.connect(tmp_path)
    # task_records is a large projection: its snapshot is the meta row.
    meta = json.loads(
        conn.execute(
            "SELECT data FROM projection_rows WHERE key = ? AND row_key = ''",
            (stale_key,),
        ).fetchone()[0]
    )
    meta["state"]["version"] = "stale"
    conn.execute(
        "UPDATE projection_rows SET data = ? WHERE key = ? AND row_key = ''",
        (json.dumps(meta), stale_key),
    )
    conn.commit()
    conn.close()
    from src.journal import seq_cache
    from src.journal.projections import cache as cache_module

    seq_cache.invalidate(tmp_path)
    monkeypatch.setattr(cache_module, "_LIVE", {})

    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **k: events.append((a, k))
    )
    try:
        restore_projections_on_start(tmp_path)
    finally:
        gc.unfreeze()

    restores = {
        a[3]["projection"]: a[3] for a, _ in events if a[0] == "projection/restore"
    }
    assert set(PROJECTIONS) <= set(restores)
    for key, payload in restores.items():
        assert {
            "restored_from_seq",
            "tail_events",
            "fold_ms",
            "fold_s",
            "full_fold",
        } <= set(payload)
        assert payload["tail_events"] >= 0 and payload["fold_s"] >= 0
    assert restores[stale_key]["full_fold"] is True
    assert restores[stale_key]["restored_from_seq"] == 0
    assert restores["element_versions"]["full_fold"] is False

    mismatches = [(a, k) for a, k in events if a[0] == "projection/snapshot-mismatch"]
    assert len(mismatches) == 1, mismatches
    ((args, kwargs),) = mismatches
    assert args[3] == {
        "projection": stale_key,
        "snapshot_version": "stale",
        "expected_version": expected_version,
    }
    assert kwargs["element_id"] == "COM-993" and kwargs["delivery"] is True


@verifies(
    "COM-975",
    note="full collections respect the interval and the gen-2 growth threshold.",
)
def test_gc_maintain_full_collection_interval_and_growth_threshold():
    """"""
    gc_maintain._last_full_at = None
    assert (
        gc_maintain.collect_if_idle(idle_after_s=0, min_interval_s=3600, min_growth=0.0)
        is True
    )
    # inside the interval a second full collection is refused
    assert (
        gc_maintain.collect_if_idle(idle_after_s=0, min_interval_s=3600, min_growth=0.0)
        is False
    )
    # past the interval but with impossible growth it is still refused
    assert (
        gc_maintain.collect_if_idle(idle_after_s=0, min_interval_s=0, min_growth=1e9)
        is False
    )


@verifies("COM-992", note="the collector is disabled during the fold, the loaded")
def test_startup_fold_gc_disabled_then_frozen(monkeypatch):
    """
    objects are frozen right after it and the collector is enabled again."""
    order: list[str] = []
    real_disable, real_enable, real_freeze = gc.disable, gc.enable, gc.freeze
    monkeypatch.setattr(
        gc, "disable", lambda: (order.append("disable"), real_disable())[1]
    )
    monkeypatch.setattr(
        gc, "enable", lambda: (order.append("enable"), real_enable())[1]
    )
    monkeypatch.setattr(
        gc, "freeze", lambda: (order.append("freeze"), real_freeze())[1]
    )

    def fold():
        order.append("fold")
        assert not gc.isenabled()
        return 1

    assert gc.isenabled()
    try:
        assert gc_maintain.startup_fold(fold) == 1
    finally:
        gc.unfreeze()
    assert order == ["disable", "fold", "freeze", "enable"]
    assert gc.isenabled()
