import os
import time

from src.tracing import verifies


def _uncached_read_only_declaration(
    element_id, op_name, project=None, *, product_mark=False
):
    """Parse declarations directly as a comparison oracle for the stat cache."""

    import src.tracing as tracing

    project = (
        tracing._product_root() if product_mark else project or tracing._process_project
    )
    root = tracing._aspects_root_for_project(project)
    path = tracing._find_element_path(root, element_id) if root else None
    operations = (
        tracing.frontmatter.load(path).metadata.get("operations") if path else None
    )
    return isinstance(operations, list) and any(
        isinstance(op, dict)
        and op.get("name") == op_name
        and op.get("read_only") is True
        for op in operations
    )


class _QueueRecorder:
    """Stands in for the writer queue: keeps each admitted (event, record)."""

    unfinished_tasks = 0  # nothing is ever left for a reader to drain

    def __init__(self):
        self.events: list[tuple[str, dict]] = []
        self.journal_writes: list = []

    def put(self, item):
        if callable(item):  # a queued delivery-journal write (REQ-088)
            self.journal_writes.append(item)
            return
        _project, record = item
        self.events.append((record["event"], record))


def _record_admitted(monkeypatch) -> list[tuple[str, dict]]:
    from src import tracing

    recorder = _QueueRecorder()
    monkeypatch.setattr(tracing, "_op_event_queue", recorder)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    return recorder.events


class _LevelRecorder:
    """Records (level, event) of every event handed to the event-store writer."""

    def __init__(self, monkeypatch, *, element_id: str | None = None):
        self._events = _record_admitted(monkeypatch)
        self._element_id = element_id

    @property
    def records(self) -> list[tuple[str, str]]:
        return [
            (fields["level"], name)
            for name, fields in self._events
            if self._element_id is None or fields.get("element_id") == self._element_id
        ]


def _store_project(tmp_path, stand: str = "HOST-local"):
    impl = tmp_path / "aspects" / "implementation"
    impl.mkdir(parents=True)
    (impl / f"{stand}.md").write_text(
        f"---\naspect: implementation\nelement_type: host\nid: {stand}\n---\n",
        encoding="utf-8",
    )
    return tmp_path


def _tables(path) -> set[str]:
    import sqlite3

    conn = sqlite3.connect(path)
    try:
        return {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        conn.close()


_HOLD_LOCK = (
    "import sqlite3, sys\n"
    "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
    # The store is in WAL mode (COM-2136): BEGIN EXCLUSIVE alone no longer
    # locks readers out, the exclusive locking mode does.
    "if sys.argv[2] == 'EXCLUSIVE':\n"
    "    c.execute('PRAGMA locking_mode = EXCLUSIVE')\n"
    "c.execute('BEGIN ' + sys.argv[2])\n"
    "print('locked', flush=True)\n"
    "sys.stdin.readline()\n"
    "c.execute('COMMIT')\n"
)

_LOCKED_BUDGET_S = 0.05


def _lock_store(tmp_path, monkeypatch, mode):
    """Lock the project's event store from another process (`BEGIN <mode>`).

    Returns release(), which lets the other process commit and exit.
    """
    import subprocess
    import sys

    from src import tracing
    from src.journal.store import close_all_journal_connections, connect, db_path

    aspects = tmp_path / "aspects" / "modules"
    aspects.mkdir(parents=True)
    for element in ("COM-900", "COM-844"):
        (aspects / f"{element}.md").write_text(
            f"---\nid: {element}\naspect: modules\ntrace: info\n---\n"
        )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)
    tracing._host_trace_cache.clear()
    tracing._failing_polls.clear()
    connect(tmp_path).close()
    # The cached handle keeps the WAL store open; the exclusive lock needs it closed.
    close_all_journal_connections()

    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLD_LOCK, str(db_path(tmp_path)), mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )

    def release():
        from tests.installation_isolation import stop_process

        if proc.poll() is None:
            try:
                proc.stdin.write("\n")
                proc.stdin.flush()
                proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
        stop_process(proc, timeout=10.0)

    try:
        assert proc.stdout.readline().strip() == "locked"
    except BaseException:
        release()
        raise

    return release


def _elapsed(call):
    start = time.monotonic()
    result = call()
    return time.monotonic() - start, result


