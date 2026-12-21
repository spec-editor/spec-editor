import sys as _sys
import threading
import time
from pathlib import Path
from pathlib import Path as _Path

import pytest

from src.config.project_runtime_paths import project_runtime_dir
from src.tracing import get_trace as _REAL_GET_TRACE  # noqa: N812
from src.tracing import verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import (
    _bare,
    _smoke_entry_modules,
    _store_project,
    _uncached_read_only_declaration,
)


@verifies("REQ-048", "COM-1446", note="source: SRC-BUG-530")
def test_model_operation_read_only_performance_warm_calls_do_not_reparse_or_glob(
    tmp_path, monkeypatch
):
    """Per-read span checks use a cached declaration after its first parse."""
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
    calls = 0
    glob_calls = 0
    directory_scans = 0
    real_load = tracing.frontmatter.load
    real_glob = type(model).glob
    real_iterdir = type(model).iterdir
    # Count only this lookup's own work. A daemon thread left by an earlier
    # file of the serial run (REQ-216) may glob or parse its own tree meanwhile.
    caller = threading.get_ident()

    def ours(path):
        return threading.get_ident() == caller and project in (
            Path(path),
            *Path(path).parents,
        )

    def counted_load(path):
        nonlocal calls
        calls += ours(path)
        return real_load(path)

    def counted_glob(path, pattern):
        nonlocal glob_calls
        glob_calls += ours(path)
        return real_glob(path, pattern)

    def counted_iterdir(path):
        nonlocal directory_scans
        directory_scans += ours(path)
        return real_iterdir(path)

    monkeypatch.setattr(tracing.frontmatter, "load", counted_load)
    monkeypatch.setattr(type(model), "glob", counted_glob)
    monkeypatch.setattr(type(model), "iterdir", counted_iterdir)
    assert tracing._model_operation_read_only("MOD-004", "read_element")
    cold_scans = directory_scans
    for _ in range(2950):
        assert tracing._model_operation_read_only("MOD-004", "read_element")
    assert calls == 1
    assert glob_calls == 1
    assert directory_scans == cold_scans


