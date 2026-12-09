""""""

import pytest

from src.journal import continuity, store
from src.journal import writer as w
from src.journal.reader import JournalReader
from src.tracing import implements_module
from tests.test_journal_continuity_on_start import _truncate

implements_module("COM-2427")


def _refuse_setup(tmp_path):
    w.JournalWriter(tmp_path).append("a/b")
    w.JournalWriter(tmp_path).append("a/c")
    _truncate(tmp_path)
    w._continuity_checked.clear()
    w._refusal_reported.clear()
    w._refusal_error_journaled.clear()


def test_retry_config_reads_environment(monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL_CONTINUITY_RETRIES", "4")
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL_CONTINUITY_PAUSE_S", "0.01")
    assert w._continuity_retry_config() == (4, 0.01)


def test_retry_rereads_and_recovers(tmp_path, monkeypatch):
    _refuse_setup(tmp_path)
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL_CONTINUITY_RETRIES", "3")
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL_CONTINUITY_PAUSE_S", "0")
    real = continuity.continuity_judgement
    calls = []

    def judge(path):
        calls.append(1)
        if len(calls) < 3:
            return real(path)
        return True, None, 0, 0

    monkeypatch.setattr(continuity, "continuity_judgement", judge)
    w.JournalWriter(tmp_path).append("a/d")
    assert len(calls) == 3


def test_persistent_refusal_spills_and_journals_one_error(tmp_path, monkeypatch):
    _refuse_setup(tmp_path)
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL_CONTINUITY_RETRIES", "2")
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL_CONTINUITY_PAUSE_S", "0")
    for _ in range(2):
        with pytest.raises(w.JournalContinuityError):
            w.JournalWriter(tmp_path).append("a/d")
    kinds = [e.kind for e in JournalReader(tmp_path).iter_events()]
    assert kinds.count("error/journal-continuity") == 1
    assert store.refused_spilled.get() is True
