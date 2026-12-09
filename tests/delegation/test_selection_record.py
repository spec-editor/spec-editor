"""Tests for COM-107's selection record: method, coverage and distance, stored.

Covers building the record off every outcome ``select_role`` can reach —
reused, matched, an extended role, a composed one and a blocked selection —
and the append-only file it round-trips through: writing, reading back,
filtering by role and task, paging, and refusing a malformed or unjustified
line.


"""

from __future__ import annotations

import json

import pytest

from src.delegation.gap_closure import GapClosureMethod
from src.delegation.role_composer import ProximityMetric, RoleComposerConfig
from src.delegation.role_selection import (
    AgentsTree,
    RoleCandidate,
    SelectionOutcome,
    select_role,
)
from src.delegation.role_spec import (
    RoleProvenance,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
)
from src.delegation.selection_record import (
    SELECTION_RECORD_KIND,
    SelectionMethod,
    SelectionRecord,
    SelectionRecordError,
    append_selection_record,
    read_selection_records,
    record_for_selection,
    selection_record_path,
)
from src.tracing import implements_module

implements_module("COM-107")


def _entry(
    name: str, *tools: str, verdict: SkillScanVerdict = SkillScanVerdict.SAFE
) -> SkillCatalogEntry:
    return SkillCatalogEntry(name=name, tools=tools, verdict=verdict)


CATALOG = SkillCatalog.of(
    _entry("physics", "Solver", "Read"),
    _entry("thermal", "Solver"),
    _entry("optics", "Solver"),
    _entry("astro_navigation", "Solver", verdict=SkillScanVerdict.DANGEROUS),
)

TREE = AgentsTree.of(RoleCandidate.declared("physics_modeller", ("physics", "thermal")))


def _composed_for_task(task: str) -> AgentsTree:
    from src.delegation.role_composer import compose_role

    result = compose_role(
        ("physics", "thermal"),
        CATALOG,
        name="thermal_modeller",
        purpose="composed for the task",
        provenance=RoleProvenance(composed_by="project-manager", task=task),
    )
    assert result.role is not None
    return AgentsTree.of(
        RoleCandidate.declared("physics_modeller", ("physics", "thermal")),
        RoleCandidate.from_composed(result.role),
    )


# ── record_for_selection: one outcome at a time ─────────────────────────


def test_a_matched_selection_records_reuse_with_its_coverage_and_distance() -> None:
    selection = select_role(("physics", "thermal"), TREE)
    assert selection.outcome is SelectionOutcome.MATCHED

    record = record_for_selection(selection)

    assert record.outcome is SelectionOutcome.MATCHED
    assert record.method is SelectionMethod.REUSE
    assert record.role == "physics_modeller"
    assert record.coverage == 1.0
    assert record.distance == 0.0
    assert record.distance_metric is ProximityMetric.SKILL_JACCARD
    assert record.justification == selection.justification


def test_a_reused_selection_records_reuse_too() -> None:
    tree = _composed_for_task("compute the regime")
    selection = select_role(("physics", "thermal"), tree, task="compute the regime")
    assert selection.outcome is SelectionOutcome.REUSED

    record = record_for_selection(selection)

    assert record.method is SelectionMethod.REUSE
    assert record.role == "thermal_modeller"
    assert record.task == "compute the regime"


def test_an_extended_role_records_the_internal_catalog_method() -> None:
    selection = select_role(("physics", "thermal", "optics"), TREE, catalog=CATALOG)
    assert selection.outcome is SelectionOutcome.EXTEND_ROLE

    record = record_for_selection(selection)

    assert record.method is SelectionMethod.INTERNAL_CATALOG
    assert record.role == "physics_modeller"
    assert record.coverage is not None
    assert record.distance is not None


def test_an_extended_role_records_external_search_when_the_closure_found_it() -> None:
    selection = select_role(("physics", "thermal", "optics"), TREE, catalog=CATALOG)
    assert selection.outcome is SelectionOutcome.EXTEND_ROLE

    record = record_for_selection(
        selection, gap_closure_method=GapClosureMethod.EXTERNAL_SEARCH
    )

    assert record.method is SelectionMethod.EXTERNAL_SEARCH


def test_a_composed_role_records_the_new_role_method() -> None:
    narrow = AgentsTree.of(RoleCandidate.declared("plotter", ()))
    selection = select_role(
        ("physics", "thermal"),
        narrow,
        catalog=CATALOG,
        task="compute the regime",
        config=RoleComposerConfig(max_missing_skills=0, max_missing_share=0.0),
    )
    assert selection.outcome is SelectionOutcome.COMPOSED

    record = record_for_selection(selection)

    assert record.method is SelectionMethod.NEW_ROLE
    assert record.role == selection.composed.name
    assert record.task == "compute the regime"


