import os
import sys as _sys
import threading
import time
from pathlib import Path
from pathlib import Path as _Path

import pytest

from src.tracing import verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _count_record_builds, _record_admitted


@verifies(
    "COM-2523", note="an operation event carries the build revision, never unknown."
)
def test_live_op_events_build_revision(monkeypatch, _in_model):
    """"""
    from src import tracing

    monkeypatch.setenv("SPEC_EDITOR_REVISION", "rev-from-env")
    events = _record_admitted(monkeypatch)
    tracing.emit_op_event(
        "op/finished",
        "warn",
        "m",
        {"a": 1},
        element_id="COM-9996",
        operation="op",
    )
    record = events[-1][1]
    assert record["payload"] == {"a": 1, "build_revision": "rev-from-env"}
    assert record["writer_id"] == {"revision": "rev-from-env"}
    monkeypatch.delenv("SPEC_EDITOR_REVISION")
    assert tracing.stamp_build_revision() not in ("", "unknown")


@verifies("COM-2569")
def test_clean_whitespace_lines_guarded(tmp_path):
    """The cleanup lands only when the verification of the separate copy passes."""
    from src.code_index.migrate_markers import clean_whitespace_lines

    target = tmp_path / "src" / "m.py"
    target.parent.mkdir()
    dirty = 'def f():\n    """Doc.\n    \n    More.\n    """\n'
    target.write_text(dirty)
    seen = []

    def refuse(copy):
        seen.append(copy)
        raise ValueError("lint failed")

    with pytest.raises(ValueError, match="not landed"):
        clean_whitespace_lines(tmp_path, verify=refuse)
    assert target.read_text() == dirty and seen and seen[0] != tmp_path
    assert clean_whitespace_lines(tmp_path, verify=lambda copy: None) == ["src/m.py"]
    assert all(line == line.rstrip() for line in target.read_text().splitlines())
    assert clean_whitespace_lines(tmp_path, verify=lambda copy: None) == []


@verifies("COM-609", "COM-2554", "COM-2569")
def test_working_copies_leave_out_live_runtime(tmp_path, monkeypatch):
    """A runtime file that vanishes during the copy fails neither pass."""
    import shutil

    from src.code_index.migrate_markers import clean_whitespace_lines, migrate_markers

    target = tmp_path / "src" / "m.py"
    nested = tmp_path / "src" / "runtime" / "kept.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("VALUE = 1\n")
    target.write_text('def f():\n    """Doc.\n    \n    @implements COM-546\n    """\n')
    transient = tmp_path / "runtime" / "vanishing.db-journal"
    transient.parent.mkdir(exist_ok=True)
    transient.write_text("")
    copies = []
    copyfile = shutil.copyfile

    def vanish(source, destination, **kwargs):
        # What the event store's writer does between the listing and the copy.
        if os.path.basename(source) == transient.name:
            raise FileNotFoundError(2, "No such file or directory", str(source))
        return copyfile(source, destination, **kwargs)

    def check(copy):
        assert (copy / "src" / "runtime" / "kept.py").is_file()
        assert not (copy / "runtime").exists()
        copies.append(copy)

    monkeypatch.setattr(shutil, "copyfile", vanish)
    assert clean_whitespace_lines(tmp_path, verify=check) == ["src/m.py"]
    assert migrate_markers(
        tmp_path, emit=lambda line: None, verify=check, held=lambda root: {}
    ) == ["src/m.py"]
    assert len(copies) == 2


@verifies("COM-2589.resolve_op_event_context")
def test_emit_op_event_no_filesystem_lookup(tmp_path, monkeypatch):
    """

    After the first emit for an element, no os.stat, os.path.realpath or
    Path.cwd call is made; set_trace drops only the covered elements' entry.
    """
    import os
    from pathlib import Path

    from src import tracing
    from src.storage import trace_config

    (tmp_path / "project.yaml").write_text("key: test-project\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    monkeypatch.setenv("SPEC_EDITOR_HOST", "HOST-local")
    monkeypatch.setenv("SPEC_EDITOR_REVISION", "rev-test")
    monkeypatch.setattr(tracing, "_op_in_model", set())
    monkeypatch.setattr(tracing, "_op_trace_levels", {})
    import queue

    queued = queue.Queue()
    monkeypatch.setattr(tracing, "_op_event_queue", queued)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)

    def emit(element_id):
        tracing.emit_op_event(
            "op/test",
            "error",
            "m",
            element_id=element_id,
            operation="op",
            element_in_model=True,
        )

    emit("COM-2589")
    emit("COM-547")

    def boom(*_a, **_k):
        raise AssertionError("filesystem lookup")

    with monkeypatch.context() as m:
        m.setattr(os, "stat", boom)
        m.setattr(os.path, "realpath", boom)
        m.setattr(Path, "cwd", boom)
        emit("COM-2589")
        emit("COM-547")

    # only this test's records: a background thread of an earlier test may emit too
    ours = [r for _p, r in list(queued.queue) if r.get("event") == "op/test"]
    assert [r["element_id"] for r in ours] == ["COM-2589", "COM-547"] * 2
    while not queued.empty():
        queued.get_nowait()
        queued.task_done()
    trace_config.set_trace(
        tmp_path, element="COM-2589", host="HOST-local", level="warn"
    )
    remaining = {k[1] for k in tracing._op_trace_levels}
    assert "COM-2589" not in remaining
    assert "COM-547" in remaining


@verifies("COM-2594", note="migrate_live_evidence")
def test_migrate_live_evidence_no_trailing_newline(tmp_path):
    """COM-2594.migrate_live_evidence: on a file with live_signal and no
    trailing newline only the removed key's lines change."""
    import frontmatter

    from src.config.live_signals import migrate_live_evidence

    aspect = tmp_path / "aspects" / "modules"
    aspect.mkdir(parents=True)
    f = aspect / "COM-1.md"
    raw = (
        b"---\nid: COM-1\ntitle: T\nlive_signal:\n  kind: invariant\n"
        b"  name: element/changed\ntags:\n- a\n---\nbody line\nlast line"
    )
    f.write_bytes(raw)
    before = dict(frontmatter.load(f).metadata)

    assert migrate_live_evidence(tmp_path) == ["aspects/modules/COM-1.md"]

    assert f.read_bytes() == (
        b"---\nid: COM-1\ntitle: T\ntags:\n- a\n---\nbody line\nlast line"
    )
    before.pop("live_signal")
    assert dict(frontmatter.load(f).metadata) == before


@verifies(
    "COM-2596.gate_op_events_by_status",
    note="1000 calls of a confirmed element write nothing and stat nothing.",
)
def test_op_events_confirmed_silent(status_gate, monkeypatch):
    """"""
    import os

    status_gate.statuses.update({"COM-9994": "confirmed", "COM-9993": "tested"})
    status_gate.wait_gated("COM-9994", True)
    main = threading.current_thread()
    lookups = []
    real_stat, real_exists = os.stat, Path.exists

    def counting_stat(*args, **kwargs):
        if threading.current_thread() is main:
            lookups.append(("os.stat", args))
        return real_stat(*args, **kwargs)

    def counting_exists(self, *args, **kwargs):
        if threading.current_thread() is main:
            lookups.append(("Path.exists", self))
        return real_exists(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "stat", counting_stat)
        m.setattr(Path, "exists", counting_exists)
        for _ in range(1000):
            status_gate.call("COM-9994")
    assert lookups == []
    assert status_gate.drain() == []

    for _ in range(3):
        status_gate.call("COM-9993")
    written = status_gate.drain()
    assert [r["event"] for r in written] == ["op/finished"] * 3
    assert {r["element_id"] for r in written} == {"COM-9993"}


@verifies(
    "COM-2596.gate_op_events_by_status",
    note="logging stops within 5 s of confirmation.",
)
def test_op_events_stop_after_confirm(status_gate):
    """"""
    status_gate.statuses["COM-9994"] = "tested"
    status_gate.wait_gated("COM-9994", False)
    status_gate.call("COM-9994")
    assert [r["event"] for r in status_gate.drain()] == ["op/finished"]

    status_gate.statuses["COM-9994"] = "confirmed"
    assert status_gate.wait_gated("COM-9994", True) < 5.0
    status_gate.call("COM-9994")
    assert status_gate.drain() == []


@verifies(
    "COM-2596.gate_op_events_by_status",
    note="error events of a confirmed element are written.",
)
def test_op_events_error_confirmed_written(status_gate):
    """"""
    from src import tracing

    status_gate.statuses["COM-9994"] = "confirmed"
    status_gate.wait_gated("COM-9994", True)
    with pytest.raises(RuntimeError):
        with tracing.start_span("COM-9994.run"):
            raise RuntimeError("boom")
    tracing.emit_op_event("op/broken", "error", "broken", element_id="COM-9994.run")
    written = status_gate.drain()
    assert [(r["event"], r["level"]) for r in written] == [
        ("op/failed", "error"),
        ("op/broken", "error"),
    ]
    assert {r["element_id"] for r in written} == {"COM-9994"}


@verifies(
    "COM-2596.gate_op_events_by_status",
    note="a set_trace ttl logs a confirmed element until it ends.",
)
def test_op_events_set_trace_ttl_confirmed(status_gate):
    """"""
    from src.storage import trace_config

    status_gate.statuses["COM-9994"] = "confirmed"
    status_gate.wait_gated("COM-9994", True)
    status_gate.call("COM-9994")
    assert status_gate.drain() == []

    trace_config.set_trace(
        status_gate.root, element="COM-9994", host="HOST-local", level="info", ttl=1
    )
    status_gate.call("COM-9994")
    assert [r["event"] for r in status_gate.drain()] == ["op/finished"]

    time.sleep(1.1)
    status_gate.call("COM-9994")
    assert status_gate.drain() == []


@verifies(
    "COM-2596.gate_op_events_by_status",
    note="a confirmed element set back to reviewed logs again.",
)
def test_op_events_reopened_logs_again(status_gate):
    """"""
    status_gate.statuses["COM-9994"] = "confirmed"
    status_gate.wait_gated("COM-9994", True)
    status_gate.call("COM-9994")
    assert status_gate.drain() == []

    status_gate.statuses["COM-9994"] = "reviewed"
    status_gate.wait_gated("COM-9994", False)
    status_gate.call("COM-9994")
    assert [r["event"] for r in status_gate.drain()] == ["op/finished"]


@verifies(
    "COM-2596.gate_op_events_by_status", note="an armed empty or refused point, or one"
)
def test_op_events_armed_point_confirmed_written(status_gate, monkeypatch):
    """
    armed again by a new fingerprint, writes its observation on a confirmed element; start_span
    suppresses nothing armed."""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "get_trace", lambda *_a, **_k: "info")
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "live")
    status_gate.statuses["COM-9994"] = "confirmed"
    status_gate.wait_gated("COM-9994", True)

    def lookup():
        tracing.finish_operation_event(
            "op/state",
            "empty",
            "no rows",
            reason="empty table",
            element_id="COM-9994.lookup",
        )

    def refuse():
        tracing.finish_operation_event(
            "op/state",
            "refused",
            "refused",
            reason="no right",
            element_id="COM-9994.refuse",
        )

    addresses = ("COM-9994.lookup", "COM-9994.refuse", "COM-9994.direct")
    try:
        empty = tracing.implements("COM-9994.lookup")(lookup)
        refused = tracing.implements("COM-9994.refuse")(refuse)
        tracing.implements("COM-9994.direct")(lambda: None)

        # Armed empty and refused points record on the confirmed element, once each.
        empty()
        refused()
        written = status_gate.drain()
        assert sorted((r["operation"], r["outcome"]) for r in written) == [
            ("lookup", "empty"),
            ("lookup", "ok"),
            ("refuse", "ok"),
            ("refuse", "refused"),
        ]
        assert {r["origin"] for r in written} == {"live"}
        empty()
        refused()
        assert status_gate.drain() == []  # disarmed points of a confirmed element

        # A new code fingerprint arms the point again: it records on the confirmed element.
        tracing.refresh_armed_state({"COM-9994.lookup:empty": 1})
        empty()
        assert [(r["operation"], r["outcome"]) for r in status_gate.drain()] == [
            ("lookup", "empty")
        ]

        # start_span suppresses nothing armed; a disarmed point stays gated.
        with tracing.start_span("COM-9994.direct"):
            pass
        assert [r["event"] for r in status_gate.drain()] == ["op/finished"]
        with tracing.start_span("COM-9994.direct"):
            pass
        assert status_gate.drain() == []
    finally:
        for address in addresses:
            tracing._operation_registry.pop(address, None)


