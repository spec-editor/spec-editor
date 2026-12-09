"""Locks in REQ-005: one dry-run storage, merged reads, real files untouched."""

from __future__ import annotations

import ast
from pathlib import Path

from src.storage.dry_run import DryRunStorage
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module

implements_module("REQ-005")


SRC = Path(__file__).resolve().parent.parent / "src"


def _el(eid: str, title: str) -> Element:
    return Element(
        id=eid,
        aspect="modules",
        element_type="module",
        title=title,
        status=ElementStatus.DRAFT,
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_single_dry_run_storage_class() -> None:
    defs = []
    for path in SRC.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and "dryrun" in node.name.lower():
                defs.append((path.relative_to(SRC).as_posix(), node.name))
    assert defs == [("storage/dry_run.py", "DryRunStorage")]


def test_merges_reads_and_leaves_real_files_unchanged(tmp_path: Path) -> None:
    real = tmp_path / "real"
    FilesystemStorage(real).write_element(_el("MOD-001", "Real"))
    before = _snapshot(real)

    storage = DryRunStorage(real, tmp_path / "out")
    storage.write_element(_el("MOD-002", "Temp"))
    storage.write_element(_el("MOD-001", "Overridden"))

    assert {s.id for s in storage.list_all()} == {"MOD-001", "MOD-002"}
    assert storage.read_element("MOD-001").title == "Overridden"
    assert storage.read_element("MOD-002").title == "Temp"
    assert _snapshot(real) == before


def test_single_filesystem_storage_class() -> None:
    defs = []
    for path in SRC.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and node.name == "FilesystemStorage":
                defs.append(path.relative_to(SRC).as_posix())
    assert defs == ["storage/filesystem.py"]


def test_duplicate_storage_modules_do_not_exist() -> None:
    import importlib

    import pytest

    for name in ("dry_run_storage", "filesystem_storage"):
        assert not (SRC / "storage" / f"{name}.py").exists()
        with pytest.raises(ImportError):
            importlib.import_module(f"src.storage.{name}")
