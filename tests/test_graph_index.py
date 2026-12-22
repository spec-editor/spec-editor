import importlib.util
import re
from pathlib import Path

import pytest

from src.tracing import verifies

ROOT = Path(__file__).resolve().parent.parent
_PATTERN = re.compile(r"\b(GraphIndex|graph_index|GraphBackend)\b")


@verifies(
    "COM-2669", note="no GraphIndex over element files remains; one storage component."
)
def test_graph_index_removed():
    """"""
    assert importlib.util.find_spec("src.graph_index") is None
    from src.storage.filesystem import FilesystemStorage

    # the index-freshness walk is gone; no graph index hangs off FilesystemStorage
    assert not hasattr(FilesystemStorage, "graph_index")
    assert not hasattr(FilesystemStorage, "_graph_index")

    offenders = []
    for base in ("src", "plugins"):
        for path in (ROOT / base).rglob("*.py"):
            if any(p in {"node_modules", ".venv", "__pycache__"} for p in path.parts):
                continue
            if _PATTERN.search(path.read_text(encoding="utf-8", errors="ignore")):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []

    from src.storage.adapter import StorageAdapter
    from src.storage.graph_storage import GraphStorage

    assert issubclass(GraphStorage, StorageAdapter)
    assert issubclass(FilesystemStorage, StorageAdapter)


@verifies("COM-2667", note="write_element and every other StorageAdapter operation")
def test_graph_storage_no_file_walk(tmp_path, monkeypatch):
    """
    of GraphStorage run with no element file walk; the revision is the DB
    transaction counter (E1)."""
    import glob
    import os
    import threading

    from src.storage.adapter import StorageAdapter
    from src.storage.graph_storage import GraphStorage
    from src.storage.models import Element, RelationshipEntry
    from src.tracing import drain_op_events

    # an element file on disk that a walking implementation would pick up
    (tmp_path / "aspects" / "modules").mkdir(parents=True)
    (tmp_path / "aspects" / "modules" / "MOD-777.md").write_text(
        "---\nid: MOD-777\ntitle: On disk\n---\nfile body\n", encoding="utf-8"
    )

    storage = GraphStorage(tmp_path, db_path=str(tmp_path / "g.lbdb"))
    try:
        # the op-event writer thread may build its own index: let it finish and
        # record only walks made from this (the test's) thread
        drain_op_events(60)
        me = threading.get_ident()
        walks: list[str] = []

        def _forbid(name, real):
            def wrapper(*a, **kw):
                if threading.get_ident() == me:
                    walks.append(name)
                return real(*a, **kw)

            return wrapper

        for owner, attr in (
            (Path, "rglob"),
            (Path, "glob"),
            (Path, "iterdir"),
            (Path, "read_text"),
            (os, "walk"),
            (os, "scandir"),
            (os, "listdir"),
            (glob, "glob"),
            (glob, "iglob"),
        ):
            monkeypatch.setattr(
                owner,
                attr,
                _forbid(
                    f"{getattr(owner, '__name__', owner)}.{attr}", getattr(owner, attr)
                ),
            )

        def el(eid, title, aspect="a", **kw):
            return Element(
                aspect=aspect, element_type="module", id=eid, title=title, **kw
            )

        rev0 = storage.revision_number()
        assert storage.current_revision() == str(rev0)

        # write_element and every StorageAdapter operation
        assert (
            storage.write_element(el("MOD-001", "One", content="hello body")).element_id
            == "MOD-001"
        )
        assert storage.revision_number() == rev0 + 1
        new_id = storage.allocate_id("MOD")
        assert new_id == "MOD-002"
        with storage.batch_write():
            storage.write_element(
                el(
                    new_id,
                    "Two",
                    aspect="b",
                    parent="MOD-001",
                    relationships={
                        "uses": [RelationshipEntry(role="uses", target="MOD-001")]
                    },
                )
            )
        assert storage.revision_number() == rev0 + 2
        with storage.parent_update_lock():
            assert storage.read_element("MOD-001").children == ["MOD-002"]
        assert storage.exists("MOD-002") and not storage.exists("MOD-777")
        assert [s.id for s in storage.list_all()] == ["MOD-001", "MOD-002"]
        assert [s.id for s in storage.list_all(offset=1, limit=1)] == ["MOD-002"]
        assert [s.id for s in storage.list_aspect("b")] == ["MOD-002"]
        assert storage.count_all() == 2 and storage.count_aspect("a") == 1
        assert [s.id for s in storage.find_related("MOD-001")] == ["MOD-002"]
        assert [s.id for s in storage.search("BODY")] == ["MOD-001"]
        assert storage.search("file body") == []  # the file on disk is not read
        assert storage.get_element_path("MOD-001") is None
        assert storage.get_element_paths() == {}
        assert storage.refresh_if_changed() is False
        # reads leave the transaction counter alone
        assert storage.revision_number() == rev0 + 2
        storage.delete_element("MOD-002")
        assert not storage.exists("MOD-002")
        assert storage.read_element("MOD-001").children == []
        assert storage.revision_number() == rev0 + 3

        assert walks == []
    finally:
        monkeypatch.undo()
        storage.close()

    # every abstract StorageAdapter operation is implemented by GraphStorage itself
    abstract = getattr(StorageAdapter, "__abstractmethods__", frozenset())
    assert all(name in GraphStorage.__dict__ for name in abstract)


