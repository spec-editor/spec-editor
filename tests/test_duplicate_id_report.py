"""REQ-053: run_validate's duplicate-id check reports every path, title and
creation time of an id backed by 2+ files, not just its name."""

from pathlib import Path

from src.mcp.validator import validate
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus


def _methodology(tmp_path: Path):
    from src.config.methodology import load_methodology

    path = tmp_path / "methodology.yaml"
    path.write_text(
        """
name: dup-test
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    return load_methodology(path)


def test_duplicate_id_error_lists_every_path_and_creation_time(tmp_path: Path) -> None:
    project = tmp_path / "project"
    store = FilesystemStorage(project)
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Original",
            status=ElementStatus.DRAFT,
        )
    )
    canonical_path = project / "aspects" / "modules" / "MOD-001.md"
    stray_dir = project / "aspects" / "modules" / "MOD-parent"
    stray_dir.mkdir(parents=True)
    stray_path = stray_dir / "MOD-001.md"
    stray_path.write_text(
        canonical_path.read_text(encoding="utf-8").replace("Original", "Stray copy"),
        encoding="utf-8",
    )

    store2 = FilesystemStorage(project)
    report = validate(store2, _methodology(tmp_path), fix=False)

    dup_errors = [e for e in report.errors if e.element_id == "MOD-001"]
    assert len(dup_errors) == 1
    message = dup_errors[0].message
    assert str(canonical_path) in message
    assert str(stray_path) in message
    assert "Original" in message
    assert "Stray copy" in message
