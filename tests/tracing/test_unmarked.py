import os
import sys as _sys
import time
from pathlib import Path
from pathlib import Path as _Path

import pytest

from src.tracing import implements, implements_module, verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _record_admitted, _uncached_read_only_declaration


class TestImplements:
    def test_decorator_sets_attribute(self):
        @implements("MOD-001")
        class MyClass:
            pass

        assert MyClass.__implements__ == "MOD-001"

    def test_decorator_on_function(self, _in_model):
        @implements("COM-546")
        def my_func():
            pass

        assert my_func.__implements__ == "COM-546"


def test_self_applied_implements_storage_journal():
    """COM-551: storage and journal core operations are @implements-marked."""
    import subprocess
    import sys

    # Other tests clear the registry; decorators only register at import time.
    # A fresh interpreter imports them: a reload here would replace the classes
    # every later test already holds.
    code = (
        "import src.journal.writer, src.storage.filesystem\n"
        "from src.tracing import operation_registry\n"
        "print(*operation_registry())"
    )
    imported = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert imported.returncode == 0, imported.stderr
    registry = imported.stdout.split()
    for op in ("read_element", "write_element", "delete_element", "append_event"):
        assert f"MOD-004.{op}" in registry


def test_model_operation_read_only_invalidation_on_declaration_change(
    tmp_path, monkeypatch
):
    """A declaration edit changes the read-only decision on the next lookup."""
    import src.tracing as tracing

    project = tmp_path / "project"
    model = project / "aspects" / "modules"
    model.mkdir(parents=True)
    declaration = model / "MOD-004.md"
    declaration.write_text(
        "---\noperations:\n  - name: read_element\n    read_only: true\n---\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(tracing, "_process_project", project)
    tracing._stat_cache_entries.clear()
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    declaration.write_text(
        "---\noperations:\n  - name: read_element\n    read_only: false\n---\n",
        encoding="utf-8",
    )
    assert tracing._model_operation_read_only("MOD-004", "read_element") is False


def test_warmed_read_only_span_checks_stay_under_per_read_budget(tmp_path, monkeypatch):
    """2,950 warmed storage-read span checks avoid repeated model parsing."""
    import src.tracing as tracing

    project = tmp_path / "project"
    model = project / "aspects" / "modules"
    model.mkdir(parents=True)
    (model / "MOD-004.md").write_text(
        "---\noperations:\n  - name: read_element\n    read_only: true\n---\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(tracing, "_process_project", project)
    tracing._stat_cache_entries.clear()
    tracing._model_operation_read_only("MOD-004", "read_element")
    started = time.perf_counter()
    for _ in range(2950):
        assert tracing._model_operation_read_only("MOD-004", "read_element")
    elapsed_ms = (time.perf_counter() - started) * 1000
    # Local helper microbenchmark only. End-to-end REQ-048/COM-515 budgets
    # require separate measurements of real calls/pages under active workers.
    assert elapsed_ms < 200.0


@pytest.mark.parametrize("new_aspect", [False, True])
def test_model_operation_read_only_invalidation_after_missing_declaration(
    operation_declaration,
    monkeypatch,
    new_aspect,
):
    from unittest.mock import Mock

    import src.tracing as tracing

    path = operation_declaration
    glob = Mock(wraps=type(path).glob)
    monkeypatch.setattr(type(path), "glob", lambda self, pattern: glob(self, pattern))
    for _ in range(20):
        assert tracing._model_operation_read_only("MOD-NEW", "read_element") is False
    assert glob.call_count == 1
    directory = path.parent.parent / "new_aspect" if new_aspect else path.parent
    directory.mkdir(exist_ok=True)
    (directory / "MOD-NEW.md").write_text(path.read_text())
    tracing._missing_elements.clear()  # the 60 s missing-id memo (COM-1446) expires
    assert tracing._model_operation_read_only("MOD-NEW", "read_element") is True


def test_model_operation_read_only_invalidation_after_move_delete_and_recreate(
    operation_declaration,
):
    import src.tracing as tracing

    path = operation_declaration
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    other = path.parent.parent / "other"
    other.mkdir()
    path = path.rename(other / path.name)
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    content = path.read_text()
    path.unlink()
    assert tracing._model_operation_read_only("MOD-004", "read_element") is False
    path.write_text(content)
    tracing._missing_elements.clear()  # the 60 s missing-id memo (COM-1446) expires
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True


def test_model_operation_read_only_invalidation_atomic_replace_preserving_mtime(
    operation_declaration,
):
    import os

    import src.tracing as tracing

    path = operation_declaration
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    stamp = path.stat()
    replacement = path.with_suffix(".tmp")
    replacement.write_text(path.read_text().replace("true", "null"))
    assert replacement.stat().st_size == stamp.st_size
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(path)
    assert tracing._model_operation_read_only("MOD-004", "read_element") is False


def test_model_operation_read_only_invalidation_model_created_after_lookup(
    tmp_path, monkeypatch
):
    import src.tracing as tracing

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    assert tracing._model_operation_read_only("MOD-004", "read_element") is False
    model = tmp_path / "aspects" / "modules"
    model.mkdir(parents=True)
    (model / "MOD-004.md").write_text(
        "---\noperations:\n- name: read_element\n  read_only: true\n---\n"
    )
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True


def test_model_operation_read_only_invalidation_project_isolation(
    operation_declaration, tmp_path, monkeypatch
):
    import src.tracing as tracing

    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    other = tmp_path / "other" / "aspects" / "modules"
    other.mkdir(parents=True)
    (other / "MOD-004.md").write_text(
        operation_declaration.read_text().replace("true", "false")
    )
    monkeypatch.chdir(other.parent.parent)
    monkeypatch.setattr(tracing, "_process_project", other.parent.parent)
    assert tracing._model_operation_read_only("MOD-004", "read_element") is False
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True


def test_model_operation_read_only_performance_concurrent_cold_reads_parse_once(
    operation_declaration, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    import src.tracing as tracing

    load = Mock(wraps=tracing.frontmatter.load)
    monkeypatch.setattr(tracing.frontmatter, "load", load)
    with ThreadPoolExecutor(max_workers=8) as pool:
        decisions = list(
            pool.map(
                lambda _: tracing._model_operation_read_only("MOD-004", "read_element"),
                range(64),
            )
        )
    assert all(decisions)
    assert load.call_count == 1


def test_model_operation_read_only_invalidation_concurrent_warm_reads_after_rename(
    operation_declaration, monkeypatch
):
    """A cached operation miss becomes a hit after an edit, across reader threads."""
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    import src.tracing as tracing

    load = Mock(wraps=tracing.frontmatter.load)
    monkeypatch.setattr(tracing.frontmatter, "load", load)

    def decisions(_):
        return (
            tracing._model_operation_read_only("MOD-004", "read_element"),
            tracing._model_operation_read_only("MOD-004", "fetch_element"),
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(decisions, range(64))) == [(True, False)] * 64
        assert load.call_count == 1
        operation_declaration.write_text(
            operation_declaration.read_text().replace("read_element", "fetch_element")
        )
        assert list(pool.map(decisions, range(64))) == [(False, True)] * 64
    assert load.call_count == 2


@pytest.mark.parametrize(
    "declaration",
    [
        "operations: []",
        "operations: {}",
        "operations: null",
        "operations:\n- ignored\n- name: read_element\n  read_only: 'true'",
        "operations:\n- name: read_element",
    ],
)
def test_model_operation_read_only_invalidation_removed_or_non_boolean_flag(
    operation_declaration, declaration
):
    import src.tracing as tracing

    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    operation_declaration.write_text(f"---\n{declaration}\n---\n")
    assert tracing._model_operation_read_only("MOD-004", "read_element") is False


@pytest.mark.parametrize("level,expected_count", [("info", 0), ("debug", 2)])
def test_read_only_cache_preserves_nested_spans_and_run_id(
    operation_declaration, monkeypatch, level, expected_count
):
    import src.tracing as tracing

    monkeypatch.setattr(tracing, "get_trace", lambda *a, **k: level)
    events = []

    class Queue:
        unfinished_tasks = 0

        def put(self, item):
            events.append(item[1])

    monkeypatch.setattr(tracing, "_op_event_queue", Queue())
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    # Warm the actual declaration path, then enter nested spans twice. The
    # read-only spans still exist even when their end events are filtered.
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    with tracing.start_span("MOD-004.write_element") as parent:
        for _ in range(2):
            with tracing.start_span("MOD-004.read_element") as child:
                assert tracing._span_id.get() == child
                assert tracing._parent_span_id.get() == parent
    reads = [e for e in events if e["operation"] == "read_element"]
    assert len(reads) == expected_count
    assert all(e["event"] == "op/finished" and e["level"] == "debug" for e in reads)
    assert all(e["parent_span_id"] == parent for e in reads)
    assert len({e["span_id"] for e in reads}) == expected_count
    assert len({e["run_id"] for e in events}) == 1
    assert tracing._span_id.get() is None
    # A live edit changes event filtering on the next call without a restart.
    operation_declaration.write_text(
        operation_declaration.read_text().replace("true", "false")
    )
    with tracing.start_span("MOD-004.read_element"):
        pass
    assert events[-1]["operation"] == "read_element"
    assert events[-1]["level"] == "info"


def test_read_only_cache_preserves_persisted_spans_and_journal_run_id(
    operation_declaration, tmp_path, monkeypatch
):
    """COM-549: warm spans and live edits retain parentage and the journal run."""
    import sqlite3

    import src.tracing as tracing
    from src.journal import store

    (tmp_path / "project.yaml").write_text("key: tracing-test\nid: tracing-test-id\n")
    monkeypatch.setattr(tracing, "get_trace", lambda *args, **kwargs: "debug")
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    child_spans = []
    with tracing.start_span("MOD-004.write_element") as parent:
        run_id = tracing._run_id.get()
        tracing.emit_op_event(
            "run/start",
            "info",
            "tracing regression",
            {},
            operation="write_element",
            delivery=True,
            run_id=run_id,
        )
        for flag in ("true", "false"):
            operation_declaration.write_text(
                f"---\noperations:\n- name: read_element\n  read_only: {flag}\n---\n"
            )
            for _ in range(2):
                with tracing.start_span("MOD-004.read_element") as child:
                    child_spans.append(child)
    tracing._op_event_queue.join()

    journal_runs = [e for e in store.load_events(tmp_path) if e.kind == "run/start"]
    assert len(journal_runs) == 1
    assert journal_runs[0].run_id == run_id
    with sqlite3.connect(store.op_db_path(tmp_path)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT * FROM op_events WHERE event = 'op/finished' "
            "AND operation IN ('read_element', 'write_element') ORDER BY seq"
        ).fetchall()
    reads = [r for r in rows if r["operation"] == "read_element"]
    assert len(rows) == 5
    assert [r["span_id"] for r in reads] == child_spans
    assert [r["level"] for r in reads] == ["debug", "debug", "info", "info"]
    assert all(r["parent_span_id"] == parent for r in reads)
    assert rows[-1]["span_id"] == parent
    assert rows[-1]["parent_span_id"] is None
    assert {r["run_id"] for r in rows} == {journal_runs[0].run_id}
    assert all(r["outcome"] == "ok" and r["duration_ms"] >= 0 for r in rows)
    assert tracing._span_id.get() is None
    assert tracing._run_id.get() is None


@pytest.mark.parametrize("flags", [(True, False), (False, True), (True, None)])
def test_model_operation_read_only_invalidation_duplicate_declarations_preserve_any(
    operation_declaration, flags
):
    """Caching preserves the original any-match rule, including after edits."""
    import src.tracing as tracing

    assert tracing._model_operation_read_only("MOD-004", "read_element") is True
    operation_declaration.write_text(
        "---\noperations:\n"
        + "".join(
            "- name: read_element\n  read_only: "
            + ("null" if flag is None else str(flag).lower())
            + "\n"
            for flag in flags
        )
        + "---\n"
    )
    expected = _uncached_read_only_declaration("MOD-004", "read_element")
    assert expected is True
    for _ in range(2):
        assert tracing._model_operation_read_only("MOD-004", "read_element") is expected


@pytest.mark.parametrize("level", ["warn", "info", "debug"])
@pytest.mark.parametrize(
    "options", [{}, {"storage_level": True}, {"read_only": True}, {"silent": True}]
)
def test_read_only_cache_preserves_span_options_and_failures(
    operation_declaration, monkeypatch, level, options
):
    """Cold/warm caching and live edits retain span filtering and exceptions."""
    import src.tracing as tracing

    events = _record_admitted(monkeypatch)
    monkeypatch.setattr(tracing, "get_trace", lambda *a, **k: level)
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    cached_lookup = tracing._model_operation_read_only

    def observe(lookup):
        events.clear()
        monkeypatch.setattr(tracing, "_model_operation_read_only", lookup)
        with pytest.raises(LookupError, match="read failed"):
            with tracing.start_span("MOD-004.read_element", **options):
                raise LookupError("read failed")
        assert tracing._span_id.get() is None
        assert tracing._run_id.get() is None
        return [
            {
                field: record.get(field)
                for field in (
                    "event",
                    "level",
                    "message",
                    "address",
                    "element_id",
                    "operation",
                    "outcome",
                    "error",
                )
            }
            for _, record in events
        ]

    for flag in ("true", "false"):
        operation_declaration.write_text(
            f"---\noperations:\n- name: read_element\n  read_only: {flag}\n---\n"
        )
        expected = observe(_uncached_read_only_declaration)
        assert observe(cached_lookup) == expected
        assert observe(cached_lookup) == expected


def test_extract_signature_reads_params_return_and_errors():
    """COM-574: signature comes from code; unknown address yields empty one."""
    from src import tracing

    def impl(message: str, limit: int) -> bool:
        """Do it.

        Raises:
            ValueError: bad input
        """
        return True

    tracing._operation_registry["COM-9998.probe"] = impl
    try:
        sig = tracing.extract_signature("COM-9998.probe")
    finally:
        tracing._operation_registry.pop("COM-9998.probe", None)
    assert sig["parameters"] == [
        {"name": "message", "type": "str"},
        {"name": "limit", "type": "int"},
    ]
    assert sig["return_type"] == "bool"
    assert sig["errors"] == ["ValueError"]
    assert Path(sig["file_path"]).name == Path(__file__).name
    assert sig["symbol"].endswith("impl")


def test_extract_signature_empty_for_unregistered_address():
    from src import tracing

    sig = tracing.extract_signature("COM-9997.none")
    assert sig["parameters"] == [] and sig["errors"] == [] and sig["symbol"] is None


def test_live_evidence_waiting_expected_time():
    """@implements python -m pytest -q tests/test_tracing.py -k live_evidence_waiting_expected_time -- stub: fill it, do not rename it."""
    from src import tracing
    from src.storage.models import Element

    tracing._operation_registry["COM-9996.run"] = lambda: None
    try:
        element = Element(
            id="COM-9996",
            aspect="modules",
            element_type="component",
            title="Runtime",
            status="tested",
        )
        promotion = {
            "ts": "2026-11-10T12:00:00+00:00",
            "payload": {
                "element_ids": [element.id],
                "revision": "shipped",
                "host": "HOST-test",
            },
        }
        history = [
            {
                "ts": f"2026-11-10T11:{minute}:00+00:00",
                "kind": "op/finished",
                "elements": [element.id],
                "env": "live",
                "payload": {
                    "build_revision": "old",
                    "host": "HOST-test",
                    "operation": "run",
                    "origin": "live",
                },
            }
            for minute in (40, 50)
        ]
        waiting = tracing.derive_live_evidence(element, promotion, history)
        assert waiting["verdict"] == "waiting"
        assert waiting["expected_at"] == "2026-11-10T12:10:00+00:00"
    finally:
        tracing._operation_registry.pop("COM-9996.run", None)
