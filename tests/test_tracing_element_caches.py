"""Event model selection and stat-fingerprint caches of emit_op_event."""

import os
import time
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

import src.tracing as tracing
from src.tracing import implements_module, verifies

implements_module("COM-1446", "COM-609", "REQ-216")


_PRODUCT_KEY = "product-model"


def _model(project, key):
    modules = project / "aspects" / "modules"
    modules.mkdir(parents=True)
    (project / "project.yaml").write_text(f"key: {key}\n", encoding="utf-8")
    return modules


def _element(directory, element_id):
    path = directory / f"{element_id}.md"
    path.write_text(f"---\nid: {element_id}\n---\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def isolated_caches(bound_project, tmp_path, monkeypatch):
    """Fresh caches and an isolated product model holding the product's ids."""
    # Load the real storage boundary before replacing the product model. Its
    # import-time marks must not depend on which -k selection runs first.
    import src.config.methodology  # noqa: F401
    import src.journal.models  # noqa: F401

    for name in (
        "_stat_cache_entries",
        "_aspects_roots",
        "_found_elements",
        "_missing_elements",
        "_op_trace_levels",
    ):
        monkeypatch.setattr(tracing, name, {})
    monkeypatch.setattr(tracing, "_op_in_model", set())
    product = tmp_path / "product"
    _element(_model(product, _PRODUCT_KEY), "COM-511")
    # The product root is the tree two levels above src/tracing.py.
    monkeypatch.setattr(tracing, "__file__", str(product / "src" / "tracing.py"))
    return product


@pytest.fixture
def captured_events(monkeypatch):
    """Keep the real emitter and model checks; capture its storage boundary."""
    tracing.drain_op_events(timeout=5)
    events = []

    class Queue:
        unfinished_tasks = 0

        def put(self, item):
            events.append(item)

    monkeypatch.setattr(tracing, "_op_event_queue", Queue())
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    return events


def _own_model(project, monkeypatch):
    """A bound project carrying the product's key."""
    modules = _model(project, _PRODUCT_KEY)
    monkeypatch.setattr(tracing, "_process_project", project)
    return modules


def _strict_by_ci(monkeypatch):
    monkeypatch.setenv("CI", "1")
    monkeypatch.delenv("SPEC_EDITOR_IMPLEMENTS_MODE", raising=False)
    assert tracing._implements_mode() == "strict"


def _emit(element_id="COM-404", **fields):
    tracing.emit_op_event(
        "cache/miss",
        "info",
        "cache lookup",
        element_id=element_id,
        operation="read_element",
        trace_level="info",
        **fields,
    )


def test_project_key_reparses_when_file_changes(tmp_path, monkeypatch):
    path = tmp_path / "project.yaml"
    path.write_text("key: one\n", encoding="utf-8")
    parsed = []
    real_parse = tracing._parse_project_key

    def counted_parse(path):
        parsed.append(path)
        return real_parse(path)

    monkeypatch.setattr(tracing, "_parse_project_key", counted_parse)
    for _ in range(3):
        assert tracing._project_key(tmp_path) == "one"
    assert parsed == [path]
    stamp = path.stat()
    path.write_text("key: two\n", encoding="utf-8")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    assert tracing._project_key(tmp_path) == "two"
    assert parsed == [path, path]


def test_missing_element_is_remembered_then_expires(tmp_path, monkeypatch):
    modules = _own_model(tmp_path, monkeypatch)
    now = [100.0]
    monkeypatch.setattr(tracing, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assert tracing._model_has_element("COM-404") is False
    _element(modules, "COM-404")
    now[0] += 59.999
    assert tracing._model_has_element("COM-404") is False
    now[0] = 160.0
    assert tracing._model_has_element("COM-404") is True


def test_unknown_id_is_not_searched_again_within_ttl(
    tmp_path, monkeypatch, captured_events, isolated_caches
):
    _own_model(tmp_path, monkeypatch)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    calls = []
    real_glob = Path.glob

    def counted_glob(path, pattern):
        if "COM-404" in pattern:
            calls.append((path, pattern))
        return real_glob(path, pattern)

    monkeypatch.setattr(Path, "glob", counted_glob)
    for _ in range(101):
        _emit()
    # A caller-named id is searched once in the event project's model and once
    # in the product's model, then never again within the TTL.
    assert calls == [
        (tmp_path / "aspects", "**/COM-404.md"),
        (isolated_caches / "aspects", "**/COM-404.md"),
    ]
    assert len(captured_events) == 101


def test_aspects_root_and_missing_ids_are_memoized_per_project(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    _own_model(first, monkeypatch)
    _element(_own_model(second, monkeypatch), "COM-404")
    scans = []
    real_iterdir = Path.iterdir

    def counted_iterdir(path):
        if path in (first / "aspects", second / "aspects"):
            scans.append(path)
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", counted_iterdir)
    for _ in range(3):
        monkeypatch.setattr(tracing, "_process_project", first)
        assert tracing._model_has_element("COM-404") is False
        monkeypatch.setattr(tracing, "_process_project", second)
        assert tracing._model_has_element("COM-404") is True
    assert scans == [first / "aspects", second / "aspects"]


def test_thousand_events_for_unknown_id_take_at_most_50ms(tmp_path, monkeypatch):
    _own_model(tmp_path, monkeypatch)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")

    def emit():
        # Filter journal I/O out of the cache budget, after the real model check.
        tracing.emit_op_event(
            "cache/miss",
            "debug",
            "unknown id",
            element_id="COM-404",
            operation="read_element",
            trace_level="error",
        )

    emit()  # The first event pays for the search and imports.
    start = time.perf_counter()
    for _ in range(1000):
        emit()
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert elapsed_ms <= 50, f"1,000 cached events took {elapsed_ms:.1f} ms"


_DECLARATION = "---\noperations:\n- name: read_element\n  read_only: {flag}\n---\n"


@pytest.mark.parametrize("existence_first", [False, True])
def test_nested_read_only_declaration_uses_one_lookup(
    tmp_path, monkeypatch, existence_first
):
    _own_model(tmp_path, monkeypatch)
    nested = tmp_path / "aspects" / "modules" / "MOD-001" / "deeper"
    nested.mkdir(parents=True)
    (nested / "COM-9.md").write_text(_DECLARATION.format(flag="true"), encoding="utf-8")
    calls = []
    real_glob = Path.glob

    def counted_glob(path, pattern):
        if path == tmp_path / "aspects":
            calls.append(pattern)
        return real_glob(path, pattern)

    monkeypatch.setattr(Path, "glob", counted_glob)
    if existence_first:
        assert tracing._model_has_element("COM-9") is True
    for _ in range(3):
        assert tracing._model_operation_read_only("COM-9", "read_element") is True
    assert tracing._model_has_element("COM-9") is True
    assert calls == ["**/COM-9.md"]


@pytest.mark.parametrize("level,expected", [("info", []), ("debug", ["debug"])])
def test_nested_read_only_declaration_controls_span_events(
    tmp_path, monkeypatch, captured_events, level, expected
):
    modules = _own_model(tmp_path, monkeypatch)
    nested = modules / "MOD-001" / "deeper"
    nested.mkdir(parents=True)
    (nested / "COM-9.md").write_text(_DECLARATION.format(flag="true"), encoding="utf-8")
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    monkeypatch.setattr(tracing, "get_trace", lambda *args, **kwargs: level)
    with tracing.start_span("COM-9.read_element"):
        pass
    assert [record["level"] for _, record in captured_events] == expected
    assert all(record["event"] == "op/finished" for _, record in captured_events)


def test_read_only_declaration_comes_from_bound_project_not_cwd(
    tmp_path, monkeypatch, captured_events
):
    modules = _own_model(tmp_path / "project", monkeypatch)
    cwd_modules = _model(tmp_path / "other", "other-model")
    for directory, flag in ((modules, "true"), (cwd_modules, "false")):
        (directory / "COM-9.md").write_text(
            _DECLARATION.format(flag=flag), encoding="utf-8"
        )
    monkeypatch.chdir(cwd_modules.parent.parent)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    monkeypatch.setattr(tracing, "get_trace", lambda *args, **kwargs: "debug")
    with tracing.start_span("COM-9.read_element"):
        pass
    ((project, record),) = captured_events
    assert project == modules.parent.parent
    assert record["level"] == "debug"
    assert record["event"] == "op/finished"


@pytest.mark.parametrize("atomic", [False, True], ids=["edit", "atomic-replace"])
def test_edit_invalidates_existence_and_read_only(
    tmp_path, monkeypatch, captured_events, atomic
):
    _own_model(tmp_path, monkeypatch)
    path = tmp_path / "aspects" / "modules" / "COM-9.md"
    path.write_text(_DECLARATION.format(flag="true"), encoding="utf-8")
    assert tracing._model_has_element("COM-9") is True
    assert tracing._model_operation_read_only("COM-9", "read_element") is True
    loads = []
    real_load = tracing.frontmatter.load

    def counted_load(path):
        loads.append(path)
        return real_load(path)

    monkeypatch.setattr(tracing.frontmatter, "load", counted_load)
    monkeypatch.setattr(tracing, "get_trace", lambda *args, **kwargs: "debug")
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    with tracing.start_span("COM-9.read_element"):
        pass
    assert loads == []  # The warmed file is not parsed again.
    stamp = path.stat()
    changed = path.with_suffix(".tmp") if atomic else path
    # The atomic writer preserves size and mtime, so identity/ctime matter.
    changed.write_text(
        _DECLARATION.format(flag="null" if atomic else "false"), encoding="utf-8"
    )
    os.utime(
        changed,
        ns=(
            stamp.st_atime_ns,
            stamp.st_mtime_ns if atomic else stamp.st_mtime_ns + 1_000_000_000,
        ),
    )
    if atomic:
        changed.replace(path)
    with tracing.start_span("COM-9.read_element"):
        pass
    assert [record["level"] for _, record in captured_events] == ["debug", "info"]
    assert tracing._model_operation_read_only("COM-9", "read_element") is False
    assert loads == [path]
    assert tracing._model_has_element("COM-9") is True
    path.unlink()
    assert tracing._model_has_element("COM-9") is False
    assert tracing._model_operation_read_only("COM-9", "read_element") is False
    # COM-2589: an element emit_op_event already resolved stays resolved in the
    # process, with no further filesystem lookup.
    _emit("COM-9")
    assert len(captured_events) == 3
    assert loads == [path]


@pytest.mark.parametrize("via", ["bound", "project-path"])
@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
def test_element_checked_in_event_project(
    tmp_path, monkeypatch, captured_events, isolated_caches, via, present
):
    """SRC-BUG-1158: a record demo scenario id is checked in the event's
    project (its project_path, else the bound project), never in the model
    of the folder the process was started in."""
    worker, checkout = tmp_path / "worker", tmp_path / "checkout"
    worker_modules = _model(worker, _PRODUCT_KEY)
    checkout_modules = _model(checkout, _PRODUCT_KEY)
    # The id sits only in the event's project, or only in the start folder.
    _element(worker_modules if present else checkout_modules, "SCN-001-D1")
    monkeypatch.chdir(checkout)
    bound = checkout if via == "project-path" else worker
    monkeypatch.setattr(tracing, "_process_project", bound)
    _strict_by_ci(monkeypatch)
    fields = {"project_path": str(worker)} if via == "project-path" else {}
    if present:
        _emit("SCN-001-D1", **fields)
        ((destination, record),) = captured_events
        assert destination == bound
        assert record["element_id"] == "SCN-001-D1"
    else:
        with pytest.raises(ValueError, match="SCN-001-D1.*not in the model"):
            _emit("SCN-001-D1", **fields)
        assert captured_events == []


def test_product_mark_checked_in_product_model(tmp_path, monkeypatch, isolated_caches):
    """SRC-BUG-1167: a storage event (COM-511, marked in the product's code)
    in a test project carrying the product's key and lacking COM-511 is not
    refused under CI; once the product's model lacks it, it is."""
    from src.storage import filesystem

    _element(_own_model(tmp_path, monkeypatch), "MOD-001")
    journal = []
    monkeypatch.setattr(
        tracing,
        "_write_delivery_event",
        lambda event, payload, fields: journal.append((event, payload["element_id"])),
    )
    _strict_by_ci(monkeypatch)

    def storage_write():
        # An event naming no element takes the surrounding span's product mark.
        with tracing.start_span(
            "COM-511.write_element", silent=True, product_mark=True
        ):
            filesystem._emit_event(
                "element/changed",
                {"element_id": "MOD-001", "action": "updated"},
                elements=["MOD-001"],
                project_path=str(tmp_path),
            )

    storage_write()
    assert journal == [("element/changed", "MOD-001")]
    (isolated_caches / "aspects" / "modules" / "COM-511.md").unlink()
    # A found element is held per process (COM-2589): check as a fresh one.
    monkeypatch.setattr(tracing, "_op_in_model", set())
    with pytest.raises(ValueError, match="COM-511.*not in the model"):
        storage_write()
    assert journal == [("element/changed", "MOD-001")]


@pytest.mark.parametrize("product_has_id", [True, False], ids=["present", "absent"])
@verifies("COM-1446", "COM-609", "REQ-216")
def test_product_mark_checked_in_product_model_from_marker(
    tmp_path, monkeypatch, captured_events, isolated_caches, product_has_id
):
    """An id taken from an @implements marker is accepted from the product's
    model and refused under CI even when the event's model holds it."""
    monkeypatch.setattr(
        tracing, "_operation_registry", dict(tracing.operation_registry())
    )
    _element(_own_model(tmp_path, monkeypatch), "MOD-001")
    _element(tmp_path / "aspects" / "modules", "COM-77")
    if product_has_id:
        _element(isolated_caches / "aspects" / "modules", "COM-77")
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with warnings.catch_warnings():  # the import-time check may warn in soft mode
        warnings.simplefilter("ignore", UserWarning)

        # A plain id opens no span (COM-546): only an address supplies the id.
        @tracing.implements("COM-77.read_element")
        def marked():
            tracing.emit_op_event(
                "cache/miss",
                "info",
                "product mark",
                operation="read_element",
                trace_level="info",
            )

    _strict_by_ci(monkeypatch)
    if product_has_id:
        marked()
        (destination, record), (_, finished) = captured_events
        assert destination == tmp_path
        assert record["element_id"] == "COM-77"
        assert record["event"] == "cache/miss"
        assert finished["event"] == "op/finished"
    else:
        with pytest.raises(ValueError, match="COM-77.*not in the model"):
            marked()
        assert captured_events == []


@pytest.mark.parametrize("product_has_id", [True, False], ids=["present", "absent"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("log_begin_end", [False, True], ids=["end-only", "begin-end"])
@pytest.mark.asyncio
async def test_product_mark_checked_in_product_model_from_operation(
    tmp_path,
    monkeypatch,
    captured_events,
    isolated_caches,
    product_has_id,
    asynchronous,
    log_begin_end,
):
    """Generated operation-span events retain the source of their marked id."""
    modules = _own_model(tmp_path, monkeypatch)
    # Conflicting declarations also prove that a product operation's read-only
    # flag comes from its own model, even with an identical project key.
    (modules / "COM-77.md").write_text(_DECLARATION.format(flag="false"))
    if product_has_id:
        (isolated_caches / "aspects" / "modules" / "COM-77.md").write_text(
            _DECLARATION.format(flag="true")
        )
    monkeypatch.setattr(tracing, "_operation_registry", {})
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1" if log_begin_end else "0")
    monkeypatch.setattr(tracing, "get_trace", lambda *args, **kwargs: "debug")
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")

    def sync_body():
        pass

    async def async_body():
        pass

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        marked = tracing.implements("COM-77.read_element")(
            async_body if asynchronous else sync_body
        )
    _strict_by_ci(monkeypatch)

    async def invoke():
        if asynchronous:
            await marked()
        else:
            marked()

    if product_has_id:
        await invoke()
        ((destination, record),) = captured_events
        assert destination == tmp_path
        assert record["element_id"] == "COM-77"
        assert record["event"] == "op/finished"
        assert record["level"] == "debug"
    else:
        with pytest.raises(ValueError, match="COM-77.*not in the model"):
            await invoke()
        assert captured_events == []
    assert tracing._current_element.get() is None
    assert tracing._run_id.get() is None
    assert tracing._span_id.get() is None
    assert tracing._parent_span_id.get() is None


@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
def test_element_checked_in_event_project_overrides_marker(
    tmp_path, monkeypatch, captured_events, present
):
    """An explicit id is a project id even when the caller carries a mark."""
    modules = _own_model(tmp_path, monkeypatch)
    if present:
        _element(modules, "COM-77")
    _strict_by_ci(monkeypatch)

    @tracing.implements("COM-511")
    def marked():
        _emit("COM-77.read_element")

    if present:
        marked()
        assert len(captured_events) == 1
    else:
        with pytest.raises(ValueError, match="COM-77.*not in the model"):
            marked()
        assert captured_events == []


def test_explicit_id_held_only_by_product_model_is_accepted(
    tmp_path, monkeypatch, captured_events
):
    """COM-1446: a caller-named id is accepted when the product's model holds it."""
    _own_model(tmp_path, monkeypatch)
    _strict_by_ci(monkeypatch)
    _emit("COM-511")  # only in the product model
    assert len(captured_events) == 1
    with pytest.raises(ValueError, match="COM-404.*not in the model"):
        _emit("COM-404")  # in neither


@verifies("COM-1446")
def test_ci_explicit_id_either_model_accepted_neither_rejected(
    tmp_path, monkeypatch, captured_events
):
    """COM-1446: under CI an explicit id held by the product model or by the
    event's project is accepted; held by neither it is a strict-mode error.


    """
    modules = _own_model(tmp_path, monkeypatch)
    _element(modules, "MOD-77")  # only in the event project
    _strict_by_ci(monkeypatch)
    _emit("COM-511")  # only in the product model
    _emit("MOD-77")  # only in the event project
    assert len(captured_events) == 2
    with pytest.raises(ValueError, match="COM-404.*not in the model"):
        _emit("COM-404")  # in neither
    assert len(captured_events) == 2


@pytest.mark.parametrize("read_only_first", [True, False])
def test_operation_validation_and_read_only_share_cached_declarations(
    monkeypatch, isolated_caches, read_only_first
):
    """Both consumers of the stat cache must agree on its parsed value type."""
    monkeypatch.setattr(tracing, "_process_project", isolated_caches)
    path = isolated_caches / "aspects" / "modules" / "COM-77.md"
    path.write_text(
        _DECLARATION.format(flag="true").removesuffix("---\n")
        + "- name: write_element\n  read_only: false\n---\n"
    )
    checks = [
        lambda: tracing._model_has_operation("COM-77", "write_element"),
        lambda: tracing._model_operation_read_only("COM-77", "read_element"),
    ]
    if read_only_first:
        checks.reverse()
    for check in checks:
        assert check() is True
    assert tracing._model_operation_read_only("COM-77", "write_element") is False


def test_read_only_declaration_uses_explicit_span_project(
    tmp_path, monkeypatch, captured_events
):
    bound, event_project = tmp_path / "bound", tmp_path / "event"
    for project, flag in ((bound, "false"), (event_project, "true")):
        modules = _model(project, _PRODUCT_KEY)
        (modules / "COM-77.md").write_text(_DECLARATION.format(flag=flag))
    monkeypatch.setattr(tracing, "_process_project", bound)
    monkeypatch.setattr(tracing, "get_trace", lambda *args, **kwargs: "debug")
    _strict_by_ci(monkeypatch)
    with tracing.start_span("COM-77.read_element", project_path=event_project):
        pass
    ((destination, record),) = captured_events
    assert destination == bound
    assert record["level"] == "debug"


def test_stat_cache_is_the_single_cache_helper(tmp_path, monkeypatch):
    """COM-1446: project key and read-only declarations both go through
    `_stat_cache`; no second stat-fingerprint mechanism exists."""
    import inspect

    assert inspect.getsource(tracing).count("st_mtime_ns") == 1
    seen = []
    real = tracing._stat_cache
    monkeypatch.setattr(
        tracing,
        "_stat_cache",
        lambda path, parse: seen.append(parse) or real(path, parse),
    )
    (tmp_path / "project.yaml").write_text(f"key: {_PRODUCT_KEY}\n")
    assert tracing._project_key(tmp_path) == _PRODUCT_KEY
    modules = _model(tmp_path, _PRODUCT_KEY)
    (modules / "COM-77.md").write_text(_DECLARATION.format(flag="true"))
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    assert tracing._model_operation_read_only("COM-77", "read_element") is True
    assert tracing._parse_project_key in seen
    assert tracing._read_only_declarations in seen


@verifies("COM-1446")
def test_write_element_under_ci_stores_event_without_com511_in_project(
    tmp_path, monkeypatch, isolated_caches
):
    """SRC-BUG-1167: the real write_element entry point, in an isolated temp
    project with CI set whose model lacks COM-511, succeeds and stores its
    operation event in the operation event store.


    """
    import sqlite3

    from src.journal import store
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    project = tmp_path / "temp-project"
    _model(project, "temp-project-key")
    assert not list(project.rglob("COM-511.md"))
    monkeypatch.setattr(tracing, "_process_project", project.resolve())
    # The write also runs other marked operations of the product's code, each
    # checked in the product's model (COM-1446).
    for address in tracing.operation_registry():
        _element(isolated_caches / "aspects" / "modules", address.partition(".")[0])
    _strict_by_ci(monkeypatch)

    FilesystemStorage(project).write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="T",
            status=ElementStatus.DRAFT,
        )
    )
    tracing.drain_op_events(timeout=10)

    with sqlite3.connect(store.op_db_path(project)) as connection:
        rows = connection.execute(
            "SELECT element_id FROM op_events WHERE operation = 'write_element'"
        ).fetchall()
    assert rows == [("MOD-001",)]
