"""COM-353/COM-354/COM-355: the duty summary, read off fixture journal records.

The night of SRC-BUG-134 as the journal has it — an incident, a task done, a
verification, a release, an account limit, and interventions of every origin
including one nobody can attribute — and the four things the requirements ask
of the assembly over it: determinism, an explicit answer for an empty interval,
all three sections present with references that lead back to real records, an
empty section marked rather than omitted, and interventions kept apart by
origin.




"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.journal.duty_summary import (
    EMPTY_SECTION_MARKER,
    NO_EVENTS_MARKER,
    ORIGIN_HUMAN,
    ORIGIN_OPERATOR,
    ORIGIN_OPS,
    ORIGIN_UNDETERMINED,
    SECTION_ORDER,
    build_duty_summary,
    read_duty_records,
)
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies

implements_module("COM-353", "COM-354", "COM-355")


NIGHT_START = datetime(2026, 9, 27, 0, 0, tzinfo=UTC)
NIGHT_END = datetime(2026, 9, 27, 6, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def project_identity(tmp_path, monkeypatch):
    (tmp_path / "project.yaml").write_text("key: duty-summary-test\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)


def _ts(minutes: int) -> str:
    """A moment ``minutes`` into the night, in the journal's own spelling."""
    at = NIGHT_START + timedelta(minutes=minutes)
    return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")