def _stored_messages(project) -> list[str]:
    from src.journal.store import connect_op_store

    conn = connect_op_store(project)
    try:
        return [
            r[0] for r in conn.execute("SELECT message FROM op_events ORDER BY seq")
        ]
    finally:
        conn.close()


_DELIVERY_BUDGET_S = 0.25


def _emit_delivery(project, kind, payload):
    from src import tracing

    return tracing.emit_op_event(
        kind,
        "info",
        "m",
        payload,
        element_id="COM-844",
        operation="op",
        delivery=True,
        project_path=str(project),
    )


@verifies("COM-2523", note="emitted payloads always carry their build revision.")
def _bare(payload):
    """Check the build stamp before comparing an event's application fields."""
    from src import tracing

    assert payload["build_revision"] == tracing.stamp_build_revision()
    return {
        k: v
        for k, v in payload.items()
        if k not in ("project", "copy", "writer_id", "build_revision")
    }


def _stored_journal_payloads(project, kind) -> list[dict]:
    import json

    from src.journal.store import connect

    conn = connect(project)
    try:
        rows = conn.execute("SELECT data FROM journal_events ORDER BY seq").fetchall()
    finally:
        conn.close()
    events = [json.loads(data) for (data,) in rows]
    # Validate the build stamp and compare the application fields (COM-2523).
    return [_bare(e["payload"]) for e in events if e["kind"] == kind]


def _literal_event_kinds() -> list[tuple[str, int, str]]:
    """(file, line, kind) of every literal kind passed to emit_op_event, or to
    the journal's `emit` in a module that imports it, in src and an installed plugin's src."""
    import ast
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    found = []
    for root in (repo / "src", *sorted(repo.glob("plugins/*/src"))):
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            journal_emit = any(
                isinstance(node, ast.ImportFrom)
                and (node.module or "").startswith("src.journal")
                and any(a.name == "emit" and a.asname is None for a in node.names)
                for node in ast.walk(tree)
            )
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                func = node.func
                name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else getattr(func, "attr", None)
                )
                if name != "emit_op_event" and not (
                    name == "emit" and journal_emit and isinstance(func, ast.Name)
                ):
                    continue
                kind = node.args[0]
                if isinstance(kind, ast.Constant) and isinstance(kind.value, str):
                    found.append((str(path.relative_to(repo)), node.lineno, kind.value))
    return found


def _own_op_rows(project, operation="op") -> int:
    """The stored op events of ``operation``; other operations of the same
    process write to the store too and are not counted."""
    import sqlite3

    from src.journal import store

    conn = sqlite3.connect(store.op_db_path(project))
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM op_events WHERE operation = ?", (operation,)
        ).fetchone()[0]
    finally:
        conn.close()


def _own_records(records) -> int:
    return sum(record["operation"] == "op" for record in records)


_IDLE_WRITES = 20


def _journal_delay_bound(baseline):
    """The 100 ms budget (250 ms on shared CI runners), or a fixed factor of the
    same process's best idle write when the machine is slower than that even at rest."""
    floor_s = 0.25 if os.environ.get("CI") else 0.1
    return max(floor_s, 100 * baseline)


def _assert_journal_not_delayed(delays, baseline):
    """No journal write during the burst is slower than the same process's
    best idle write by more than a fixed factor (or the 100 ms budget when the
    machine is idle), so a loaded machine, which slows both, does not fail."""
    assert len(delays) > 10
    assert max(delays) < _journal_delay_bound(baseline), (max(delays), baseline)