@pytest.mark.asyncio
@verifies("COM-1446", note="supply the product model absent from a public snapshot.")
async def test_model_operation_read_only_performance_metrics_and_card_semantics_2950(
    tmp_path,
    monkeypatch,
):
    """Exercise real storage, metrics and a design card with both lookup paths.

    This isolated data test establishes semantic equivalence and bounds
    declaration work. Live workers/HTTP/page budgets need stand verification.
    """
    import inspect
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    import src.tracing as tracing
    from src.agents.tools import run_metrics_tool
    from src.config.engine import MethodologyEngine
    from src.config.methodology import Methodology
    from src.journal.store import append_op_event
    from src.mcp.journal_tools import element_view
    from src.storage.filesystem import FilesystemStorage

    monkeypatch.chdir(tmp_path)
    # The fixture model holds only the measured elements, not those whose
    # operations the metrics run calls (COM-546: soft mode does not refuse them).
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    modules = tmp_path / "aspects" / "modules"
    modules.mkdir(parents=True)
    declaration = modules / "MOD-004.md"
    declaration.write_text(
        "---\nid: MOD-004\naspect: modules\nelement_type: module\ntitle: Storage\n"
        "status: reviewed\noperations:\n- name: read_element\n  read_only: true\n---\n"
    )
    monkeypatch.setattr(tracing, "_PRODUCT_ROOT", tmp_path)
    for index in range(2948):
        eid = f"MOD-{index + 1000}"
        (modules / f"{eid}.md").write_text(
            f"---\nid: {eid}\naspect: modules\nelement_type: component\n"
            f"title: Component {index}\nstatus: {'reviewed' if index % 2 else 'draft'}\n"
            "parent: MOD-004\n---\n"
        )
    metrics = tmp_path / "aspects" / "metrics"
    metrics.mkdir()
    (metrics / "GAU-900.md").write_text(
        "---\nid: GAU-900\naspect: metrics\nelement_type: gauge\ntitle: Reads\n"
        "status: reviewed\nrelationships:\n  measures:\n  - role: measures\n    target: MOD-004\n---\n"
    )
    append_op_event(
        tmp_path,
        {
            "ts": (datetime.now(UTC) - timedelta(seconds=30)).isoformat(),
            "element_id": "MOD-004",
            "operation": "read_element",
            "event": "op/finished",
            "level": "debug",
            "message": "read",
            "run_id": "fixture",
            "outcome": "ok",
            "host": "default",
            "origin": "live",  # COM-2423: only live events count in rollups
        },
    )
    storage = FilesystemStorage(tmp_path)
    assert len(storage.list_all()) == 2950
    cached_lookup = tracing._model_operation_read_only
    monkeypatch.setattr(
        tracing, "_model_operation_read_only", _uncached_read_only_declaration
    )
    expected_metrics = await run_metrics_tool(storage, "default")
    engine = MethodologyEngine(Methodology(name="tracing-regression"))
    expected_engine_metrics = engine.compute_metrics(storage).model_dump()
    expected_card = element_view(tmp_path, storage, element_id="MOD-1000")
    assert expected_metrics["total_elements"] == 2950
    assert expected_engine_metrics["total_elements"] == 2950
    assert expected_metrics["runtime_values"]["GAU-900"] == 1
    assert expected_card["available"] is True

    monkeypatch.setattr(tracing, "_model_operation_read_only", cached_lookup)
    tracing._stat_cache_entries.clear()
    metadata_loads = 0
    real_load = tracing.frontmatter.load
    product_declaration = tracing._find_element_path(
        tracing._aspects_root_for_project(tracing._product_root()), "MOD-004"
    )

    def count_metadata_loads(file, *args, **kwargs):
        nonlocal metadata_loads
        # Trace-level polling also reads this file periodically. Count only
        # the operation-declaration lookup, leaving those semantics intact.
        if (
            isinstance(file, Path)
            and file == product_declaration
            and inspect.currentframe().f_back.f_code.co_name
            == "_read_only_declarations"
        ):
            metadata_loads += 1
        return real_load(file, *args, **kwargs)

    monkeypatch.setattr(tracing.frontmatter, "load", count_metadata_loads)
    for _ in range(2):
        assert await run_metrics_tool(storage, "default") == expected_metrics
        assert engine.compute_metrics(storage).model_dump() == expected_engine_metrics
        assert element_view(tmp_path, storage, element_id="MOD-1000") == expected_card
    assert metadata_loads == 1


@verifies("COM-1446", note="a foreign project key never skips a product mark.")
def test_implements_checks_product_model_for_foreign_project(monkeypatch, tmp_path):
    """"""
    from src import tracing

    (tmp_path / "aspects" / "modules").mkdir(parents=True)
    (tmp_path / "aspects" / "modules" / "MOD-001.md").write_text(
        "---\nid: MOD-001\n---\n"
    )
    (tmp_path / "project.yaml").write_text("key: some-foreign-project\n")
    product = tmp_path / "product"
    modules = product / "aspects" / "modules"
    modules.mkdir(parents=True)
    (modules / "MOD-001.md").write_text("---\nid: MOD-001\n---\n")
    monkeypatch.setattr(tracing, "_PRODUCT_ROOT", product)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")

    assert tracing._model_has_element("COM-9999", product_mark=True) is False
    with pytest.warns(UserWarning, match="COM-9999.*not in the model"):
        tracing.implements("COM-9999")(lambda: 1)


@verifies("COM-546", note="decorated function is retrievable by its address.")
def test_implements_registers_operation_and_get_implementation_finds_it(
    monkeypatch, op_events
):
    """"""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    fn = tracing.implements("COM-9996.ok")(lambda: 1)
    assert tracing.get_implementation("COM-9996.ok") is fn
    assert tracing.get_implementation("COM-9996.absent") is None


@verifies("COM-546", note="strict mode fails the import, soft mode warns.")
def test_implements_address_check_strict_raises_soft_warns(monkeypatch, op_events):
    """"""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: False)
    monkeypatch.setattr(tracing, "_model_has_element", lambda e, **kw: False)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    with pytest.raises(ValueError, match="COM-9996.missing"):
        tracing.implements("COM-9996.missing")(lambda: 1)
    assert tracing.get_implementation("COM-9996.missing") is None

    # SRC-1729 (one place names an operation): an existing element that does not list
    # the operation only warns, even in strict mode.
    monkeypatch.setattr(tracing, "_model_has_element", lambda e, **kw: True)
    with pytest.warns(UserWarning, match="COM-9996.unlisted"):
        unlisted = tracing.implements("COM-9996.unlisted")(lambda: 1)
    assert tracing.get_implementation("COM-9996.unlisted") is unlisted

    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with pytest.warns(UserWarning, match="COM-9996.missing"):
        fn = tracing.implements("COM-9996.missing")(lambda: 1)
    assert tracing.get_implementation("COM-9996.missing") is fn


