"""Concurrency regression tests for FilesystemStorage index rebuilds.

Bug repro (see the MCP HTTP server, src/mcp/server.py, ThreadingHTTPServer
with one FilesystemStorage per project shared across request threads):
``list_all_elements`` used to call ``storage._rebuild_index()`` on every
call to "pick up disk changes from external tools", and the old
``_rebuild_index`` cleared ``_index``, ``_summary_cache``, ``_search_cache``,
``_title_cache`` and ``_aspect_index`` *in place* before refilling them.
Any concurrent reader (``list_all``, ``count_all``, ``list_aspect``,
``read_element`` via ``_resolve_path``, ``find_related``, ``search``) that
ran inside that window saw an empty or partial index — observed as an
all-zero ``run_metrics`` result when a second request landed on the
ThreadingHTTPServer while ``list_all_elements`` was mid-rebuild.

The fix (src/storage/filesystem.py):
  - ``_rebuild_index`` builds into local dicts/sets and swaps them into the
    instance attributes atomically (one rebinding assignment per
    attribute) at the end, under ``_rebuild_lock``.
  - Writers (``write_element``, ``delete_element``, parent-sync helpers)
    take the same lock around their cache mutations so a rebuild can't
    swap away an in-flight write.
  - ``refresh_if_changed()`` fingerprints the aspects tree (file count +
    max mtime) and only calls ``_rebuild_index`` when it actually changed;
    ``list_all_elements`` now calls that instead of an unconditional
    ``_rebuild_index()``.

This module covers:
  - ``TestRebuildIndexRace``: direct storage-layer race, including a
    monkeypatched reproduction of the *old* buggy body to demonstrate the
    failure it would have caused.
  - ``TestMCPHandlerConcurrency``: the same race exercised through
    ``MCPHandler.handle_request("tools/call", ...)`` for
    ``list_all_elements`` and ``run_metrics`` on one handler, which is the
    HTTP-level symptom from the bug report (the ``TestHTTPTransport``
    class in tests/test_mcp_server.py is broken by a pre-existing
    ``ImportError`` unrelated to this fix, so this exercises the same code
    path one layer below the socket).
"""

from __future__ import annotations

import concurrent.futures
import functools
import json
import threading
from pathlib import Path

import pytest

from src.storage.filesystem import FilesystemStorage, _fast_parse_file_with_base
from src.storage.models import Element, ElementStatus

ELEMENT_COUNT = 200


def _buggy_rebuild_index(self: FilesystemStorage) -> None:
    """The pre-fix ``FilesystemStorage._rebuild_index`` body (bug repro only).

    Clears the caches in place, then refills them after parsing all files
    — no lock, no atomic swap. Bound via ``monkeypatch`` in
    ``test_old_rebuild_index_body_is_racy`` to demonstrate that the race
    described in the module docstring reproduces on the old code, before
    asserting that the real fix doesn't have it.
    """
    self._index.clear()
    self._summary_cache.clear()
    self._search_cache.clear()
    self._title_cache.clear()
    self._aspect_index.clear()

    if not self._aspects_path.is_dir():
        return

    md_files = list(self._aspects_path.rglob("*.md"))
    args = [(f, self._aspects_path) for f in md_files]
    parse_with_schema = functools.partial(
        _fast_parse_file_with_base, schema=self._schema
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(parse_with_schema, args))

    for result in results:
        if result is None:
            continue
        element_id, rel_path, aspect, title, summary, search_text = result
        self._index[element_id] = rel_path
        self._summary_cache[element_id] = summary
        self._search_cache[element_id] = search_text
        self._update_title_cache(element_id, aspect, title)
        if aspect:
            self._aspect_index.setdefault(aspect, set()).add(element_id)


def _populate(storage: FilesystemStorage, count: int = ELEMENT_COUNT) -> None:
    for i in range(1, count + 1):
        storage.write_element(
            Element(
                id=f"MOD-{i:03d}",
                aspect="modules",
                element_type="module",
                title=f"Module {i}",
                status=ElementStatus.DRAFT,
                content=f"Concurrency test element number {i}.",
            )
        )


