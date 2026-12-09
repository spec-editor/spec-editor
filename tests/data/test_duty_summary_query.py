"""COM-356: the duty-summary query entry point serves the builder's own result.

One assembly, two readers: what the Inbox and Ops views render and what the
owner gets for an interval they ask for are the same payload, because the entry
point returns the builder's result verbatim and counts nothing of its own. An
empty interval comes back explicitly marked, not as an empty payload.


"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.journal.duty_query import duty_summary_for_interval, query_duty_summary
from src.journal.duty_summary import (
    EMPTY_SECTION_MARKER,
    NO_EVENTS_MARKER,
    SECTION_ORDER,
    build_duty_summary,
)
from src.journal.writer import JournalWriter
from src.tracing import implements_module

implements_module("COM-356")


NIGHT_START = datetime(2026, 9, 27, 0, 0, tzinfo=UTC)
NIGHT_END = datetime(2026, 9, 27, 6, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def project_identity(tmp_path, monkeypatch):
    (tmp_path / "project.yaml").write_text("key: duty-summary-query-test\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with one incident, one release and one Ops intervention."""
    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
    writer = JournalWriter(tmp_path)
    writer.append(
        "delivery/deploy-incident-opened",
        {"cause_key": "npm-install-timeout"},
        ts="2026-09-27T01:00:00.000Z",
    )
    writer.append(
        "delivery/green-stand-deployed",
        {"revision": "rev-42"},
        ts="2026-09-27T02:00:00.000Z",
    )
    writer.append(
        "ops/action-applied",
        {"check": "restart_storm", "action": "pause_role", "outcome": "applied"},
        agent="ops",
        ts="2026-09-27T03:00:00.000Z",
    )
    return tmp_path


def test_duty_summary_query_payload_equals_the_builder(project: Path) -> None:
    """The entry point's payload for an interval is the builder's output for
    that same interval — nothing added, nothing recomputed."""
    payload = query_duty_summary(project, since=NIGHT_START, until=NIGHT_END)
    built = build_duty_summary(project, since=NIGHT_START, until=NIGHT_END)

    assert payload == built.payload()
    assert (
        duty_summary_for_interval(project, since=NIGHT_START, until=NIGHT_END) == built
    )
    assert [section["id"] for section in payload["sections"]] == list(SECTION_ORDER)
    assert payload["no_events"] is False
    incidents = payload["sections"][0]
    assert incidents["rows"][0]["ref"]["journal_seq"] == 1
    assert incidents["rows"][0]["recognised_by"] == "npm-install-timeout"


def test_duty_summary_query_empty_period_is_marked_not_empty(project: Path) -> None:
    """An interval with no records yields the explicitly marked summary rather
    than an empty payload, so the view never shows an unexplained blank."""
    quiet = NIGHT_END + timedelta(days=1)
    payload = query_duty_summary(project, since=quiet, until=quiet + timedelta(hours=6))

    assert payload["no_events"] is True
    assert payload["marker"] == NO_EVENTS_MARKER
    assert [section["id"] for section in payload["sections"]] == list(SECTION_ORDER)
    assert all(section["rows"] == [] for section in payload["sections"])
    assert all(
        section["marker"] == EMPTY_SECTION_MARKER for section in payload["sections"]
    )
    assert (
        payload
        == build_duty_summary(
            project, since=quiet, until=quiet + timedelta(hours=6)
        ).payload()
    )