def _seed_model(project: Path) -> None:
    """A small FilesystemStorage (.md) model: two aspects, a parent, a link."""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, RelationshipEntry

    fs = FilesystemStorage(project)
    fs.write_element(
        Element(
            aspect="modules",
            element_type="module",
            id="MOD-001",
            title="Billing",
            content="charges the customer",
        )
    )
    fs.write_element(
        Element(
            aspect="modules",
            element_type="component",
            id="COM-001",
            title="Invoice",
            parent="MOD-001",
            content="renders an invoice",
        )
    )
    fs.write_element(
        Element(
            aspect="requirements",
            element_type="requirement",
            id="REQ-001",
            title="Invoices are exact",
            content="totals round to cents",
            relationships={
                "implemented_by": [
                    RelationshipEntry(role="implemented_by", target="COM-001")
                ]
            },
        )
    )


@verifies("COM-2668", note="select_storage_backend returns FilesystemStorage or")
def test_backend_selected_by_config(tmp_path):
    """
    GraphStorage by config, and the .md format round-trips for git (E2)."""
    from src.storage.adapter import StorageAdapter
    from src.storage.backend import _load_model, select_storage_backend
    from src.storage.filesystem import FilesystemStorage
    from src.storage.graph_storage import GraphStorage

    project = tmp_path / "project"
    project.mkdir()

    # default (no env, no local.yaml): FilesystemStorage
    store = select_storage_backend(project, env={})
    assert type(store) is FilesystemStorage and isinstance(store, StorageAdapter)

    # local.yaml selects the graph backend
    (project / "local.yaml").write_text("storage_backend: graph\n", encoding="utf-8")
    store = select_storage_backend(project, env={})
    try:
        assert type(store) is GraphStorage and isinstance(store, StorageAdapter)
    finally:
        store.close()

    # the env var overrides local.yaml; filesystem stays selectable
    store = select_storage_backend(
        project, env={"SPEC_EDITOR_STORAGE_BACKEND": "filesystem"}
    )
    assert type(store) is FilesystemStorage

    with pytest.raises(ValueError):
        select_storage_backend(project, env={"SPEC_EDITOR_STORAGE_BACKEND": "neo4j"})

    # .md round-trip for git: export .md -> graph -> .md gives the same files
    _seed_model(project)
    files = {
        p.relative_to(project).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted((project / "aspects").rglob("*.md"))
    }
    assert len(files) == 3
    source = FilesystemStorage(project)
    graph = GraphStorage(tmp_path / "graph", db_path=str(tmp_path / "g.lbdb"))
    back_dir = tmp_path / "back"
    back_dir.mkdir()
    try:
        _load_model(source, graph)
        back = FilesystemStorage(back_dir)
        _load_model(graph, back)
        for s in source.list_all():
            assert (
                back.read_element(s.id).model_dump()
                == source.read_element(s.id).model_dump()
            )
    finally:
        graph.close()
    round_tripped = {
        p.relative_to(back_dir).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted((back_dir / "aspects").rglob("*.md"))
    }
    assert round_tripped == files


