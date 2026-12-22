""""""

from types import SimpleNamespace

import pytest

from src.storage.violates import check_released_violates
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1810")


class _Storage:
    def __init__(self, sources):
        self._sources = sources

    def read_element(self, eid):
        return self._sources[eid]


def _bug(links):
    return SimpleNamespace(
        relationships={"violates": [SimpleNamespace(target=t) for t in links]}
    )


def test_check_released_violates_reports_links_of_released_bugs_only():
    storage = _Storage({"SRC-1": _bug(["REQ-1", "REQ-2"]), "SRC-2": _bug(["REQ-3"])})
    released = {"SRC-1": "v1"}
    assert check_released_violates(storage, ["SRC-1", "SRC-2"], released.get) == [
        "SRC-1->REQ-1",
        "SRC-1->REQ-2",
    ]


def test_check_released_violates_skips_missing_source():
    assert check_released_violates(_Storage({}), ["SRC-9"], lambda _b: "v1") == []


@pytest.mark.parametrize(
    "kind, payload, elements",
    [
        ("deployment/recorded", {"commit": "abc"}, ["REQ-1"]),
        (
            "deployment/recorded",
            {"snapshot_revision_id": "abc", "source_ids": ["SRC-1"]},
            [],
        ),
        (
            "deployment/recorded",
            {"commit": "abc", "metadata": {"source_ids": ["SRC-1"]}},
            [],
        ),
        ("delivery/blue-promoted", {"revision": "abc", "element_ids": ["REQ-1"]}, []),
    ],
)
def test_check_released_violates_validator_reports_released_bug_only(
    bound_project, kind, payload, elements
):
    """Exercise real release evidence through the validator without mutating either bug."""
    import shutil

    from src.config._data_path import data_path
    from src.config.methodology import load_methodology
    from src.journal.context import emit
    from src.journal.reader import JournalReader
    from src.mcp.validator import validate
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    shutil.copy(SAMPLE_METHODOLOGY_PATH, bound_project / "methodology.yaml")
    storage = FilesystemStorage(bound_project)
    for source_id in ("SRC-1", "SRC-2"):
        storage.write_element(
            Element(
                id=source_id,
                aspect="sources",
                element_type="source",
                title=source_id,
                status=ElementStatus.REVIEWED,
                relationships={
                    "violates": [
                        RelationshipEntry(role="violates", target="REQ-1"),
                        RelationshipEntry(role="violates", target="REQ-2"),
                    ]
                },
            ),
            actor="owner",
            run_id="fixture",
        )
    for target in ("REQ-1", "REQ-2"):
        storage.write_element(
            Element(
                id=target,
                aspect="non_functional",
                element_type="requirement",
                title=target,
                derived_from=["SRC-1"],
            ),
            actor="owner",
            run_id="fixture",
        )
    methodology = load_methodology(bound_project / "methodology.yaml")

    def remarks():
        report = validate(storage, methodology, fix=False)
        return [w for w in report.warnings if "released_violates:" in w.message]

    for event_kind, event_payload in (
        ("deployment/recorded", {"purpose": "test", "status": "live"}),
        ("deployment/recorded", {"purpose": "release", "status": "failed"}),
        ("deployment/recorded", {"purpose": "release", "status": "deploying"}),
        ("deployment/recorded", {"purpose": "release", "status": "rolled_back"}),
        ("delivery/blue-promotion-coalesced", {"revision": "pending"}),
    ):
        emit(event_kind, event_payload, project_path=bound_project, elements=["REQ-1"])
    assert remarks() == []
    emit(
        kind,
        {
            "purpose": "release",
            "status": "live",
            "deployment_id": "release-abc",
            **payload,
        },
        project_path=bound_project,
        elements=elements,
    )
    before = JournalReader(bound_project).last_seq()
    warnings = remarks()
    assert len(warnings) == 2
    assert {w.element_id for w in warnings} == {"SRC-1"}
    assert all(
        w.field == "relationships.violates" and "abc" in w.message for w in warnings
    )
    for target in ("REQ-1", "REQ-2"):
        assert any(f"SRC-1->{target}" in w.message for w in warnings)
    assert len(remarks()) == 2
    assert JournalReader(bound_project).last_seq() == before
    assert len(storage.read_element("SRC-1").relationships["violates"]) == 2
    assert len(storage.read_element("SRC-2").relationships["violates"]) == 2
