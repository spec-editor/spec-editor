"""iter_events(kinds=…) is served by the shared event store (COM-517, COM-1228)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.journal import seq_cache, store
from src.journal.models import JournalEvent
from src.journal.reader import JournalReader, hot_window_since
from src.journal.seq_cache import cache_stats, cached_events, folded_events, invalidate
from src.journal.writer import JournalWriter
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.installation_isolation import allocate_worker_port

REPO_ROOT = Path(__file__).parent.parent

#: SRC-BUG-458: the journal the control server ran on (856 134 events, 1.3 GB).
_FIXTURE_EVENTS = 856_134
_FIXTURE_DAYS = 13
_EVENT_PAD = "x" * 1300
_RSS_BUDGET_MB = 1536
_FOLD_BUDGET_MS = 3000
_START_BUDGET_S = 120.0
#: Kinds the load-time tools fold through ``cached_events``, plus bulk kinds.
_FIXTURE_KINDS = (
    "agent/heartbeat",
    "llm/profile-decision",
    "ops/git-objects",
    "worker/permit-timeout",
    "host/deployed",
    "deploy/failed",
    "verify/criterion-started",
    "verify/criterion-finished",
    "run/started",
    "run/finished",
    "element/changed",
    "llm/call",
)


def _manifest(path: Path) -> None:
    """The project manifest every journal record is stamped from (COM-530)."""
    (path / "project.yaml").write_text("key: cache-fixture\n", encoding="utf-8")


def _write(path: Path, kinds: list[str]) -> None:
    _manifest(path)
    writer = JournalWriter(path)
    for kind in kinds:
        writer.append(kind, {})


def _ts(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _append(path: Path, kind: str, moment: datetime) -> None:
    store.append_event(path, JournalEvent(seq=1, ts=_ts(moment), kind=kind, payload={}))


def _spy_reads(monkeypatch) -> list[dict]:
    """Record the keyword arguments of every store read the cache makes."""
    reads: list[dict] = []
    real = JournalReader.iter_events

    def spy(self, **kwargs):
        if kwargs.get("min_seq") is not None and kwargs.get("kinds") is not None:
            reads.append(kwargs)
        return real(self, **kwargs)

    monkeypatch.setattr(JournalReader, "iter_events", spy)
    return reads


@verifies("COM-517")
def test_iter_events_kinds_incremental_cache_shares_objects(tmp_path: Path) -> None:
    """"""
    invalidate()
    _write(tmp_path, ["run/started", "run/finished", "run/started"])
    reader = JournalReader(tmp_path)
    first = list(reader.iter_events(kinds=["run/started"]))
    both = list(reader.iter_events(kinds=["run/started", "run/finished"]))
    assert [e.seq for e in first] == sorted(e.seq for e in first)
    assert len(both) == 3
    held = {e.seq: e for e in cached_events(tmp_path, ("run/started",))}
    assert all(held[e.seq] is e for e in first)
    assert all(held[e.seq] is e for e in both if e.seq in held)


@verifies("COM-517")
def test_iter_events_kinds_incremental_cache_reads_only_tail(tmp_path: Path) -> None:
    """"""
    invalidate()
    _write(tmp_path, ["run/started"])
    first = list(JournalReader(tmp_path).iter_events(kinds=["run/started"]))
    _write(tmp_path, ["run/started"])
    second = list(JournalReader(tmp_path).iter_events(kinds=["run/started"]))
    assert len(second) == 2
    assert second[0] is first[0]
    stats = cache_stats(tmp_path)
    assert stats["events"] == 2 and stats["hot_window_days"] == 3


@verifies("COM-517")
def test_cached_events_shared_event_objects_across_overlapping_kinds(
    tmp_path: Path, monkeypatch
) -> None:
    """Overlapping kind sets get the same objects; nothing held is read again."""
    invalidate()
    _write(tmp_path, ["run/started", "run/finished", "element/changed", "run/started"])
    reads = _spy_reads(monkeypatch)

    started = cached_events(tmp_path, ("run/started",))
    pair = cached_events(tmp_path, ("run/finished", "run/started"))
    triple = cached_events(tmp_path, ("element/changed", "run/finished", "run/started"))

    # each new combination read only the kind the store did not hold yet
    assert [sorted(r["kinds"]) for r in reads] == [
        ["run/started"],
        ["run/finished"],
        ["element/changed"],
    ]
    assert [e.kind for e in started] == ["run/started", "run/started"]
    assert len(pair) == 3 and len(triple) == 4
    assert [e.seq for e in triple] == sorted(e.seq for e in triple)
    held = {e.seq: e for e in triple}
    assert all(held[e.seq] is e for e in started + pair)

    # the store holds each event once, whatever combinations were asked for
    stats = cache_stats(tmp_path)
    assert stats["keys"] == 3 and stats["events"] == 4 and stats["bytes"] > 0

    # a new event extends the store with the tail only and invalidates nothing
    _write(tmp_path, ["run/finished"])
    del reads[:]
    again = cached_events(tmp_path, ("element/changed", "run/finished", "run/started"))
    assert all(r["min_seq"] == triple[-1].seq + 1 for r in reads) and reads
    assert len(again) == 5 and all(a is b for a, b in zip(again, triple))
    assert cache_stats(tmp_path)["events"] == 5


@verifies("COM-1228")
def test_cached_events_hot_window_only_on_30_day_journal(
    tmp_path: Path, monkeypatch
) -> None:
    """The cache holds the 3-day hot window; what leaves it is folded and dropped."""
    invalidate()
    now = datetime.now(UTC)
    moments = [
        now - timedelta(days=day, hours=hours)
        for day in range(29, -1, -1)
        for hours in (18, 12, 6, 0)
    ]
    for moment in moments:
        _append(tmp_path, "run/started", moment)
    cutoff = hot_window_since()
    hot = [m for m in moments if _ts(m) >= cutoff]
    assert 3 * 4 <= len(hot) <= 4 * 4 < len(moments)
    reads = _spy_reads(monkeypatch)

    first = cached_events(tmp_path, ("run/started",))

    assert [e.ts for e in first] == [_ts(m) for m in hot]
    assert [r["since_ts"] for r in reads] == [
        cutoff
    ]  # cold events are not even decoded
    assert cache_stats(tmp_path)["events"] == len(hot)

    # more history and more reads do not grow it past the window
    _append(tmp_path, "run/started", now - timedelta(days=10))
    _append(tmp_path, "run/started", now)
    for _ in range(3):
        second = cached_events(tmp_path, ("run/started",))
    assert len(second) == len(hot) + 1
    assert cache_stats(tmp_path)["events"] == len(hot) + 1
    assert folded_events(tmp_path, "run/started") == {
        "count": 1,
        "last_seq": second[-1].seq - 1,
    }

    # two days later, same process: the events that left the window are gone
    later = hot_window_since(days=1)
    monkeypatch.setattr(seq_cache, "hot_window_since", lambda: later)
    still_hot = [e for e in second if e.ts >= later]
    assert 0 < len(still_hot) < len(second)
    third = cached_events(tmp_path, ("run/started",))
    assert len(third) == len(still_hot) and all(
        a is b for a, b in zip(third, still_hot)
    )
    assert cache_stats(tmp_path)["events"] == len(still_hot)
    assert folded_events(tmp_path, "run/started")["count"] == 1 + len(second) - len(
        still_hot
    )


def _free_port() -> int:
    return allocate_worker_port()


def _fill_journal(project: Path, events: int, days: int = _FIXTURE_DAYS) -> None:
    """``events`` journal events spread evenly over the last ``days`` days."""
    (project / "aspects").mkdir(parents=True)
    _manifest(project)
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project / "methodology.yaml",
    )
    conn = store.connect(project)
    assert conn is not None
    templates = [
        JournalEvent(
            seq=1,
            ts="2026-10-01T00:00:00.000Z",
            kind=kind,
            elements=["COM-1"],
            payload={"pad": _EVENT_PAD},
        ).model_dump(mode="json")
        for kind in _FIXTURE_KINDS
    ]
    first = (store.last_seq(project) or 0) + 1
    start = datetime.now(UTC) - timedelta(days=days)
    step = days * 86400 / events

    def rows(lo: int, hi: int):
        for i in range(lo, hi):
            ts = _ts(start + timedelta(seconds=i * step))
            row = {**templates[i % len(templates)], "seq": first + i, "ts": ts}
            yield first + i, ts, json.dumps(row, separators=(",", ":"))

    conn.execute("BEGIN")
    for lo in range(0, events, 50_000):
        conn.executemany(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            rows(lo, min(lo + 50_000, events)),
        )
    # the store is the journal's active source, as on a migrated project (COM-602)
    conn.execute(
        "INSERT OR REPLACE INTO journal_meta (key, value) VALUES ('store_enabled', '1')"
    )
    conn.execute("COMMIT")
    # the live store is a WAL database (COM-1008): readers do not block the writer
    conn.execute("PRAGMA journal_mode = WAL")
    conn.close()


def _call_tool(port: int, name: str, arguments: dict) -> dict:
    conn = HTTPConnection("127.0.0.1", port, timeout=120)
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    # The registry holds the bound test project and this one, so the engine
    # is strict (COM-1361): a call names its project key (REQ-376).
    headers = {"Content-Type": "application/json", "X-Project-Key": "cache-fixture"}
    conn.request("POST", "/mcp", body, headers)
    response = conn.getresponse()
    answer = json.loads(response.read())
    conn.close()
    assert response.status == 200 and "error" not in answer, (name, answer)
    return answer


def _rss_mb(pid: int) -> float:
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=True
    )
    return int(out.stdout.strip()) / 1024


@pytest.mark.slow
@pytest.mark.timeout(1500)
@pytest.mark.usefixtures("loopback_listener")
@verifies("COM-1228", "REQ-151")
def test_cached_events_memory_budget_real_server_on_856k_events(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """A real server on the SRC-BUG-458 journal stays under 1.5 GB and folds in under 3 s."""
    run_memory_budget(tmp_path_factory, _FIXTURE_EVENTS)


@verifies("REQ-151")
def run_memory_budget(factory: pytest.TempPathFactory, events: int) -> None:
    """Build the journal lazily at ``events`` size, check the budgets, always remove the tree."""
    root = factory.mktemp("memory_budget")
    try:
        _check_memory_budget(root / "proj", events)
    finally:
        shutil.rmtree(root, ignore_errors=True)


_TMP_LIMIT_BYTES = 10 * 1024 * 1024


def _tree_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


@pytest.mark.timeout(300)
@pytest.mark.usefixtures("loopback_listener")
@verifies("REQ-151")
def test_cached_events_memory_budget_leaves_no_large_tmp(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """After the memory-budget run no directory over 10 MB of its own remains under
    the base dir (earlier tests of a serial run keep theirs)."""
    base = tmp_path_factory.getbasetemp()
    before = set(base.iterdir())
    run_memory_budget(tmp_path_factory, 20_000)
    large = [
        d
        for d in set(base.iterdir()) - before
        if d.is_dir() and _tree_size(d) > _TMP_LIMIT_BYTES
    ]
    assert not large, large


def _check_memory_budget(project: Path, events: int) -> None:
    _fill_journal(project, events)
    assert store.last_seq(project) >= events
    # What an earlier run of the server left behind: the projection snapshots
    # (COM-990), the episodic index of the journal (COM-463) and the events
    # older than the hot window moved to the archive (MOD-004.archive_hot_events).
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from src.journal import store; "
            "from src.journal.projections import restore_to_journal_head; "
            "from src.mcp.server import restore_projections_on_start; "
            "from src.memory.episodic import EpisodicProvider; "
            f"p = {str(project)!r}; "
            "restore_projections_on_start(p); "
            "restore_to_journal_head(p); "
            "EpisodicProvider(p).index_new(); "
            "store.archive_hot_events(p); "
            "store.connect(p).execute('PRAGMA wal_checkpoint(TRUNCATE)')",
        ],
        check=True,
        cwd=str(REPO_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    port = _free_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from src.mcp.server import mcp_server; "
            f"mcp_server(path={str(project)!r}, transport='http', port={port}, host='127.0.0.1', key='cache-fixture')",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(REPO_ROOT),
    )
    try:
        t0 = time.monotonic()
        status = None
        while time.monotonic() - t0 < _START_BUDGET_S:
            try:
                c = HTTPConnection("127.0.0.1", port, timeout=2)
                c.request("GET", "/capabilities")
                r = c.getresponse()
                r.read()
                c.close()
                status = r.status
                break
            except OSError:
                time.sleep(0.3)
        assert status == 200, f"no 200 from /capabilities within {_START_BUDGET_S}s"

        # Replayed load: the load-time tools that fold the journal through
        # cached_events (COM-915), round after round, with new events between.
        peak = _rss_mb(proc.pid)
        for round_no in range(5):
            _call_tool(port, "agent_health", {})
            _call_tool(port, "registry_get", {})
            _call_tool(port, "inbox", {})
            _call_tool(port, "summarize_runtime", {})
            _append(project, "agent/heartbeat", datetime.now(UTC))
            peak = max(peak, _rss_mb(proc.pid))
        assert peak < _RSS_BUDGET_MB, f"server RSS {peak:.0f} MB under replayed load"
        # The port is bound before the warm-up (COM-2618): wait for its fold.
        while not _fold_phases(project) and time.monotonic() - t0 < _START_BUDGET_S:
            time.sleep(0.3)
    finally:
        from tests.installation_isolation import stop_process

        stop_process(proc, timeout=30.0)

    folds = _fold_phases(project)
    assert folds, "the server journalled no journal_fold start-up phase"
    assert folds[-1]["duration_s"] * 1000 < _FOLD_BUDGET_MS, folds[-1]
    shutil.rmtree(project, ignore_errors=True)


def _fold_phases(project: Path) -> list[dict]:
    return [
        e.payload
        for e in store.load_events(project, kinds=["server/starting"])
        if e.payload.get("phase") == "journal_fold"
    ]


@verifies("COM-2137", note="an unfiltered or min_seq read streams in bounded pages.")
def test_iter_events_bounded_memory(tmp_path: Path, monkeypatch) -> None:
    """"""
    import src.journal.reader as reader_module

    monkeypatch.setattr(reader_module, "ITER_PAGE_SIZE", 7)
    for i in range(40):
        store.append_event(
            tmp_path,
            JournalEvent(
                seq=1, ts=_ts(datetime.now(UTC)), kind="run/started", payload={"i": i}
            ),
        )
    sizes: list[int] = []
    real = reader_module.read_events

    def spy(project_path, **filters):
        page = real(project_path, **filters)
        sizes.append(len(page))
        return page

    monkeypatch.setattr(reader_module, "read_events", spy)
    reader = JournalReader(tmp_path)
    everything = [e.seq for e in reader.iter_events()]
    assert everything == sorted(everything) and len(everything) == 40
    assert max(sizes) <= 7 and len(sizes) >= 6
    tail = [e.seq for e in reader.iter_events(min_seq=31)]
    assert tail == everything[30:]


def test_seq_cache_bounds_high_volume_and_evicts_lru(
    tmp_path: Path, monkeypatch
) -> None:
    import src.journal.seq_cache as sc

    monkeypatch.setattr(sc, "HIGH_VOLUME_KIND_CAP", 5)
    monkeypatch.setattr(sc, "MAX_EVENTS_PER_KIND", 6)
    monkeypatch.setattr(sc, "MAX_TOTAL_EVENTS", 8)
    sc.invalidate(tmp_path)

    now = datetime.now(UTC)
    for i in range(12):
        store.append_event(
            tmp_path,
            JournalEvent(seq=1, ts=_ts(now), kind="mcp/tool_called", payload={"i": i}),
        )
    for i in range(6):
        store.append_event(
            tmp_path,
            JournalEvent(seq=1, ts=_ts(now), kind="kind/a", payload={"i": i}),
        )
        store.append_event(
            tmp_path,
            JournalEvent(seq=1, ts=_ts(now), kind="kind/b", payload={"i": i}),
        )

    # JournalReader.iter_events bypasses seq_cache for high-volume kinds
    streamed = list(JournalReader(tmp_path).iter_events(kinds=["mcp/tool_called"]))
    assert len(streamed) == 12
    assert sc.cache_stats(tmp_path)["events"] == 0

    # Direct cached_events enforces HIGH_VOLUME_KIND_CAP (5)
    capped = sc.cached_events(tmp_path, ("mcp/tool_called",))
    assert len(capped) == 5
    assert [e.payload["i"] for e in capped] == [7, 8, 9, 10, 11]

    # Loading kind/a (6) + kind/b (6) exceeds MAX_TOTAL_EVENTS (8) and evicts LRU kinds
    a_evs = sc.cached_events(tmp_path, ("kind/a",))
    assert len(a_evs) == 6
    b_evs = sc.cached_events(tmp_path, ("kind/b",))
    assert len(b_evs) == 6
    assert sc.cache_stats(tmp_path)["events"] <= 8

    # Normal kind exceeding MAX_EVENTS_PER_KIND (6): iter_events falls through
    # to bounded paged scan and returns all events without dropping any.
    for i in range(10):
        store.append_event(
            tmp_path,
            JournalEvent(seq=1, ts=_ts(now), kind="kind/big", payload={"i": i}),
        )
    all_big = list(JournalReader(tmp_path).iter_events(kinds=["kind/big"]))
    assert len(all_big) == 10
    assert [e.payload["i"] for e in all_big] == list(range(10))
    assert sc.cache_stats(tmp_path)["events"] <= 8
    sc.invalidate(tmp_path)
