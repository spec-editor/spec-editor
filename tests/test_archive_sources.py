"""COM-120: archive_sources / unarchive."""

from datetime import UTC, datetime, timedelta

import pytest

from src.storage import archive as archive_mod
from src.storage.archive import (
    ARCHIVE_DIR,
    DEFAULT_ARCHIVE_DAYS,
    LEGACY_ARCHIVE_DIR,
    archive_sources,
    count_archivable_sources,
    find_archived_path,
    read_archived,
    unarchive,
)
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies

implements_module("COM-120")


_SRC = "---\naspect: sources\nelement_type: source\nid: {id}\ntitle: T {id}\nstatus: {status}\n---\nbody {id}\n"


def _project(tmp_path, items):
    d = tmp_path / "aspects" / "sources"
    d.mkdir(parents=True)
    for eid, status in items:
        (d / f"{eid}.md").write_text(_SRC.format(id=eid, status=status))
    return tmp_path


def test_archive_sources_moves_only_old_deprecated(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [("SRC-001", "deprecated"), ("SRC-002", "reviewed")])
    assert archive_sources(p, 7) == []  # deprecated just now: too recent
    future = datetime.now(UTC) + timedelta(days=8)
    assert archive_sources(p, 7, now=future) == ["SRC-001"]
    assert (p / "aspects/sources/SRC-002.md").exists()
    assert not (p / "archive").exists()
    assert len(list((p / ARCHIVE_DIR).glob("*/SRC-001.md"))) == 1


def test_archive_then_read_and_unarchive(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [("SRC-001", "deprecated")])
    future = datetime.now(UTC) + timedelta(days=8)
    assert archive_sources(p, 7, now=future) == ["SRC-001"]
    assert not (p / "archive").exists()
    assert len(list((p / ARCHIVE_DIR).glob("*/SRC-001.md"))) == 1
    storage = FilesystemStorage(p)
    assert not storage.exists("SRC-001")
    assert storage.read_element("SRC-001").content.strip() == "body SRC-001"
    unarchive(p, "SRC-001")
    assert (p / "aspects/sources/SRC-001.md").exists()
    with pytest.raises(KeyError):
        unarchive(p, "SRC-001")


def test_find_and_read_legacy_archive_path(tmp_path):
    legacy_dir = tmp_path / LEGACY_ARCHIVE_DIR / "2026-10"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "SRC-099.md"
    legacy_file.write_text(_SRC.format(id="SRC-099", status="deprecated"))
    assert find_archived_path(tmp_path, "SRC-099") == legacy_file
    assert read_archived(tmp_path, "SRC-099").content.strip() == "body SRC-099"


@verifies("COM-120")
def test_unarchive_restores_directly_from_spec_editor_archive_dir(
    tmp_path, monkeypatch
):
    """unarchive restores a source placed straight into .spec-editor/archive/sources."""
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [])
    archived = p / ARCHIVE_DIR / "2026-10" / "SRC-040.md"
    archived.parent.mkdir(parents=True)
    archived.write_text(_SRC.format(id="SRC-040", status="deprecated"))

    dest = unarchive(p, "SRC-040")
    assert dest == p / "aspects" / "sources" / "SRC-040.md"
    assert dest.read_text() == _SRC.format(id="SRC-040", status="deprecated")
    assert not archived.exists()
    assert not any(archived.parent.iterdir())


@verifies("COM-120.count_archivable_sources")
def test_count_archivable_sources_matches_dry_run_and_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [("SRC-001", "deprecated"), ("SRC-002", "reviewed")])
    now = datetime.now(UTC)
    future = now + timedelta(days=8)

    # Track calls to parse_md_file and _deprecated_at to verify caching.
    parse_calls = 0
    dep_calls = 0
    real_parse = archive_mod.parse_md_file
    real_dep = archive_mod._deprecated_at

    def counting_parse(*args, **kwargs):
        nonlocal parse_calls
        parse_calls += 1
        return real_parse(*args, **kwargs)

    def counting_dep(*args, **kwargs):
        nonlocal dep_calls
        dep_calls += 1
        return real_dep(*args, **kwargs)

    monkeypatch.setattr(archive_mod, "parse_md_file", counting_parse)
    monkeypatch.setattr(archive_mod, "_deprecated_at", counting_dep)

    # Too recent: 0 archivable
    assert count_archivable_sources(p, 7, now=now) == 0
    first_parse_calls = parse_calls
    first_dep_calls = dep_calls
    assert first_parse_calls == 2  # SRC-001, SRC-002
    assert first_dep_calls == 1  # SRC-001 only

    # Repeat call with future timestamp reuses cache without re-scanning files or journal.
    assert count_archivable_sources(p, 7, now=future) == 1
    assert count_archivable_sources(p, 7, now=future) == 1
    assert parse_calls == first_parse_calls
    assert dep_calls == first_dep_calls

    # Read-only check: SRC-001 is still in active model.
    assert (p / "aspects/sources/SRC-001.md").exists()

    # Matches dry_run and invalidates cache after archive_sources / unarchive.
    assert count_archivable_sources(p, 7, now=now) == len(
        archive_sources(p, 7, now=now, dry_run=True)
    )
    assert archive_sources(p, 7, now=future, dry_run=True) == ["SRC-001"]
    assert archive_sources(p, 7, now=future) == ["SRC-001"]
    assert count_archivable_sources(p, 7, now=future) == 0
    unarchive(p, "SRC-001")
    assert count_archivable_sources(p, 7, now=future) == 1


