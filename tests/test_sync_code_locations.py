"""Integration coverage for declared code-location reporting, repair and refusal."""

import shutil
from pathlib import Path

import pytest

from src.storage.code_locations import (
    StaleCodeLocationError,
    stale_report,
    sync_code_locations,
)
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element
from src.tracing import implements_module, verifies

implements_module("COM-1803")


ROOT = Path(__file__).resolve().parent.parent


def _el(eid, locs):
    return Element(
        id=eid,
        title=eid,
        aspect="modules",
        element_type="component",
        content="x",
        attributes={"code_locations": locs},
    )


@pytest.fixture
def storage(tmp_path):
    shutil.copy(
        ROOT / "data/methodologies/waterfall.yaml", tmp_path / "methodology.yaml"
    )
    return FilesystemStorage(tmp_path)


@pytest.fixture(params=["string", "mapping"])
def location(request):
    def entry(path):
        if request.param == "mapping":
            return {"path": path, "line": 7, "symbol": "example"}
        return path

    return entry


@pytest.fixture
def stale_storage(storage, tmp_path, location):
    """Start with valid declarations, then move one file and delete another."""
    (tmp_path / "old").mkdir()
    (tmp_path / "old/moved.py").write_text("x", encoding="utf-8")
    (tmp_path / "gone.py").write_text("x", encoding="utf-8")
    (tmp_path / "ok.py").write_text("x", encoding="utf-8")
    storage.write_element(_el("COM-1", [location("ok.py")]), intent="create")
    storage.write_element(
        _el(
            "COM-2", [location("old/moved.py"), location("gone.py"), location("ok.py")]
        ),
        intent="create",
    )
    storage.write_element(_el("COM-3", []), intent="create")
    assert stale_report(storage, tmp_path) == {"count": 0, "elements": {}}

    (tmp_path / "new").mkdir()
    (tmp_path / "old/moved.py").rename(tmp_path / "new/moved.py")
    (tmp_path / "gone.py").unlink()
    return storage


@verifies("COM-1803")
def test_sync_code_locations_report_counts_elements(stale_storage, tmp_path):
    """"""
    before = {path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")}

    assert stale_report(stale_storage, tmp_path) == {
        "count": 1,
        "elements": {"COM-2": ["old/moved.py", "gone.py"]},
    }
    assert {
        path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")
    } == before


@verifies("COM-1803")
def test_sync_code_locations_repairs_and_persists(stale_storage, tmp_path, location):
    """"""
    assert stale_report(stale_storage, tmp_path)["count"] == 1

    assert sync_code_locations(stale_storage, tmp_path) == {
        "repointed": {"COM-2": {"old/moved.py": "new/moved.py"}},
        "removed": {"COM-2": ["gone.py"]},
        "count": 0,
    }

    reopened = FilesystemStorage(tmp_path)
    assert reopened.read_element("COM-2").attributes["code_locations"] == [
        location("new/moved.py"),
        location("ok.py"),
    ]
    assert reopened.read_element("COM-1").attributes["code_locations"] == [
        location("ok.py")
    ]
    assert reopened.read_element("COM-3").attributes["code_locations"] == []
    assert stale_report(reopened, tmp_path) == {"count": 0, "elements": {}}
    assert sync_code_locations(reopened, tmp_path) == {
        "repointed": {},
        "removed": {},
        "count": 0,
    }


@pytest.mark.parametrize("intent", ["create", "update"])
@verifies("COM-1803")
def test_sync_code_locations_write_refuses_nonexistent_file(
    storage, tmp_path, location, intent
):
    """"""
    (tmp_path / "ok.py").write_text("x", encoding="utf-8")
    if intent == "update":
        storage.write_element(_el("COM-4", [location("ok.py")]), intent="create")
    before = {path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")}

    with pytest.raises(
        StaleCodeLocationError, match=r"COM-4:.*nonexistent file: nope\.py"
    ):
        storage.write_element(
            _el("COM-4", [location("ok.py"), location("nope.py")]),
            intent=intent,
        )

    assert {
        path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")
    } == before
    reopened = FilesystemStorage(tmp_path)
    if intent == "update":
        assert reopened.read_element("COM-4").attributes["code_locations"] == [
            location("ok.py")
        ]
    else:
        assert not reopened.exists("COM-4")
    assert stale_report(reopened, tmp_path) == {"count": 0, "elements": {}}