def _run_concurrent_race(
    storage: FilesystemStorage,
    total_count: int,
    rebuild_iterations: int = 30,
    reader_iterations: int = 200,
) -> dict[str, list]:
    """One rebuilder thread + 4 reader threads hammering the same storage.

    Returns a dict of any observations that deviated from the fully
    populated state — every value empty means no reader ever observed an
    inconsistent (empty/partial) index while a rebuild was in flight.
    """
    failures: dict[str, list] = {
        "list_all": [],
        "count_all": [],
        "list_aspect": [],
        "read_element": [],
    }

    def rebuilder() -> None:
        for _ in range(rebuild_iterations):
            storage._rebuild_index()

    def reader_list_all() -> None:
        for _ in range(reader_iterations):
            n = len(storage.list_all())
            if n != total_count:
                failures["list_all"].append(n)

    def reader_count_all() -> None:
        for _ in range(reader_iterations):
            n = storage.count_all()
            if n != total_count:
                failures["count_all"].append(n)

    def reader_list_aspect() -> None:
        for _ in range(reader_iterations):
            n = len(storage.list_aspect("modules"))
            if n != total_count:
                failures["list_aspect"].append(n)

    def reader_read_element() -> None:
        for _ in range(reader_iterations):
            try:
                storage.read_element("MOD-001")
            except KeyError as exc:
                failures["read_element"].append(str(exc))

    threads = [
        threading.Thread(target=rebuilder),
        threading.Thread(target=reader_list_all),
        threading.Thread(target=reader_count_all),
        threading.Thread(target=reader_list_aspect),
        threading.Thread(target=reader_read_element),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return failures


class TestRebuildIndexRace:
    """Regression test for the all-zero run_metrics bug (see module docstring)."""

    @pytest.fixture
    def storage(self, tmp_path: Path) -> FilesystemStorage:
        s = FilesystemStorage(tmp_path)
        _populate(s, ELEMENT_COUNT)
        assert s.count_all() == ELEMENT_COUNT
        return s

    def test_old_rebuild_index_body_is_racy(
        self, storage: FilesystemStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Demonstrates the pre-fix bug.

        Temporarily reverts ``_rebuild_index`` to the old clear-then-refill
        body (no lock, no atomic swap) and reruns the exact race exercised
        by ``test_fixed_rebuild_index_has_no_race`` below. This assertion
        is what would have failed against the code as it stood before this
        fix — it reliably surfaces empty/partial reads because the clear()
        calls open a real window before the refill loop completes.
        """
        monkeypatch.setattr(FilesystemStorage, "_rebuild_index", _buggy_rebuild_index)
        failures = _run_concurrent_race(storage, ELEMENT_COUNT)
        total = sum(len(v) for v in failures.values())
        assert total > 0, (
            "Expected the pre-fix _rebuild_index (clear-then-refill, no "
            f"lock, no atomic swap) to exhibit the race described in the "
            f"bug report; observed no inconsistency at all: {failures}"
        )

    def test_fixed_rebuild_index_has_no_race(self, storage: FilesystemStorage) -> None:
        """The fix: atomic swap + lock means readers never see a partial index."""
        failures = _run_concurrent_race(storage, ELEMENT_COUNT)
        assert failures == {
            "list_all": [],
            "count_all": [],
            "list_aspect": [],
            "read_element": [],
        }, failures


def _make_mcp_project(tmp_path: Path, count: int = ELEMENT_COUNT) -> Path:
    (tmp_path / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    storage = FilesystemStorage(tmp_path)
    _populate(storage, count)
    return tmp_path


class TestMCPHandlerConcurrency:
    """Handler-level repro: list_all_elements + run_metrics on one MCPHandler.

    The HTTP transport test class (tests/test_mcp_server.py::
    TestHTTPTransport) is broken by a pre-existing ``ImportError``
    (``MCPHTTPServer`` does not exist) unrelated to this fix, so this
    exercises the same ``MCPHandler.handle_request`` code path used by the
    real ``ThreadingHTTPServer`` one layer below the socket — same shared
    ``FilesystemStorage`` instance, same handler dispatch, real threads.
    """

    def test_list_all_elements_and_run_metrics_never_race_to_zero(
        self, tmp_path: Path
    ) -> None:
        from src.mcp.server import MCPHandler

        project_path = _make_mcp_project(tmp_path, ELEMENT_COUNT)
        handler = MCPHandler(project_path=project_path, writable=False)
        storage = handler._get_state(str(project_path))["storage"]

        totals: list[tuple[str, int]] = []
        errors: list[str] = []
        lock = threading.Lock()
        stop = threading.Event()

        def rebuilder() -> None:
            # list_all_elements now calls the cheap, fingerprint-gated
            # refresh_if_changed() instead of an unconditional
            # _rebuild_index(), so — with nothing changing on disk during
            # this test — it would no longer naturally trigger concurrent
            # rebuilds. Drive real concurrent rebuilds directly here so
            # the reader threads below actually race against them, the
            # same way two overlapping list_all_elements calls used to.
            while not stop.is_set():
                storage._rebuild_index()

        def call_list_all_elements() -> None:
            for _ in range(20):
                result = handler.handle_request(
                    "tools/call",
                    {
                        "name": "list_all_elements",
                        "arguments": {"project_path": str(project_path)},
                    },
                )
                if "isError" in result:
                    with lock:
                        errors.append(f"list_all_elements: {result}")
                    continue
                data = json.loads(result["content"][0]["text"])
                with lock:
                    totals.append(("list_all_elements", data["total"]))

        def call_run_metrics() -> None:
            for _ in range(20):
                result = handler.handle_request(
                    "tools/call",
                    {
                        "name": "run_metrics",
                        "arguments": {"project_path": str(project_path)},
                    },
                )
                if "isError" in result:
                    with lock:
                        errors.append(f"run_metrics: {result}")
                    continue
                data = json.loads(result["content"][0]["text"])
                with lock:
                    totals.append(("run_metrics", data["total_elements"]))

        rebuild_thread = threading.Thread(target=rebuilder)
        reader_threads = [
            threading.Thread(target=call_list_all_elements) for _ in range(2)
        ] + [threading.Thread(target=call_run_metrics) for _ in range(2)]

        rebuild_thread.start()
        for t in reader_threads:
            t.start()
        for t in reader_threads:
            t.join()
        stop.set()
        rebuild_thread.join()

        assert not errors, errors
        assert len(totals) == 80  # 4 reader threads x 20 calls each
        bad = [(name, n) for name, n in totals if n != ELEMENT_COUNT]
        assert not bad, f"total dropped from {ELEMENT_COUNT} at least once: {bad}"
