"""Exercise the sampled-journal builder through its API and CLI."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from scripts import journal_fixture
from src.tracing import implements_module

implements_module("COM-1657")


SCRIPT = Path(journal_fixture.__file__)


def _live_project(root, sequences):
    db = root / "runtime" / "events.db"
    db.parent.mkdir(parents=True)
    tree = root / "aspects" / "requirements"
    tree.mkdir(parents=True)
    (tree / "REQ-1.md").write_text(
        "---\nid: REQ-1\n---\nLive requirement\n", encoding="utf-8"
    )
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript(
            "CREATE TABLE journal_events (seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, data TEXT NOT NULL);"
            "CREATE TABLE journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "INSERT INTO journal_meta VALUES ('schema_version', '1');"
            "CREATE INDEX journal_events_ts ON journal_events (ts);"
            "CREATE INDEX journal_events_kind ON journal_events (json_extract(data, '$.kind'));"
            "CREATE TABLE journal_event_elements (element_id TEXT NOT NULL, seq INTEGER NOT NULL, "
            "PRIMARY KEY(element_id, seq)) WITHOUT ROWID;"
            "CREATE TRIGGER journal_event_elements_ins AFTER INSERT ON journal_events BEGIN "
            "INSERT OR IGNORE INTO journal_event_elements (element_id, seq) "
            "SELECT value, NEW.seq FROM json_each(NEW.data, '$.elements') WHERE type = 'text'; END;"
            "CREATE TRIGGER journal_event_elements_del AFTER DELETE ON journal_events BEGIN "
            "DELETE FROM journal_event_elements WHERE seq = OLD.seq; END;"
        )
        con.executemany(
            "INSERT INTO journal_events VALUES (?, ?, ?)",
            (
                (
                    seq,
                    "2026-10-21T00:00:00Z",
                    json.dumps(
                        {"seq": seq, "kind": "note/test", "elements": ["REQ-1"]}
                    ),
                )
                for seq in sequences
            ),
        )
    return db


@pytest.mark.parametrize(
    "keep, expected",
    [(1, [90]), (3, [20, 40, 90]), (5, [2, 10, 20, 40, 90]), (9, [2, 10, 20, 40, 90])],
)
def test_journal_fixture_retains_latest_sequences_and_tree(tmp_path, keep, expected):
    sequences = [2, 10, 20, 40, 90]
    db = _live_project(tmp_path / "live", sequences)
    before = db.read_bytes()
    out = tmp_path / "sample"

    assert journal_fixture.build_fixture(db, out, keep) == len(expected)

    with closing(sqlite3.connect(out / "runtime" / "events.db")) as con:
        assert [
            row[0] for row in con.execute("SELECT seq FROM journal_events ORDER BY seq")
        ] == expected
        assert [
            row[0]
            for row in con.execute(
                "SELECT seq FROM journal_event_elements ORDER BY seq"
            )
        ] == expected
        assert con.execute("SELECT * FROM journal_meta").fetchall() == [
            ("schema_version", "1")
        ]
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall() == [
            ("journal_event_elements_ins",),
            ("journal_event_elements_del",),
        ]
        assert con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'journal_events_kind'"
        ).fetchall() == [("journal_events_kind",)]
        assert not con.execute(
            "SELECT name FROM sqlite_master WHERE name = 'fixture_element_seq'"
        ).fetchall()
    source = db.parent.parent / "aspects" / "requirements" / "REQ-1.md"
    target = out / "aspects" / "requirements" / "REQ-1.md"
    assert target.read_bytes() == source.read_bytes()
    target.write_text("sample edits", encoding="utf-8")
    assert "Live requirement" in source.read_text(encoding="utf-8")
    assert db.read_bytes() == before
    assert sorted(path.name for path in (out / "runtime").iterdir()) == ["events.db"]


def test_journal_fixture_includes_committed_wal_events(tmp_path):
    # URI metacharacters must be escaped when opening the source read-only.
    db = _live_project(tmp_path / "live?#", [1])
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO journal_events VALUES (2, 'now', '{}')")
        writer.commit()
        assert Path(str(db) + "-wal").stat().st_size > 0
        assert journal_fixture.build_fixture(db, tmp_path / "sample", keep=1) == 1
        with closing(
            sqlite3.connect(tmp_path / "sample" / "runtime" / "events.db")
        ) as sample:
            assert sample.execute("SELECT seq FROM journal_events").fetchall() == [(2,)]
        assert writer.execute("SELECT COUNT(*) FROM journal_events").fetchone() == (2,)


@pytest.mark.parametrize("keep", [None, 1_000], ids=["default-300k", "bulk-trim"])
def test_journal_fixture_cli_samples_large_journal(tmp_path, keep):
    db = _live_project(tmp_path / "live", range(1, 300_002))
    command = [sys.executable, str(SCRIPT), "--copy", str(db)]
    out = tmp_path / "journal_fixture"
    tree_file = Path("requirements/REQ-1.md")
    if keep is not None:
        out = tmp_path / "custom-sample"
        tree = tmp_path / "custom-tree"
        tree.mkdir()
        tree_file = Path("COM-1657.md")
        (tree / tree_file).write_text("custom element tree", encoding="utf-8")
        command.extend(["--keep", str(keep), "--out", str(out), "--tree", str(tree)])
    result = subprocess.run(
        command,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    expected = 300_000 if keep is None else keep
    assert f"kept {expected} events" in result.stdout
    with closing(sqlite3.connect(out / "runtime" / "events.db")) as con:
        assert con.execute(
            "SELECT MIN(seq), MAX(seq), COUNT(*) FROM journal_events"
        ).fetchone() == (300_002 - expected, 300_001, expected)
        assert con.execute(
            "SELECT MIN(seq), MAX(seq), COUNT(*) FROM journal_event_elements"
        ).fetchone() == (300_002 - expected, 300_001, expected)
    assert (out / "aspects" / tree_file).is_file()
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT COUNT(*) FROM journal_events").fetchone() == (
            300_001,
        )


def test_journal_fixture_empty_journal_and_custom_tree(tmp_path):
    db = _live_project(tmp_path / "live", [])
    tree = tmp_path / "custom-tree"
    tree.mkdir()
    (tree / "COM-1.md").write_text("custom tree", encoding="utf-8")
    out = tmp_path / "sample"
    assert journal_fixture.build_fixture(db, out, tree=tree) == 0
    assert (out / "aspects" / "COM-1.md").read_text(encoding="utf-8") == "custom tree"
    assert not (out / "aspects" / "requirements").exists()


@pytest.mark.parametrize("keep", [0, -1])
def test_journal_fixture_rejects_invalid_keep(tmp_path, keep):
    db = _live_project(tmp_path / "live", [1])
    out = tmp_path / "sample"
    with pytest.raises(ValueError, match="positive"):
        journal_fixture.build_fixture(db, out, keep)
    assert not out.exists()


@pytest.mark.parametrize("destination", ["live", "sample", "alias", "file"])
def test_journal_fixture_refuses_existing_output_without_modifying_it(
    tmp_path, destination
):
    db = _live_project(tmp_path / "live", [1, 2])
    out = tmp_path / destination
    if destination == "file":
        out.write_text("keep me", encoding="utf-8")
        sentinel = out
    elif destination == "alias":
        out.symlink_to(db.parent.parent, target_is_directory=True)
        sentinel = out / "sentinel"
    else:
        out.mkdir(exist_ok=True)
        sentinel = out / "sentinel"
    sentinel.write_text("keep me", encoding="utf-8")
    before = db.read_bytes()
    with pytest.raises(FileExistsError, match="already exists"):
        journal_fixture.build_fixture(db, out, keep=1)
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert db.read_bytes() == before


def test_journal_fixture_refuses_dangling_output_symlink(tmp_path):
    db = _live_project(tmp_path / "live", [1, 2])
    out = tmp_path / "sample"
    target = tmp_path / "missing-output"
    out.symlink_to(target, target_is_directory=True)
    before = db.read_bytes()

    with pytest.raises(FileExistsError, match="already exists"):
        journal_fixture.build_fixture(db, out, keep=1)

    assert out.is_symlink()
    assert out.readlink() == target
    assert not target.exists()
    assert db.read_bytes() == before


def test_journal_fixture_refuses_output_resolving_to_existing_directory(tmp_path):
    db = _live_project(tmp_path / "live", [1, 2])
    target = tmp_path / "sample"
    target.mkdir()
    out = tmp_path / "missing" / ".." / "sample"

    with pytest.raises(FileExistsError, match="already exists"):
        journal_fixture.build_fixture(db, out, keep=1)

    assert list(target.iterdir()) == []
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("linked_tree", [False, True])
def test_journal_fixture_refuses_output_inside_source_tree(tmp_path, linked_tree):
    db = _live_project(tmp_path / "live", [1])
    tree = db.parent.parent / "aspects"
    if linked_tree:
        moved = tmp_path / "element-tree"
        tree.rename(moved)
        tree.symlink_to(moved, target_is_directory=True)
    out = tree / "sample"
    with pytest.raises(ValueError, match="outside"):
        journal_fixture.build_fixture(db, out)
    assert not out.exists()


def test_journal_fixture_cli_reports_invalid_input(tmp_path):
    db = _live_project(tmp_path / "live", [1])
    out = tmp_path / "sample"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--copy",
            str(db),
            "--out",
            str(out),
            "--keep",
            "-1",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "keep must be a positive" in result.stderr
    assert "Traceback" not in result.stderr
    assert not out.exists()


def test_journal_fixture_missing_tree_fails_before_copying(tmp_path):
    db = _live_project(tmp_path / "live", [1])
    out = tmp_path / "sample"
    with pytest.raises(NotADirectoryError):
        journal_fixture.build_fixture(db, out, tree=tmp_path / "missing-tree")
    assert not out.exists()


def test_journal_fixture_missing_source_does_not_create_database(tmp_path):
    db = tmp_path / "missing" / "runtime" / "events.db"
    out = tmp_path / "sample"
    with pytest.raises(FileNotFoundError):
        journal_fixture.build_fixture(db, out)
    assert not db.exists()
    assert not out.exists()


def test_journal_fixture_requires_current_element_index_schema(tmp_path):
    db = _live_project(tmp_path / "live", [1, 2])
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("DROP TABLE journal_event_elements")
    before = db.read_bytes()
    out = tmp_path / "sample"
    with pytest.raises(sqlite3.OperationalError, match="journal_event_elements"):
        journal_fixture.build_fixture(db, out, keep=1)
    assert not out.exists()
    assert not list(tmp_path.glob(".journal-fixture-*"))
    assert db.read_bytes() == before


def test_journal_fixture_failed_copy_leaves_no_partial_sample(tmp_path, monkeypatch):
    db = _live_project(tmp_path / "live", [1, 2])
    before = db.read_bytes()
    out = tmp_path / "sample"

    def fail(*args):
        raise OSError("tree copy failed")

    monkeypatch.setattr(journal_fixture.shutil, "copytree", fail)
    with pytest.raises(OSError, match="tree copy failed"):
        journal_fixture.build_fixture(db, out, keep=1)
    assert not out.exists()
    assert not list(tmp_path.glob(".journal-fixture-*"))
    assert db.read_bytes() == before