def test_a_blocked_selection_records_no_method_and_no_role() -> None:
    selection = select_role(
        ("physics", "astro_navigation"), AgentsTree(), catalog=CATALOG
    )
    assert selection.outcome is SelectionOutcome.BLOCKED

    record = record_for_selection(selection)

    assert record.method is None
    assert record.role == ""
    assert record.justification == selection.justification


# ── append/read: the file round-trips every branch ──────────────────────


def test_append_and_read_round_trip_every_outcome(tmp_path) -> None:
    matched = record_for_selection(select_role(("physics", "thermal"), TREE))
    blocked = record_for_selection(
        select_role(("astro_navigation",), AgentsTree(), catalog=CATALOG)
    )

    stored_matched = append_selection_record(tmp_path, matched)
    stored_blocked = append_selection_record(tmp_path, blocked)

    assert stored_matched.seq == 1
    assert stored_blocked.seq == 2
    assert stored_matched.ts

    records = read_selection_records(tmp_path)
    # Newest first by default.
    assert [r.seq for r in records] == [2, 1]
    assert records[1].outcome is SelectionOutcome.MATCHED
    assert records[1].method is SelectionMethod.REUSE
    assert records[1].coverage == 1.0
    assert records[0].outcome is SelectionOutcome.BLOCKED
    assert records[0].method is None


def test_read_filters_by_role_and_task(tmp_path) -> None:
    append_selection_record(
        tmp_path,
        record_for_selection(
            select_role(("physics", "thermal"), TREE, task="task one")
        ),
    )
    other_tree = AgentsTree.of(RoleCandidate.declared("plotter", ("plotting",)))
    append_selection_record(
        tmp_path,
        record_for_selection(select_role(("plotting",), other_tree, task="task two")),
    )

    by_role = read_selection_records(tmp_path, role="physics_modeller")
    assert len(by_role) == 1
    assert by_role[0].role == "physics_modeller"

    by_task = read_selection_records(tmp_path, task="task two")
    assert len(by_task) == 1
    assert by_task[0].task == "task two"


def test_read_pages_with_limit_and_offset(tmp_path) -> None:
    for _ in range(3):
        append_selection_record(
            tmp_path, record_for_selection(select_role(("physics", "thermal"), TREE))
        )

    page = read_selection_records(tmp_path, limit=1, offset=1)
    assert len(page) == 1
    assert page[0].seq == 2  # newest first: seq 3, then 2, then 1


def test_reading_an_absent_file_is_an_empty_result(tmp_path) -> None:
    assert read_selection_records(tmp_path) == ()


def test_a_blank_justification_is_refused_on_write(tmp_path) -> None:
    record = SelectionRecord(outcome=SelectionOutcome.BLOCKED, justification="   ")

    with pytest.raises(SelectionRecordError, match="justification"):
        append_selection_record(tmp_path, record)

    assert not selection_record_path(tmp_path).exists()


def test_a_malformed_line_is_reported_by_number(tmp_path) -> None:
    path = selection_record_path(tmp_path)
    path.write_text("not json\n", encoding="utf-8")

    with pytest.raises(SelectionRecordError, match="line 1"):
        read_selection_records(tmp_path)


def test_an_unknown_key_is_a_schema_error_not_a_silent_drop(tmp_path) -> None:
    path = selection_record_path(tmp_path)
    path.write_text(
        json.dumps({"kind": SELECTION_RECORD_KIND, "outcome": "matched", "bogus": 1})
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(SelectionRecordError, match="unknown keys"):
        read_selection_records(tmp_path)


# ── the MCP tool ─────────────────────────────────────────────────────────


def test_the_mcp_tool_reads_the_stored_records(tmp_path) -> None:
    from src.mcp.system_tools import handle_system_command

    append_selection_record(
        tmp_path,
        record_for_selection(select_role(("physics", "thermal"), TREE, task="t1")),
    )

    result = handle_system_command(
        {
            "command": "read_selection_records",
            "project_path": str(tmp_path),
        }
    )

    assert result["status"] == "ok"
    assert len(result["records"]) == 1
    entry = result["records"][0]
    assert entry["role"] == "physics_modeller"
    assert entry["outcome"] == "matched"
    assert entry["method"] == "reuse"
    assert entry["coverage"] == 1.0
    assert entry["distance"] == 0.0


def test_a_stored_record_round_trips_through_json_dict() -> None:
    record = record_for_selection(select_role(("physics", "thermal"), TREE))
    again = SelectionRecord.from_json_dict(record.to_json_dict())

    assert again.role == record.role
    assert again.outcome is record.outcome
    assert again.method is record.method
    assert again.coverage == record.coverage
    assert again.distance == record.distance
