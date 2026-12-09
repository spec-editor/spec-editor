"""run_validate: report_parentless_elements and report_misplaced_element_files."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.agents.tools import run_validate_tool
from src.config.engine import MethodologyEngine
from src.config.methodology import Methodology
from src.mcp.validator import ValidationReport, _check_misplaced_element_files
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element
from tests.test_validator_requirement_form import _element, _run


def test_parentless_element_is_an_error_naming_id_and_parent_type(
    tmp_path: Path,
) -> None:
    report = _run(tmp_path, _element(id="COM-001", title="Orphan", parent=None))
    hits = [e for e in report.errors if "report_parentless_elements" in e.message]
    assert [e.element_id for e in hits] == ["COM-001"]
    assert "modules.module" in hits[0].message


def test_element_with_parent_or_root_type_is_not_parentless(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        _element(id="MOD-001", element_type="module", title="Root module"),
        _element(id="COM-001", title="Child", parent="MOD-001"),
    )
    assert not [e for e in report.errors if "report_parentless_elements" in e.message]


def test_parentless_check_does_not_modify_elements(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _run(tmp_path, _element(id="COM-001", title="Orphan", parent=None))
    before = (project / "aspects" / "modules" / "COM-001.md").read_text(
        encoding="utf-8"
    )
    _run(tmp_path)
    after = (project / "aspects" / "modules" / "COM-001.md").read_text(encoding="utf-8")
    assert before == after


class _FakeStorage:
    def __init__(self, paths: dict[str, str]) -> None:
        self._paths = paths

    def get_element_path(self, element_id: str) -> str | None:
        return self._paths.get(element_id)


def _misplaced(paths: dict[str, str]) -> ValidationReport:
    report = ValidationReport()
    elements = [
        _element(id="MOD-001", element_type="module", title="Module"),
        _element(id="COM-001", title="Child", parent="MOD-001"),
    ]
    _check_misplaced_element_files(report, _FakeStorage(paths), elements)
    return report


def test_child_file_in_aspect_root_is_a_warning_with_expected_and_actual() -> None:
    report = _misplaced(
        {"MOD-001": "modules/MOD-001.md", "COM-001": "modules/COM-001.md"}
    )
    assert not report.errors
    assert [w.element_id for w in report.warnings] == ["COM-001"]
    message = report.warnings[0].message
    assert "aspects/modules/MOD-001" in message
    assert "aspects/modules/COM-001.md" in message


def test_child_file_under_parent_folder_is_not_reported() -> None:
    report = _misplaced(
        {"MOD-001": "modules/MOD-001.md", "COM-001": "modules/MOD-001/COM-001.md"}
    )
    assert not report.warnings


def test_filesystem_storage_nests_child_so_validate_has_no_misplaced_warning(
    tmp_path: Path,
) -> None:
    report = _run(
        tmp_path,
        _element(id="MOD-001", element_type="module", title="Module"),
        _element(id="COM-001", title="Child", parent="MOD-001"),
    )
    assert not [
        w for w in report.warnings if "report_misplaced_element_files" in w.message
    ]


def _project(
    project: Path, element_types: list[dict], *elements: Element
) -> tuple[FilesystemStorage, Methodology]:
    methodology = Methodology(
        name="parent-checks",
        aspects=[
            {"name": "modules", "title": "Modules", "element_types": element_types}
        ],
    )
    project.mkdir(exist_ok=True)
    (project / "methodology.yaml").write_text(
        yaml.safe_dump(methodology.model_dump(exclude_unset=True)), encoding="utf-8"
    )
    storage = FilesystemStorage(project)
    for element in elements:
        storage.write_element(element)
    return storage, methodology


@pytest.mark.parametrize(
    "element_types",
    [
        [
            {"name": "component", "title": "Component", "parent": "module"},
            {"name": "module", "title": "Module", "parent": None},
        ],
        [
            {"name": "module", "title": "Module"},
            {"name": "component", "title": "Component"},
        ],
    ],
    ids=["declared-hierarchy", "declaration-order-hierarchy"],
)
async def test_run_validate_reports_every_parentless_element_without_requirement_form(
    tmp_path: Path, element_types: list[dict]
) -> None:
    storage, methodology = _project(
        tmp_path,
        element_types,
        _element(id="MOD-001", element_type="module", title="Root"),
        _element(id="COM-001", title="Missing parent", parent=None),
        _element(id="COM-002", title="Empty parent", parent=""),
        _element(id="COM-003", title="Valid child", parent="MOD-001"),
    )
    assert methodology.requirement_form is None
    before = _files(tmp_path)

    report = await run_validate_tool(storage, MethodologyEngine(methodology))

    hits = [e for e in report["errors"] if "report_parentless_elements" in e["message"]]
    assert {e["element_id"] for e in hits} == {"COM-001", "COM-002"}
    assert len(hits) == 2
    for entry in hits:
        assert entry["severity"] == "error"
        assert entry["field"] == "parent"
        assert entry["element_id"] in entry["message"]
        assert "modules.module" in entry["message"]
    assert report["passed"] is False
    assert report["fixed"] == 0
    assert _files(tmp_path) == before


def test_parentless_check_uses_hierarchy_instead_of_allowed_parents(
    tmp_path: Path,
) -> None:
    report = _run(
        tmp_path,
        _element(id="MOD-001", element_type="module", title="Root"),
        _element(id="COM-001", title="Orphan"),
        allowed_parents={"modules.module": ["modules.module"], "modules.component": []},
    )

    hits = [e for e in report.errors if "report_parentless_elements" in e.message]
    assert [e.element_id for e in hits] == ["COM-001"]
    assert "modules.module" in hits[0].message


def _files(project: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(project)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in (project / "aspects").rglob("*.md")
    }


async def test_run_validate_warns_for_every_child_file_in_aspect_root_without_modifying(
    tmp_path: Path,
) -> None:
    storage, methodology = _project(
        tmp_path,
        [
            {"name": "module", "title": "Module", "parent": None},
            {"name": "component", "title": "Component", "parent": "module"},
        ],
        _element(id="MOD-001", element_type="module", title="Root"),
        _element(id="COM-001", title="Misplaced child one", parent="MOD-001"),
        _element(id="COM-002", title="Misplaced child two", parent="MOD-001"),
        _element(id="COM-003", title="Correctly nested child", parent="MOD-001"),
    )
    for eid in ("COM-001", "COM-002"):
        source = tmp_path / "aspects" / storage.get_element_path(eid)
        source.rename(tmp_path / "aspects" / "modules" / source.name)
    storage.refresh_if_changed()
    before = _files(tmp_path)

    report = await run_validate_tool(storage, MethodologyEngine(methodology))

    hits = [
        w
        for w in report["warnings"]
        if "report_misplaced_element_files" in w["message"]
    ]
    assert {w["element_id"] for w in hits} == {"COM-001", "COM-002"}
    assert len(hits) == 2
    for entry in hits:
        assert entry["severity"] == "warning"
        assert entry["element_id"] in entry["message"]
        assert "expected folder 'aspects/modules/MOD-001'" in entry["message"]
        assert (
            f"actual location 'aspects/modules/{entry['element_id']}.md'"
            in entry["message"]
        )
    assert report["errors"] == []
    assert report["passed"] is True
    assert report["fixed"] == 0
    assert _files(tmp_path) == before


@pytest.mark.parametrize(
    ("parent_path", "expected_folder"),
    [
        ("modules/GRAND-001/MOD-001.md", "modules/GRAND-001/MOD-001"),
        ("modules/MOD-001/index.md", "modules/MOD-001"),
        ("other/MOD-001.md", "other/MOD-001"),
    ],
)
def test_misplaced_warning_uses_the_parents_actual_folder(
    parent_path: str, expected_folder: str
) -> None:
    report = _misplaced({"MOD-001": parent_path, "COM-001": "modules/COM-001.md"})

    assert len(report.warnings) == 1
    assert f"expected folder 'aspects/{expected_folder}'" in report.warnings[0].message


def test_misplaced_child_is_reported_even_when_parent_file_is_missing() -> None:
    report = ValidationReport()
    child = _element(id="COM-001", title="Child", parent="MOD-001")
    before = child.model_dump()

    _check_misplaced_element_files(
        report, _FakeStorage({"COM-001": "modules/COM-001.md"}), [child]
    )

    assert [w.element_id for w in report.warnings] == ["COM-001"]
    assert "expected folder 'aspects/modules/MOD-001'" in report.warnings[0].message
    assert child.model_dump() == before


def test_child_without_a_file_location_is_not_reported_as_misplaced() -> None:
    report = _misplaced({"MOD-001": "modules/MOD-001.md"})
    assert not report.warnings