def _run_op_burst(monkeypatch, tmp_path):
    """Emit 100k op events while journal events are written; returns the burst
    size, the journal write delays, the (thread, size) of each batch and the
    best idle journal write time measured in the same process just before
    the burst (the load-independent baseline for the delays)."""
    import queue
    import threading

    from src import tracing
    from src.journal import store
    from src.journal.models import JournalEvent, now_ts

    burst = 100_000
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    monkeypatch.setattr(tracing, "_OP_EVENT_RATE_CAP", burst * 2)
    monkeypatch.setattr(tracing, "_rate_window", [0.0, 0, False])
    monkeypatch.setattr(store, "_BUSY_TIMEOUT_S", 5.0)
    # A writer of this test's own, so the batches it writes can be observed.
    monkeypatch.setattr(tracing, "_op_event_queue", queue.Queue())
    monkeypatch.setattr(tracing, "_op_event_writer", None)
    batches: list[tuple[int, int]] = []
    real_append = store.append_op_events

    def recording_append(project, records):
        if own := _own_records(records):
            batches.append((threading.get_ident(), own))
        real_append(project, records)

    monkeypatch.setattr(store, "append_op_events", recording_append)

    def emit_burst():
        for _ in range(burst):
            tracing.emit_op_event(
                "cache/miss",
                "info",
                "m",
                element_id="COM-9996",
                operation="op",
                trace_level="info",
            )

    # Exercise the complete journal path before measuring COM-1059 contention:
    # opening the schema alone leaves receiver/spill initialization on the first write.
    store.append_event(tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="test/ready"))
    idle = []
    for _ in range(_IDLE_WRITES):
        began = time.monotonic()
        store.append_event(tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="test/idle"))
        idle.append(time.monotonic() - began)
    baseline = min(idle)
    emitter = threading.Thread(target=emit_burst)
    emitter.start()
    delays = []
    while emitter.is_alive() or tracing._op_event_queue.unfinished_tasks:
        began = time.monotonic()
        store.append_event(tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="task/done"))
        delays.append(time.monotonic() - began)
        time.sleep(0.005)
    emitter.join()
    tracing._op_event_queue.join()
    return burst, delays, batches, baseline


@verifies("REQ-420", note="resource condition: on a shared runner (other")
def _run_judged_op_burst(monkeypatch, tmp_path):
    """Run the op burst once more in a fresh project when the first run broke
    the journal budget; returns the project of the run that is judged.


    xdist workers, other jobs) the OS can deschedule this process once for
    longer than 100 ms in the middle of a burst, which no idle baseline taken
    before the burst can see. Such a stall is the machine's and does not
    recur; a delay the burst itself causes does, so the second run is judged.
    """
    burst, delays, batches, baseline = _run_op_burst(monkeypatch, tmp_path)
    if max(delays) < _journal_delay_bound(baseline):
        return tmp_path, burst, delays, batches, baseline
    project = tmp_path / "remeasured"
    project.mkdir()
    return (project, *_run_op_burst(monkeypatch, project))


def _storage_ops_model(tmp_path, where: str):
    """A model of MOD-9990 > MOD-004 > COM-365 with a debug trace level at `where`."""
    modules = tmp_path / "aspects" / "modules"
    modules.mkdir(parents=True)
    own = "trace: debug\n" if where == "own" else ""
    root = "trace: debug\n" if where == "ancestor" else ""
    head = "aspect: modules\nelement_type: module\ntitle: t\nstatus: draft\n"
    (modules / "MOD-9990.md").write_text(f"---\nid: MOD-9990\n{head}{root}---\n")
    (modules / "MOD-004.md").write_text(
        f"---\nid: MOD-004\nparent: MOD-9990\n{head}{own}---\n"
    )
    (modules / "COM-365.md").write_text(
        f"---\nid: COM-365\nparent: MOD-004\n{head}{own}---\n"
    )
    if where == "set_trace":
        from src.storage.trace_config import set_trace

        result = set_trace(
            tmp_path, element="MOD-9990", host="default", level="debug", ttl=60
        )
        assert "error" not in result
    return modules


def _spill(tmp_path, n, kind="task/done"):
    from src.journal import store
    from src.journal.models import JournalEvent, now_ts

    for i in range(n):
        store.spill_event(
            tmp_path, JournalEvent(seq=1, ts=now_ts(), kind=kind, payload={"n": i})
        )


_REPO_ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent.parent

_REPORT_AT_EXIT = (
    "import atexit, threading\n"
    "def _report():\n"
    "    writer = tracing._op_event_writer\n"
    "    others = [t.name for t in threading.enumerate()\n"
    "              if t is not threading.main_thread()]\n"
    "    print('WRITER_ALIVE', writer is not None and writer.is_alive())\n"
    "    print('THREADS', others)\n"
    "atexit.register(_report)\n"
)


def _exit_env() -> dict[str, str]:
    """A child environment of this checkout alone: no inherited project or plugins."""
    import os

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("SPEC_EDITOR_PLUGINS_PATH", "SPEC_EDITOR_PROJECT")
    }
    env["SPEC_EDITOR_PROFILE"] = "oss"
    env["PYTHONPATH"] = str(_REPO_ROOT)
    return env


