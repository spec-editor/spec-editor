"""COM-941: the control server declares a silent execution loop down."""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.journal.projections import get_projection
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.mcp import registry_tools
from src.mcp.loop_down import detect_loop_down, start_loop_down_watch


@pytest.fixture(autouse=True)
def _fake_loop_pids_alive(monkeypatch):
    from src.mcp import loop_down

    real = loop_down._pid_alive
    monkeypatch.setattr(loop_down, "_pid_alive", lambda pid: pid in (7, 8) or real(pid))


def _seed(project):
    w = JournalWriter(project)
    w.append("loop/heartbeat", {"pid": 7, "revision": "r"})
    w.append(
        "run/start",
        {"loop_pid": 7, "task_id": "T1", "attempt": 2, "role": "coder"},
        run_id="R1",
        parent_run_id="parent",
        agent="coder",
        elements=["COM-941"],
    )
    w.append("run/start", {"loop_pid": 7}, run_id="R2")
    w.append("run/end", {}, run_id="R2")
    w.append("run/start", {"loop_pid": 7}, run_id="already-aborted")
    w.append("run/aborted", {}, run_id="already-aborted")
    w.append("run/start", {"loop_pid": 8}, run_id="other-loop")
    w.append("run/start", {"pid": 7}, run_id="unowned")


def test_detect_loop_down_once_and_aborts_unfinished(tmp_path):
    _seed(tmp_path)
    later = datetime.now(UTC) + timedelta(seconds=190)
    assert detect_loop_down(tmp_path, interval=60, now=later)
    assert not detect_loop_down(tmp_path, interval=60, now=later)
    events = list(JournalReader(tmp_path).iter_events())
    assert [e.kind for e in events].count("loop/down") == 1
    aborted = [
        e
        for e in events
        if e.kind == "run/aborted" and e.payload.get("reason") == "loop_down"
    ]
    assert [e.run_id for e in aborted] == ["R1"]
    assert aborted[0].payload["reason"] == "loop_down"
    assert aborted[0].payload["loop_pid"] == 7
    assert aborted[0].agent == "coder"
    assert aborted[0].elements == ["COM-941"]
    assert aborted[0].parent_run_id == "parent"
    record = get_projection(tmp_path, "task_records")["task_records"]["T1"]["attempts"][
        "2"
    ]
    assert record["outcome"] == "failed"
    assert record["stop_reason"] == "loop_down"
    assert (
        json.loads((tmp_path / ".spec-editor/loop_down.json").read_text())["pid"] == 7
    )


def test_fresh_heartbeat_is_not_down(tmp_path):
    _seed(tmp_path)
    assert not detect_loop_down(tmp_path, interval=60)


@pytest.mark.parametrize("seconds, expected", [(179.999, False), (180, True)])
def test_down_after_exactly_three_missed_heartbeats(tmp_path, seconds, expected):
    beat = datetime(2026, 10, 25, 10, tzinfo=UTC)
    JournalWriter(tmp_path).append("loop/heartbeat", {"pid": 7}, ts=beat.isoformat())
    assert detect_loop_down(tmp_path, now=beat + timedelta(seconds=seconds)) is expected


def test_current_loop_is_the_latest_started_pid(tmp_path):
    now = datetime.now(UTC)
    writer = JournalWriter(tmp_path)
    writer.append(
        "loop/started", {"pid": 7}, ts=(now - timedelta(minutes=4)).isoformat()
    )
    writer.append(
        "loop/started", {"pid": 8}, ts=(now - timedelta(seconds=200)).isoformat()
    )
    # A late event from the prior process must not make it the current loop.
    writer.append("loop/heartbeat", {"pid": 7}, ts=now.isoformat())
    assert detect_loop_down(tmp_path, now=now)
    down = list(JournalReader(tmp_path).iter_events(kinds=["loop/down"]))
    assert [event.payload["pid"] for event in down] == [8]


def test_stopped_event_does_not_extend_the_heartbeat_deadline(tmp_path):
    now = datetime.now(UTC)
    writer = JournalWriter(tmp_path)
    writer.append(
        "loop/heartbeat", {"pid": 7}, ts=(now - timedelta(seconds=200)).isoformat()
    )
    writer.append(
        "loop/stopped", {"pid": 7}, ts=(now - timedelta(seconds=1)).isoformat()
    )
    assert detect_loop_down(tmp_path, now=now)