@pytest.fixture
@verifies("REQ-294", note="account identity survives model normalization.")
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project whose journal holds one night of records."""
    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
    writer = JournalWriter(tmp_path)
    # Incident: recognised by the normalised cause of the deploy failure.
    writer.append(
        "delivery/deploy-incident-opened",
        {"cause_key": "npm-install-timeout", "plan_id": "PLAN-7"},
        ts=_ts(10),
        elements=["COM-215"],
    )
    # Done / verified / released.
    writer.append("task/done", {"task_id": "T-1", "outcome": "merged"}, ts=_ts(20))
    writer.append(
        "task/verify",
        {"task_id": "T-1", "verdict": "passed", "attempt": 1},
        ts=_ts(25),
    )
    writer.append(
        "delivery/green-stand-deployed",
        {"revision": "rev-42", "status": "deployed"},
        ts=_ts(30),
    )
    # Account limit: the weekly window used up, and the pause lifting.
    writer.append(
        "provider/rate_limited",
        {
            "role": "coder",
            "account_id": "claude-primary",
            "provider": "claude_code",
            "model": "opus",
            "reason": "weekly_limit",
            "task_id": "T-2",
        },
        ts=_ts(40),
    )
    # Interventions, one per origin plus one the journal cannot attribute.
    writer.append(
        "ops/action-applied",
        {
            "check": "restart_storm",
            "action": "pause_role",
            "addressee_id": "coder",
            "outcome": "applied",
        },
        agent="ops",
        ts=_ts(50),
    )
    writer.append(
        "delivery/validator-human-round-recorded",
        {"actor": "human", "source_id": "SRC-BUG-134", "outcome": "accept"},
        ts=_ts(60),
    )
    writer.append(
        "server/restart_requested",
        {"requested_by": "operator", "reason": "bundle changed"},
        ts=_ts(70),
    )
    writer.append(
        "gate/decision",
        {"gate": "review", "task_id": "T-3", "decision": "approved"},
        ts=_ts(80),
    )
    # Outside the interval: the half-open end must leave it out.
    writer.append(
        "task/done",
        {"task_id": "T-9"},
        ts=NIGHT_END.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    )
    return tmp_path


def test_duty_summary_arbitrary_period_reads_only_the_interval(project: Path) -> None:
    """The interval is the caller's, and half-open: the record stamped exactly
    at ``until`` belongs to the next interval, not this one."""
    summary = build_duty_summary(project, since=NIGHT_START, until=NIGHT_END)

    done = summary.section("done_verified_released")
    assert done is not None
    assert [row.target for row in done.rows if row.activity == "done"] == ["T-1"]

    later = build_duty_summary(
        project, since=NIGHT_END, until=NIGHT_END + timedelta(hours=1)
    )
    later_done = later.section("done_verified_released")
    assert later_done is not None
    assert [row.target for row in later_done.rows] == ["T-9"]


def test_duty_summary_deterministic_over_unchanged_journal(project: Path) -> None:
    """Repeated assembly over an unchanged journal is byte-identical."""
    first = build_duty_summary(project, since=NIGHT_START, until=NIGHT_END)
    second = build_duty_summary(project, since=NIGHT_START, until=NIGHT_END)

    assert first.model_dump_json() == second.model_dump_json()
    assert first.payload() == second.payload()


def test_duty_summary_empty_period_carries_the_no_events_marker(
    project: Path,
) -> None:
    """An interval with no records still returns a summary, and says so."""
    quiet_start = NIGHT_END + timedelta(days=1)
    summary = build_duty_summary(
        project, since=quiet_start, until=quiet_start + timedelta(hours=6)
    )

    assert summary.no_events is True
    assert summary.marker == NO_EVENTS_MARKER
    assert [section.id for section in summary.sections] == list(SECTION_ORDER)
    assert all(section.empty for section in summary.sections)
    assert all(section.marker == EMPTY_SECTION_MARKER for section in summary.sections)


def test_duty_summary_sections_are_present_and_reference_the_journal(
    project: Path,
) -> None:
    """All three required sections are there, and every row leads back to the
    record it was read off."""
    summary = build_duty_summary(project, since=NIGHT_START, until=NIGHT_END)
    records = read_duty_records(project, since=NIGHT_START, until=NIGHT_END)
    by_seq = {record.seq: record for record in records}

    assert [section.id for section in summary.sections] == list(SECTION_ORDER)
    assert summary.no_events is False

    incidents = summary.section("incidents")
    assert incidents is not None
    assert [row.recognised_by for row in incidents.rows] == ["npm-install-timeout"]
    assert incidents.rows[0].ref.elements == ("COM-215",)

    done = summary.section("done_verified_released")
    assert done is not None
    assert [row.activity for row in done.rows] == ["done", "verified", "released"]

    limits = summary.section("account_limits")
    assert limits is not None
    assert [(row.account_id, row.limit_event) for row in limits.rows] == [
        ("claude-primary", "exhaustion")
    ]

    for section in summary.sections:
        for row in section.rows:
            record = by_seq[row.ref.journal_seq]
            assert row.ref.kind == record.kind == row.kind
            assert row.ref.ts == record.ts == row.at


def test_duty_summary_empty_section_is_marked_not_omitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A section with no data is present-and-empty with its marker; the ones
    with data carry no marker."""
    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
    JournalWriter(tmp_path).append("task/done", {"task_id": "T-1"}, ts=_ts(5))

    summary = build_duty_summary(tmp_path, since=NIGHT_START, until=NIGHT_END)

    assert [section.id for section in summary.sections] == list(SECTION_ORDER)
    assert summary.marker == ""
    done = summary.section("done_verified_released")
    assert done is not None
    assert done.empty is False
    assert done.marker == ""
    for section_id in ("incidents", "account_limits", "interventions"):
        section = summary.section(section_id)
        assert section is not None
        assert section.empty is True
        assert section.marker == EMPTY_SECTION_MARKER
    assert summary.payload()["sections"][0]["empty"] is True


def test_duty_summary_intervention_rows_keep_their_source_apart(
    project: Path,
) -> None:
    """Every intervention is one row with its own origin — human, operator and
    Ops never merge, and the one the journal cannot attribute is kept with the
    undetermined marker instead of being dropped."""
    summary = build_duty_summary(project, since=NIGHT_START, until=NIGHT_END)
    interventions = summary.section("interventions")
    assert interventions is not None

    origins = [row.origin for row in interventions.rows]
    assert origins == [
        ORIGIN_OPS,
        ORIGIN_HUMAN,
        ORIGIN_OPERATOR,
        ORIGIN_UNDETERMINED,
    ]
    assert len(set(origins)) == len(origins)

    ops_row, human_row, operator_row, unknown_row = interventions.rows
    assert (ops_row.target, ops_row.outcome) == ("coder", "applied")
    assert (human_row.target, human_row.outcome) == ("SRC-BUG-134", "accept")
    assert operator_row.at == _ts(70)
    assert unknown_row.kind == "gate/decision"
    assert unknown_row.target == "T-3"
    assert unknown_row.outcome == "approved"
