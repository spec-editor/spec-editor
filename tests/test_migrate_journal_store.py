"""COM-602: merge real JSONL and SQLite histories through explicit migration."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.config.project_runtime_paths import project_runtime_dir
from src.journal import store
from src.journal.models import JournalEvent
from src.tracing import verifies


def source_events(project):
    """Inspect explicit migration inputs; production readers never open them."""
    result = []
    for path in sorted((project / "journal").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            try:
                result.append(JournalEvent.model_validate_json(line))
            except ValueError:
                pass
    return result


def event(seq, ts, **payload):
    return JournalEvent(seq=seq, ts=ts, kind="test/migration", payload=payload)


def seed(project, source, own=()):
    journal = project / "journal"
    journal.mkdir(exist_ok=True)
    for e in source:
        with (journal / f"{e.ts[:10]}.jsonl").open("a") as stream:
            stream.write(json.dumps(e.model_dump(mode="json")) + "\n")
    conn = store.connect(project)
    for e in own:
        conn.execute(
            "INSERT INTO journal_events VALUES (?, ?, ?)", (e.seq, e.ts, store._dump(e))
        )
    conn.close()


def rows(project):
    conn = store.connect(project)
    try:
        return conn.execute(
            "SELECT seq, ts, data FROM journal_events ORDER BY seq"
        ).fetchall()
    finally:
        conn.close()


def history(project):
    return [
        json.loads(data)
        for _, _, data in rows(project)
        if json.loads(data)["kind"] != "journal/store_migrated"
    ]


def write_state(project, cursor, fired):
    runtime = project_runtime_dir(project)
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "engine_cursor.json").write_text(
        json.dumps({"seq": cursor, "other": "keep"})
    )
    (runtime / "engine_fired_keys.json").write_text(json.dumps(fired))


def state(project):
    runtime = project_runtime_dir(project)
    return [
        json.loads((runtime / name).read_text())
        for name in ("engine_cursor.json", "engine_fired_keys.json")
    ]


def test_merge_preserves_jsonl_deduplicates_twins_and_sorts_store(bound_project):
    project = bound_project
    source = [
        event(
            100 + i,
            f"2026-01-01T00:{i // 60:02}:{i % 60:02}Z",
            i=i,
            nested={"a": 1, "b": 2},
        )
        for i in range(100)
    ]
    twins = [
        e.model_copy(
            update={
                "seq": i + 1,
                "payload": {
                    "nested": {"b": 2, "a": 1},
                    "i": e.payload["i"],
                },
            }
        )
        for i, e in enumerate(source[-10:])
    ]
    # Store seq order deliberately disagrees with timestamp order, including a tie.
    newer = [
        event(11 + i, f"2026-02-01T00:00:{(9 - i) // 2:02}Z", own=i) for i in range(10)
    ]
    seed(project, source, twins + newer)
    write_state(project, 15, {"twin": 5, "new": 11, "zero": 0, "label": "keep"})

    assert store.migrate_journal_store(project) == {"events": 110, "enabled": True}
    actual = history(project)
    assert actual[:100] == [e.model_dump(mode="json") for e in source]
    ordered = sorted(newer, key=lambda e: (e.ts, e.seq))
    assert actual[100:] == [
        e.model_copy(update={"seq": 200 + i}).model_dump(mode="json")
        for i, e in enumerate(ordered)
    ]
    mapping = {e.seq: 200 + i for i, e in enumerate(ordered)}
    assert state(project) == [
        {"seq": mapping[15], "other": "keep"},
        {"twin": 194, "new": mapping[11], "zero": 0, "label": "keep"},
    ]
    assert store.is_enabled(project)
    seqs = [seq for seq, _, _ in sorted(rows(project), key=lambda r: (r[1], r[0]))]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
    before = rows(project), state(project)
    store.migrate_journal_store(project)
    assert (rows(project), state(project)) == before


def test_199_jsonl_and_ten_overlapping_store_seqs(bound_project):
    source = [
        event(i + 1, f"2026-01-01T00:{i // 60:02}:{i % 60:02}Z", source=i)
        for i in range(199)
    ]
    own = [event(i + 1, f"2026-02-01T00:00:{i:02}Z", own=i) for i in range(10)]
    seed(bound_project, source, own)
    assert store.migrate_journal_store(bound_project)["enabled"]
    assert history(bound_project) == [e.model_dump(mode="json") for e in source] + [
        e.model_copy(update={"seq": 200 + i}).model_dump(mode="json")
        for i, e in enumerate(own)
    ]


@pytest.mark.parametrize("damage", ["missing", "extra", "differing", "ts"])
def test_verification_rolls_back_and_reports_differences_in_jsonl(
    bound_project, monkeypatch, damage
):
    source = [event(100, "2026-01-01T00:00:00Z", source=True)]
    own = [event(1, "2026-02-01T00:00:00Z", own=True)]
    seed(bound_project, source, own)
    write_state(bound_project, 1, {"key": 1})
    before = rows(bound_project), state(bound_project)
    verify = store._migration_differences

    def corrupt(conn, expected):
        if damage == "missing":
            conn.execute("DELETE FROM journal_events WHERE seq=100")
        elif damage == "extra":
            conn.execute(
                "INSERT INTO journal_events SELECT 999, ts, data FROM journal_events WHERE seq=100"
            )
        elif damage == "ts":
            conn.execute("UPDATE journal_events SET ts='wrong' WHERE seq=100")
        else:
            conn.execute(
                "UPDATE journal_events SET data=json_set(data, '$.payload.changed', 1) WHERE seq=100"
            )
        return verify(conn, expected)

    monkeypatch.setattr(store, "_migration_differences", corrupt)
    assert not store.migrate_journal_store(bound_project)["enabled"]
    assert not store.is_enabled(bound_project)
    assert (rows(bound_project), state(bound_project)) == before
    diagnostics = source_events(bound_project)[-1]
    assert diagnostics.kind == "journal/store_migration_mismatch"
    assert diagnostics.payload[{"ts": "differing"}.get(damage, damage)]
    monkeypatch.setattr(store, "_migration_differences", verify)
    # Retry includes the diagnostic as JSONL history, without copying own rows twice.
    assert store.migrate_journal_store(bound_project)["enabled"]
    assert sum(e["payload"].get("own") is True for e in history(bound_project)) == 1


@pytest.mark.parametrize(
    "invalid", ["reversed_jsonl", "early_store", "malformed", "bad_ts"]
)
def test_invalid_history_is_not_enabled(bound_project, invalid):
    source = [event(10, "2026-01-01T00:00:01Z"), event(20, "2026-01-01T00:00:02Z")]
    own = [event(1, "2026-02-01T00:00:00Z", own=True)]
    if invalid == "reversed_jsonl":
        source[0] = source[0].model_copy(update={"ts": "2026-01-01T00:00:03Z"})
    elif invalid == "early_store":
        own[0] = own[0].model_copy(update={"ts": "2025-01-01T00:00:00Z"})
    elif invalid == "bad_ts":
        own[0] = own[0].model_copy(update={"ts": "bad timestamp"})
    seed(bound_project, source, own)
    if invalid == "malformed":
        with next((bound_project / "journal").glob("*.jsonl")).open("a") as stream:
            stream.write("not json\n")
    before = rows(bound_project)
    assert not store.migrate_journal_store(bound_project)["enabled"]
    assert not store.is_enabled(bound_project)
    assert rows(bound_project) == before
    assert source_events(bound_project)[-1].kind == "journal/store_migration_mismatch"


@verifies("COM-2168")
def test_duplicate_seq_is_imported_under_new_seq_and_reported(bound_project):
    """"""
    source = [event(10, "2026-01-01T00:00:01Z"), event(20, "2026-01-01T00:00:02Z")]
    source[1] = source[1].model_copy(update={"seq": 10})
    seed(bound_project, source)
    result = store.migrate_journal_store(bound_project)
    assert result["enabled"]
    assert result["renumbered_seqs"] == [{"from": 10, "to": 11}]
    assert store.is_enabled(bound_project)
    stored = [r for r in rows(bound_project) if "test/migration" in r[2]]
    assert [r[0] for r in stored] == [10, 11]


@pytest.mark.parametrize("new_row", [False, True])
def test_interrupted_state_rewrite_resumes_without_double_remap(
    bound_project, monkeypatch, new_row
):
    source = [event(100, "2026-01-01T00:00:00Z")]
    own = [event(1, "2026-02-01T00:00:00Z"), event(2, "2026-02-01T00:00:01Z")]
    seed(bound_project, source, own)
    write_state(bound_project, 1, {"key": 2})
    from src.storage import atomic_write

    real = atomic_write.atomic_write_text

    def fail_second(path, text):
        if path.name == "engine_fired_keys.json":
            raise OSError("interrupted state rewrite")
        real(path, text)

    monkeypatch.setattr(atomic_write, "atomic_write_text", fail_second)
    with pytest.raises(OSError, match="interrupted"):
        store.migrate_journal_store(bound_project)
    assert not store.is_enabled(bound_project)
    assert state(bound_project)[0]["seq"] == 101
    if new_row:
        conn = store.connect(bound_project)
        e = event(103, "2026-02-01T00:00:00.500Z", added="during restart")
        conn.execute(
            "INSERT INTO journal_events VALUES (?, ?, ?)", (e.seq, e.ts, store._dump(e))
        )
        conn.close()
    monkeypatch.setattr(atomic_write, "atomic_write_text", real)
    assert store.migrate_journal_store(bound_project)["enabled"]
    assert state(bound_project) == [
        {"seq": 101, "other": "keep"},
        {"key": 103 if new_row else 102},
    ]
    before = rows(bound_project), state(bound_project)
    store.migrate_journal_store(bound_project)
    assert (rows(bound_project), state(bound_project)) == before


@pytest.mark.parametrize("location", ["inside", "outside", "other_project"])
def test_migrate_with_path_other_cwd_binds_before_tracing(tmp_path, location):
    project = tmp_path / "target"
    project.mkdir()
    (project / "project.yaml").write_text(
        "key: migration-test\nid: migration-test-id\n"
    )
    (project / "aspects").mkdir()
    seed(
        project,
        [event(10, "2026-01-01T00:00:00Z", source=True)],
        [event(1, "2026-02-01T00:00:00Z", own=True)],
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    if location == "other_project":
        (outside / "project.yaml").write_text("key: wrong\nid: wrong-id\n")
        (outside / "aspects").mkdir()
        (outside / "local.yaml").write_text("{}\n")
    root = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "PYTHONPATH": str(root),
        "HOME": str(tmp_path / "home"),
        "SPEC_EDITOR_NATIVE_CORE": "",
        "SPEC_EDITOR_PROJECT": "",
    }
    cmd = [sys.executable, "-m", "src.main", "migrate", "-p", str(project), "--yes"]
    cwd = project if location == "inside" else outside
    first = subprocess.run(
        cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=60
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert store.is_enabled(project)
    data = history(project)
    assert [
        (e["seq"], e["payload"]) for e in data if e["kind"] == "test/migration"
    ] == [(10, {"source": True}), (11, {"own": True})]
    second = subprocess.run(
        cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=60
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert (
        sum(
            json.loads(d)["kind"] == "journal/store_migrated"
            for _, _, d in rows(project)
        )
        == 1
    )
    assert not (project_runtime_dir(outside) / "events.db").exists()


@pytest.mark.parametrize("source_only", [True, False])
def test_cursor_gaps_and_source_only_positions(bound_project, source_only):
    source = [event(100, "2026-01-01T00:00:00Z"), event(200, "2026-01-01T00:00:01Z")]
    own = (
        []
        if source_only
        else [event(10, "2026-02-01T00:00:00Z"), event(30, "2026-02-01T00:00:01Z")]
    )
    seed(bound_project, source, own)
    write_state(
        bound_project,
        200 if source_only else 20,
        {"before": 5, "between": 150 if source_only else 25, "after": 999},
    )
    assert store.migrate_journal_store(bound_project)["enabled"]
    assert state(bound_project) == [
        {"seq": 200 if source_only else 201, "other": "keep"},
        {
            "before": 0,
            "between": 100 if source_only else 201,
            "after": 200 if source_only else 202,
        },
    ]


def test_mismatch_retry_without_initial_jsonl(bound_project, monkeypatch):
    seed(bound_project, [], [event(1, "2026-01-01T00:00:00Z", own=True)])
    verify = store._migration_differences
    monkeypatch.setattr(store, "_migration_differences", lambda *_: {"missing": [1]})
    assert not store.migrate_journal_store(bound_project)["enabled"]
    monkeypatch.setattr(store, "_migration_differences", verify)
    assert store.migrate_journal_store(bound_project)["enabled"]
    assert sum(e["payload"].get("own") is True for e in history(bound_project)) == 1


def test_timestamp_order_uses_instants_not_iso_string_spelling(bound_project):
    seed(
        bound_project,
        [event(10, "2026-01-01T00:00:00Z")],
        [
            event(1, "2026-02-01T01:00:00+01:00", own="first"),
            event(2, "2026-02-01T00:30:00Z", own="second"),
        ],
    )
    assert store.migrate_journal_store(bound_project)["enabled"]
    assert [e["payload"]["own"] for e in history(bound_project)[1:]] == [
        "first",
        "second",
    ]


def test_unreadable_source_is_not_silently_omitted(bound_project, monkeypatch):
    seed(
        bound_project,
        [event(100, "2026-01-01T00:00:00Z")],
        [event(1, "2026-02-01T00:00:00Z")],
    )
    before = rows(bound_project)
    real = Path.open

    def refuse_source(path, mode="r", *args, **kwargs):
        if path.name == "2026-01-01.jsonl" and mode == "r":
            raise PermissionError("source inaccessible")
        return real(path, mode, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "open", refuse_source)
        assert not store.migrate_journal_store(bound_project)["enabled"]
    assert not store.is_enabled(bound_project)
    assert rows(bound_project) == before
    diagnostics = source_events(bound_project)[-1]
    assert (
        diagnostics.payload["unreadable_jsonl_files"][0]["file"] == "2026-01-01.jsonl"
    )


def test_migrate_journal_consolidates_199_records_and_twins(bound_project):
    source = [
        event(i + 1, f"2026-01-01T00:{i // 60:02}:{i % 60:02}Z", source=i)
        for i in range(199)
    ]
    twins = [e.model_copy(update={"seq": i + 1}) for i, e in enumerate(source[-10:])]
    newer = [event(i + 11, f"2026-02-01T00:00:{9 - i:02}Z", own=i) for i in range(10)]
    seed(bound_project, source, twins + newer)
    write_state(bound_project, 11, {"twin": 1, "new": 11})
    assert store.migrate_journal_store(bound_project) == {
        "events": 209,
        "enabled": True,
    }
    actual = history(bound_project)
    assert len(actual) == 209
    assert actual[:199] == [e.model_dump(mode="json") for e in source]
    assert [e["seq"] for e in actual[199:]] == list(range(200, 210))
    assert [e["ts"] for e in actual] == sorted(e["ts"] for e in actual)
    assert state(bound_project) == [
        {"seq": 209, "other": "keep"},
        {"twin": 190, "new": 209},
    ]
    before = rows(bound_project), state(bound_project)
    store.migrate_journal_store(bound_project)
    assert before == (rows(bound_project), state(bound_project))
