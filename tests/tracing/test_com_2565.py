import sys as _sys
from pathlib import Path as _Path

import pytest

from src.tracing import verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _touch_with, _write_operation_modules


@verifies(
    "COM-2565",
    note="one list: code names once, the model keeps the rest, origin on each entry.",
)
def test_code_decorator_operation():
    from src.mcp.operation_list import build_operation_list
    from src.storage.models import Element

    element = Element(
        id="COM-9997",
        aspect="modules",
        element_type="component",
        title="Runtime",
        attributes={
            "operations": [{"name": "run", "description": "Runs it."}, {"name": "stop"}]
        },
    )
    listed = build_operation_list(
        element, {"COM-9997.run", "COM-9997.start", "COM-1.other"}
    )
    assert [op["name"] for op in listed] == ["run", "start", "stop"]
    by_name = {op["name"]: op for op in listed}
    assert (
        by_name["run"]["origin"] == "code"
        and by_name["run"]["description"] == "Runs it."
    )
    assert by_name["start"]["origin"] == "code"
    assert by_name["stop"]["origin"] == "planned"
    assert build_operation_list(element, None)[0]["origin"] == "model"


@verifies(
    "COM-2565", note="inputs and output of a code operation come from the function."
)
def test_code_decorator_operation_signature(tmp_path):
    from src.mcp.operation_list import build_operation_list, code_operation_addresses
    from src.storage.models import Element

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mod_x.py").write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.do_it')\n"
        "def do_it(a, b: int) -> str:\n    return ''\n"
    )
    element = Element(
        id="COM-9997", aspect="modules", element_type="component", title="X"
    )
    (op,) = build_operation_list(element, code_operation_addresses(tmp_path))
    assert op["name"] == "do_it" and op["origin"] == "code"
    assert op["inputs"] == ["a", "b"] and op["outputs"] == ["str"]


@verifies("COM-2565", note="read_element shows each operation once with its origin.")
def test_operation_origin_in_read_element(tmp_path):
    import asyncio

    from src.agents.tools import read_element
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "runtime.py").write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.run')\n"
        "def run():\n    pass\n"
    )
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="COM-9997",
            aspect="modules",
            element_type="component",
            title="Runtime",
            attributes={"operations": [{"name": "stop"}]},
        )
    )
    operations = asyncio.run(read_element(storage, "COM-9997"))["attributes"][
        "operations"
    ]
    assert [(op["name"], op["origin"]) for op in operations] == [
        ("run", "code"),
        ("stop", "planned"),
    ]


@verifies("COM-2565", note="addresses come from the held index, no time-based cache.")
def test_code_addresses_follow_changed_files(tmp_path):
    import os

    from src.code_index.bindings import refresh_held_index
    from src.mcp import operation_list
    from src.mcp.operation_list import code_operation_addresses

    assert not hasattr(operation_list, "_ADDRESS_CACHE")
    (tmp_path / "src").mkdir()
    module = tmp_path / "src" / "runtime.py"
    module.write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.run')\n"
        "def run():\n    pass\n"
    )
    assert set(code_operation_addresses(tmp_path)) == {"COM-9997.run"}
    module.write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.stop')\n"
        "def stop():\n    pass\n"
    )
    stat = module.stat()
    os.utime(module, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    refresh_held_index(tmp_path)  # the change notification (COM-2590)
    assert set(code_operation_addresses(tmp_path)) == {"COM-9997.stop"}


@verifies("COM-2565", note="a KPI target may name an operation only code has.")
def test_kpi_target_code_only_operation(tmp_path):
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "runtime.py").write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.run')\n"
        "def run():\n    pass\n"
    )
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="COM-9997", aspect="modules", element_type="component", title="Runtime"
        ),
        actor="test",
        intent="create",
    )
    kpi = Element(
        id="KPI-9997",
        aspect="quality",
        element_type="kpi",
        title="Threshold",
        attributes={"target": {"operation": "COM-9997.run", "minimum": 1}},
    )
    storage.write_element(kpi, actor="test", intent="create")
    kpi.attributes["target"]["operation"] = "COM-9997.missing"
    with pytest.raises(ValueError, match="unknown operation address"):
        storage.write_element(kpi, actor="test", intent="update")


@verifies(
    "COM-2565", note="a second call after one changed file re-parses only that file."
)
def test_operation_list_incremental_reparse(tmp_path, monkeypatch):
    """A1: build_operation_list over the held index re-parses only the changed file."""
    from src.code_index import bindings
    from src.mcp.operation_list import build_operation_list, code_operation_addresses
    from src.storage.models import Element

    # Only the notification below refreshes: no background walk races it.
    monkeypatch.setattr(bindings, "_REFRESH_MIN_S", float("inf"))
    modules = _write_operation_modules(tmp_path, 5)
    element = Element(
        id="COM-9997", aspect="modules", element_type="component", title="Runtime"
    )
    parsed: list[str] = []
    original = bindings._file_bindings

    def spy(path, base):
        parsed.append(path.name)
        return original(path, base)

    monkeypatch.setattr(bindings, "_file_bindings", spy)
    first = build_operation_list(element, code_operation_addresses(tmp_path))
    assert [op["name"] for op in first] == [f"op{i}" for i in range(5)]
    assert sorted(p for p in parsed if p.endswith(".py")) == sorted(
        m.name for m in modules
    )

    parsed.clear()
    _touch_with(
        modules[2],
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.renamed')\n"
        "def renamed():\n    pass\n",
    )
    bindings.refresh_held_index(tmp_path)  # the change notification (COM-2590)
    second = build_operation_list(element, code_operation_addresses(tmp_path))
    assert parsed == ["op2.py"]
    assert {op["name"] for op in second} == {"op0", "op1", "renamed", "op3", "op4"}
    assert all(op["origin"] == "code" for op in second)


