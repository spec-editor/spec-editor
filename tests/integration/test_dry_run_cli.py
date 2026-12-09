"""REQ-005: a dry run never modifies the real project's files."""

from pathlib import Path

from src.storage.dry_run import DryRunStorage
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _element(element_id: str, title: str) -> Element:
    return Element(id=element_id, aspect="modules", element_type="module", title=title)


def test_dry_run_modifies_no_project_files(tmp_path: Path) -> None:
    project = tmp_path / "project"
    output = tmp_path / "out"
    project.mkdir()
    FilesystemStorage(project).write_element(_element("MOD-001", "Existing"))
    before = _snapshot(project)

    store = DryRunStorage(project, output)
    store.write_element(_element("MOD-002", "New one"))
    store.write_element(_element("MOD-001", "Changed title"), dedupe_by_title=False)

    assert _snapshot(project) == before
    assert store.read_element("MOD-002").title == "New one"
    assert {s.id for s in store.list_all()} == {"MOD-001", "MOD-002"}