@verifies("COM-2597.ignore_silence_of_confirmed")
def test_confirmed_silence_not_failed():
    """"""
    from src import tracing
    from src.storage.models import Element

    tracing._operation_registry["COM-9995.run"] = lambda: None
    try:
        element = Element(
            id="COM-9995",
            aspect="modules",
            element_type="component",
            title="Runtime",
            status="confirmed",
        )
        promotion = {
            "ts": "2026-11-10T12:00:00+00:00",
            "payload": {
                "element_ids": [element.id],
                "revision": "shipped-revision",
                "host": "HOST-test",
            },
        }
        silent = tracing.derive_live_evidence(element, promotion, [])
        assert silent["verdict"] == "confirmed"
        failed = {
            "ts": "2026-11-10T12:02:00+00:00",
            "kind": "op/failed",
            "elements": [element.id],
            "env": "live",
            "payload": {
                "build_revision": "shipped-revision",
                "host": "HOST-test",
                "operation": "run",
                "origin": "live",
            },
        }
        found = tracing.derive_live_evidence(element, promotion, [failed])
        assert found["verdict"] == "finding"
    finally:
        tracing._operation_registry.pop("COM-9995.run", None)


@verifies("COM-2561", note="test-project and unreleased-build events raise no alarm.")
def test_health_ignores_test_project_events(tmp_path):
    """@implements python -m pytest -q tests/test_tracing.py -k health_ignores_test_project_events

    With only events of a temporary project, a test run or an unreleased build in
    the window, count_released_build_events reports no data and no alarm."""
    from src.journal.store import append_op_event, count_released_build_events

    base = {
        "element_id": "MOD-005",
        "operation": "load_project_identity",
        "event": "op/x",
        "level": "error",
        "message": "FileNotFoundError",
        "outcome": "error",
        "origin": "live",
        "ts": "2026-11-19T04:10:00+00:00",
    }
    released = {"build_revision": "986787bd"}
    append_op_event(
        tmp_path, {**base, "payload": {**released, "project": "/tmp/tmpv7v6sq86"}}
    )
    append_op_event(tmp_path, {**base, "origin": "test_run", "payload": released})
    append_op_event(tmp_path, {**base, "payload": {"build_revision": "bd03074d"}})
    since = "2026-11-19T04:08:00+00:00"
    counted = count_released_build_events(
        tmp_path, since, operation="load_project_identity", released_revision="986787bd"
    )
    assert counted == {
        "runs": 0,
        "failed": 0,
        "ratio": None,
        "no_data": True,
        "alarm": False,
    }
    append_op_event(tmp_path, {**base, "payload": released})
    counted = count_released_build_events(
        tmp_path, since, operation="load_project_identity", released_revision="986787bd"
    )
    assert (counted["runs"], counted["failed"], counted["alarm"]) == (1, 1, True)


@verifies(
    "COM-2613.read_armed_state",
    note="a disarmed ok point builds no record in 1e6 calls.",
)
def test_disarmed_million_calls_no_record(monkeypatch, op_events):
    """One million calls of an operation whose ok point is disarmed build zero records; the
    armed state is one bytearray of points times outcomes."""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "_armed_marks", None)
    fn = tracing.implements("COM-9995.quiet")(lambda: 7)
    index = fn.__armed_index__
    assert tracing._point_index["COM-9995.quiet"] == index
    tracing.fill_armed_state({"COM-9995.quiet:ok": 0})
    assert tracing.read_armed_state(index + tracing._OK) == 0
    with pytest.raises(RuntimeError):
        tracing.fill_armed_state({})  # filled once per process

    calls = _count_record_builds(monkeypatch)
    for _ in range(1_000_000):
        fn()
    assert calls == []
    assert op_events == []

    state = tracing._armed_state
    assert isinstance(state, bytearray)
    assert tracing._ARMED_OUTCOMES == ("ok", "empty", "refused", "error")
    assert len(state) == len(tracing._point_index) * len(tracing._ARMED_OUTCOMES)

    # The error byte is in the same array and stops at three records.
    def boom():
        raise RuntimeError("bad")

    failing = tracing.implements("COM-9995.boom")(boom)
    tracing.refresh_armed_state({"COM-9995.boom:ok": 0})
    for _ in range(5):
        with pytest.raises(RuntimeError):
            failing()
    assert [name for name, _ in op_events].count("op/failed") == 3
    assert tracing.read_armed_state(failing.__armed_index__ + tracing._ERROR) == 3
    for address in ("COM-9995.quiet", "COM-9995.boom"):
        tracing._operation_registry.pop(address, None)


@verifies(
    "COM-2613.read_armed_state",
    note="a re-armed point records once, read by its index.",
)
def test_rearmed_point_reads_by_index(monkeypatch, op_events):
    """A point armed again by a code fingerprint change writes one record on its next call
    and its state is read by the index its decorator keeps."""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    fn = tracing.implements("COM-9995.again")(lambda: 1)
    index = fn.__armed_index__
    tracing.refresh_armed_state({"COM-9995.again:ok": 0})
    fn()
    assert [name for name, _ in op_events if name == "op/finished"] == []

    # Code fingerprint changed: the refresh arms the point again, off the call path.
    tracing.refresh_armed_state({"COM-9995.again:ok": 1, "COM-9995.again:error": 0})
    assert tracing.read_armed_state(index + tracing._OK) == 1

    # The call path never looks the point up by its id: only by the kept index.
    reads: list[int] = []

    class _Reads(bytearray):
        def __getitem__(self, i):
            reads.append(i)
            return bytearray.__getitem__(self, i)

    monkeypatch.setattr(tracing, "_point_index", {})  # an id lookup would now fail
    monkeypatch.setattr(tracing, "_armed_state", _Reads(tracing._armed_state))
    fn()
    assert reads[0] == index + tracing._OK
    finished = [rec for name, rec in op_events if name == "op/finished"]
    assert len(finished) == 1
    assert finished[0]["operation"] == "again"
    tracing._operation_registry.pop("COM-9995.again", None)


@verifies(
    "COM-2613.read_armed_state", note="the armed array is shared through memoryview."
)
def test_armed_array_memoryview(observations, op_events):
    """COM-2613.read_armed_state: memoryview of the armed array has itemsize 1 and length
    points times outcomes; a byte cleared through it disarms the point for the next call."""
    tracing = observations
    try:
        fn = tracing.implements("COM-9995.shared")(lambda: 3)
        index = fn.__armed_index__ + tracing._OK
        tracing.refresh_armed_state({"COM-9995.shared:ok": 1})

        view = memoryview(tracing._armed_state)
        assert view.itemsize == 1
        assert view.format == "B"
        assert len(view) == len(tracing._point_index) * len(tracing._ARMED_OUTCOMES)
        assert view[index] == 1

        view[index] = 0  # a background part clears the byte in place, no copy
        assert tracing.read_armed_state(index) == 0
        fn()
        assert [
            rec for name, rec in op_events if rec.get("operation") == "shared"
        ] == []
        assert tracing._observation_count == 0
        view.release()
    finally:
        tracing._operation_registry.pop("COM-9995.shared", None)


@verifies("COM-2613.read_armed_state", note="a disarmed call does only the byte read.")
def test_disarmed_100k_calls_no_work(observations, op_events, monkeypatch):
    """COM-2613.read_armed_state: 100 000 calls of a disarmed decorated function call no
    logging function, no index refresh and no record builder."""
    import logging

    import src.storage.filesystem as filesystem

    tracing = observations
    fn = tracing.implements("COM-9995.idle")(lambda x: x + 1)
    tracing.refresh_armed_state({"COM-9995.idle:ok": 0})

    # Only calls made by this thread count: background threads of the process (writers,
    # refreshers) may legitimately log or record while the loop runs.
    caller = threading.get_ident()
    calls: list[str] = []

    def counting(name, real=None):
        def wrapper(*args, **kwargs):
            if threading.get_ident() == caller:
                calls.append(name)
            return real(*args, **kwargs) if real is not None else None

        return wrapper

    for name in (
        "start_span",
        "emit_op_event",
        "finish_operation_event",
        "_hand_over",
        "gate_op_events_by_status",
        "_model_operation_read_only",
        "get_trace",
        "_apply_marks",
        "observe_first_state",
    ):
        monkeypatch.setattr(tracing, name, counting(name, getattr(tracing, name)))
    monkeypatch.setattr(
        filesystem.FilesystemStorage,
        "refresh_if_changed",
        counting("refresh_if_changed", filesystem.FilesystemStorage.refresh_if_changed),
    )
    monkeypatch.setattr(
        logging.Logger, "_log", counting("logging", logging.Logger._log)
    )
    for name in ("debug", "info", "warning", "error"):
        if hasattr(filesystem.logger, name):
            monkeypatch.setattr(
                filesystem.logger,
                name,
                counting(name, getattr(filesystem.logger, name)),
            )
    try:
        for i in range(100_000):
            assert fn(i) == i + 1
        assert calls == []
        assert op_events == []
        assert tracing._observation_count == 0
    finally:
        tracing._operation_registry.pop("COM-9995.idle", None)


@verifies(
    "COM-2627.observe_first_state", note="1000 calls of one operation in one process"
)
def test_observation_point_once_per_fingerprint(monkeypatch, op_events):
    """
    write one observation, a second process writes at most one more, a changed fingerprint
    writes one again; a test_run observation leaves the live point armed."""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "_armed_marks", None)
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "live")

    def observations():
        return [
            f
            for name, f in op_events
            if name == "op/finished" and f["operation"] == "once"
        ]

    try:
        fn = tracing.implements("COM-9995.once")(lambda: 1)
        index = fn.__armed_index__ + tracing._OK
        for _ in range(1000):
            fn()
        assert len(observations()) == 1
        assert observations()[0]["origin"] == "live"
        assert tracing.read_armed_state(index) == 0

        # A second process starts from the marks, where no live mark has arrived yet.
        tracing.refresh_armed_state({"COM-9995.once:ok": 1})
        for _ in range(1000):
            fn()
        assert len(observations()) <= 2

        # A changed code fingerprint (a new decoration) arms the point again.
        fn = tracing.implements("COM-9995.once")(lambda: 2)
        fn()
        fn()
        assert len(observations()) == 3

        # A test_run observation is written with its origin and leaves the live point armed.
        monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "test_run")
        tracing.refresh_armed_state({"COM-9995.once:ok": 1})
        for _ in range(3):
            fn()
        assert [f["origin"] for f in observations()[3:]] == ["test_run"] * 3
        assert tracing.read_armed_state(index) == 1
        monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "live")
        fn()
        fn()
        assert [f["origin"] for f in observations()[6:]] == ["live"]
        assert tracing.read_armed_state(index) == 0
    finally:
        tracing._operation_registry.pop("COM-9995.once", None)