@verifies("COM-546", note="on a project whose MOD-004 is a different element,")
def test_implements_foreign_project_no_warning(monkeypatch, tmp_path):
    """
    the product's mark MOD-004.read_element prints no warning; on the product's
    own model a wrong operation still warns."""
    import warnings as _warnings

    from src import tracing

    product = tmp_path / "product"
    (product / "aspects" / "modules").mkdir(parents=True)
    (product / "aspects" / "modules" / "MOD-004.md").write_text(
        "---\nid: MOD-004\noperations:\n  - name: read_element\n    read_only: true\n---\n"
    )
    foreign = tmp_path / "site"
    (foreign / "aspects" / "modules").mkdir(parents=True)
    (foreign / "aspects" / "modules" / "MOD-004.md").write_text(
        "---\nid: MOD-004\ntitle: Site pages\n---\n"
    )
    (foreign / "project.yaml").write_text("key: site-project\n")
    monkeypatch.chdir(foreign)
    monkeypatch.setattr(tracing, "_PRODUCT_ROOT", product)
    monkeypatch.setattr(tracing, "_process_project", foreign)
    monkeypatch.setattr(tracing, "_operation_registry", {})
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")

    with _warnings.catch_warnings(record=True) as caught:
        _warnings.simplefilter("always")
        tracing.implements("MOD-004.read_element")(lambda: 1)
    assert not [w for w in caught if "@implements" in str(w.message)]

    with pytest.warns(
        UserWarning, match="no operation 'no_such_op' on element 'MOD-004'"
    ):
        tracing.implements("MOD-004.no_such_op")(lambda: 1)


@verifies("COM-546", note="decorator with several ids and a note; addresses record")
def test_implements_decorator_only_marker(monkeypatch):
    """
    per call, plain ids do not; implements_module and verifies exist."""
    from src import tracing

    real_start_span = tracing.start_span
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    monkeypatch.setattr(tracing, "_check_ids", lambda ids: None)
    monkeypatch.setattr(tracing, "_operation_registry", {})
    spans = []

    class _Span:
        def __init__(self, address, *a, **k):
            spans.append(address)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(tracing, "start_span", _Span)

    @tracing.implements("COM-1", "COM-1.op", note="remark")
    def both():
        return 1

    @tracing.implements("COM-2")
    def plain():
        return 2

    assert both() == 1 and plain() == 2
    assert spans == ["COM-1.op"]
    assert both.__implements_ids__ == ("COM-1", "COM-1.op")
    assert both.__implements_note__ == "remark"
    assert tracing.operation_registry()["COM-1.op"] is both
    assert plain.__emits_op_events__ is False

    @tracing.verifies("COM-1")
    def checks():
        pass

    assert checks.__verifies__ == ("COM-1",)
    tracing.implements_module("COM-3")
    assert tracing.implements_module.__name__ == "implements_module"

    # Plain ids return the original function, with no call wrapper.
    original = lambda: 3
    assert tracing.implements("COM-4")(original) is original
    monkeypatch.setattr(tracing, "start_span", real_start_span)
    monkeypatch.setattr(tracing, "_model_operation_read_only", lambda *a, **k: False)
    events = []
    monkeypatch.setattr(
        tracing,
        "finish_operation_event",
        lambda event, outcome, *a, **k: events.append((event, outcome, k)),
    )

    @tracing.implements("COM-5.run")
    def operation(fail=False):
        if fail:
            raise RuntimeError("failed")
        return 5

    assert operation() == operation() == 5
    with pytest.raises(RuntimeError, match="failed"):
        operation(True)
    # Other marked operations (e.g. a journal connection) may finish meanwhile.
    own = [e for e in events if e[2].get("address") == "COM-5.run"]
    assert [(event, outcome) for event, outcome, _ in own] == [
        ("op/finished", "ok"),
        ("op/finished", "ok"),
        ("op/failed", "error"),
    ]
    assert all(fields["trace_level"] == "trace" for _, _, fields in own)


