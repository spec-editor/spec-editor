""""""

from __future__ import annotations

from src.journal.rotation import journal_files
from src.tracing import implements_module

implements_module(
    "REQ-069", note="one ``journal_files`` for reader, writer and rotation."
)


def _touch(path, name):
    (path / name).write_text("", encoding="utf-8")


def test_journal_files_monthly_sorted(tmp_path):
    for name in ("2026-09.jsonl", "2026-07.jsonl", "2026-08.jsonl", "notes.txt"):
        _touch(tmp_path, name)
    assert [p.name for p in journal_files(tmp_path)] == [
        "2026-07.jsonl",
        "2026-08.jsonl",
        "2026-09.jsonl",
    ]


def test_journal_files_monthly_wins_over_daily(tmp_path):
    _touch(tmp_path, "2026-09.jsonl")
    _touch(tmp_path, "2026-10-01.jsonl")
    assert [p.name for p in journal_files(tmp_path)] == ["2026-09.jsonl"]


def test_journal_files_daily_sorted(tmp_path):
    for name in ("2026-10-02.jsonl", "2026-09-30.jsonl", "2026-10-01.jsonl"):
        _touch(tmp_path, name)
    assert [p.name for p in journal_files(tmp_path)] == [
        "2026-09-30.jsonl",
        "2026-10-01.jsonl",
        "2026-10-02.jsonl",
    ]


def test_journal_files_missing_dir(tmp_path):
    assert journal_files(tmp_path / "journal") == []
