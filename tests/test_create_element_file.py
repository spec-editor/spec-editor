""""""

from pathlib import Path

import pytest

from src.storage.create_file import create_element_file
from src.storage.models import ElementFilePathExistsError
from src.tracing import implements_module

implements_module("COM-520")


def test_create_element_file_refuses_existing_path(tmp_path: Path) -> None:
    target = tmp_path / "COM-999.md"
    target.write_text("original content", encoding="utf-8")

    with pytest.raises(ElementFilePathExistsError):
        create_element_file(target, "new content")

    assert target.read_text(encoding="utf-8") == "original content"
    assert list(tmp_path.glob("COM-*.md")) == [target]


def test_create_element_file_writes_new_file(tmp_path: Path) -> None:
    target = tmp_path / "COM-998.md"
    create_element_file(target, "hello")
    assert target.read_text(encoding="utf-8") == "hello"
    assert list(tmp_path.glob("COM-*.md")) == [target]