@verifies("COM-2669", note="switch_storage_backend on a copy of the live model")
def test_backend_parity_every_read(tmp_path, monkeypatch):
    """
    gives equal results from both backends for every element and StorageAdapter
    read; the live backend changes only after that (E3, A1)."""
    from src.storage import backend as backend_mod
    from src.storage.backend import (
        _reads,
        select_storage_backend,
        switch_storage_backend,
    )
    from src.storage.filesystem import FilesystemStorage
    from src.storage.graph_storage import GraphStorage

    project = tmp_path / "project"
    project.mkdir()
    _seed_model(project)
    expected = _reads(FilesystemStorage(project))
    # every element and every read kind is part of the comparison
    for eid in ("MOD-001", "COM-001", "REQ-001"):
        for kind in (
            "read_element",
            "exists",
            "find_related",
            "search",
            "search_title",
        ):
            assert f"{kind}:{eid}" in expected
    for key in (
        "list_all",
        "list_all[1:2]",
        "count_all",
        "search:<empty>",
        "list_aspect:modules",
        "count_aspect:requirements",
    ):
        assert key in expected

    # A1: a difference on the copy leaves the live backend unchanged
    real_reads = backend_mod._reads
    calls: list[str] = []

    def skewed(store):
        out = real_reads(store)
        calls.append(str(getattr(store, "_project_path", "")))
        if isinstance(store, GraphStorage):
            out["count_all"] = -1
        return out

    monkeypatch.setattr(backend_mod, "_reads", skewed)
    result = switch_storage_backend(project, "graph", env={})
    assert result == {"switched": False, "differences": ["count_all"]}
    # the comparison ran on a copy, never on the live project
    assert calls and all(not c.startswith(str(project)) for c in calls)
    assert not (project / "local.yaml").exists()
    assert not (project / ".graph").exists()
    assert type(select_storage_backend(project, env={})) is FilesystemStorage
    monkeypatch.setattr(backend_mod, "_reads", real_reads)

    # E3: equal reads on the copy -> the live backend switches to the graph
    result = switch_storage_backend(project, "graph", env={})
    assert result == {"switched": True, "differences": []}
    assert "storage_backend: graph" in (project / "local.yaml").read_text(
        encoding="utf-8"
    )
    live = select_storage_backend(project, env={})
    try:
        assert type(live) is GraphStorage
        assert _reads(live) == expected
    finally:
        live.close()
    # already on the target: nothing to do
    assert switch_storage_backend(project, "graph", env={}) == {
        "switched": False,
        "differences": [],
    }


@verifies("COM-2234", note="the process RSS with background work finished. The")
def _settled_rss() -> int:
    """
    op-event writer builds the product model's index on its first event; that
    memory (over 100 MB) is not the graph updates' and must not land between two
    measurements."""
    import gc

    import psutil

    from src.tracing import drain_op_events

    drain_op_events(60)
    gc.collect()
    return psutil.Process().memory_info().rss


