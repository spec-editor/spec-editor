"""WID-136 / SRC-BUG-1355 — ``list_all_elements`` file dates for nested elements."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from src.agents.tools import list_all_elements
from src.config._data_path import data_path
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("WID-136")


def test_nested_element_has_file_dates_from_project_root_cwd(
    tmp_path: Path, monkeypatch
) -> None:
    """An element under a parent folder (modules/MOD-001/COM-028.md) must get
    file_created and file_modified when the cwd is the project root; a path
    that does not resolve fails the test."""
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "source").mkdir()
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Parent",
            status=ElementStatus.REVIEWED,
        )
    )
    storage.write_element(
        Element(
            id="COM-028",
            aspect="modules",
            element_type="component",
            title="Nested",
            status=ElementStatus.REVIEWED,
            parent="MOD-001",
        )
    )
    path = Path(storage.get_element_paths()["COM-028"])
    assert path.parent.name == "MOD-001", path
    assert path.exists(), path

    monkeypatch.chdir(tmp_path)
    result = asyncio.run(list_all_elements(storage))
    row = next(e for e in result["elements"] if e["id"] == "COM-028")
    assert row.get("file_created"), row
    assert row.get("file_modified"), row
