"""COM-120: archive_sources / unarchive."""

from datetime import UTC, datetime, timedelta

import pytest

from src.storage.archive import archive_sources, unarchive
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module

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


def test_archive_then_read_and_unarchive(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    p = _project(tmp_path, [("SRC-001", "deprecated")])
    future = datetime.now(UTC) + timedelta(days=8)
    assert archive_sources(p, 7, now=future) == ["SRC-001"]
    storage = FilesystemStorage(p)
    assert not storage.exists("SRC-001")
    assert storage.read_element("SRC-001").content.strip() == "body SRC-001"
    unarchive(p, "SRC-001")
    assert (p / "aspects/sources/SRC-001.md").exists()
    with pytest.raises(KeyError):
        unarchive(p, "SRC-001")