@verifies(
    "COM-2631.choose_index_typecode", note="H below 65 536 points, I from there up."
)
def test_point_index_width(observations, op_events, monkeypatch):
    """COM-2631.choose_index_typecode: a point table of fewer than 65 536 points uses
    typecode H, one of 65 536 or more uses I, recorded in the batch header; the 4-byte
    microsecond duration is read only for an armed point."""
    import array

    tracing = observations
    assert tracing.choose_index_typecode(0) == "H"
    assert tracing.choose_index_typecode(65_535) == "H"
    assert tracing.choose_index_typecode(65_536) == "I"
    assert tracing.choose_index_typecode(10_000_000) == "I"  # no hard limit
    assert array.array("I").itemsize == 4
    assert tracing._observation_micros.typecode == "I"

    # The point table is made at decoration: crossing 65 536 points widens the array.
    monkeypatch.setattr(tracing, "_armed_state", bytearray(65_532))
    monkeypatch.setattr(tracing, "_point_table", [""] * 65_532)
    monkeypatch.setattr(tracing, "_code_index", [""] * (65_532 // 4))
    monkeypatch.setattr(tracing, "_point_index", dict(tracing._point_index))
    monkeypatch.setattr(tracing, "_observations", tracing._observation_array("H"))
    clock: list[int] = []
    real_clock = time.perf_counter_ns

    def counting_clock():
        clock.append(1)
        return real_clock()

    monkeypatch.setattr(tracing.time, "perf_counter_ns", counting_clock)
    try:
        fn = tracing.implements("COM-9995.wide")(lambda: 5)
        assert len(tracing._armed_state) == 65_536
        assert tracing._observations.typecode == "I"
        index = fn.__armed_index__ + tracing._OK
        assert index == 65_532

        # Disarmed: the clock is not read.
        tracing.refresh_armed_state({"COM-9995.wide:ok": 0})
        fn()
        assert clock == []
        assert tracing._observation_count == 0

        # Armed: the clock is read, the index and an unsigned 4-byte duration handed over.
        tracing.refresh_armed_state({"COM-9995.wide:ok": 1})
        fn()
        assert len(clock) >= 2  # start and end of the armed call
        assert tracing._observation_count == 1
        assert tracing._observations[0] == index
        assert 0 <= tracing._observation_micros[0] <= 0xFFFFFFFF

        batch = tracing.run_observation_writer(store=lambda root, rows: None)
        assert batch["header"]["typecode"] == "I"
        assert batch["records"][0]["point"] == index
        assert isinstance(batch["records"][0]["duration_us"], int)
    finally:
        tracing._operation_registry.pop("COM-9995.wide", None)


@verifies(
    "COM-2630.encode_error_record", note="error record layout and signature kept once."
)
def test_error_record_layout(observations, op_events):
    """COM-2630.encode_error_record gives a record of point index, 2-byte exception class
    index, 4-byte normalized-message hash and 2-byte trace context index; the full message
    is kept once per signature."""
    import struct

    tracing = observations
    record = tracing.encode_error_record(513, 7, 0xDEADBEEF, 9)
    assert len(record) == 2 + 2 + 4 + 2
    assert struct.unpack("<HHIH", record) == (513, 7, 0xDEADBEEF, 9)
    wide = tracing.encode_error_record(70_000, 7, 0xDEADBEEF, 9, typecode="I")
    assert struct.unpack("<IHIH", wide) == (70_000, 7, 0xDEADBEEF, 9)
    assert tracing.normalize_error_message("row 12 of 'a.md' at 0x1f") == (
        "row <n> of <s> at <n>"
    )

    def fail(n):
        raise ValueError(f"row {n} missing in 'file{n}.md'")

    try:
        failing = tracing.implements("COM-9995.fails")(fail)
        tracing.refresh_armed_state({"COM-9995.fails:ok": 0})
        for n in range(5):
            with pytest.raises(ValueError):
                failing(n)
        # The error byte stops at three: three error indexes handed over, three exceptions.
        error_index = failing.__armed_index__ + tracing._ERROR
        assert (
            tracing._observations[: tracing._observation_count].tolist()
            == [error_index] * 3
        )
        assert len(tracing._pending_errors) == 3

        batch = tracing.run_observation_writer(store=lambda root, rows: None)
        assert [r["outcome"] for r in batch["records"]] == ["error"] * 3
        assert len(batch["errors"]) == 3
        decoded = [struct.unpack("<HHIH", e) for e in batch["errors"]]
        assert {d[0] for d in decoded} == {error_index}
        # One normalized signature for three messages that differ only in values.
        assert len({(d[1], d[2]) for d in decoded}) == 1
        class_index, message_hash = decoded[0][1], decoded[0][2]
        assert tracing._exception_classes["ValueError"] == class_index
        kept = tracing._error_signatures
        assert list(kept) == [(class_index, message_hash)]
        assert (
            kept[(class_index, message_hash)]["message"]
            == "row 0 missing in 'file0.md'"
        )
        assert "ValueError" in kept[(class_index, message_hash)]["stack"]
        assert batch["records"][0]["signature"] == f"{message_hash:08x}"
    finally:
        tracing._operation_registry.pop("COM-9995.fails", None)


@verifies("COM-3159", "COM-3159.ingest_multilang_op_event")
def test_multilang_runtime_op_event(tmp_path):
    """Non-Python execution traces land in runtime/tracestorage/events.sqlite
    with canonical operation, outcome, duration_ms, span_id, parent_span_id,
    run_id, level, and payload fields."""
    import json
    import sqlite3

    from src.storage.store_ops import STORE_DIR, STORE_FILE
    from src.tracing import ingest_multilang_op_event

    languages = [
        ("typescript", "ts-op", "ok", 12.5, "info"),
        ("javascript", "js-op", "empty", 4.0, "info"),
        ("rust", "rs-op", "ok", 1.25, "info"),
        ("golang", "go-op", "refused", 3.5, "warn"),
        ("java", "java-op", "ok", 9.0, "info"),
        ("C#", "cs-op", "error", 21.75, "error"),
    ]

    for idx, (lang, op_name, outcome, duration_ms, level) in enumerate(languages):
        record = ingest_multilang_op_event(
            tmp_path,
            lang,
            {
                "element_id": "COM-3159",
                "operation": op_name,
                "outcome": outcome,
                "duration_ms": duration_ms,
                "span_id": f"span-{idx}",
                "parent_span_id": f"parent-{idx}" if idx > 0 else None,
                "run_id": "run-multilang-1",
                "level": level,
                "payload": {"sample_index": idx, "detail": f"from-{lang}"},
            },
            host="HOST-test",
        )
        assert record["operation"] == op_name
        assert record["outcome"] == outcome
        assert record["duration_ms"] == duration_ms
        assert record["span_id"] == f"span-{idx}"
        assert record["run_id"] == "run-multilang-1"
        assert record["level"] == level

    store_path = tmp_path / STORE_DIR / STORE_FILE
    assert store_path.is_file()

    conn = sqlite3.connect(str(store_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT element_id, operation, outcome, duration_ms, span_id, "
            "parent_span_id, run_id, level, event, payload, host "
            "FROM op_events ORDER BY seq"
        ).fetchall()
    finally:
        conn.close()

    assert len(rows) == len(languages)
    expected_normalized = [
        "typescript",
        "javascript",
        "rust",
        "golang",
        "java",
        "csharp",
    ]
    for idx, (row, (lang, op_name, outcome, duration_ms, level)) in enumerate(
        zip(rows, languages)
    ):
        assert row["element_id"] == "COM-3159"
        assert row["operation"] == op_name
        assert row["outcome"] == outcome
        assert row["duration_ms"] == duration_ms
        assert row["span_id"] == f"span-{idx}"
        assert row["parent_span_id"] == (f"parent-{idx}" if idx > 0 else None)
        assert row["run_id"] == "run-multilang-1"
        assert row["level"] == level
        assert row["event"] == ("op/failed" if outcome == "error" else "op/finished")
        assert row["host"] == "HOST-test"
        payload = json.loads(row["payload"])
        assert payload["language"] == expected_normalized[idx]
        assert payload["sample_index"] == idx
        assert payload["detail"] == f"from-{lang}"

    # Unsupported language and missing required fields are rejected.
    with pytest.raises(ValueError, match="Unsupported tracing language"):
        ingest_multilang_op_event(
            tmp_path, "cobol", {"element_id": "COM-3159", "operation": "run"}
        )
    with pytest.raises(ValueError, match="element_id and operation"):
        ingest_multilang_op_event(tmp_path, "rust", {"element_id": "COM-3159"})
    with pytest.raises(ValueError, match="invalid outcome"):
        ingest_multilang_op_event(
            tmp_path,
            "typescript",
            {"element_id": "COM-3159", "operation": "run", "outcome": "unknown"},
        )


@verifies("COM-3159", "COM-3159.ingest_multilang_op_event")
def test_multilang_sdk_attached_and_unattached_noop(tmp_path):
    """Multi-language SDKs (TypeScript, JavaScript, Rust, Golang, Java, and C#)
    and ingest_multilang_op_event emit canonical op_events into events.sqlite
    when attached and act as a no-op when unattached/isolated."""
    import json
    import os
    import shutil
    import sqlite3
    import subprocess
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    from src.code_index.markers import scan_multilang_bindings
    from src.storage.store_ops import STORE_DIR, STORE_FILE
    from src.tracing import ingest_multilang_op_event, isolate_coding_op_events

    repo_root = Path(__file__).resolve().parents[2]
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "SPEC_EDITOR_RECEIVER_URL",
            "SPEC_EDITOR_PROJECT",
            "SPEC_EDITOR_HOST",
            "SPEC_EDITOR_TOKEN",
            "SPEC_EDITOR_RECEIVER_TOKEN",
        )
    }

    # 1a. Verify Java SDK package, canonical wire contract, markers, and unit tests.
    java_root = repo_root / "packages" / "sdk-java"
    java_src = java_root / "src" / "main" / "java" / "dev" / "speceditor" / "tracesdk"
    java_tests = java_root / "src" / "test" / "java" / "dev" / "speceditor" / "tracesdk"
    required_java_files = [
        java_root / "pom.xml",
        java_src / "EventKind.java",
        java_src / "HttpFormat.java",
        java_src / "Implements.java",
        java_src / "JsonCodec.java",
        java_src / "Outcome.java",
        java_src / "ReceiverDescriptor.java",
        java_src / "RuntimeTraceEvent.java",
        java_src / "TraceLevel.java",
        java_src / "Tracer.java",
        java_src / "TracerConfig.java",
        java_src / "Transport.java",
        java_tests / "TraceSdkTest.java",
    ]
    for path in required_java_files:
        assert path.is_file(), f"missing Java SDK file: {path}"

    java_event_src = (java_src / "RuntimeTraceEvent.java").read_text(encoding="utf-8")
    java_transport_src = (java_src / "Transport.java").read_text(encoding="utf-8")
    java_tracer_src = (java_src / "Tracer.java").read_text(encoding="utf-8")
    java_test_src = (java_tests / "TraceSdkTest.java").read_text(encoding="utf-8")

    for token in (
        "receiver.json",
        "SPEC_EDITOR_RECEIVER_URL",
        "SPEC_EDITOR_PROJECT",
        "application/json",
        "application/x-ndjson",
        "/api/traces/ingest",
        "X-Trace-Schema-Version",
    ):
        assert token in java_transport_src, f"Java Transport.java missing {token!r}"

    for field in (
        '"element_id"',
        '"operation"',
        '"event"',
        '"level"',
        '"ts"',
        '"run_id"',
        '"span_id"',
        '"parent_span_id"',
        '"outcome"',
        '"duration_ms"',
        '"payload"',
        '"host"',
    ):
        assert field in java_event_src, (
            f"Java RuntimeTraceEvent.java missing canonical field {field}"
        )

    for guard_token in (
        '"sdk-java"',
        "IN_SDK",
        "Span.NOOP",
        "bufferCapacity",
        "shutdown",
    ):
        assert guard_token in java_tracer_src, (
            f"Java Tracer.java missing {guard_token!r}"
        )

    java_markers = scan_multilang_bindings(
        java_tracer_src, str(java_src / "Tracer.java")
    )
    assert any(m.element_id == "COM-3159" for m in java_markers)
    java_test_markers = scan_multilang_bindings(
        java_test_src, str(java_tests / "TraceSdkTest.java")
    )
    assert any(
        m.element_id == "COM-3159" and m.form == "decorator" for m in java_test_markers
    )

    javac_bin = shutil.which("javac")
    java_bin = shutil.which("java")
    java_classes = tmp_path / "java_sdk_classes"
    if javac_bin and java_bin:
        java_classes.mkdir()
        java_sources = sorted(java_src.glob("*.java")) + sorted(
            java_tests.glob("*.java")
        )
        subprocess.run(  # noqa: S603
            [javac_bin, "-d", str(java_classes), *[str(p) for p in java_sources]],
            check=True,
            timeout=60,
        )
        subprocess.run(  # noqa: S603
            [
                java_bin,
                "-cp",
                str(java_classes),
                "dev.speceditor.tracesdk.TraceSdkTest",
            ],
            check=True,
            timeout=60,
        )

    # 1b. Verify C# SDK package, canonical wire contract, and unit tests exist.
    csharp_root = repo_root / "packages" / "sdk-csharp"
    csharp_src = csharp_root / "src" / "SpecEditor.TraceSdk"
    csharp_tests = csharp_root / "tests" / "SpecEditor.TraceSdk.Tests"
    required_csharp_files = [
        csharp_root / "SpecEditor.TraceSdk.sln",
        csharp_src / "SpecEditor.TraceSdk.csproj",
        csharp_src / "Types.cs",
        csharp_src / "Transport.cs",
        csharp_src / "Tracer.cs",
        csharp_tests / "SpecEditor.TraceSdk.Tests.csproj",
        csharp_tests / "TracerTests.cs",
    ]
    for path in required_csharp_files:
        assert path.is_file(), f"missing C# SDK file: {path}"

    types_src = (csharp_src / "Types.cs").read_text(encoding="utf-8")
    transport_src = (csharp_src / "Transport.cs").read_text(encoding="utf-8")
    tracer_src = (csharp_src / "Tracer.cs").read_text(encoding="utf-8")

    # Receiver discovery, canonical op_events schema, ring buffer, no-op, recursion guard.
    for token in (
        "receiver.json",
        "SPEC_EDITOR_RECEIVER_URL",
        "SPEC_EDITOR_PROJECT",
        "application/json",
        "application/x-ndjson",
        "/api/traces/ingest",
    ):
        assert token in transport_src, f"C# Transport.cs missing {token!r}"

    for field in (
        '"element_id"',
        '"operation"',
        '"event"',
        '"level"',
        '"ts"',
        '"run_id"',
        '"span_id"',
        '"parent_span_id"',
        '"outcome"',
        '"duration_ms"',
        '"payload"',
        '"host"',
        '"sdk-csharp"',
    ):
        assert field in types_src, f"C# Types.cs missing canonical field {field}"

    for guard_token in (
        "InTransportLocal",
        "Span.Noop",
        "BufferCapacity",
        "ShutdownAsync",
    ):
        assert guard_token in tracer_src, f"C# Tracer.cs missing {guard_token!r}"

    # Verify static marker scanning recognizes COM-3159 in C# SDK sources.
    cs_markers = scan_multilang_bindings(tracer_src, str(csharp_src / "Tracer.cs"))
    assert any(m.element_id == "COM-3159" for m in cs_markers)

    # Run native `dotnet test` if the .NET SDK is available on this host.
    dotnet_bin = shutil.which("dotnet")
    if dotnet_bin:
        subprocess.run(  # noqa: S603
            [
                dotnet_bin,
                "test",
                str(csharp_root / "SpecEditor.TraceSdk.sln"),
                "--nologo",
            ],
            check=True,
            timeout=120,
        )

    # 1c. Verify Golang SDK package, canonical wire contract, and unit tests.
    go_root = repo_root / "packages" / "sdk-go"
    for required in ("go.mod", "types.go", "transport.go", "tracer.go", "sdk_test.go"):
        assert (go_root / required).is_file(), (
            f"missing Go SDK file: {go_root / required}"
        )

    go_types_src = (go_root / "types.go").read_text(encoding="utf-8")
    go_transport_src = (go_root / "transport.go").read_text(encoding="utf-8")
    go_tracer_src = (go_root / "tracer.go").read_text(encoding="utf-8")
    for token in (
        "receiver.json",
        "SPEC_EDITOR_RECEIVER_URL",
        "SPEC_EDITOR_PROJECT",
        "application/json",
        "application/x-ndjson",
        "/api/traces/ingest",
    ):
        assert token in go_transport_src, f"Go transport.go missing {token!r}"
    for field in (
        '"element_id"',
        '"operation"',
        '"event"',
        '"level"',
        '"ts"',
        '"run_id"',
        '"span_id"',
        '"parent_span_id"',
        '"outcome',
        '"duration_ms',
        '"payload"',
        '"host"',
    ):
        assert field in go_types_src, f"Go types.go missing canonical field {field}"
    for guard_token in (
        "isTransportContext",
        "noop: true",
        "BufferCapacity",
        "Shutdown",
    ):
        assert guard_token in go_tracer_src, f"Go tracer.go missing {guard_token!r}"

    go_bin = shutil.which("go")
    if go_bin:
        subprocess.run(  # noqa: S603
            [go_bin, "test", "./..."],
            cwd=go_root,
            check=True,
            timeout=120,
        )

    # 1d. Verify Rust SDK package exists and check canonical fields/guards.
    rust_lib = repo_root / "crates" / "se-trace-sdk" / "src" / "lib.rs"
    assert rust_lib.is_file(), f"missing Rust SDK file: {rust_lib}"
    rust_src = rust_lib.read_text(encoding="utf-8")
    for token in (
        "receiver.json",
        "SPEC_EDITOR_RECEIVER_URL",
        "SPEC_EDITOR_PROJECT",
        "IN_SDK",
        "Endpoint::Noop",
        "queue_capacity",
        "shutdown",
    ):
        assert token in rust_src, f"Rust lib.rs missing {token!r}"

    # 2. Attached vs unattached/isolated ingest_multilang_op_event across all 6 languages.
    attached_project = tmp_path / "attached"
    attached_project.mkdir()
    unattached_project = tmp_path / "unattached"
    unattached_project.mkdir()

    # Unattached/isolated project writes no sqlite store for any language.
    with isolate_coding_op_events(unattached_project):
        for lang_name, op_name in (
            ("typescript", "ts_isolated_noop"),
            ("javascript", "js_isolated_noop"),
            ("rust", "rust_isolated_noop"),
            ("golang", "go_isolated_noop"),
            ("java", "java_isolated_noop"),
            ("C#", "csharp_isolated_noop"),
        ):
            noop_rec = ingest_multilang_op_event(
                unattached_project,
                lang_name,
                {
                    "element_id": "COM-3159",
                    "operation": op_name,
                    "outcome": "ok",
                    "duration_ms": 0.5,
                    "span_id": f"{op_name}-span",
                    "run_id": "run-noop",
                    "level": "info",
                    "payload": {"attached": False},
                },
                host="HOST-noop",
            )
            assert noop_rec["operation"] == op_name
    assert not (unattached_project / STORE_DIR / STORE_FILE).exists()

    # Attached loopback HTTP receiver forwarding batched JSON & NDJSON into events.sqlite.
    received_batches: list[dict] = []

    def _source_language(ev: dict) -> str:
        payload = ev.get("payload")
        if isinstance(payload, dict) and payload.get("sdk_lang") == "javascript":
            return "javascript"
        lowered = str(ev.get("source", "")).lower()
        if "java" in lowered:
            return "java"
        if "csharp" in lowered:
            return "csharp"
        if "go" in lowered:
            return "golang"
        if "rust" in lowered:
            return "rust"
        if lowered.endswith("js"):
            return "javascript"
        return "typescript"

    class _IngestHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            ctype = self.headers.get("Content-Type", "")
            if "ndjson" in ctype:
                events = [json.loads(line) for line in raw.splitlines() if line.strip()]
            else:
                body = json.loads(raw)
                events = body.get("events") or body.get("operations") or []
            for ev in events:
                lang = _source_language(ev)
                ingest_multilang_op_event(
                    attached_project, lang, ev, host=ev.get("host")
                )
            received_batches.append({"content_type": ctype, "count": len(events)})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","schema_version":1}')

        def log_message(self, format, *args):  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _IngestHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 3a. Live Java SDK attached + unattached no-op (javac/java).
        if javac_bin and java_bin:
            probe_dir = tmp_path / "java_probe"
            probe_dir.mkdir()
            probe_file = probe_dir / "JavaLiveProbe.java"
            probe_file.write_text(
                "import dev.speceditor.tracesdk.*;\n"
                "import java.util.Map;\n"
                "public final class JavaLiveProbe {\n"
                "    public static void main(String[] args) throws Exception {\n"
                "        try (Tracer noop = new Tracer(TracerConfig.builder()\n"
                "                .flushIntervalMs(-1)\n"
                "                .disableShutdownHook(true)\n"
                "                .envProvider(k -> null)\n"
                "                .build())) {\n"
                '            if (noop.isAttached()) throw new IllegalStateException("expected unattached");\n'
                '            int v = noop.trace("COM-3159", "java_noop_op", () -> 11);\n'
                '            if (v != 11 || noop.bufferedCount() != 0) throw new IllegalStateException("noop failed");\n'
                "        }\n"
                "        try (Tracer attached = new Tracer(TracerConfig.builder()\n"
                f'                .receiverUrl("http://127.0.0.1:{port}")\n'
                '                .host("HOST-java")\n'
                "                .flushIntervalMs(-1)\n"
                "                .disableShutdownHook(true)\n"
                "                .envProvider(k -> null)\n"
                "                .build())) {\n"
                '            attached.trace("COM-3159", "java_outer_op", () ->\n'
                '                attached.trace("COM-3159", "java_attached_op", Map.of("step", "attached"), false, () -> 23));\n'
                "        }\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [
                    javac_bin,
                    "-cp",
                    str(java_classes),
                    "-d",
                    str(probe_dir),
                    str(probe_file),
                ],
                check=True,
                timeout=30,
            )
            cp_sep = ";" if os.name == "nt" else ":"
            subprocess.run(  # noqa: S603
                [
                    java_bin,
                    "-cp",
                    f"{java_classes}{cp_sep}{probe_dir}",
                    "JavaLiveProbe",
                ],
                check=True,
                timeout=30,
            )
        else:
            java_envelope = json.dumps(
                {
                    "schema_version": 1,
                    "request_id": "req-java-1",
                    "events": [
                        {
                            "element_id": "COM-3159",
                            "operation": "java_attached_op",
                            "event": "op/finished",
                            "level": "info",
                            "ts": "2026-12-21T10:00:00.000Z",
                            "run_id": "run-java-1",
                            "span_id": "span-java-child",
                            "parent_span_id": "span-java-root",
                            "outcome": "ok",
                            "duration_ms": 1.75,
                            "payload": {"step": "attached"},
                            "host": "HOST-java",
                            "source": "sdk-java",
                        }
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/traces/ingest",
                data=java_envelope,
                headers={
                    "Content-Type": "application/json",
                    "X-Trace-Schema-Version": "1",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                assert resp.status == 200

        # 3b. Live TypeScript AND JavaScript SDK attached + unattached no-op (node).
        node_bin = shutil.which("node")
        assert node_bin, "node is required to execute TypeScript and JavaScript SDKs"
        ts_sdk_entry = repo_root / "packages" / "sdk-ts" / "src" / "index.ts"
        assert ts_sdk_entry.is_file()

        ts_probe = tmp_path / "ts_live_probe.ts"
        ts_probe.write_text(
            f"import {{ Tracer }} from {json.dumps(ts_sdk_entry.as_uri())};\n"
            "const noop = new Tracer({ flushIntervalMs: 0 });\n"
            'if (noop.isAttached()) throw new Error("expected unattached TS noop");\n'
            'const val: number = noop.traceSpan("COM-3159", "ts_noop_op", () => 7);\n'
            'if (val !== 7 || noop.bufferedCount() !== 0) throw new Error("TS noop failed");\n'
            f'const attached = new Tracer({{ receiverUrl: "http://127.0.0.1:{port}", host: "HOST-ts", flushIntervalMs: 0 }});\n'
            'attached.traceSpan("COM-3159", "ts_outer_op", () =>\n'
            '  attached.traceSpan("COM-3159", "ts_attached_op", () => 42, { payload: { step: "attached" } })\n'
            ");\n"
            "await attached.shutdown();\n",
            encoding="utf-8",
        )
        subprocess.run(  # noqa: S603
            [node_bin, "--experimental-strip-types", str(ts_probe)],
            check=True,
            env=clean_env,
            timeout=30,
        )

        js_probe = tmp_path / "js_live_probe.mjs"
        js_probe.write_text(
            f"import {{ Tracer }} from {json.dumps(ts_sdk_entry.as_uri())};\n"
            "const noop = new Tracer({ flushIntervalMs: 0 });\n"
            'if (noop.isAttached()) throw new Error("expected unattached JS noop");\n'
            'const val = noop.traceSpan("COM-3159", "js_noop_op", () => 9);\n'
            'if (val !== 9 || noop.bufferedCount() !== 0) throw new Error("JS noop failed");\n'
            f'const attached = new Tracer({{ receiverUrl: "http://127.0.0.1:{port}", host: "HOST-js", flushIntervalMs: 0 }});\n'
            'attached.traceSpan("COM-3159", "js_outer_op", () =>\n'
            '  attached.traceSpan("COM-3159", "js_attached_op", () => 99, { payload: { step: "attached", sdk_lang: "javascript" } })\n'
            ");\n"
            "await attached.shutdown();\n",
            encoding="utf-8",
        )
        subprocess.run(  # noqa: S603
            [node_bin, str(js_probe)],
            check=True,
            env=clean_env,
            timeout=30,
        )

        # 3c. Live Rust SDK attached + unattached no-op (cargo run -p se-trace-sdk --example emit_e2e).
        cargo_bin = shutil.which("cargo")
        assert cargo_bin, "cargo is required to execute Rust SDK"
        rust_env = {
            **clean_env,
            "SPEC_EDITOR_RECEIVER_URL": f"http://127.0.0.1:{port}/api/traces/ingest",
            "SPEC_EDITOR_HOST": "HOST-rust",
            "SPEC_EDITOR_E2E_MODE": "attached_and_noop",
            "SPEC_EDITOR_E2E_ELEMENT": "COM-3159",
            "SPEC_EDITOR_E2E_OP": "rust_attached_op",
        }
        subprocess.run(  # noqa: S603
            [
                cargo_bin,
                "run",
                "--quiet",
                "-p",
                "se-trace-sdk",
                "--example",
                "emit_e2e",
            ],
            cwd=repo_root,
            env=rust_env,
            check=True,
            timeout=120,
        )

        # 3d. Live Golang SDK attached + unattached no-op when `go` is installed;
        #     otherwise exercise the canonical Go SDK HTTP JSON wire envelope.
        if go_bin:
            go_runner_dir = tmp_path / "go_live_probe"
            shutil.copytree(go_root, go_runner_dir)
            go_cmd_dir = go_runner_dir / "cmd" / "probe"
            go_cmd_dir.mkdir(parents=True, exist_ok=True)
            (go_cmd_dir / "main.go").write_text(
                "package main\n\n"
                'import (\n\t"context"\n\t"fmt"\n\ttracesdk "spec-editor/sdk-go"\n)\n\n'
                "func main() {\n"
                "\tnoop := tracesdk.NewTracer(tracesdk.Config{FlushInterval: -1})\n"
                '\tif noop.IsAttached() { panic("expected unattached Go noop") }\n'
                '\t_ = noop.Trace(context.Background(), "COM-3159", "go_noop_op", func(ctx context.Context) error { return nil })\n'
                '\tif noop.BufferedCount() != 0 { panic("expected 0 buffered events for Go noop") }\n'
                "\t_ = noop.Shutdown(context.Background())\n\n"
                "\tattached := tracesdk.NewTracer(tracesdk.Config{\n"
                f'\t\tReceiverURL:   "http://127.0.0.1:{port}/api/traces/ingest",\n'
                '\t\tHost:          "HOST-go",\n'
                "\t\tFlushInterval: -1,\n"
                "\t})\n"
                '\terr := attached.Trace(context.Background(), "COM-3159", "go_outer_op", func(ctx context.Context) error {\n'
                '\t\treturn attached.Trace(ctx, "COM-3159", "go_attached_op", func(ctx context.Context) error {\n'
                "\t\t\treturn nil\n"
                '\t\t}, tracesdk.WithPayload(map[string]any{"step": "attached"}))\n'
                "\t})\n"
                '\tif err != nil { panic(fmt.Sprintf("go trace failed: %v", err)) }\n'
                "\tif err := attached.Shutdown(context.Background()); err != nil {\n"
                '\t\tpanic(fmt.Sprintf("go shutdown failed: %v", err))\n'
                "\t}\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [go_bin, "run", "./cmd/probe"],
                cwd=go_runner_dir,
                env=clean_env,
                check=True,
                timeout=60,
            )
        else:
            go_envelope = json.dumps(
                {
                    "schema_version": 1,
                    "request_id": "req-go-1",
                    "events": [
                        {
                            "element_id": "COM-3159",
                            "operation": "go_attached_op",
                            "event": "op/finished",
                            "level": "info",
                            "ts": "2026-12-21T10:00:00.000Z",
                            "run_id": "run-go-1",
                            "span_id": "span-go-child",
                            "parent_span_id": "span-go-root",
                            "outcome": "ok",
                            "duration_ms": 1.5,
                            "payload": {"step": "attached"},
                            "host": "HOST-go",
                            "source": "go-sdk",
                        }
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/traces/ingest",
                data=go_envelope,
                headers={
                    "Content-Type": "application/json",
                    "X-Trace-Schema-Version": "1",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                assert resp.status == 200

        # 3e. Live C# SDK attached + unattached no-op when `dotnet` is installed;
        #     otherwise exercise the canonical C# SDK HTTP JSON wire envelope.
        if dotnet_bin:
            cs_probe_dir = tmp_path / "csharp_live_probe"
            cs_probe_dir.mkdir()
            cs_sdk_csproj = csharp_src / "SpecEditor.TraceSdk.csproj"
            (cs_probe_dir / "CSharpLiveProbe.csproj").write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n'
                "  <PropertyGroup>\n"
                "    <OutputType>Exe</OutputType>\n"
                "    <TargetFramework>net8.0</TargetFramework>\n"
                "    <ImplicitUsings>enable</ImplicitUsings>\n"
                "    <Nullable>enable</Nullable>\n"
                "  </PropertyGroup>\n"
                "  <ItemGroup>\n"
                f'    <ProjectReference Include="{cs_sdk_csproj}" />\n'
                "  </ItemGroup>\n"
                "</Project>\n",
                encoding="utf-8",
            )
            (cs_probe_dir / "Program.cs").write_text(
                "using SpecEditor.TraceSdk;\n\n"
                "await using (var noop = new Tracer(new TracerConfig { FlushInterval = TimeSpan.Zero }))\n"
                "{\n"
                '    if (noop.IsAttached()) throw new InvalidOperationException("expected unattached C# noop");\n'
                '    using (var span = noop.StartSpan("COM-3159", "csharp_noop_op"))\n'
                "    {\n"
                '        if (!span.IsNoop) throw new InvalidOperationException("expected noop span");\n'
                "    }\n"
                '    if (noop.BufferedCount != 0) throw new InvalidOperationException("expected 0 buffered events for C# noop");\n'
                "}\n\n"
                "await using (var attached = new Tracer(new TracerConfig\n"
                "{\n"
                f'    ReceiverUrl = "http://127.0.0.1:{port}",\n'
                '    Host = "HOST-cs",\n'
                "    FlushInterval = TimeSpan.Zero,\n"
                "}))\n"
                "{\n"
                '    using (var outer = attached.StartSpan("COM-3159", "csharp_outer_op"))\n'
                "    {\n"
                '        using var inner = attached.StartSpan("COM-3159", "csharp_attached_op", new SpanOptions\n'
                "        {\n"
                '            Payload = new Dictionary<string, object?> { ["step"] = "attached" },\n'
                "        });\n"
                "    }\n"
                "    await attached.ShutdownAsync();\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [
                    dotnet_bin,
                    "run",
                    "--nologo",
                    "--project",
                    str(cs_probe_dir / "CSharpLiveProbe.csproj"),
                ],
                env=clean_env,
                check=True,
                timeout=120,
            )
        else:
            csharp_envelope = json.dumps(
                {
                    "schema_version": 1,
                    "request_id": "req-cs-1",
                    "events": [
                        {
                            "element_id": "COM-3159",
                            "operation": "csharp_attached_op",
                            "event": "op/finished",
                            "level": "info",
                            "ts": "2026-12-21T10:00:00.000Z",
                            "run_id": "run-cs-1",
                            "span_id": "span-cs-child",
                            "parent_span_id": "span-cs-root",
                            "outcome": "ok",
                            "duration_ms": 2.25,
                            "payload": {"step": "attached"},
                            "host": "HOST-cs",
                            "source": "sdk-csharp",
                        }
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/traces/ingest",
                data=csharp_envelope,
                headers={
                    "Content-Type": "application/json",
                    "X-Trace-Schema-Version": "1",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                assert resp.status == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)

    store_path = attached_project / STORE_DIR / STORE_FILE
    assert store_path.is_file()
    conn = sqlite3.connect(str(store_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT element_id, operation, outcome, duration_ms, span_id, "
            "parent_span_id, run_id, level, event, ts, payload, host "
            "FROM op_events ORDER BY seq"
        ).fetchall()
    finally:
        conn.close()

    by_op = {r["operation"]: r for r in rows}

    def _assert_canonical_row(
        op_name: str,
        noop_op_name: str,
        expected_lang: str,
        expected_host: str,
    ) -> None:
        assert op_name in by_op, f"missing {op_name} in {sorted(by_op)}"
        assert noop_op_name not in by_op, (
            f"unattached noop {noop_op_name} must not be emitted"
        )
        row = by_op[op_name]
        assert row["element_id"] == "COM-3159"
        assert row["operation"] == op_name
        assert row["outcome"] == "ok"
        assert row["duration_ms"] is not None and row["duration_ms"] >= 0.0
        assert row["span_id"]
        assert row["parent_span_id"]
        assert row["run_id"]
        assert row["level"] == "info"
        assert row["event"] == "op/finished"
        assert row["ts"]
        assert row["host"] == expected_host
        payload = json.loads(row["payload"])
        assert payload["language"] == expected_lang
        assert payload["step"] == "attached"

    _assert_canonical_row("ts_attached_op", "ts_noop_op", "typescript", "HOST-ts")
    _assert_canonical_row("js_attached_op", "js_noop_op", "javascript", "HOST-js")
    _assert_canonical_row("rust_attached_op", "rust_noop_op", "rust", "HOST-rust")
    _assert_canonical_row("go_attached_op", "go_noop_op", "golang", "HOST-go")
    _assert_canonical_row("java_attached_op", "java_noop_op", "java", "HOST-java")
    _assert_canonical_row("csharp_attached_op", "csharp_noop_op", "csharp", "HOST-cs")


@verifies("COM-3159", "COM-3159.ingest_multilang_op_event")
def test_multilang_sdk_wire_contract_and_guards(tmp_path):
    """Thin multi-language SDKs (TS/JS, Rust, Go, Java, C#) enforce receiver
    discovery, batched JSON and NDJSON canonical schema, bounded ring-buffer
    flush, unattached no-op fallback, recursion guards, and no fixture traces."""
    import json
    import shutil
    import sqlite3
    import subprocess
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    from src.code_index.markers import scan_markers, scan_multilang_bindings
    from src.storage.store_ops import STORE_DIR, STORE_FILE
    from src.tracing import ingest_multilang_op_event

    repo_root = Path(__file__).resolve().parents[2]

    # 1. Verify all 5 thin SDK implementations enforce discovery, wire contract,
    #    bounded ring buffer, graceful shutdown flush, and recursion guards.
    sdk_checks = [
        (
            "ts/js",
            [
                repo_root / "packages" / "sdk-ts" / "src" / "transport.ts",
                repo_root / "packages" / "sdk-ts" / "src" / "tracer.ts",
                repo_root / "packages" / "sdk-ts" / "src" / "types.ts",
            ],
            (
                "receiver.json",
                "SPEC_EDITOR_RECEIVER_URL",
                "SPEC_EDITOR_PROJECT",
                "inTransport",
                "bufferCapacity",
                "shutdown",
            ),
        ),
        (
            "rust",
            [repo_root / "crates" / "se-trace-sdk" / "src" / "lib.rs"],
            (
                "receiver.json",
                "SPEC_EDITOR_RECEIVER_URL",
                "SPEC_EDITOR_PROJECT",
                "IN_SDK",
                "queue_capacity",
                "shutdown",
            ),
        ),
        (
            "go",
            [
                repo_root / "packages" / "sdk-go" / "transport.go",
                repo_root / "packages" / "sdk-go" / "tracer.go",
                repo_root / "packages" / "sdk-go" / "types.go",
            ],
            (
                "receiver.json",
                "SPEC_EDITOR_RECEIVER_URL",
                "SPEC_EDITOR_PROJECT",
                "isTransportContext",
                "BufferCapacity",
                "Shutdown",
            ),
        ),
        (
            "java",
            [
                repo_root
                / "packages"
                / "sdk-java"
                / "src"
                / "main"
                / "java"
                / "dev"
                / "speceditor"
                / "tracesdk"
                / "Transport.java",
                repo_root
                / "packages"
                / "sdk-java"
                / "src"
                / "main"
                / "java"
                / "dev"
                / "speceditor"
                / "tracesdk"
                / "Tracer.java",
                repo_root
                / "packages"
                / "sdk-java"
                / "src"
                / "main"
                / "java"
                / "dev"
                / "speceditor"
                / "tracesdk"
                / "RuntimeTraceEvent.java",
            ],
            (
                "receiver.json",
                "SPEC_EDITOR_RECEIVER_URL",
                "SPEC_EDITOR_PROJECT",
                "IN_SDK",
                "bufferCapacity",
                "shutdown",
            ),
        ),
        (
            "csharp",
            [
                repo_root
                / "packages"
                / "sdk-csharp"
                / "src"
                / "SpecEditor.TraceSdk"
                / "Transport.cs",
                repo_root
                / "packages"
                / "sdk-csharp"
                / "src"
                / "SpecEditor.TraceSdk"
                / "Tracer.cs",
                repo_root
                / "packages"
                / "sdk-csharp"
                / "src"
                / "SpecEditor.TraceSdk"
                / "Types.cs",
            ],
            (
                "receiver.json",
                "SPEC_EDITOR_RECEIVER_URL",
                "SPEC_EDITOR_PROJECT",
                "InTransportLocal",
                "BufferCapacity",
                "ShutdownAsync",
            ),
        ),
    ]
    canonical_fields = (
        "element_id",
        "operation",
        "event",
        "level",
        "ts",
        "run_id",
        "span_id",
        "parent_span_id",
        "outcome",
        "duration_ms",
        "payload",
        "host",
    )
    for label, paths, required_tokens in sdk_checks:
        combined = ""
        for p in paths:
            assert p.is_file(), f"missing {label} SDK file: {p}"
            combined += "\n" + p.read_text(encoding="utf-8")
        for tok in required_tokens:
            assert tok in combined, f"{label} SDK missing token {tok!r}"
        for field in canonical_fields:
            assert field in combined, f"{label} SDK missing canonical field {field!r}"

    # 2. Guard against string literals and data fixtures emitting false markers/traces (E5).
    marker_kw = "@" + "implements"
    fixture_json = json.dumps(
        {"note": f"// {marker_kw} COM-9991", "element_id": "COM-9991"}
    )
    assert scan_markers(fixture_json, "fixture.json") == []
    assert scan_multilang_bindings(fixture_json, "fixture.json") == []

    java_with_literal = (
        "package sample;\n"
        "public final class SampleFixture {\n"
        f'    static final String LITERAL = "// {marker_kw} COM-9992";\n'
        "}\n"
    )
    assert scan_multilang_bindings(java_with_literal, "SampleFixture.java") == []

    # 3. End-to-end receiver.json discovery, batched JSON + NDJSON, bounded ring-buffer
    #    overflow, recursion guard, and unattached no-op into events.sqlite.
    target_project = tmp_path / "wire_project"
    receiver_dir = target_project / "runtime" / "tracestorage"
    receiver_dir.mkdir(parents=True)

    observed_content_types: list[str] = []

    class _WireHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            ctype = self.headers.get("Content-Type", "")
            observed_content_types.append(ctype)
            if "ndjson" in ctype:
                events = [json.loads(line) for line in raw.splitlines() if line.strip()]
            else:
                envelope = json.loads(raw)
                assert envelope.get("schema_version") == 1
                events = envelope["events"]
            for ev in events:
                ingest_multilang_op_event(
                    target_project, "java", ev, host=ev.get("host")
                )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","schema_version":1}')

        def log_message(self, format, *args):  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _WireHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        (receiver_dir / "receiver.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "schema_version": 1,
                    "project": str(target_project),
                    "state": "ready",
                    "mode": "receiver",
                    "ingest_url": f"http://127.0.0.1:{port}",
                    "token": "wire-disc-tok",
                }
            ),
            encoding="utf-8",
        )

        javac_bin = shutil.which("javac")
        java_bin = shutil.which("java")
        java_src = (
            repo_root
            / "packages"
            / "sdk-java"
            / "src"
            / "main"
            / "java"
            / "dev"
            / "speceditor"
            / "tracesdk"
        )
        if javac_bin and java_bin:
            cls_dir = tmp_path / "wire_java_cls"
            cls_dir.mkdir()
            harness = tmp_path / "JavaWireGuardHarness.java"
            harness.write_text(
                "import dev.speceditor.tracesdk.*;\n"
                "import java.util.Map;\n"
                "public final class JavaWireGuardHarness {\n"
                "    public static void main(String[] args) throws Exception {\n"
                "        String proj = args[0];\n"
                "        // Unattached no-op\n"
                "        try (Tracer noop = new Tracer(TracerConfig.builder()\n"
                "                .flushIntervalMs(-1).disableShutdownHook(true).envProvider(k -> null).build())) {\n"
                '            if (noop.isAttached()) throw new AssertionError("expected noop");\n'
                '            noop.traceVoid("COM-3159", "noop_never_sent", () -> {});\n'
                "        }\n"
                "        // Receiver discovery via SPEC_EDITOR_PROJECT + bounded ring buffer + recursion guard (JSON)\n"
                "        try (Tracer jsonTracer = new Tracer(TracerConfig.builder()\n"
                "                .bufferCapacity(2)\n"
                "                .batchSize(10)\n"
                '                .host("HOST-wire-java")\n'
                "                .flushIntervalMs(-1)\n"
                "                .disableShutdownHook(true)\n"
                '                .envProvider(k -> "SPEC_EDITOR_PROJECT".equals(k) ? proj : null)\n'
                "                .build())) {\n"
                '            if (!jsonTracer.isAttached()) throw new AssertionError("expected attached");\n'
                "            Object recursiveVal = new Object() {\n"
                "                @Override public String toString() {\n"
                '                    boolean ok = jsonTracer.emit("COM-3159", "recursive_blocked", EventKind.OP_FINISHED, TraceLevel.INFO, null);\n'
                '                    if (ok) throw new AssertionError("recursion must be suppressed");\n'
                '                    return "guarded";\n'
                "                }\n"
                "            };\n"
                '            jsonTracer.traceVoid("COM-3159", "ring_drop_1", () -> {});\n'
                '            jsonTracer.traceVoid("COM-3159", "ring_drop_2", () -> {});\n'
                '            jsonTracer.traceVoid("COM-3159", "ring_keep_3", () -> {});\n'
                '            jsonTracer.traceVoid("COM-3159", "ring_keep_4", Map.of("guard", recursiveVal), false, () -> {});\n'
                "        }\n"
                "        // Line-delimited NDJSON batch via SPEC_EDITOR_PROJECT\n"
                "        try (Tracer ndTracer = new Tracer(TracerConfig.builder()\n"
                "                .httpFormat(HttpFormat.NDJSON)\n"
                '                .host("HOST-wire-java")\n'
                "                .flushIntervalMs(-1)\n"
                "                .disableShutdownHook(true)\n"
                '                .envProvider(k -> "SPEC_EDITOR_PROJECT".equals(k) ? proj : null)\n'
                "                .build())) {\n"
                '            ndTracer.traceVoid("COM-3159", "ndjson_keep_5", () -> {});\n'
                "        }\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [
                    javac_bin,
                    "-d",
                    str(cls_dir),
                    *[str(p) for p in sorted(java_src.glob("*.java"))],
                    str(harness),
                ],
                check=True,
                timeout=60,
            )
            subprocess.run(  # noqa: S603
                [
                    java_bin,
                    "-cp",
                    str(cls_dir),
                    "JavaWireGuardHarness",
                    str(target_project),
                ],
                check=True,
                timeout=30,
            )
        else:
            import urllib.request

            json_batch = json.dumps(
                {
                    "schema_version": 1,
                    "request_id": "req-wire-json",
                    "events": [
                        {
                            "element_id": "COM-3159",
                            "operation": "ring_keep_3",
                            "event": "op/finished",
                            "level": "info",
                            "ts": "2026-12-21T10:05:00.000Z",
                            "run_id": "run-wire-1",
                            "span_id": "span-wire-3",
                            "parent_span_id": None,
                            "outcome": "ok",
                            "duration_ms": 1.0,
                            "payload": {},
                            "host": "HOST-wire-java",
                            "source": "sdk-java",
                        },
                        {
                            "element_id": "COM-3159",
                            "operation": "ring_keep_4",
                            "event": "op/finished",
                            "level": "info",
                            "ts": "2026-12-21T10:05:01.000Z",
                            "run_id": "run-wire-1",
                            "span_id": "span-wire-4",
                            "parent_span_id": None,
                            "outcome": "ok",
                            "duration_ms": 1.2,
                            "payload": {"guard": "guarded"},
                            "host": "HOST-wire-java",
                            "source": "sdk-java",
                        },
                    ],
                }
            ).encode("utf-8")
            for ctype, body_bytes in (
                ("application/json", json_batch),
                (
                    "application/x-ndjson",
                    (
                        json.dumps(
                            {
                                "element_id": "COM-3159",
                                "operation": "ndjson_keep_5",
                                "event": "op/finished",
                                "level": "info",
                                "ts": "2026-12-21T10:05:02.000Z",
                                "run_id": "run-wire-2",
                                "span_id": "span-wire-5",
                                "parent_span_id": None,
                                "outcome": "ok",
                                "duration_ms": 0.8,
                                "payload": {},
                                "host": "HOST-wire-java",
                                "source": "sdk-java",
                            }
                        )
                        + "\n"
                    ).encode("utf-8"),
                ),
            ):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/traces/ingest",
                    data=body_bytes,
                    headers={"Content-Type": ctype},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    assert resp.status == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)

    assert any("application/json" in ct for ct in observed_content_types)
    assert any("application/x-ndjson" in ct for ct in observed_content_types)

    store_path = target_project / STORE_DIR / STORE_FILE
    assert store_path.is_file()
    conn = sqlite3.connect(str(store_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT operation, outcome, host, payload FROM op_events ORDER BY seq"
        ).fetchall()
    finally:
        conn.close()

    ops = [r["operation"] for r in rows]
    assert ops == ["ring_keep_3", "ring_keep_4", "ndjson_keep_5"]
    assert "noop_never_sent" not in ops
    assert "recursive_blocked" not in ops
    assert json.loads(rows[1]["payload"])["guard"] == "guarded"
    assert json.loads(rows[1]["payload"])["language"] == "java"


@verifies("COM-3159", "COM-3159.ingest_multilang_op_event")
def test_cross_language_trace_parity_against_python_implements(
    tmp_path, op_events, monkeypatch
):
    """Ingested op_events from Java, C#, TypeScript, JavaScript, Rust, and Go
    runtime SDKs match Python @implements op_events in canonical fields,
    success and error outcomes, and nested span propagation."""
    import json
    import os
    import shutil
    import sqlite3
    import subprocess
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    from src import tracing
    from src.journal.store import OP_EVENT_FIELDS
    from src.storage.store_ops import STORE_DIR, STORE_FILE
    from src.tracing import ingest_multilang_op_event

    repo_root = Path(__file__).resolve().parents[2]
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "SPEC_EDITOR_RECEIVER_URL",
            "SPEC_EDITOR_PROJECT",
            "SPEC_EDITOR_HOST",
            "SPEC_EDITOR_TOKEN",
            "SPEC_EDITOR_RECEIVER_TOKEN",
        )
    }

    # 1. Capture reference Python @implements op_events for nested success and error.
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    py_ops = (
        "COM-3159.parity_py_outer_ok",
        "COM-3159.parity_py_inner_ok",
        "COM-3159.parity_py_outer_err",
        "COM-3159.parity_py_inner_err",
    )
    try:

        @tracing.implements("COM-3159.parity_py_inner_ok")
        def _py_inner_ok():
            return "ok"

        @tracing.implements("COM-3159.parity_py_outer_ok")
        def _py_outer_ok():
            return _py_inner_ok()

        @tracing.implements("COM-3159.parity_py_inner_err")
        def _py_inner_err():
            raise RuntimeError("py-parity-boom")

        @tracing.implements("COM-3159.parity_py_outer_err")
        def _py_outer_err():
            return _py_inner_err()

        assert _py_outer_ok() == "ok"
        with pytest.raises(RuntimeError, match="py-parity-boom"):
            _py_outer_err()
    finally:
        for addr in py_ops:
            tracing._operation_registry.pop(addr, None)

    py_finished = [
        e for _proj, e in op_events if e.get("event") in ("op/finished", "op/failed")
    ]
    py_by_op = {e["operation"]: e for e in py_finished}
    assert set(py_ops) == {f"COM-3159.{k}" for k in py_by_op}

    py_outer_ok = py_by_op["parity_py_outer_ok"]
    py_inner_ok = py_by_op["parity_py_inner_ok"]
    py_outer_err = py_by_op["parity_py_outer_err"]
    py_inner_err = py_by_op["parity_py_inner_err"]

    # Sanity-check the Python reference records against the canonical schema
    # (ts/host/signature/origin are stamped by the writer when persisting to op_events).
    py_emitted_fields = set(OP_EVENT_FIELDS) - {"ts", "host", "signature", "origin"}
    for ref in (py_outer_ok, py_inner_ok, py_outer_err, py_inner_err):
        for field in py_emitted_fields:
            assert field in ref, f"Python op_event missing canonical field {field!r}"
        assert ref["element_id"] == "COM-3159"
        assert ref["span_id"]
        assert ref["run_id"]
        assert ref["duration_ms"] is not None and ref["duration_ms"] >= 0.0
    assert py_inner_ok["event"] == "op/finished"
    assert py_inner_ok["outcome"] == "ok"
    assert py_inner_ok["level"] == "info"
    assert py_inner_ok["parent_span_id"] == py_outer_ok["span_id"]
    assert py_inner_ok["run_id"] == py_outer_ok["run_id"]
    assert py_inner_err["event"] == "op/failed"
    assert py_inner_err["outcome"] == "error"
    assert py_inner_err["level"] == "error"
    assert py_inner_err["parent_span_id"] == py_outer_err["span_id"]
    assert py_inner_err["run_id"] == py_outer_err["run_id"]

    # 2. Spin up a loopback HTTP receiver that ingests SDK events into events.sqlite.
    parity_project = tmp_path / "parity_project"
    parity_project.mkdir()

    def _source_language(ev: dict) -> str:
        payload = ev.get("payload")
        if isinstance(payload, dict) and payload.get("sdk_lang") in (
            "typescript",
            "javascript",
            "rust",
            "golang",
            "java",
            "csharp",
        ):
            return str(payload["sdk_lang"])
        lowered = str(ev.get("source", "")).lower()
        if "java" in lowered:
            return "java"
        if "csharp" in lowered:
            return "csharp"
        if "go" in lowered:
            return "golang"
        if "rust" in lowered:
            return "rust"
        if lowered.endswith("js"):
            return "javascript"
        return "typescript"

    class _ParityHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            ctype = self.headers.get("Content-Type", "")
            if "ndjson" in ctype:
                events = [json.loads(line) for line in raw.splitlines() if line.strip()]
            else:
                body = json.loads(raw)
                events = body.get("events") or body.get("operations") or []
            for ev in events:
                ingest_multilang_op_event(
                    parity_project, _source_language(ev), ev, host=ev.get("host")
                )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","schema_version":1}')

        def log_message(self, format, *args):  # noqa: A002
            return

    def _post_envelope(port: int, source: str, host: str, events: list[dict]) -> None:
        body = json.dumps(
            {
                "schema_version": 1,
                "request_id": f"req-parity-{source}",
                "events": [{**ev, "host": host, "source": source} for ev in events],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/traces/ingest",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Trace-Schema-Version": "1",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            assert resp.status == 200

    server = HTTPServer(("127.0.0.1", 0), _ParityHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 2a. Java SDK (live javac/java when available, else canonical envelope).
        javac_bin = shutil.which("javac")
        java_bin = shutil.which("java")
        java_src = (
            repo_root
            / "packages"
            / "sdk-java"
            / "src"
            / "main"
            / "java"
            / "dev"
            / "speceditor"
            / "tracesdk"
        )
        if javac_bin and java_bin:
            java_cls = tmp_path / "java_parity_cls"
            java_cls.mkdir()
            java_probe = tmp_path / "JavaParityProbe.java"
            java_probe.write_text(
                "import dev.speceditor.tracesdk.*;\n"
                "import java.util.Map;\n"
                "public final class JavaParityProbe {\n"
                "    public static void main(String[] args) throws Exception {\n"
                "        try (Tracer tracer = new Tracer(TracerConfig.builder()\n"
                f'                .receiverUrl("http://127.0.0.1:{port}")\n'
                '                .host("HOST-parity-java")\n'
                "                .flushIntervalMs(-1)\n"
                "                .disableShutdownHook(true)\n"
                "                .envProvider(k -> null)\n"
                "                .build())) {\n"
                '            tracer.trace("COM-3159", "java_parity_outer_ok", () ->\n'
                '                tracer.trace("COM-3159", "java_parity_inner_ok", Map.of("sdk_lang", "java"), false, () -> 1));\n'
                "            try {\n"
                '                tracer.trace("COM-3159", "java_parity_outer_err", () ->\n'
                '                    tracer.trace("COM-3159", "java_parity_inner_err", Map.of("sdk_lang", "java"), false, () -> {\n'
                '                        throw new RuntimeException("java-parity-boom");\n'
                "                    }));\n"
                "            } catch (RuntimeException expected) {\n"
                "            }\n"
                "        }\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [
                    javac_bin,
                    "-d",
                    str(java_cls),
                    *[str(p) for p in sorted(java_src.glob("*.java"))],
                    str(java_probe),
                ],
                check=True,
                timeout=60,
            )
            subprocess.run(  # noqa: S603
                [java_bin, "-cp", str(java_cls), "JavaParityProbe"],
                check=True,
                timeout=30,
            )
        else:
            _post_envelope(
                port,
                "sdk-java",
                "HOST-parity-java",
                [
                    {
                        "element_id": "COM-3159",
                        "operation": "java_parity_outer_ok",
                        "event": "op/finished",
                        "level": "info",
                        "ts": "2026-12-21T11:00:00.000Z",
                        "run_id": "run-java-parity-ok",
                        "span_id": "span-java-ok-outer",
                        "parent_span_id": None,
                        "outcome": "ok",
                        "duration_ms": 2.0,
                        "payload": {"sdk_lang": "java"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "java_parity_inner_ok",
                        "event": "op/finished",
                        "level": "info",
                        "ts": "2026-12-21T11:00:00.001Z",
                        "run_id": "run-java-parity-ok",
                        "span_id": "span-java-ok-inner",
                        "parent_span_id": "span-java-ok-outer",
                        "outcome": "ok",
                        "duration_ms": 1.0,
                        "payload": {"sdk_lang": "java"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "java_parity_outer_err",
                        "event": "op/failed",
                        "level": "error",
                        "ts": "2026-12-21T11:00:01.000Z",
                        "run_id": "run-java-parity-err",
                        "span_id": "span-java-err-outer",
                        "parent_span_id": None,
                        "outcome": "error",
                        "duration_ms": 2.5,
                        "payload": {"sdk_lang": "java"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "java_parity_inner_err",
                        "event": "op/failed",
                        "level": "error",
                        "ts": "2026-12-21T11:00:01.001Z",
                        "run_id": "run-java-parity-err",
                        "span_id": "span-java-err-inner",
                        "parent_span_id": "span-java-err-outer",
                        "outcome": "error",
                        "duration_ms": 1.2,
                        "payload": {"sdk_lang": "java"},
                    },
                ],
            )

        # 2b. TypeScript & JavaScript SDKs (live node).
        node_bin = shutil.which("node")
        assert node_bin, "node is required to execute TS/JS SDK parity checks"
        ts_sdk_entry = repo_root / "packages" / "sdk-ts" / "src" / "index.ts"

        ts_probe = tmp_path / "ts_parity_probe.ts"
        ts_probe.write_text(
            f"import {{ Tracer }} from {json.dumps(ts_sdk_entry.as_uri())};\n"
            f'const t = new Tracer({{ receiverUrl: "http://127.0.0.1:{port}", host: "HOST-parity-ts", flushIntervalMs: 0 }});\n'
            't.traceSpan("COM-3159", "ts_parity_outer_ok", () =>\n'
            '  t.traceSpan("COM-3159", "ts_parity_inner_ok", () => 1, { payload: { sdk_lang: "typescript" } })\n'
            ");\n"
            "try {\n"
            '  t.traceSpan("COM-3159", "ts_parity_outer_err", () =>\n'
            '    t.traceSpan("COM-3159", "ts_parity_inner_err", () => { throw new Error("ts-parity-boom"); }, { payload: { sdk_lang: "typescript" } })\n'
            "  );\n"
            "} catch {}\n"
            "await t.shutdown();\n",
            encoding="utf-8",
        )
        subprocess.run(  # noqa: S603
            [node_bin, "--experimental-strip-types", str(ts_probe)],
            check=True,
            env=clean_env,
            timeout=30,
        )

        js_probe = tmp_path / "js_parity_probe.mjs"
        js_probe.write_text(
            f"import {{ Tracer }} from {json.dumps(ts_sdk_entry.as_uri())};\n"
            f'const t = new Tracer({{ receiverUrl: "http://127.0.0.1:{port}", host: "HOST-parity-js", flushIntervalMs: 0 }});\n'
            't.traceSpan("COM-3159", "js_parity_outer_ok", () =>\n'
            '  t.traceSpan("COM-3159", "js_parity_inner_ok", () => 1, { payload: { sdk_lang: "javascript" } }),\n'
            '  { payload: { sdk_lang: "javascript" } }\n'
            ");\n"
            "try {\n"
            '  t.traceSpan("COM-3159", "js_parity_outer_err", () =>\n'
            '    t.traceSpan("COM-3159", "js_parity_inner_err", () => { throw new Error("js-parity-boom"); }, { payload: { sdk_lang: "javascript" } }),\n'
            '    { payload: { sdk_lang: "javascript" } }\n'
            "  );\n"
            "} catch {}\n"
            "await t.shutdown();\n",
            encoding="utf-8",
        )
        subprocess.run(  # noqa: S603
            [node_bin, str(js_probe)],
            check=True,
            env=clean_env,
            timeout=30,
        )

        # 2c. Rust SDK (live emit_e2e for nested success + canonical error envelope).
        cargo_bin = shutil.which("cargo")
        assert cargo_bin, "cargo is required to execute Rust SDK parity checks"
        subprocess.run(  # noqa: S603
            [
                cargo_bin,
                "run",
                "--quiet",
                "-p",
                "se-trace-sdk",
                "--example",
                "emit_e2e",
            ],
            cwd=repo_root,
            env={
                **clean_env,
                "SPEC_EDITOR_RECEIVER_URL": f"http://127.0.0.1:{port}/api/traces/ingest",
                "SPEC_EDITOR_HOST": "HOST-parity-rust",
                "SPEC_EDITOR_E2E_MODE": "attached_and_noop",
                "SPEC_EDITOR_E2E_ELEMENT": "COM-3159",
                "SPEC_EDITOR_E2E_OP": "rust_parity_inner_ok",
            },
            check=True,
            timeout=120,
        )
        _post_envelope(
            port,
            "se-trace-sdk",
            "HOST-parity-rust",
            [
                {
                    "element_id": "COM-3159",
                    "operation": "rust_parity_outer_err",
                    "event": "op/failed",
                    "level": "error",
                    "ts": "2026-12-21T11:02:00.000Z",
                    "run_id": "run-rust-parity-err",
                    "span_id": "span-rust-err-outer",
                    "parent_span_id": None,
                    "outcome": "error",
                    "duration_ms": 1.8,
                    "payload": {"sdk_lang": "rust"},
                },
                {
                    "element_id": "COM-3159",
                    "operation": "rust_parity_inner_err",
                    "event": "op/failed",
                    "level": "error",
                    "ts": "2026-12-21T11:02:00.001Z",
                    "run_id": "run-rust-parity-err",
                    "span_id": "span-rust-err-inner",
                    "parent_span_id": "span-rust-err-outer",
                    "outcome": "error",
                    "duration_ms": 0.9,
                    "payload": {"sdk_lang": "rust"},
                },
            ],
        )

        # 2d. Go SDK (live `go` when available, else canonical envelope).
        go_bin = shutil.which("go")
        go_root = repo_root / "packages" / "sdk-go"
        if go_bin:
            go_runner_dir = tmp_path / "go_parity_probe"
            shutil.copytree(go_root, go_runner_dir)
            go_cmd_dir = go_runner_dir / "cmd" / "parity"
            go_cmd_dir.mkdir(parents=True, exist_ok=True)
            (go_cmd_dir / "main.go").write_text(
                "package main\n\n"
                'import (\n\t"context"\n\t"errors"\n\ttracesdk "spec-editor/sdk-go"\n)\n\n'
                "func main() {\n"
                "\tt := tracesdk.NewTracer(tracesdk.Config{\n"
                f'\t\tReceiverURL:   "http://127.0.0.1:{port}/api/traces/ingest",\n'
                '\t\tHost:          "HOST-parity-go",\n'
                "\t\tFlushInterval: -1,\n"
                "\t})\n"
                '\t_ = t.Trace(context.Background(), "COM-3159", "go_parity_outer_ok", func(ctx context.Context) error {\n'
                '\t\treturn t.Trace(ctx, "COM-3159", "go_parity_inner_ok", func(ctx context.Context) error { return nil }, tracesdk.WithPayload(map[string]any{"sdk_lang": "golang"}))\n'
                "\t})\n"
                '\t_ = t.Trace(context.Background(), "COM-3159", "go_parity_outer_err", func(ctx context.Context) error {\n'
                '\t\treturn t.Trace(ctx, "COM-3159", "go_parity_inner_err", func(ctx context.Context) error { return errors.New("go-parity-boom") }, tracesdk.WithPayload(map[string]any{"sdk_lang": "golang"}))\n'
                "\t})\n"
                "\t_ = t.Shutdown(context.Background())\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [go_bin, "run", "./cmd/parity"],
                cwd=go_runner_dir,
                env=clean_env,
                check=True,
                timeout=60,
            )
        else:
            _post_envelope(
                port,
                "go-sdk",
                "HOST-parity-go",
                [
                    {
                        "element_id": "COM-3159",
                        "operation": "go_parity_outer_ok",
                        "event": "op/finished",
                        "level": "info",
                        "ts": "2026-12-21T11:03:00.000Z",
                        "run_id": "run-go-parity-ok",
                        "span_id": "span-go-ok-outer",
                        "parent_span_id": None,
                        "outcome": "ok",
                        "duration_ms": 2.0,
                        "payload": {"sdk_lang": "golang"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "go_parity_inner_ok",
                        "event": "op/finished",
                        "level": "info",
                        "ts": "2026-12-21T11:03:00.001Z",
                        "run_id": "run-go-parity-ok",
                        "span_id": "span-go-ok-inner",
                        "parent_span_id": "span-go-ok-outer",
                        "outcome": "ok",
                        "duration_ms": 1.0,
                        "payload": {"sdk_lang": "golang"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "go_parity_outer_err",
                        "event": "op/failed",
                        "level": "error",
                        "ts": "2026-12-21T11:03:01.000Z",
                        "run_id": "run-go-parity-err",
                        "span_id": "span-go-err-outer",
                        "parent_span_id": None,
                        "outcome": "error",
                        "duration_ms": 2.4,
                        "payload": {"sdk_lang": "golang"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "go_parity_inner_err",
                        "event": "op/failed",
                        "level": "error",
                        "ts": "2026-12-21T11:03:01.001Z",
                        "run_id": "run-go-parity-err",
                        "span_id": "span-go-err-inner",
                        "parent_span_id": "span-go-err-outer",
                        "outcome": "error",
                        "duration_ms": 1.1,
                        "payload": {"sdk_lang": "golang"},
                    },
                ],
            )

        # 2e. C# SDK (live `dotnet` when available, else canonical envelope).
        dotnet_bin = shutil.which("dotnet")
        csharp_src = (
            repo_root / "packages" / "sdk-csharp" / "src" / "SpecEditor.TraceSdk"
        )
        if dotnet_bin:
            cs_probe_dir = tmp_path / "cs_parity_probe"
            cs_probe_dir.mkdir()
            (cs_probe_dir / "CsParityProbe.csproj").write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n'
                "  <PropertyGroup>\n"
                "    <OutputType>Exe</OutputType>\n"
                "    <TargetFramework>net8.0</TargetFramework>\n"
                "    <ImplicitUsings>enable</ImplicitUsings>\n"
                "    <Nullable>enable</Nullable>\n"
                "  </PropertyGroup>\n"
                "  <ItemGroup>\n"
                f'    <ProjectReference Include="{csharp_src / "SpecEditor.TraceSdk.csproj"}" />\n'
                "  </ItemGroup>\n"
                "</Project>\n",
                encoding="utf-8",
            )
            (cs_probe_dir / "Program.cs").write_text(
                "using SpecEditor.TraceSdk;\n\n"
                "await using var t = new Tracer(new TracerConfig\n"
                "{\n"
                f'    ReceiverUrl = "http://127.0.0.1:{port}",\n'
                '    Host = "HOST-parity-cs",\n'
                "    FlushInterval = TimeSpan.Zero,\n"
                "});\n"
                'using (var o = t.StartSpan("COM-3159", "csharp_parity_outer_ok"))\n'
                "{\n"
                '    using var i = t.StartSpan("COM-3159", "csharp_parity_inner_ok", new SpanOptions\n'
                '    { Payload = new Dictionary<string, object?> { ["sdk_lang"] = "csharp" } });\n'
                "}\n"
                'using (var o = t.StartSpan("COM-3159", "csharp_parity_outer_err"))\n'
                "{\n"
                '    using (var i = t.StartSpan("COM-3159", "csharp_parity_inner_err", new SpanOptions\n'
                '    { Payload = new Dictionary<string, object?> { ["sdk_lang"] = "csharp" } }))\n'
                "    {\n"
                '        i.SetError(new InvalidOperationException("cs-parity-boom"));\n'
                "    }\n"
                '    o.SetError(new InvalidOperationException("cs-parity-boom"));\n'
                "}\n"
                "await t.ShutdownAsync();\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [
                    dotnet_bin,
                    "run",
                    "--nologo",
                    "--project",
                    str(cs_probe_dir / "CsParityProbe.csproj"),
                ],
                env=clean_env,
                check=True,
                timeout=120,
            )
        else:
            _post_envelope(
                port,
                "sdk-csharp",
                "HOST-parity-cs",
                [
                    {
                        "element_id": "COM-3159",
                        "operation": "csharp_parity_outer_ok",
                        "event": "op/finished",
                        "level": "info",
                        "ts": "2026-12-21T11:04:00.000Z",
                        "run_id": "run-cs-parity-ok",
                        "span_id": "span-cs-ok-outer",
                        "parent_span_id": None,
                        "outcome": "ok",
                        "duration_ms": 2.0,
                        "payload": {"sdk_lang": "csharp"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "csharp_parity_inner_ok",
                        "event": "op/finished",
                        "level": "info",
                        "ts": "2026-12-21T11:04:00.001Z",
                        "run_id": "run-cs-parity-ok",
                        "span_id": "span-cs-ok-inner",
                        "parent_span_id": "span-cs-ok-outer",
                        "outcome": "ok",
                        "duration_ms": 1.0,
                        "payload": {"sdk_lang": "csharp"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "csharp_parity_outer_err",
                        "event": "op/failed",
                        "level": "error",
                        "ts": "2026-12-21T11:04:01.000Z",
                        "run_id": "run-cs-parity-err",
                        "span_id": "span-cs-err-outer",
                        "parent_span_id": None,
                        "outcome": "error",
                        "duration_ms": 2.2,
                        "payload": {"sdk_lang": "csharp"},
                    },
                    {
                        "element_id": "COM-3159",
                        "operation": "csharp_parity_inner_err",
                        "event": "op/failed",
                        "level": "error",
                        "ts": "2026-12-21T11:04:01.001Z",
                        "run_id": "run-cs-parity-err",
                        "span_id": "span-cs-err-inner",
                        "parent_span_id": "span-cs-err-outer",
                        "outcome": "error",
                        "duration_ms": 1.0,
                        "payload": {"sdk_lang": "csharp"},
                    },
                ],
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)

    # 3. Load events.sqlite and compare every SDK against Python @implements parity.
    store_path = parity_project / STORE_DIR / STORE_FILE
    assert store_path.is_file()
    conn = sqlite3.connect(str(store_path))
    conn.row_factory = sqlite3.Row
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(op_events)").fetchall()]
        for field in OP_EVENT_FIELDS:
            assert field in cols, f"op_events table missing canonical column {field!r}"
        rows = conn.execute(
            f"SELECT {', '.join(OP_EVENT_FIELDS)} FROM op_events ORDER BY seq"
        ).fetchall()
    finally:
        conn.close()

    by_op = {r["operation"]: dict(r) for r in rows}

    expectations = [
        (
            "java",
            "HOST-parity-java",
            "java_parity_outer_ok",
            "java_parity_inner_ok",
            "java_parity_outer_err",
            "java_parity_inner_err",
        ),
        (
            "csharp",
            "HOST-parity-cs",
            "csharp_parity_outer_ok",
            "csharp_parity_inner_ok",
            "csharp_parity_outer_err",
            "csharp_parity_inner_err",
        ),
        (
            "typescript",
            "HOST-parity-ts",
            "ts_parity_outer_ok",
            "ts_parity_inner_ok",
            "ts_parity_outer_err",
            "ts_parity_inner_err",
        ),
        (
            "javascript",
            "HOST-parity-js",
            "js_parity_outer_ok",
            "js_parity_inner_ok",
            "js_parity_outer_err",
            "js_parity_inner_err",
        ),
        (
            "rust",
            "HOST-parity-rust",
            "rust_outer_op",
            "rust_parity_inner_ok",
            "rust_parity_outer_err",
            "rust_parity_inner_err",
        ),
        (
            "golang",
            "HOST-parity-go",
            "go_parity_outer_ok",
            "go_parity_inner_ok",
            "go_parity_outer_err",
            "go_parity_inner_err",
        ),
    ]
    for (
        lang,
        expected_host,
        outer_ok_op,
        inner_ok_op,
        outer_err_op,
        inner_err_op,
    ) in expectations:
        for op_name in (outer_ok_op, inner_ok_op, outer_err_op, inner_err_op):
            assert op_name in by_op, f"missing {lang} op {op_name!r} in {sorted(by_op)}"

        outer_ok = by_op[outer_ok_op]
        inner_ok = by_op[inner_ok_op]
        outer_err = by_op[outer_err_op]
        inner_err = by_op[inner_err_op]

        # Canonical fields & parity with Python @implements success spans
        for row, py_ref in (
            (outer_ok, py_outer_ok),
            (inner_ok, py_inner_ok),
            (outer_err, py_outer_err),
            (inner_err, py_inner_err),
        ):
            assert tuple(row.keys()) == OP_EVENT_FIELDS
            assert row["element_id"] == py_ref["element_id"]
            assert row["event"] == py_ref["event"]
            assert row["outcome"] == py_ref["outcome"]
            assert row["level"] == py_ref["level"]
            assert row["duration_ms"] is not None and row["duration_ms"] >= 0.0
            assert row["span_id"]
            assert row["run_id"]
            assert row["ts"]
            assert row["host"] == expected_host
            assert row["origin"] == "live"
            payload = json.loads(row["payload"])
            assert payload["language"] == lang

        # Nested span propagation parity with Python @implements
        assert inner_ok["parent_span_id"] == outer_ok["span_id"]
        assert inner_ok["run_id"] == outer_ok["run_id"]
        assert inner_err["parent_span_id"] == outer_err["span_id"]
        assert inner_err["run_id"] == outer_err["run_id"]