@verifies("COM-2565", note="read_element never ast.parses an unchanged file.")
def test_read_element_no_ast_parse_unchanged(tmp_path, monkeypatch):
    """A2: read_element over a large code tree parses no unchanged file again."""
    import ast
    import asyncio

    from src.agents.tools import read_element
    from src.code_index import bindings
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    # Only the notification below refreshes: no background walk races it.
    monkeypatch.setattr(bindings, "_REFRESH_MIN_S", float("inf"))
    modules = _write_operation_modules(tmp_path, 200)
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="COM-9997",
            aspect="modules",
            element_type="component",
            title="Runtime",
            attributes={"operations": [{"name": "planned_op"}]},
        )
    )
    asyncio.run(read_element(storage, "COM-9997"))

    parsed_sources: list[str] = []
    original_parse = ast.parse

    def spy(source, *args, **kwargs):
        parsed_sources.append(source if isinstance(source, str) else "")
        return original_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", spy)
    operations = asyncio.run(read_element(storage, "COM-9997"))["attributes"][
        "operations"
    ]
    assert parsed_sources == []
    assert len(operations) == 201
    assert operations[-1] == {"name": "planned_op", "origin": "planned"}

    changed = (
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.fresh')\n"
        "def fresh():\n    pass\n"
    )
    _touch_with(modules[7], changed)
    bindings.refresh_held_index(tmp_path)  # the change notification (COM-2590)
    operations = asyncio.run(read_element(storage, "COM-9997"))["attributes"][
        "operations"
    ]
    assert parsed_sources == [changed]
    assert "fresh" in {op["name"] for op in operations}
    assert "op7" not in {op["name"] for op in operations}


@verifies(
    "COM-2565",
    "COM-2926",
    note="@implements unwraps third-party wrappers before checking whether the target lies in the product tree.",
)
def test_implements_unwraps_wrapper_for_product_tree_check(tmp_path, monkeypatch):
    import warnings

    import click

    from src import tracing

    aspects = tmp_path / "aspects" / "modules" / "MOD-002"
    aspects.mkdir(parents=True)
    (aspects / "COM-9997.md").write_text("---\nid: COM-9997\ntitle: X\n---\n")
    monkeypatch.setitem(
        tracing._aspects_roots, str(tracing._product_root()), tmp_path / "aspects"
    )
    monkeypatch.setattr(tracing, "_found_elements", {})
    monkeypatch.setattr(tracing, "_missing_elements", {})
    monkeypatch.setattr(tracing, "_operation_registry", {})

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        @tracing.implements("COM-9997.wrapped_op")
        @click.pass_context
        def _wrapped_cmd(ctx):
            return ctx

    user_warnings = [w for w in caught if issubclass(w.category, UserWarning)]
    assert user_warnings == [], [str(w.message) for w in user_warnings]


@verifies(
    "COM-2565",
    note="read_element avoids full-tree walks on bare symbol anchors and full-project scans.",
)
def test_read_element_no_full_tree_walk_on_symbol_anchor(tmp_path, monkeypatch):
    import asyncio
    import os

    from src.agents.tools import read_element
    from src.code_index import bindings
    from src.mcp.operation_list import code_operation_addresses
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, Provenance

    monkeypatch.setattr(bindings, "_REFRESH_MIN_S", float("inf"))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "target.py").write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.run')\n"
        "def run(x: int) -> str:\n"
        "    return str(x)\n"
    )
    (tmp_path / "src" / "other.py").write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-1000.other_op')\n"
        "def other_op() -> None:\n"
        "    pass\n\n"
        "def missing_bare_symbol() -> None:\n"
        "    pass\n"
    )

    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="COM-9998",
            aspect="modules",
            element_type="component",
            title="Dependency",
        )
    )
    storage.write_element(
        Element(
            id="COM-9997",
            aspect="modules",
            element_type="component",
            title="Target",
            provenance=Provenance(symbol="missing_bare_symbol"),
            relationships={"depends_on": [{"role": "dep", "target": "COM-9998"}]},
        )
    )

    # Warm the held index before measuring the read_element request path.
    bindings.held_index(tmp_path)

    held_calls = 0
    original_held_index = bindings.held_index

    def spy_held_index(project_path):
        nonlocal held_calls
        held_calls += 1
        return original_held_index(project_path)

    def forbid_walk(*args, **kwargs):
        raise AssertionError("os.walk must not run on read_element")

    def forbid_list_all(*args, **kwargs):
        raise AssertionError("storage.list_all must not run on read_element")

    monkeypatch.setattr(bindings, "held_index", spy_held_index)
    monkeypatch.setattr(os, "walk", forbid_walk)
    monkeypatch.setattr(storage, "list_all", forbid_list_all)

    result = asyncio.run(read_element(storage, "COM-9997"))

    assert held_calls == 1
    assert result["attributes"]["operations"] == [
        {
            "name": "run",
            "inputs": ["x"],
            "outputs": ["str"],
            "origin": "code",
        }
    ]
    assert result["code_location_anchors"]["is_stale"] is True
    assert result["code_location_anchors"]["stale"] == [
        {
            "anchor": "missing_bare_symbol",
            "kind": "symbol",
            "path": "",
            "symbol": "missing_bare_symbol",
            "reason": "symbol_not_found",
        }
    ]
    assert any(
        entry["kind"] == "marker" and entry["anchor"] == "@implements COM-9997.run"
        for entry in result["code_location_anchors"]["resolved"]
    )
    assert result["has_suspect_relationships"] is False
    assert len(result["relationships"]["depends_on"]) == 1
    assert result["relationships"]["depends_on"][0]["target"] == "COM-9998"

    scoped = code_operation_addresses(tmp_path, element_id="COM-9997")
    assert scoped == {"COM-9997.run": {"inputs": ["x"], "outputs": ["str"]}}