@verifies("COM-546")
def test_read_only_declaration(monkeypatch):
    """read_only is declared in the decorator; a get_/list_ name prefix never implies it."""
    from src import tracing

    monkeypatch.setattr(tracing, "_check_ids", lambda ids: None)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: True)
    monkeypatch.setattr(tracing, "_operation_registry", {})
    monkeypatch.setattr(tracing, "_model_operation_read_only", lambda *a, **k: False)
    events = []
    monkeypatch.setattr(
        tracing,
        "finish_operation_event",
        lambda event, outcome, *a, **k: events.append(k),
    )

    @tracing.implements("COM-6.declared", read_only=True)
    def declared():
        return 1

    @tracing.implements("COM-6.get_by_name")
    def get_by_name():
        return 2

    assert declared() == 1 and get_by_name() == 2
    own = {
        k["address"]: k.get("level")
        for k in events
        if k.get("address", "").startswith("COM-6.")
    }
    assert own["COM-6.declared"] == "debug"
    assert own["COM-6.get_by_name"] is None


@verifies("COM-546")
def test_implements_strict_soft_mode(monkeypatch):
    """Strict raises for an id absent from the product's model; soft only warns."""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: False)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    with pytest.raises(ValueError, match="element not in the model"):
        tracing.implements("COM-999999")(lambda: 1)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with pytest.warns(UserWarning, match="element not in the model"):
        tracing.implements("COM-999999")(lambda: 1)


@verifies(
    "COM-2564", note="a source id is rejected in strict mode, warned in lenient mode."
)
def test_implements_rejects_source_id(monkeypatch, op_events):
    """"""
    import warnings

    from src import tracing

    monkeypatch.setattr(tracing, "_derived_elements", lambda s: ["COM-9996"])
    monkeypatch.setattr(tracing, "_marker_warnings", [])
    monkeypatch.setattr(tracing, "_SOURCE_MARKERS_STRICT", True)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    with pytest.raises(
        ValueError, match=r"SRC-BUG-1.*COM-9996|COM-9996.*SRC-BUG-1"
    ) as exc:
        tracing.implements("SRC-BUG-1")(lambda: 1)
    assert ".py" in str(exc.value)
    with pytest.raises(ValueError, match="SRC-BUG-1"):
        tracing.verifies("SRC-BUG-1")(lambda: 1)

    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with pytest.warns(UserWarning, match="SRC-BUG-1"):
        fn = tracing.implements("SRC-BUG-1")(lambda: 1)
        tracing.report_marker_warnings()
    assert callable(fn)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        tracing.verifies("SRC-BUG-1")(lambda: 1)
        tracing.report_marker_warnings()
    assert any("SRC-BUG-1" in str(w.message) for w in caught)


@verifies(
    "COM-2564", note="the code index never sees a source as an implementation target."
)
def test_no_source_id_in_markers(monkeypatch, op_events):
    """"""
    from src import tracing

    monkeypatch.setattr(tracing, "_marker_warnings", [])
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with pytest.warns(UserWarning, match="SRC-BUG-1"):
        fn = tracing.implements("SRC-BUG-1", "COM-9996")(lambda: 1)
        tracing.report_marker_warnings()
    assert fn.__implements_ids__ == ("COM-9996",)
    assert fn.__implements__ == "COM-9996"
    with pytest.warns(UserWarning, match="SRC-BUG-1"):
        check = tracing.verifies("SRC-BUG-1", "COM-9996")(lambda: 1)
        tracing.report_marker_warnings()
    assert check.__verifies__ == ("COM-9996",)


@verifies("COM-2564", note="no marker call in src/ or plugins/ names a source id.")
def test_no_source_id_in_markers_scans_src_and_plugins():
    """No decorator or implements_module call in src/ or plugins/ names a SRC-* id."""
    from tests.test_source_marker_rejection import test_no_marker_call_names_a_source_id

    test_no_marker_call_names_a_source_id()