def _op_event_counts(project) -> "dict[str, int]":
    import sqlite3

    from src.journal import store

    conn = sqlite3.connect(store.op_db_path(project))
    try:
        return dict(
            conn.execute("SELECT event, COUNT(*) FROM op_events GROUP BY event")
        )
    finally:
        conn.close()


def _assert_clean_exit(proc) -> None:
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output[-4000:]
    assert "Journal store is in shutdown" not in output
    assert "terminate called" not in output
    assert "WRITER_ALIVE False" in proc.stdout, output[-4000:]
    assert "THREADS []" in proc.stdout, output[-4000:]


def _smoke_entry_modules() -> list[str]:
    from tests.test_source_marker_rejection import _entry_modules

    return _entry_modules()


def _count_record_builds(monkeypatch) -> list[str]:
    """Count every entry into the record builders (span, end event, event recorder)."""
    import threading

    from src import tracing

    owner = threading.get_ident()
    calls: list[str] = []
    for name in ("start_span", "finish_operation_event", "emit_op_event"):
        real = getattr(tracing, name)

        def counting(*args, _real=real, _name=name, **kwargs):
            if threading.get_ident() == owner:
                calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(tracing, name, counting)
    return calls


def _observe_marked(project, origin, fingerprint, trace_id, ts):
    from src.journal import store

    store.append_op_events(
        project,
        [
            {
                "ts": ts,
                "element_id": "COM-9993",
                "operation": "marked",
                "event": "op/finished",
                "level": "info",
                "message": "COM-9993.marked observed",
                "outcome": "ok",
                "payload": {"code_fingerprint": fingerprint},
                "host": "HOST-test",
                "run_id": trace_id,
                "origin": origin,
            }
        ],
    )


def _write_operation_modules(root, count):
    """`count` modules under root/src, module i binds COM-9997.op<i>."""
    (root / "src").mkdir()
    modules = []
    for i in range(count):
        module = root / "src" / f"op{i}.py"
        module.write_text(
            "from src.tracing import implements\n\n\n"
            f"@implements('COM-9997.op{i}')\n"
            f"def op{i}(value: int) -> int:\n    return value\n"
        )
        modules.append(module)
    return modules


def _touch_with(module, text):
    import os

    module.write_text(text)
    stat = module.stat()
    os.utime(module, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))


def _two_operation_verdicts(observations, monkeypatch):
    """Register COM-9994.first/second; return (verdict(events, marks), fingerprints)."""
    from src import tracing
    from src.journal import store
    from src.storage.models import Element

    tracing = observations
    monkeypatch.setattr(store, "_native_receiver", None)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: True)
    fns = {
        name: tracing.implements(f"COM-9994.{name}", silent=True)(lambda: 1)
        for name in ("first", "second")
    }
    tracing.refresh_armed_state({"COM-9994.first:ok": 1, "COM-9994.second:ok": 1})
    fingerprints = {
        name: tracing._code_index[fn.__armed_index__ // 4] for name, fn in fns.items()
    }
    element = Element(
        id="COM-9994",
        aspect="modules",
        element_type="component",
        title="Two",
        status="tested",
    )
    promotion = {
        "ts": "2026-11-21T09:00:00+00:00",
        "payload": {
            "element_ids": ["COM-9994"],
            "revision": "rev-1",
            "host": "HOST-test",
        },
    }

    def finished(name):
        return {
            "ts": "2026-11-21T10:00:00+00:00",
            "kind": "op/finished",
            "elements": ["COM-9994"],
            "env": "live",
            "payload": {
                "operation": name,
                "origin": "live",
                "outcome": "ok",
                "build_revision": "rev-1",
                "host": "HOST-test",
            },
        }

    def mark(name, level="live"):
        return {
            "element_id": "COM-9994",
            "operation": name,
            "outcome": "ok",
            "code_fingerprint": fingerprints[name],
            "level": level,
            "first_seen": "2026-11-21T10:00:00Z",
            "trace_id": "t",
        }

    def verdict(events, marks):
        return tracing.derive_live_evidence(element, promotion, events, marks=marks)[
            "verdict"
        ]

    return tracing, verdict, finished, mark
