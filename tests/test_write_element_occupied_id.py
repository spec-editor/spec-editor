"""COM-447: create under an occupied id is rejected and journaled."""

from pathlib import Path

import pytest

from src.journal.reader import JournalReader
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementIdConflictError, ElementStatus
from src.tracing import implements_module

implements_module("COM-447")


def _el(title: str, content: str) -> Element:
    return Element(
        id="COM-001",
        aspect="modules",
        element_type="component",
        title=title,
        content=content,
        status=ElementStatus.DRAFT,
    )


def test_write_element_create_occupied_id_rejected(tmp_path: Path):
    storage = FilesystemStorage(tmp_path)
    storage.write_element(_el("First", "original"), intent="create")

    with pytest.raises(ElementIdConflictError):
        storage.write_element(_el("Second", "overwritten"), intent="create")

    assert storage.read_element("COM-001").content == "original"
    assert len(storage.list_all()) == 1


def test_write_element_occupied_id_journal(tmp_path: Path):
    storage = FilesystemStorage(tmp_path)
    storage.write_element(_el("First", "original"), intent="create")
    with pytest.raises(ElementIdConflictError):
        storage.write_element(_el("Second", "overwritten"), intent="create")

    events = list(
        JournalReader(tmp_path).iter_events(kinds=["element/create_rejected"])
    )
    assert len(events) == 1
    payload = events[0].payload
    assert payload["element_id"] == "COM-001"
    assert payload["occupied_by_path"]
    assert payload["entry"]
