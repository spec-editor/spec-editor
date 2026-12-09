"""COM-462: run_validate flags a stale draft source without analysis task."""

import os
import time

from src.config.methodology import Methodology
from src.mcp.validator import validate
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element


def _setup(tmp_path):
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(aspect="sources", element_type="source", id="SRC-1", title="t")
    )
    path = tmp_path / "aspects" / storage.get_element_path("SRC-1")
    old = time.time() - 3600
    os.utime(path, (old, old))
    return storage


def _warns(storage, queued):
    r = validate(
        storage,
        Methodology(name="t"),
        analysis_queued=queued,
        draft_threshold_minutes=30,
    )
    return [w for w in r.warnings if "draft_without_analysis" in w.message]


def test_draft_without_analysis_lint(tmp_path):
    storage = _setup(tmp_path)
    w = _warns(storage, set())
    assert len(w) == 1 and "SRC-1" in w[0].message and "minutes" in w[0].message


def test_draft_without_analysis_lint_cleared_by_task(tmp_path):
    assert _warns(_setup(tmp_path), {"SRC-1"}) == []


def test_report_parentless_elements_error_names_id_and_parent_type(tmp_path):
    from tests.test_validator_requirement_form import _element, _run

    report = _run(tmp_path, _element(id="COM-001", title="Orphan", parent=None))
    hits = [e for e in report.errors if "report_parentless_elements" in e.message]
    assert [e.element_id for e in hits] == ["COM-001"]
    assert "modules.module" in hits[0].message


def test_report_parentless_elements_skips_element_with_parent(tmp_path):
    from tests.test_validator_requirement_form import _element, _run

    report = _run(
        tmp_path,
        _element(id="MOD-001", element_type="module", title="Root module"),
        _element(id="COM-001", title="Child", parent="MOD-001"),
    )
    assert not [e for e in report.errors if "report_parentless_elements" in e.message]


def _ui_project(tmp_path, *elements):
    """A user_interface aspect with the screen → widget → control hierarchy."""
    import yaml

    methodology = Methodology(
        name="t",
        aspects=[
            {
                "name": "user_interface",
                "title": "User Interface",
                "element_types": [
                    {"name": "screen", "title": "Screen", "parent": None},
                    {"name": "widget", "title": "Widget", "parent": "screen"},
                    {"name": "control", "title": "Control", "parent": "widget"},
                ],
            }
        ],
    )
    (tmp_path / "methodology.yaml").write_text(
        yaml.safe_dump(methodology.model_dump(exclude_unset=True)), encoding="utf-8"
    )
    storage = FilesystemStorage(tmp_path)
    for element in elements:
        storage.write_element(element)
    return storage, methodology


def _ui(element_type, eid, parent=None):
    return Element(
        aspect="user_interface",
        element_type=element_type,
        id=eid,
        title=eid,
        parent=parent,
    )


def test_report_parentless_elements_widget_and_control_without_parent(tmp_path):
    storage, methodology = _ui_project(
        tmp_path,
        _ui("screen", "SCR-001"),
        _ui("widget", "WID-001"),
        _ui("control", "WID-002"),
    )
    report = validate(storage, methodology, fix=False)
    hits = {
        e.element_id: e.message
        for e in report.errors
        if "report_parentless_elements" in e.message
    }
    assert sorted(hits) == ["WID-001", "WID-002"]
    assert "WID-001" in hits["WID-001"] and "user_interface.screen" in hits["WID-001"]
    assert "WID-002" in hits["WID-002"] and "user_interface.widget" in hits["WID-002"]


def test_report_parentless_elements_widget_and_control_with_parents(tmp_path):
    storage, methodology = _ui_project(
        tmp_path,
        _ui("screen", "SCR-001"),
        _ui("widget", "WID-001", parent="SCR-001"),
        _ui("control", "WID-002", parent="WID-001"),
    )
    report = validate(storage, methodology, fix=False)
    assert not [e for e in report.errors if "report_parentless_elements" in e.message]


def test_report_misplaced_element_files_warns_until_moved_under_parent(tmp_path):
    storage, methodology = _ui_project(
        tmp_path, _ui("screen", "SCR-001"), _ui("widget", "WID-001", parent="SCR-001")
    )
    nested = tmp_path / "aspects" / storage.get_element_path("WID-001")
    root = tmp_path / "aspects" / "user_interface" / nested.name
    content = nested.read_text(encoding="utf-8")
    nested.rename(root)
    storage.refresh_if_changed()

    def misplaced():
        report = validate(storage, methodology, fix=False)
        return [
            w for w in report.warnings if "report_misplaced_element_files" in w.message
        ]

    hits = misplaced()
    assert [w.element_id for w in hits] == ["WID-001"]
    assert "expected folder 'aspects/user_interface/SCR-001'" in hits[0].message
    assert "actual location 'aspects/user_interface/WID-001.md'" in hits[0].message
    assert root.read_text(encoding="utf-8") == content  # validation changes no element

    root.rename(nested)
    storage.refresh_if_changed()
    assert misplaced() == []
    assert FilesystemStorage(tmp_path).read_element("WID-001").parent == "SCR-001"