@verifies("COM-120.count_archivable_sources")
def test_count_archivable_sources_uses_storage_summary_and_revision(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [("SRC-010", "deprecated"), ("SRC-011", "reviewed")])
    storage = FilesystemStorage(p)
    future = datetime.now(UTC) + timedelta(days=8)

    dep_calls = 0
    real_dep = archive_mod._deprecated_at

    def counting_dep(*args, **kwargs):
        nonlocal dep_calls
        dep_calls += 1
        return real_dep(*args, **kwargs)

    def fail_parse(*args, **kwargs):
        raise AssertionError("parse_md_file should not be called when storage is given")

    monkeypatch.setattr(archive_mod, "_deprecated_at", counting_dep)
    monkeypatch.setattr(archive_mod, "parse_md_file", fail_parse)

    assert count_archivable_sources(p, 7, now=future, storage=storage) == 1
    assert count_archivable_sources(p, 7, now=future, storage=storage) == 1
    assert dep_calls == 1

    # Advancing storage revision invalidates the cache.
    monkeypatch.setattr(storage, "current_revision", lambda: "new-rev-2")
    assert count_archivable_sources(p, 7, now=future, storage=storage) == 1
    assert dep_calls == 2


@verifies("COM-120")
def test_archivable_sources_endpoint(tmp_path, monkeypatch):
    import json
    from http.server import HTTPServer
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from src.mcp.server_http import _MCPHTTPHandler

    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [("SRC-020", "deprecated")])
    old_mtime = (datetime.now(UTC) - timedelta(days=10)).timestamp()
    src_file = p / "aspects" / "sources" / "SRC-020.md"
    import os

    os.utime(src_file, (old_mtime, old_mtime))

    storage = FilesystemStorage(p)
    state = {"project_path": str(p), "storage": storage}

    class _TestHandler(_MCPHTTPHandler):
        def _model_route_state(self):
            if self.headers.get("X-Deny") == "1":
                self._send_json(403, {"error": "project_mismatch"})
                return None
            return state

    server = HTTPServer(("127.0.0.1", 0), _TestHandler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/model/archivable-sources") as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload == {"count": 1, "days": DEFAULT_ARCHIVE_DAYS}
        # Strictly read-only: file was not moved.
        assert src_file.exists()

        # Respects _model_route_state authorization failure.
        req = Request(
            f"http://127.0.0.1:{port}/api/model/archivable-sources",
            headers={"X-Deny": "1"},
        )
        with pytest.raises(HTTPError) as exc_info:
            urlopen(req)
        assert exc_info.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@verifies("COM-120")
def test_com_120_observable_only_live_operation(tmp_path, monkeypatch):
    """COM-120's only decorated operation address is the live counter.

    ``archive_sources`` and ``unarchive`` are manual CLI-only migrations and
    carry plain COM-120 markers, so ``check_observable("COM-120")`` must
    report exactly ``COM-120.count_archivable_sources``; the manual functions
    keep working unchanged.
    """
    from src.tracing import check_observable

    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [("SRC-030", "deprecated"), ("SRC-031", "reviewed")])

    info = check_observable("COM-120")
    assert info["operations"] == ["COM-120.count_archivable_sources"]
    assert info["verdict"] == "observable"

    # The manual functions remain fully functional despite the plain marker.
    future = datetime.now(UTC) + timedelta(days=8)
    assert archive_sources(p, 7, now=future) == ["SRC-030"]
    assert not (p / "aspects/sources/SRC-030.md").exists()
    restored = unarchive(p, "SRC-030")
    assert restored == p / "aspects" / "sources" / "SRC-030.md"
    assert restored.read_text() == _SRC.format(id="SRC-030", status="deprecated")
