import os
import sys as _sys
import threading
import time
from pathlib import Path
from pathlib import Path as _Path

import pytest

from src.tracing import implements, implements_module, verifies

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