def test_new_loop_heartbeat_clears_down_status(tmp_path):
    _seed(tmp_path)
    assert detect_loop_down(tmp_path, now=datetime.now(UTC) + timedelta(seconds=190))
    writer = JournalWriter(tmp_path)
    writer.append("loop/started", {"pid": 8})
    writer.append("loop/heartbeat", {"pid": 8})
    assert not detect_loop_down(tmp_path)
    assert not (tmp_path / ".spec-editor/loop_down.json").exists()


def test_every_journal_read_has_kinds_and_a_six_hour_window(tmp_path, monkeypatch):
    _seed(tmp_path)
    now = datetime.now(UTC) + timedelta(seconds=190)
    calls = []
    read = JournalReader.iter_events

    target = tmp_path.resolve()

    def bounded_read(self, **kwargs):
        if Path(self._project_path).resolve() == target:
            calls.append(kwargs)
        return read(self, **kwargs)

    monkeypatch.setattr(JournalReader, "iter_events", bounded_read)
    assert detect_loop_down(tmp_path, now=now)
    allowed = {
        "loop/started",
        "loop/heartbeat",
        "loop/stopped",
        "loop/down",
        "loop/up",
        "run/start",
        "run/gates",
        "run/end",
        "run/aborted",
    }
    assert calls
    for kwargs in calls:
        assert kwargs["kinds"] and set(kwargs["kinds"]) <= allowed
        assert kwargs["since_ts"] == (now - timedelta(hours=6)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )


def test_old_heartbeat_is_outside_the_watch_window(tmp_path):
    _seed(tmp_path)
    assert not detect_loop_down(tmp_path, now=datetime.now(UTC) + timedelta(hours=7))


@pytest.mark.parametrize("check_fails", [False, True])
def test_loop_down_watch_stop(tmp_path, check_fails):
    checked = threading.Event()
    called_after_stop = threading.Event()
    stopped = threading.Event()
    before = set(threading.enumerate())

    def detect(*args, **kwargs):
        if stopped.is_set():
            called_after_stop.set()
        checked.set()
        if check_fails:
            raise RuntimeError("journal read failed")

    stop = start_loop_down_watch(tmp_path, interval=0.02, detect=detect)
    try:
        assert checked.wait(2)
        (thread,) = [
            t
            for t in set(threading.enumerate()) - before
            if t.name == "loop-down-watch"
        ]
    finally:
        stop()
        stopped.set()
    stop()
    assert not thread.is_alive()
    assert not called_after_stop.wait(0.05)


