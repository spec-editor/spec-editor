"""COM-816: the shared view-criterion helper and the run_validate warning."""

from src.config.methodology import Methodology
from src.mcp.validator import validate
from src.mcp.view_criteria import has_view_criterion, is_view_criterion
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies

DOM_ONLY = {
    "kind": "deterministic",
    "command": "npx playwright test tests/widget.spec.ts -g 'count of rows'",
    "expected": "data-testid=row count is 3",
}
VISION_JUDGE = {"kind": "judge", "needs_vision": True, "expected": "Looks right"}
REFERENCE_SHOT = {
    "kind": "deterministic",
    "command": "npx playwright test tests/widget-screenshot.spec.ts -g click",
    "expected": "after click the list is rendered and toHaveScreenshot matches the reference",
}


@verifies("COM-816")
def test_view_criterion_helper():
    """"""
    assert is_view_criterion(VISION_JUDGE)
    assert is_view_criterion(REFERENCE_SHOT)
    assert not is_view_criterion(DOM_ONLY)
    assert not is_view_criterion({"kind": "judge", "needs_vision": False})
    assert not has_view_criterion([DOM_ONLY])
    assert has_view_criterion([DOM_ONLY, VISION_JUDGE])


def _warnings(tmp_path, acceptance):
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="WID-001",
            aspect="user_interface",
            element_type="widget",
            title="Row list",
            status=ElementStatus.CONFIRMED,
            attributes={"acceptance": acceptance},
        )
    )
    report = validate(storage, Methodology(name="t"))
    return [w for w in report.warnings if "rendered view" in w.message]


@verifies("COM-816")
def test_run_validate_warns_confirmed_widget_without_view_criterion(tmp_path):
    """"""
    warnings = _warnings(tmp_path, [DOM_ONLY])
    assert len(warnings) == 1 and "WID-001" in warnings[0].message


@verifies("COM-816")
def test_run_validate_silent_for_widget_with_view_criterion(tmp_path):
    """"""
    assert _warnings(tmp_path, [DOM_ONLY, VISION_JUDGE]) == []