@pytest.mark.parametrize("marker", ["implements", "implements_module", "verifies"])
@verifies("COM-2564")
def test_implements_no_storage_build(monkeypatch, marker):
    """An import-time marker check never builds storage, opens a journal or discovers plugins.

    Only calls from the decorating thread count: the op-event writer thread builds the
    product index on its own first write (HOST-sn1's fresh checkout overlaps this test).
    """
    from src import hooks, tracing
    from src.journal import store
    from src.storage import filesystem

    attempted = []
    marking_thread = threading.current_thread()

    def forbidden(*args, **kwargs):
        if threading.current_thread() is marking_thread:
            attempted.append(True)
        raise AssertionError("marker checks must use only already-held storage")

    tracing.drain_op_events(60)
    monkeypatch.setattr(filesystem, "_shared_storage_cache", {})
    monkeypatch.setattr(filesystem, "FilesystemStorage", forbidden)
    monkeypatch.setattr(filesystem, "shared_storage", forbidden)
    monkeypatch.setattr(store, "load_events", forbidden)
    monkeypatch.setattr(hooks, "get_plugins", forbidden)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    with pytest.raises(ValueError, match="SRC-BUG-1"):
        declaration = getattr(tracing, marker)("SRC-BUG-1")
        if marker != "implements_module":
            declaration(lambda: 42)
    assert attempted == []


@pytest.mark.parametrize("module", _smoke_entry_modules())
@verifies("COM-2564")
def test_import_smoke(module):
    """Each entry point (core, then every checkout plugin's loop entry) imports first in its own
    process, and every checkout plugin registers."""
    from tests.test_source_marker_rejection import (
        test_first_import_in_fresh_interpreter,
    )

    test_first_import_in_fresh_interpreter(module)


@verifies("COM-2600", note="three source markers give one warning carrying the count.")
def test_marker_warning_once_per_process(monkeypatch, op_events):
    """"""
    import warnings

    from src import tracing

    monkeypatch.setattr(tracing, "_marker_warnings", [])
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for _ in range(3):
            tracing.implements("SRC-BUG-1", "COM-9996")(lambda: 1)
        assert not caught
        assert tracing.report_marker_warnings() == 3
        assert tracing.report_marker_warnings() == 0
    assert len(caught) == 1
    assert "3 source marker" in str(caught[0].message)


@verifies("COM-547", note="success emits exactly op/started + op/finished.")
def test_marked_call_emits_started_and_finished(monkeypatch, op_events):
    """"""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    assert tracing.implements("COM-9996.ok")(lambda: 42)() == 42
    assert [name for name, _ in op_events] == ["op/started", "op/finished"]
    for _, fields in op_events:
        assert fields["element_id"] == "COM-9996"
        assert fields["operation"] == "ok"
    finished = op_events[1][1]
    assert finished["outcome"] == "ok"
    assert finished["duration_ms"] >= 0


@verifies("COM-547", note="exception emits op/started + op/failed, re-raised.")
def test_marked_call_emits_started_and_failed_and_reraises(monkeypatch, op_events):
    """"""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)

    def boom():
        raise RuntimeError("bad")

    with pytest.raises(RuntimeError, match="bad"):
        tracing.implements("COM-9996.boom")(boom)()
    assert [name for name, _ in op_events] == ["op/started", "op/failed"]
    failed = op_events[1][1]
    assert failed["element_id"] == "COM-9996"
    assert failed["operation"] == "boom"
    assert failed["outcome"] == "error"
    assert failed["duration_ms"] >= 0


@verifies("COM-547.emit_op_event", note="a direct call with a plain element id")
def test_direct_emit_with_plain_id_records_event(op_events, _in_model):
    """
    records the event name, level, message and payload."""
    from src import tracing

    tracing.emit_op_event(
        "cache/miss",
        "info",
        "cache missed",
        {"key": "k"},
        element_id="COM-9996",
        operation="op",
    )
    assert len(op_events) == 1
    name, fields = op_events[0]
    assert name == "cache/miss"
    assert fields["element_id"] == "COM-9996"
    assert fields["operation"] == "op"
    assert fields["level"] == "info"
    assert fields["message"] == "cache missed"
    assert _bare(fields["payload"]) == {"key": "k"}
    assert fields["writer_id"] == {"revision": fields["payload"]["build_revision"]}