def test_stop_waits_for_the_in_progress_detection(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    stopping = threading.Event()
    stopped = threading.Event()

    def detect(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        JournalWriter(tmp_path).append("loop/down", {"pid": 7})

    stop = start_loop_down_watch(tmp_path, interval=0.02, detect=detect)

    def close():
        stopping.set()
        stop()
        stopped.set()

    closer = threading.Thread(target=close)
    try:
        assert entered.wait(2)
        closer.start()
        assert stopping.wait(2)
        # A journal poll taking over five seconds must still finish before
        # shutdown returns; otherwise it could emit loop/down afterwards.
        assert not stopped.wait(5.1)
        release.set()
        closer.join(2)
        assert stopped.is_set()
    finally:
        release.set()
        stop()
        if closer.ident is not None:
            closer.join(2)
    down = list(JournalReader(tmp_path).iter_events(kinds=["loop/down"]))
    assert len(down) == 1


def test_stop_wakes_a_watch_waiting_for_a_long_poll(tmp_path):
    calls = []
    before = set(threading.enumerate())
    stop = start_loop_down_watch(
        tmp_path, poll=60, detect=lambda *a, **k: calls.append(1)
    )
    try:
        (thread,) = [
            t
            for t in set(threading.enumerate()) - before
            if t.name == "loop-down-watch"
        ]
    finally:
        stop()
    assert not thread.is_alive()
    assert calls == []


_LOOP_SCRIPT = """
import os, sys, time
from src.journal.writer import JournalWriter
from src.tracing import bind_from_args_or_env
project, interval = sys.argv[1], float(sys.argv[2])
bind_from_args_or_env(project)
writer = JournalWriter(project)
writer.append('loop/started', {'pid': os.getpid()})
writer.append('run/start', {'loop_pid': os.getpid(), 'task_id': 'T-killed', 'attempt': 1}, run_id='R-killed')
while True:
    writer.append('loop/heartbeat', {'pid': os.getpid(), 'revision': 'test'})
    print('beat', flush=True)
    time.sleep(interval)
"""


def test_loop_down_after_kill9_updates_tasks_and_pipeline_status(tmp_path, monkeypatch):
    """COM-941: process death reaches the task projection and pipeline status."""
    from src.journal.store import migrate_journal_store

    migrate_journal_store(tmp_path)
    registry = SimpleNamespace(config=SimpleNamespace(agents={}))
    monkeypatch.setattr(registry_tools.AgentRegistry, "load", lambda p: registry)
    monkeypatch.setattr(registry_tools, "get_pause_state", lambda p: {})
    monkeypatch.setattr(registry_tools, "get_pause_since", lambda p: {})
    writer = JournalWriter(tmp_path)
    writer.append("engine/heartbeat", {})
    process = subprocess.Popen(
        [sys.executable, "-c", _LOOP_SCRIPT, str(tmp_path), "0.05"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
    )
    stop = None
    try:
        assert process.stdout.readline().strip() == "beat"
        assert registry_tools.pipeline_status(tmp_path)["engine_running"] is True
        stop = start_loop_down_watch(tmp_path, interval=0.05, poll=0.01)
        process.kill()
        process.wait(timeout=5)
        marker = tmp_path / ".spec-editor/loop_down.json"
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists()
        stop()
        record = get_projection(tmp_path, "task_records")["task_records"]["T-killed"][
            "attempts"
        ]["1"]
        assert record["outcome"] == "failed"
        assert record["stop_reason"] == "loop_down"
        status = registry_tools.pipeline_status(tmp_path)
        assert status["engine_running"] is False
        assert status["execution_loop_down"]["pid"] == process.pid
        events = list(
            JournalReader(tmp_path).iter_events(kinds=["loop/down", "run/aborted"])
        )
        assert [event.kind for event in events] == ["loop/down", "run/aborted"]
        assert not detect_loop_down(tmp_path, interval=0.05)
    finally:
        if stop is not None:
            stop()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        process.stdout.close()


# ── COM-941 AC-1: down only after 3 whole intervals, loop/up after a renewed beat ──

# Recent on purpose: kind-filtered reads hold only the journal's hot window (COM-1228).
_BEAT_1 = (datetime.now(UTC) - timedelta(hours=1)).replace(second=6, microsecond=0)
_BEAT_2 = _BEAT_1 + timedelta(seconds=60)


class _Clock:
    """Stamps events the sweep writes with the simulated check time."""

    def __init__(self):
        self.now = _BEAT_1


@pytest.fixture
def clock(monkeypatch):
    clk = _Clock()
    real = JournalWriter.append

    def append(self, kind, payload=None, **kw):
        if kw.get("ts") is None:
            kw["ts"] = clk.now.isoformat()
        return real(self, kind, payload, **kw)

    monkeypatch.setattr(JournalWriter, "append", append)
    return clk


def _kinds(project, *kinds):
    return list(JournalReader(project).iter_events(kinds=list(kinds)))


def _beat(project, pid, at):
    JournalWriter(project).append("loop/heartbeat", {"pid": pid}, ts=at.isoformat())


def test_62_second_gap_at_30_second_interval_is_not_down(tmp_path):
    _beat(tmp_path, 7, _BEAT_1)
    _beat(tmp_path, 7, _BEAT_1 + timedelta(seconds=62))
    # The newest beat resets the gap.
    assert not detect_loop_down(
        tmp_path, interval=30, now=_BEAT_1 + timedelta(seconds=64)
    )
    assert not _kinds(tmp_path, "loop/down")


def test_62_second_silence_of_a_live_pid_is_not_down(tmp_path):
    _beat(tmp_path, 7, _BEAT_1)
    # 62 s is two intervals at 30 s: a live pid is not declared down.
    assert not detect_loop_down(
        tmp_path, interval=30, now=_BEAT_1 + timedelta(seconds=62)
    )
    assert not _kinds(tmp_path, "loop/down", "run/aborted")


def test_loop_up_after_a_renewed_beat_and_status_reads_running(
    clock, tmp_path, monkeypatch
):
    registry = SimpleNamespace(config=SimpleNamespace(agents={}))
    monkeypatch.setattr(registry_tools.AgentRegistry, "load", lambda p: registry)
    monkeypatch.setattr(registry_tools, "get_pause_state", lambda p: {})
    monkeypatch.setattr(registry_tools, "get_pause_since", lambda p: {})
    JournalWriter(tmp_path).append("engine/heartbeat", {})
    _beat(tmp_path, 7, _BEAT_1)
    clock.now = _BEAT_1 + timedelta(seconds=90)
    assert detect_loop_down(tmp_path, interval=30, now=clock.now)
    assert registry_tools.pipeline_status(tmp_path)["engine_running"] is False
    renewed = _BEAT_1 + timedelta(seconds=100)
    clock.now = renewed + timedelta(seconds=2)
    _beat(tmp_path, 7, renewed)
    assert not detect_loop_down(
        tmp_path, interval=30, now=renewed + timedelta(seconds=2)
    )
    # A repeated sweep does not emit a second loop/up.
    assert not detect_loop_down(
        tmp_path, interval=30, now=renewed + timedelta(seconds=4)
    )
    assert len(_kinds(tmp_path, "loop/down")) == 1
    assert len(_kinds(tmp_path, "loop/up")) == 1
    assert not (tmp_path / ".spec-editor/loop_down.json").exists()
    assert registry_tools.pipeline_status(tmp_path)["execution_loop_down"] is None


def test_kind_filtered_reads_over_100000_events(tmp_path, monkeypatch):
    from src.journal import reader as reader_module
    from src.journal.models import JournalEvent

    start = _BEAT_1 - timedelta(hours=1)
    stored = [
        JournalEvent(
            seq=i + 1,
            ts=(start + timedelta(milliseconds=i)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
            + "Z",
            kind="tool/call",
            payload={},
        )
        for i in range(100_000)
    ]
    stored.append(
        JournalEvent(
            seq=100_001,
            ts=_BEAT_1.isoformat(),
            kind="loop/heartbeat",
            payload={"pid": 7},
        )
    )
    decoded = []
    reads = []
    real_read_events = reader_module.read_events

    def fake_read_events(project_path, **filters):
        if Path(project_path).resolve() != tmp_path.resolve():
            return real_read_events(project_path, **filters)
        reads.append(filters)
        kinds = set(filters["kinds"])
        rows = [e for e in stored if e.kind in kinds]
        decoded.append(len(rows))
        return rows

    monkeypatch.setattr(reader_module, "read_events", fake_read_events)
    monkeypatch.setattr(
        "src.journal.seq_cache.cached_events",
        lambda project, kinds: fake_read_events(project, kinds=kinds),
    )
    now = _BEAT_1 + timedelta(seconds=90)
    assert (
        detect_loop_down(tmp_path, interval=30, now=now, pid_alive=lambda pid: True)
        is True
    )
    assert reads
    assert all(r.get("kinds") for r in reads)
    # No read ever decoded the 100 000 unrelated events.
    assert max(decoded) <= 1


# ── Engine sweep end to end in an isolated project ──


def test_sweep_two_beats_live_pid_writes_nothing(tmp_path):
    project = tmp_path
    writer = JournalWriter(project)
    writer.append("loop/started", {"pid": 7}, ts=_BEAT_1.isoformat())
    writer.append("run/start", {"loop_pid": 7}, run_id="R1", ts=_BEAT_1.isoformat())
    _beat(project, 7, _BEAT_1)
    _beat(project, 7, _BEAT_2)
    check = _BEAT_2.replace(second=8)
    assert not detect_loop_down(
        project, interval=30, now=check, pid_alive=lambda pid: True
    )
    assert not _kinds(project, "loop/down", "run/aborted")


def test_sweep_after_kill9_writes_exactly_one_loop_down(clock, tmp_path):
    project = tmp_path
    JournalWriter(project).append("loop/started", {"pid": 4242}, ts=_BEAT_1.isoformat())
    _beat(project, 4242, _BEAT_1)
    _beat(project, 4242, _BEAT_2)
    JournalWriter(project).append(
        "run/start", {"loop_pid": 4242}, run_id="R1", ts=_BEAT_2.isoformat()
    )
    check = _BEAT_2.replace(second=8)
    clock.now = check
    # The process was killed with -9: it is gone, though the beat is only 2 s old.
    assert detect_loop_down(project, interval=30, now=check, pid_alive=lambda p: False)
    assert not detect_loop_down(
        project,
        interval=30,
        now=check + timedelta(seconds=30),
        pid_alive=lambda p: False,
    )
    assert len(_kinds(project, "loop/down")) == 1
    assert [e.run_id for e in _kinds(project, "run/aborted")] == ["R1"]


def test_sweep_90_seconds_after_last_beat_writes_exactly_one_loop_down(clock, tmp_path):
    project = tmp_path
    JournalWriter(project).append("loop/started", {"pid": 7}, ts=_BEAT_1.isoformat())
    _beat(project, 7, _BEAT_1)
    _beat(project, 7, _BEAT_2)
    check = _BEAT_2 + timedelta(seconds=90)
    clock.now = check
    # The pid still answers, yet three whole intervals passed without a beat.
    assert detect_loop_down(project, interval=30, now=check, pid_alive=lambda p: True)
    assert not detect_loop_down(
        project, interval=30, now=check + timedelta(seconds=1), pid_alive=lambda p: True
    )
    assert len(_kinds(project, "loop/down")) == 1