@verifies("COM-2234", note="20000 repeated updates of the same 500 elements")
def test_update_native_memory_flat(tmp_path):
    """
    (changed and unchanged, with edges) raise native memory by less than 50 MB (E1)."""
    from src.storage.graph_storage import GraphStorage
    from src.storage.models import Element, RelationshipEntry

    count, rounds = 500, 40
    graph = GraphStorage(tmp_path, db_path=str(tmp_path / "g.lbdb"))

    def element(i: int, version: int) -> Element:
        return Element(
            aspect="modules",
            element_type="component",
            id=f"COM-{i:03d}",
            title=f"Item {i}",
            content=f"body {i} v{version}",
            relationships={
                "implemented_by": [
                    RelationshipEntry(
                        role="implemented_by", target=f"COM-{(i + 1) % count:03d}"
                    )
                ]
            },
        )

    try:
        for i in range(count):
            graph.write_element(element(i, 0), dedupe_by_title=False)
        # warm-up round so one-time allocations are not counted
        for i in range(count):
            graph.write_element(element(i, 1), dedupe_by_title=False)
        before = _settled_rss()
        for r in range(rounds):
            for i in range(count):
                # even rounds repeat the element unchanged, odd rounds change it
                graph.write_element(element(i, 1 + (r + 1) // 2), dedupe_by_title=False)
        growth = _settled_rss() - before
        assert graph.count_all() == count
    finally:
        graph.close()
    assert rounds * count == 20000
    assert growth < 50 * 1024 * 1024, f"native memory grew {growth / 1e6:.1f} MB"


@verifies("COM-2234", note="after many thousand node updates, changed and")
def test_day_of_updates(tmp_path, monkeypatch):
    """
    unchanged, through sync_element (GraphStorage.write_element) on a small
    buffer pool the process's native memory stays flat, no update exhausts the
    pool, and the graph index of that process still answers the validation
    queries (E1, E4)."""
    from src.config.methodology import load_methodology
    from src.mcp.validator import validate
    from src.storage import graph_storage
    from src.storage.filesystem import is_buffer_pool_exhausted
    from src.storage.graph_storage import GraphStorage
    from src.storage.models import Element, RelationshipEntry

    count, rounds = 300, 20  # 6000 node updates: a day of updates in one process
    # a larger product pool must not be what makes this pass
    monkeypatch.setattr(graph_storage, "_POOL_BYTES", 32 * 1024 * 1024)
    graph = GraphStorage(tmp_path, db_path=str(tmp_path / "g.lbdb"))

    def element(i: int, version: int) -> Element:
        return Element(
            aspect="modules",
            element_type="component",
            id=f"COM-{i:03d}",
            title=f"Item {i}",
            content=f"body {i} v{version}",
            parent=None if i == 0 else "COM-000",
            relationships={
                "depends_on": [
                    RelationshipEntry(
                        role="related", target=f"COM-{(i + 1) % count:03d}"
                    )
                ]
            },
        )

    updates = 0
    try:
        try:
            # create, then one changed round: one-time allocations are not counted
            for version in (0, 1):
                for i in range(count):
                    graph.write_element(element(i, version), dedupe_by_title=False)
            before = _settled_rss()
            for r in range(rounds):
                for i in range(count):
                    # even rounds repeat the element unchanged, odd rounds change it
                    graph.write_element(
                        element(i, 1 + (r + 1) // 2), dedupe_by_title=False
                    )
                    updates += 1
            growth = _settled_rss() - before
        except Exception as exc:  # E1: never a buffer pool exhaustion
            assert not is_buffer_pool_exhausted(exc), (
                f"buffer pool full after {updates}"
            )
            raise
        assert updates == count * rounds >= 5000
        assert growth < 50 * 1024 * 1024, f"native memory grew {growth / 1e6:.1f} MB"

        # E4: the same process's index answers the queries validation makes
        assert graph.count_all() == count
        assert graph.count_aspect("modules") == count
        listed = graph.list_all()
        assert [s.id for s in listed] == [f"COM-{i:03d}" for i in range(count)]
        last = 1 + rounds // 2  # the version every element got in the last round
        for i in (0, 1, count // 2, count - 1):
            got = graph.read_element(f"COM-{i:03d}")
            assert got.content == f"body {i} v{last}"
            assert [r.target for r in got.relationships["depends_on"]] == [
                f"COM-{(i + 1) % count:03d}"
            ]
        assert len(graph.read_element("COM-000").children) == count - 1
        assert [s.id for s in graph.list_aspect("modules")] == [s.id for s in listed]
        assert "COM-005" in {s.id for s in graph.find_related("COM-004")}
        assert [s.id for s in graph.search(f"body 7 v{last}")] == ["COM-007"]

        from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

        methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
        report = validate(graph, methodology, fix=False)
        assert report.total_checks > 0
        broken = [
            e
            for e in report.errors
            if "COM-" in str(getattr(e, "element_id", "") or "")
            and "not found" in str(getattr(e, "message", "")).lower()
        ]
        assert broken == []
    finally:
        graph.close()