@verifies("COM-547.emit_op_event", note="`<ELEMENT>.<operation>` also records")
def test_direct_emit_with_operation_address_records_operation(op_events, _in_model):
    """
    the operation name."""
    from src import tracing

    tracing.emit_op_event("cache/miss", "warn", "m", element_id="COM-9996.ok")
    name, fields = op_events[0]
    assert name == "cache/miss"
    assert fields["element_id"] == "COM-9996"
    assert fields["operation"] == "ok"
    assert fields["level"] == "warn"


@verifies("COM-547.emit_op_event", note="no id and no @implements marker -> error.")
def test_direct_emit_without_element_id_is_rejected(op_events, _in_model):
    """"""
    from src import tracing

    with pytest.raises(ValueError, match="element id required"):
        tracing.emit_op_event("cache/miss", "info", "m", operation="op")
    assert op_events == []


@verifies("COM-547.emit_op_event", note="inside a marked function the element")
def test_direct_emit_picks_up_implements_id(op_events, _in_model):
    """
    id and operation come from its @implements."""
    from src import tracing

    def body():
        tracing.emit_op_event("cache/miss", "info", "m")

    try:
        tracing.implements("COM-9996.ok")(body)()
    finally:
        tracing._operation_registry.pop("COM-9996.ok", None)
    direct = [f for n, f in op_events if n == "cache/miss"]
    assert len(direct) == 1
    assert direct[0]["element_id"] == "COM-9996"
    assert direct[0]["operation"] == "ok"


@verifies("COM-547.emit_op_event", note="an id absent from the model is an")
def test_direct_emit_unknown_id_fails_in_strict_mode(monkeypatch, op_events):
    """
    error in strict mode."""
    from src import tracing

    monkeypatch.setattr(tracing, "_model_has_element", lambda *args, **kwargs: False)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    with pytest.raises(ValueError, match="COM-9995"):
        tracing.emit_op_event(
            "cache/miss", "info", "m", element_id="COM-9995", operation="op"
        )
    assert op_events == []


@verifies("COM-547.emit_op_event", note="debug set on a module with a ttl; a")
def test_direct_debug_event_under_module_level_stored_until_ttl(
    monkeypatch, tmp_path, op_events, _in_model
):
    """
    direct debug event from a component under it is stored, and after the ttl
    expires it is not."""
    from src import tracing
    from src.storage.trace_config import set_trace

    modules = tmp_path / "aspects" / "modules"
    modules.mkdir(parents=True)
    (modules / "MOD-9990.md").write_text("---\nid: MOD-9990\n---\n")
    (modules / "COM-9990.md").write_text("---\nid: COM-9990\nparent: MOD-9990\n---\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPEC_EDITOR_HOST", "default")
    monkeypatch.setattr(tracing, "get_trace", _REAL_GET_TRACE)
    monkeypatch.setattr(tracing, "_model_trace_cache", {})
    monkeypatch.setattr(tracing, "_host_trace_cache", {})
    monkeypatch.setattr(tracing, "_op_trace_levels", {})
    monkeypatch.setattr(tracing, "_ancestor_chain_cache", {})
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)

    def _own_events():
        return [
            name
            for name, fields in op_events
            if name == "cache/miss" and fields.get("element_id") == "COM-9990"
        ]

    tracing._element_and_ancestors("COM-9990")
    set_trace(tmp_path, element="MOD-9990", host="default", level="debug", ttl=0.3)
    tracing.emit_op_event(
        "cache/miss", "debug", "m", element_id="COM-9990", operation="op"
    )
    assert _own_events() == ["cache/miss"]

    time.sleep(0.4)
    tracing.emit_op_event(
        "cache/miss", "debug", "m", element_id="COM-9990", operation="op"
    )
    assert len(_own_events()) == 1


@verifies("COM-547.emit_op_event", note="a recorded event carries the HOST-* id")
def test_direct_event_records_host_field(monkeypatch, op_events, _in_model):
    """
    of the host the code runs on in the `host` field."""
    from src import tracing

    monkeypatch.setenv("SPEC_EDITOR_HOST", "HOST-local")
    tracing.emit_op_event("x/y", "warn", "m", element_id="COM-9996", operation="op")
    tracing.emit_op_event(
        "x/y", "warn", "m", element_id="COM-9996", host="HOST-prod", operation="op"
    )
    assert [f["host"] for _, f in op_events] == ["HOST-local", "HOST-prod"]


