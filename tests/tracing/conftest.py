import collections
import sys as _sys
import time
from pathlib import Path as _Path

import pytest

from src.tracing import implements, implements_module, verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
_PARENT = str(_Path(__file__).resolve().parent.parent)
if _PARENT not in _sys.path:
    _sys.path.insert(0, _PARENT)
from _tracing_helpers import _lock_store, _record_admitted


@pytest.fixture(autouse=True)
@verifies("REQ-216", note="a continuity refusal left by an earlier file of the")
def _tracing_state(bound_project, monkeypatch):
    """Process counters belong to this test's simulated process.


    serial run would add journal/spill-replayed to this test's drain. Reset in
    place: a test's own monkeypatch.undo() must not bring that refusal back.
    """
    from src import tracing
    from src.journal import store

    monkeypatch.setattr(tracing, "_rate_window", [0.0, 0, False])
    monkeypatch.setattr(store, "_dropped_ts", [])
    monkeypatch.setattr(store, "_dropped_kinds", set())
    monkeypatch.setattr(store, "_error_reported", False)
    store._refused_unreplayed[0] = 0


@pytest.fixture
def operation_declaration(tmp_path, monkeypatch):
    import src.tracing as tracing

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    for name in (
        "_stat_cache_entries",
        "_found_elements",
        "_aspects_roots",
        "_missing_elements",
    ):
        monkeypatch.setattr(tracing, name, {})
    model = tmp_path / "aspects" / "modules"
    model.mkdir(parents=True)
    path = model / "MOD-004.md"
    path.write_text("---\noperations:\n- name: read_element\n  read_only: true\n---\n")
    return path


@pytest.fixture
def op_events(monkeypatch):
    """Record op/* events handed to the event-store writer."""
    from src import tracing

    events = _record_admitted(monkeypatch)
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: "info")
    # strict mode (COM-546): the test ids are not in the model, so treat them as present
    monkeypatch.setattr(tracing, "_model_has_element", lambda *args, **kwargs: True)
    yield events
    for address in ("COM-9996.ok", "COM-9996.boom", "COM-9996.missing"):
        tracing._operation_registry.pop(address, None)


@pytest.fixture(autouse=True)
def _log_begin_end(monkeypatch):
    """Begin/end events are an opt-in logger option (COM-549)."""
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")


@pytest.fixture
@verifies("REQ-420")
def _in_model(monkeypatch):
    """Treat synthetic test ids as present while retaining strict mode."""
    from src import tracing

    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    monkeypatch.setattr(tracing, "_model_has_element", lambda *args, **kwargs: True)
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)


@pytest.fixture
def _locked_project(tmp_path, monkeypatch):
    """A project whose event store is exclusively locked by another process.

    Yields (project, release); release() lets the other process commit and exit.
    """
    release = _lock_store(tmp_path, monkeypatch, "EXCLUSIVE")
    yield tmp_path, release
    release()


@pytest.fixture
def _write_locked_project(tmp_path, monkeypatch):
    """A project whose event store another process holds a write transaction on.

    Writes wait for the lock; reads still proceed. Yields (project, release).
    """
    (tmp_path / "project.yaml").write_text("key: test-project\n")
    release = _lock_store(tmp_path, monkeypatch, "IMMEDIATE")
    yield tmp_path, release
    release()


@pytest.fixture
@verifies("REQ-420")
def _writer_retry_boundary(monkeypatch):
    """Let SQLite busy waits expire so these tests exercise the facade's retries.

    Store-level retries and lock-holder diagnostics have their own coverage;
    nesting them here hides the writer failure until after the lock is released.


    """
    from src.journal import store

    monkeypatch.setattr(store, "journal_lock_holder", lambda *_args: None)


@pytest.fixture
def status_gate(tmp_path, monkeypatch):
    """A bound project whose element statuses the test sets; queued events are returned."""
    import queue
    from types import SimpleNamespace

    import src.storage.filesystem as filesystem
    from src import tracing

    statuses: dict[str, str] = {}

    class _Storage:
        def list_all(self):
            return [
                SimpleNamespace(id=i, status=SimpleNamespace(value=s))
                for i, s in list(statuses.items())
            ]

    monkeypatch.setattr(
        filesystem, "shared_storage_if_ready", lambda root, refresh=True: _Storage()
    )
    monkeypatch.setattr(tracing, "_status_snapshots", {})
    monkeypatch.setattr(tracing, "_status_snapshots_roots", set())
    # This test's own refresher: one busy with a real project would delay it.
    monkeypatch.setattr(tracing, "_status_refresher", None)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    monkeypatch.setattr(tracing, "_op_in_model", set())
    monkeypatch.setenv("SPEC_EDITOR_HOST", "HOST-local")
    monkeypatch.setenv("SPEC_EDITOR_REVISION", "rev-test")
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    queued = queue.Queue()
    monkeypatch.setattr(tracing, "_op_event_queue", queued)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)

    def drain():
        """This test's element events; other threads' events and writer items are skipped."""
        records = []
        while not queued.empty():
            item = queued.get_nowait()
            queued.task_done()
            if isinstance(item, tuple) and item[1].get("element_id") in statuses:
                records.append(item[1])
        return records

    def wait_gated(element_id, gated, timeout=5.0):
        """Seconds until the gate of `element_id` reads `gated` (fails after `timeout`)."""
        start = time.monotonic()
        while tracing.gate_op_events_by_status(element_id, tmp_path) is not gated:
            assert time.monotonic() - start < timeout, f"{element_id} gated != {gated}"
            time.sleep(0.05)
        return time.monotonic() - start

    def call(element_id):
        with tracing.start_span(f"{element_id}.run"):
            pass

    return SimpleNamespace(
        root=tmp_path, statuses=statuses, drain=drain, wait_gated=wait_gated, call=call
    )


@pytest.fixture
def observations(monkeypatch):
    """An empty observation handoff of the call path, restored after the test (COM-2629)."""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "_observation_count", 0)
    monkeypatch.setattr(tracing, "_pending_errors", collections.deque())
    monkeypatch.setattr(tracing, "_trace_storage_marks", {})
    monkeypatch.setattr(tracing, "_error_signatures", {})
    monkeypatch.setattr(tracing, "_recording_host", lambda root, fields: "HOST-test")
    return tracing


@pytest.fixture
def marked_point(observations, monkeypatch):
    """A decorated operation COM-9993.marked, armed, and its code fingerprint."""
    from src.journal import store

    tracing = observations
    monkeypatch.setattr(store, "_native_receiver", None)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: True)
    fn = tracing.implements("COM-9993.marked", silent=True)(lambda: 1)
    tracing.refresh_armed_state({"COM-9993.marked:ok": 1})
    yield fn.__armed_index__, tracing._code_index[fn.__armed_index__ // 4]
    tracing._operation_registry.pop("COM-9993.marked", None)
