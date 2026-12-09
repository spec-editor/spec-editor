""""""

import json

import pytest

from src.journal import writer as w
from src.journal.reader import JournalReader
from src.tracing import implements_module, verifies
from tests.test_journal_continuity_on_start import _truncate

implements_module("COM-1246")


def test_journal_write_refused_incident_outside_journal(tmp_path):
    w._refusal_reported.discard(tmp_path.resolve())
    err = w.JournalContinuityError("refused")
    assert w.report_journal_write_refused(tmp_path, err) is True
    rt = tmp_path / "runtime"
    line = json.loads((rt / "incidents" / "journal-write-refused.jsonl").read_text())
    assert line["kind"] == "incident/journal-write-refused"
    assert "journal-write-refused" in (rt / "supervisor.log").read_text()
    assert (
        json.loads((rt / "delivery_report_banner.json").read_text())["incident"]
        == line["kind"]
    )
    assert not (tmp_path / "journal").exists()


def test_journal_write_refused_incident_withdrawn_when_writes_accepted(tmp_path):
    w._refusal_reported.discard(tmp_path.resolve())
    assert w.report_journal_write_refused(tmp_path, w.JournalContinuityError("refused"))
    w.clear_journal_write_refused(tmp_path)
    rt = tmp_path / "runtime"
    assert not (rt / "incidents" / "journal-write-refused.jsonl").exists()
    assert not (rt / "delivery_report_banner.json").exists()
    assert "journal-write-refused" not in (rt / "supervisor.log").read_text()


@verifies("REQ-376", note="COM-1246 refuses writes to the active store.")
def test_journal_write_refused_supervisor_log_line_without_journal_write(tmp_path):
    w.JournalWriter(tmp_path).append("a/b")
    w.JournalWriter(tmp_path).append("a/c")

    _truncate(tmp_path)
    before = list(JournalReader(tmp_path).iter_events())
    assert len(before) == 1
    w._continuity_checked.clear()  # a new process has not checked yet
    w._refusal_reported.clear()
    with pytest.raises(w.JournalContinuityError):
        w.JournalWriter(tmp_path).append("a/d")
    log = (tmp_path / "runtime" / "supervisor.log").read_text().splitlines()
    assert [ln for ln in log if "incident/journal-write-refused" in ln]
    # the only new record is the one naming the refusal (COM-2427)
    after = list(JournalReader(tmp_path).iter_events())
    assert after[:-1] == before
    assert after[-1].kind == "error/journal-continuity"


def test_journal_write_refused_supervisor_log_has_no_line_when_not_refused(tmp_path):
    w._continuity_checked.clear()
    w.JournalWriter(tmp_path).append("a/b")
    log = tmp_path / "runtime" / "supervisor.log"
    assert not log.exists() or "journal-write-refused" not in log.read_text()