@verifies("COM-547", note="level «warning» is recorded as «warn».")
def test_level_spelling_warn_only(monkeypatch, op_events, _in_model):
    """"""
    from src import tracing

    tracing.emit_op_event(
        "cache/miss", "warning", "m", element_id="COM-9995", operation="op"
    )
    assert [rec["level"] for _, rec in op_events] == ["warn"]


@verifies("COM-556.emit_op_event", note="a delivery event always reaches the")
def test_delivery_event_op_row_only_when_trace_asks(monkeypatch, tmp_path, _in_model):
    """
    journal store runtime/events.db at every trace level; its op_events row in
    runtime/op_events.db appears only when the trace level asks."""
    import sqlite3

    from src import tracing
    from src.journal import store

    project = _store_project(tmp_path)
    monkeypatch.chdir(project)

    def emit(level):
        tracing.emit_op_event(
            "task/claimed",
            "info",
            "claimed",
            {"task": "T-1"},
            element_id="COM-9996",
            operation="op",
            delivery=True,
            trace_level=level,
            project_path=str(project),
        )
        tracing._op_event_queue.join()

    def op_rows():
        path = store.op_db_path(project)
        if not path.is_file():
            return 0
        conn = sqlite3.connect(path)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM op_events WHERE event = 'task/claimed'"
            ).fetchone()[0]
        finally:
            conn.close()

    def journal_rows():
        return [e for e in store.load_events(project) if e.kind == "task/claimed"]

    emit(None)
    assert len(journal_rows()) == 1
    assert op_rows() == 0
    emit("info")
    assert len(journal_rows()) == 2
    assert op_rows() == 1


@verifies("COM-838", note="with the option on, an address-marked function")
def test_begin_end_option_on_emits_for_operation_address(
    monkeypatch, op_events, _in_model
):
    """
    emits op/started + op/finished, the end event carrying duration and outcome;
    a plain-id marker emits no operation event."""
    from src import tracing

    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    monkeypatch.setattr(tracing, "_check_operation_address", lambda a: None)
    assert tracing.implements("COM-9996.op")(lambda: 7)() == 7
    assert [name for name, _ in op_events] == ["op/started", "op/finished"]
    assert op_events[1][1]["outcome"] == "ok"
    assert op_events[1][1]["duration_ms"] >= 0
    op_events.clear()
    assert tracing.implements("COM-9996")(lambda: 7)() == 7
    assert op_events == []


@verifies("COM-838", note="with the option off (the default) no start event")
def test_begin_end_option_off_by_default_keeps_direct_events(
    monkeypatch, op_events, _in_model
):
    """
    is produced; the operation's finish and admitted direct events are recorded."""
    from src import tracing

    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    assert tracing._log_begin_end_enabled() is False

    def body():
        tracing.emit_op_event("step/admitted", "info", "kept", operation="op")
        tracing.emit_op_event("step/dropped", "debug", "filtered", operation="op")
        return 1

    assert tracing.implements("COM-9996.op")(body)() == 1
    assert [name for name, _ in op_events] == ["step/admitted", "op/finished"]
    assert op_events[0][1]["element_id"] == "COM-9996"


@verifies("COM-838", note="with the begin/end option off, a successful call")
def test_end_event_stored_with_outcome_when_begin_end_option_off(
    monkeypatch, tmp_path, _in_model
):
    """
    stores op/finished with outcome ok and a raising call stores op/failed
    with outcome error; both carry the duration."""
    import sqlite3

    from src import tracing

    project = _store_project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: "info")

    def boom():
        raise KeyError("missing")

    try:
        assert tracing.implements("COM-9996.ok")(lambda: 5)() == 5
        with pytest.raises(KeyError):
            tracing.implements("COM-9996.boom")(boom)()
    finally:
        tracing._operation_registry.pop("COM-9996.ok", None)
        tracing._operation_registry.pop("COM-9996.boom", None)
    tracing._op_event_queue.join()

    conn = sqlite3.connect(project_runtime_dir(project) / "op_events.db")
    rows = conn.execute(
        "SELECT event, operation, outcome, duration_ms FROM op_events ORDER BY rowid"
    ).fetchall()
    conn.close()
    assert [r[:3] for r in rows] == [
        ("op/finished", "ok", "ok"),
        ("op/failed", "boom", "error"),
    ]
    assert all(r[3] is not None and r[3] >= 0 for r in rows)
