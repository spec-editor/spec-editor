"""cleanup_deprecated_sources (COM-928) and observation lint (COM-930)."""

from datetime import UTC, datetime, timedelta

from src.mcp.validator import ValidationReport, _check_observation_entries
from src.services.source_cleanup import cleanup_deprecated_sources, is_fixed_defect
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies


def _el(id_, aspect, status, content="x", **kw):
    return Element(
        id=id_,
        aspect=aspect,
        element_type="source" if aspect == "sources" else "component",
        title=id_,
        content=content,
        status=status,
        **kw,
    )


def test_cleanup_deprecated_sources(tmp_path):
    (tmp_path / "aspects" / "sources").mkdir(parents=True)
    st = FilesystemStorage(tmp_path)
    st.write_element(_el("SRC-001", "sources", ElementStatus.DEPRECATED))
    st.write_element(_el("SRC-002", "sources", ElementStatus.DEPRECATED))
    st.write_element(_el("SRC-003", "sources", ElementStatus.DEPRECATED))
    st.write_element(
        _el(
            "COM-002",
            "modules",
            ElementStatus.CONFIRMED,
            "text",
            derived_from=["SRC-001"],
        )
    )
    st.write_element(
        _el(
            "COM-001",
            "modules",
            ElementStatus.CONFIRMED,
            "see SRC-002",
            derived_from=["SRC-002"],
        )
    )
    dry = cleanup_deprecated_sources(st)
    assert dry["dry_run"] and dry["deletable"] == ["SRC-001"]
    assert dry["reported"] == [
        {"source": "SRC-003", "reason": "no confirmed requirement"}
    ]
    assert dry["blocked"] == [{"source": "SRC-002", "blocking_element": "COM-001"}]
    assert st.read_element("SRC-001")
    done = cleanup_deprecated_sources(st, approved=True)
    assert done["deleted"] == ["SRC-001"]
    assert {e.id for e in st.list_all()} == {"SRC-002", "SRC-003", "COM-001", "COM-002"}


def test_cleanup_deprecated_sources_without_confirmed_requirement_is_never_deleted(
    tmp_path,
):
    (tmp_path / "aspects" / "sources").mkdir(parents=True)
    st = FilesystemStorage(tmp_path)
    st.write_element(_el("SRC-003", "sources", ElementStatus.DEPRECATED))
    for result in (
        cleanup_deprecated_sources(st),
        cleanup_deprecated_sources(st, approved=True, project_path=tmp_path),
    ):
        assert result["deletable"] == [] and result["deleted"] == []
        assert result["reported"] == [
            {"source": "SRC-003", "reason": "no confirmed requirement"}
        ]
    assert st.read_element("SRC-003")


def test_cleanup_deprecated_sources_confirmed_requirement_approved_batch(tmp_path):
    (tmp_path / "aspects" / "sources").mkdir(parents=True)
    st = FilesystemStorage(tmp_path)
    for sid in ("SRC-001", "SRC-002"):
        st.write_element(_el(sid, "sources", ElementStatus.DEPRECATED))
    st.write_element(
        _el(
            "COM-002",
            "modules",
            ElementStatus.CONFIRMED,
            "text",
            derived_from=["SRC-001", "SRC-002"],
        )
    )
    dry = cleanup_deprecated_sources(st, project_path=tmp_path)
    assert (
        dry["dry_run"]
        and dry["deletable"] == ["SRC-001", "SRC-002"]
        and dry["deleted"] == []
    )
    done = cleanup_deprecated_sources(st, approved=True, project_path=tmp_path)
    assert done["deleted"] == ["SRC-001", "SRC-002"] and done["batch"]
    assert {e.id for e in st.list_all()} == {"COM-002"}


@verifies("COM-928")
def test_cleanup_fixed_bugs_counts_only_released():
    """"""
    released = _el(
        "SRC-BUG-001",
        "sources",
        ElementStatus.CONFIRMED,
        attributes={"phase": "released"},
    )
    open_bug = _el("SRC-BUG-002", "sources", ElementStatus.CONFIRMED)
    deprecated = _el(
        "SRC-BUG-003",
        "sources",
        ElementStatus.DEPRECATED,
        attributes={"phase": "released"},
    )
    delivered = _el(
        "SRC-BUG-005",
        "sources",
        ElementStatus.DEPRECATED,
        attributes={"closed_reason": "delivered: DEP-7"},
    )
    doc = _el(
        "SRC-004", "sources", ElementStatus.CONFIRMED, attributes={"phase": "released"}
    )
    assert [
        e.id
        for e in (released, open_bug, deprecated, delivered, doc)
        if is_fixed_defect(e)
    ] == ["SRC-BUG-001", "SRC-BUG-005"]


@verifies("COM-930")
def test_validate_observation_stale_and_non_english():
    """"""
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    new = datetime.now(UTC).isoformat()
    els = [
        _el(
            "COM-1",
            "modules",
            ElementStatus.DRAFT,
            attributes={"observation": {"added_at": old, "text": "ok"}},
        ),
        _el(
            "COM-2",
            "modules",
            ElementStatus.DRAFT,
            attributes={
                "observation": {
                    "added_at": new,
                    "text": "\u043f\u0440\u0438\u0432\u0435\u0442",
                }
            },
        ),
        _el(
            "COM-3",
            "modules",
            ElementStatus.DRAFT,
            attributes={"observation": {"added_at": new, "text": "fine"}},
        ),
    ]
    r = ValidationReport()
    _check_observation_entries(r, els)
    assert sorted(w.element_id for w in r.warnings) == ["COM-1", "COM-2"]


def test_cleanup_deprecated_sources_selection(tmp_path):
    """@implements pytest -q tests/test_source_cleanup.py -k "cleanup_deprecated_sources and selection" """
    (tmp_path / "aspects" / "sources").mkdir(parents=True)
    st = FilesystemStorage(tmp_path)
    st.write_element(_el("SRC-001", "sources", ElementStatus.DEPRECATED))
    st.write_element(_el("SRC-002", "sources", ElementStatus.DEPRECATED))
    st.write_element(_el("SRC-003", "sources", ElementStatus.CONFIRMED))
    st.write_element(
        _el("COM-001", "modules", ElementStatus.CONFIRMED, derived_from=["SRC-001"])
    )
    st.write_element(
        _el("COM-002", "modules", ElementStatus.CONFIRMED, derived_from=["SRC-002"])
    )
    st.write_element(
        _el("COM-003", "modules", ElementStatus.DRAFT, derived_from=["SRC-002"])
    )
    result = cleanup_deprecated_sources(st)
    # SRC-002 has a linked draft element, so it is neither selected nor reported;
    # the confirmed SRC-003 is not deprecated and is ignored.
    assert result["deletable"] == ["SRC-001"]
    assert result["blocked"] == [] and result["reported"] == []


def test_cleanup_deprecated_sources_dry_run(tmp_path):
    """@implements pytest -q tests/test_source_cleanup.py -k "cleanup_deprecated_sources and dry_run" """
    (tmp_path / "aspects" / "sources").mkdir(parents=True)
    st = FilesystemStorage(tmp_path)
    st.write_element(_el("SRC-001", "sources", ElementStatus.DEPRECATED))
    st.write_element(
        _el("COM-001", "modules", ElementStatus.CONFIRMED, derived_from=["SRC-001"])
    )
    result = cleanup_deprecated_sources(st)
    assert result["dry_run"] is True
    assert result["deletable"] == ["SRC-001"] and result["deleted"] == []
    assert "batch" not in result
    assert st.read_element("SRC-001")
