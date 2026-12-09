"""Explicit create/update intent of write_element (COM-519) and the merge
response (COM-521).



"""

from pathlib import Path

import pytest

from src.storage import filesystem
from src.storage.filesystem import FilesystemStorage
from src.storage.models import (
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementPathConflictError,
    ElementStatus,
    WriteResult,
)
from src.tracing import implements_module, verifies

implements_module("COM-519", "COM-521")


def _el(id_: str, title: str, content: str = "") -> Element:
    return Element(
        id=id_,
        aspect="modules",
        element_type="module",
        title=title,
        content=content,
        status=ElementStatus.DRAFT,
    )


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    captured: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        filesystem,
        "_emit_event",
        lambda kind, payload, *a, **kw: captured.append((kind, payload)),
    )
    return captured


def _actions(events: list[tuple[str, dict]]) -> list[str]:
    return [p["action"] for k, p in events if k == "element/changed"]


def test_update_of_unknown_id_is_refused_and_creates_nothing(
    tmp_path: Path,
) -> None:
    store = FilesystemStorage(tmp_path)
    with pytest.raises(ElementNotFoundForUpdateError):
        store.write_element(_el("MOD-900", "Ghost"), intent="update")
    assert not store.exists("MOD-900")
    assert store.count_all() == 0


def test_create_on_taken_id_is_refused(tmp_path: Path) -> None:
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("MOD-001", "First"), intent="create")
    with pytest.raises(ElementIdConflictError):
        store.write_element(_el("MOD-001", "Other"), intent="create")
    assert store.read_element("MOD-001").title == "First"


def test_journal_action_matches_declared_intent(
    tmp_path: Path, events: list[tuple[str, dict]]
) -> None:
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("MOD-001", "First"), intent="create")
    store.write_element(_el("MOD-001", "First", "more"), intent="update")
    assert _actions(events) == ["created", "updated"]


def test_refused_writes_emit_no_changed_event(
    tmp_path: Path, events: list[tuple[str, dict]]
) -> None:
    store = FilesystemStorage(tmp_path)
    with pytest.raises(ElementNotFoundForUpdateError):
        store.write_element(_el("MOD-002", "Ghost"), intent="update")
    assert _actions(events) == []


def test_merge_returns_existing_id_and_merged_flag_without_created_event(
    tmp_path: Path, events: list[tuple[str, dict]]
) -> None:
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("MOD-001", "Same Title"), intent="create")
    events.clear()
    result = store.write_element(
        _el("MOD-002", "same title", "longer body"), intent="create"
    )
    assert isinstance(result, WriteResult)
    assert result.element_id == "MOD-001"
    assert result.merged is True
    assert not store.exists("MOD-002")
    assert "created" not in _actions(events)


@verifies("COM-1135")
def test_status_change_through_stale_instance_updates_file_in_place(
    tmp_path: Path,
) -> None:
    """"""
    writer = FilesystemStorage(tmp_path)
    stale = FilesystemStorage(tmp_path)
    writer.write_element(_el("MOD-010", "Live", "body"), intent="create")
    path_before = writer._aspects_path / writer._index["MOD-010"]
    assert not stale.exists("MOD-010") or "MOD-010" in stale._index

    moved = _el("MOD-010", "Live", "body")
    moved.status = ElementStatus.CONFIRMED
    stale._index.pop("MOD-010", None)
    stale.write_element(moved, intent="update", actor="test", run_id="r1")

    assert path_before.exists()
    assert writer.read_element("MOD-010").status == ElementStatus.CONFIRMED
    assert len(list((tmp_path).rglob("MOD-010.md"))) == 1


@verifies("COM-1135")
def test_update_with_several_files_on_disk_is_refused_and_changes_nothing(
    tmp_path: Path,
) -> None:
    """"""
    writer = FilesystemStorage(tmp_path)
    writer.write_element(_el("MOD-020", "Twin", "body"), intent="create")
    first = writer._aspects_path / writer._index["MOD-020"]
    twin_dir = first.parent / "nested"
    twin_dir.mkdir()
    twin = twin_dir / first.name
    twin.write_text(first.read_text())
    before = {p: p.read_text() for p in (first, twin)}

    stale = FilesystemStorage(tmp_path)
    stale._index.pop("MOD-020", None)
    moved = _el("MOD-020", "Twin", "body")
    moved.status = ElementStatus.CONFIRMED
    with pytest.raises(ElementPathConflictError):
        stale.write_element(moved, intent="update")

    assert {p: p.read_text() for p in (first, twin)} == before
    assert len(list(tmp_path.rglob("MOD-020.md"))) == 2
