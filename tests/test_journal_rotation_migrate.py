""""""

import json

from src.config.project_runtime_paths import project_runtime_dir
from src.journal import store
from src.journal.reader import JournalReader
from src.journal.rotation import split_monthly_journal
from src.tracing import implements_module, verifies

implements_module("COM-383")


@verifies("REQ-376", note="COM-2137: files are explicit migration inputs.")
def test_split_monthly_into_days(tmp_path):
    jd = tmp_path / "journal"
    jd.mkdir()
    ev = lambda seq, ts: json.dumps(
        {"seq": seq, "ts": ts, "kind": "x/y", "payload": {}}
    )
    (jd / "2026-09.jsonl").write_text(
        "\n".join(
            [ev(1, "2026-09-01T00:00:00.000Z"), ev(2, "2026-09-02T00:00:00.000Z")]
        )
        + "\n"
    )
    res = split_monthly_journal(tmp_path)
    assert res == {"files": 1, "days": 2, "events": 2}
    assert not (jd / "2026-09.jsonl").exists()
    assert (jd / "2026-09-01.jsonl").is_file() and (
        jd / ".index" / "2026-09-02.json"
    ).is_file()

    assert sorted(
        {
            event.seq
            for _, events in store._input_events_by_file(tmp_path)
            for event in events
        }
    ) == [1, 2]
    assert [e.kind for e in JournalReader(tmp_path).iter_events()] == [
        "journal/rotated_daily"
    ]


def test_rotate_journal_daily_and_monthly_migration(tmp_path):
    from src.journal.store import migrate_journal_store
    from src.journal.writer import JournalWriter

    jd = tmp_path / "journal"
    jd.mkdir()
    ev = lambda seq, ts: json.dumps(
        {"seq": seq, "ts": ts, "kind": "x/y", "payload": {}}
    )
    (jd / "2026-09.jsonl").write_text(
        "\n".join(
            [ev(1, "2026-09-01T00:00:00.000Z"), ev(2, "2026-09-02T00:00:00.000Z")]
        )
        + "\n"
    )
    # COM-556/COM-602: current writers use the store; import the existing
    # file history explicitly before appending to it.
    assert migrate_journal_store(tmp_path)["enabled"]
    first = JournalWriter(tmp_path).append("a/b")
    assert first.seq == 4  # seq 3 records journal/store_migrated.
    assert [e.seq for e in JournalReader(tmp_path).iter_events()] == [1, 2, 3, 4]
    assert not list(jd.glob("2026-09-??.jsonl"))
    split_monthly_journal(tmp_path)
    assert (jd / "archive" / "2026-09.jsonl").is_file()
    seqs = [e.seq for e in JournalReader(tmp_path).iter_events()]
    assert seqs[:4] == [1, 2, 3, 4] and seqs[-1] == 5  # rotated_daily event
    assert JournalWriter(tmp_path).append("a/c").seq == 6


@verifies("REQ-376", note="COM-2136 retires files into the rollback snapshot.")
def test_migrate_cli_splits_monthly_and_is_idempotent(tmp_path):
    from click.testing import CliRunner

    from src.cli.commands import cli

    jd = tmp_path / "journal"
    jd.mkdir()
    ev = lambda seq, ts: json.dumps(
        {"seq": seq, "ts": ts, "kind": "x/y", "payload": {}}
    )
    (jd / "2026-09.jsonl").write_text(
        "\n".join(
            [ev(1, "2026-09-01T00:00:00.000Z"), ev(2, "2026-09-02T00:00:00.000Z")]
        )
        + "\n"
    )
    r = CliRunner().invoke(cli, ["migrate", "-p", str(tmp_path), "--yes"])
    assert r.exit_code == 0, r.output
    assert "journal days" in r.output, r.output

    from zipfile import ZipFile

    with ZipFile(
        project_runtime_dir(tmp_path) / "migrations/journal-store-rollback.zip"
    ) as snapshot:
        assert "journal/archive/2026-09.jsonl" in snapshot.namelist()
    assert [e.ts for e in JournalReader(tmp_path).iter_events() if e.kind == "x/y"] == [
        "2026-09-01T00:00:00.000Z",
        "2026-09-02T00:00:00.000Z",
    ]
    r2 = CliRunner().invoke(cli, ["migrate", "-p", str(tmp_path), "--yes"])
    assert r2.exit_code == 0, r2.output
    assert "no monthly files" in r2.output, r2.output


def test_split_mismatch_keeps_monthly_file(tmp_path, monkeypatch):
    import pytest

    from src.journal import rotation

    jd = tmp_path / "journal"
    jd.mkdir()
    (jd / "2026-09.jsonl").write_text(
        json.dumps(
            {"seq": 1, "ts": "2026-09-01T00:00:00.000Z", "kind": "x/y", "payload": {}}
        )
        + "\n"
    )
    real = rotation._seqs
    monkeypatch.setattr(
        rotation,
        "_seqs",
        lambda files: real(files) if files[0].name.startswith("2026-09.") else set(),
    )
    with pytest.raises(ValueError):
        rotation.split_monthly_journal(tmp_path)
    assert (jd / "2026-09.jsonl").is_file() and not (jd / "archive").exists()