@verifies(
    "COM-2590",
    note="held_index returns the existing held index and schedules _background_refresh on watcher overflow.",
)
def test_held_index_overflow_does_not_walk_synchronously(tmp_path, monkeypatch):
    import asyncio
    import threading

    from src.agents.tools import read_element
    from src.code_index import bindings
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    monkeypatch.setattr(bindings, "_REFRESH_MIN_S", float("inf"))
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    module = src_dir / "runtime.py"
    module.write_text(
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.run')\n"
        "def run():\n    pass\n",
        encoding="utf-8",
    )

    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="COM-9997",
            aspect="modules",
            element_type="component",
            title="Runtime",
        )
    )

    key = str(tmp_path.resolve())
    initial = bindings.held_index(tmp_path)
    assert "COM-9997.run" in initial
    bindings.stop_project_watcher(tmp_path)

    class _OverflowWatcher:
        def __init__(self) -> None:
            self.drains = 0

        def is_active(self) -> bool:
            return True

        def drain(self) -> dict:
            self.drains += 1
            if self.drains == 1:
                return {"overflow": True, "changed": [], "deleted": []}
            return {"overflow": False, "changed": [], "deleted": []}

    watcher = _OverflowWatcher()
    monkeypatch.setitem(
        bindings._WATCHERS,
        key,
        (watcher, [(src_dir.resolve(), tmp_path.resolve())], {".py"}),
    )

    _touch_with(
        module,
        "from src.tracing import implements\n\n\n"
        "@implements('COM-9997.after_overflow')\n"
        "def after_overflow():\n    pass\n",
    )

    caller_tid = threading.get_ident()
    bg_started = threading.Event()
    bg_release = threading.Event()
    bg_done = threading.Event()
    bg_refresh_keys: list[str] = []
    bg_calls: list[tuple[str, int]] = []

    orig_bg_refresh = bindings._background_refresh
    orig_refresh = bindings.refresh_held_index

    def spy_bg_refresh(proj_key: str) -> None:
        bg_refresh_keys.append(proj_key)
        orig_bg_refresh(proj_key)

    def spy_refresh(project_path):
        tid = threading.get_ident()
        if tid == caller_tid:
            raise AssertionError(
                "refresh_held_index must not run synchronously on watcher overflow"
            )
        bg_calls.append((str(project_path), tid))
        bg_started.set()
        assert bg_release.wait(timeout=5.0), "background refresh was not released"
        try:
            return orig_refresh(project_path)
        finally:
            bg_done.set()

    monkeypatch.setattr(bindings, "_background_refresh", spy_bg_refresh)
    monkeypatch.setattr(bindings, "refresh_held_index", spy_refresh)

    try:
        result = asyncio.run(read_element(storage, "COM-9997"))
        operations = result["attributes"]["operations"]
        assert [(op["name"], op["origin"]) for op in operations] == [("run", "code")]
        assert watcher.drains == 1

        assert bg_started.wait(timeout=5.0), "_background_refresh was not scheduled"
        assert bg_refresh_keys == [key]
        assert len(bg_calls) == 1
        assert bg_calls[0][1] != caller_tid

        bg_release.set()
        assert bg_done.wait(timeout=5.0), "background refresh did not finish"

        refreshed = bindings.held_index(tmp_path)
        assert "COM-9997.after_overflow" in refreshed
        assert "COM-9997.run" not in refreshed
    finally:
        bg_release.set()
        bindings._HELD.pop(key, None)
        bindings._REFRESHED_AT.pop(key, None)
        for stale in [k for k in list(bindings._HELD_FILES) if k[0] == key]:
            bindings._HELD_FILES.pop(stale, None)
