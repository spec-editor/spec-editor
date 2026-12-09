""""""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.journal import continuity, store
from src.journal import writer as writer_mod
from src.journal.models import JournalEvent
from src.journal.writer import JournalContinuityError, JournalWriter
from src.tracing import implements_module, verifies

implements_module(
    "COM-1401",
    note="writers re-read the marker before judging continuity; a refused write is spilled.",
)


@pytest.fixture(autouse=True)
def _bound(tmp_path, monkeypatch):
    from src import tracing

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())


def _enabled(project):
    conn = store.connect(project)
    conn.execute(
        "INSERT OR REPLACE INTO journal_meta (key, value) VALUES ('store_enabled', '1')"
    )


def test_journal_continuity_other_process_after_archive(tmp_path):
    _enabled(tmp_path)
    writer_mod._continuity_checked.clear()
    writer = JournalWriter(tmp_path)
    for days in (5, 4, 1, 0):
        writer.append(
            "t/k", {}, ts=(datetime.now(UTC) - timedelta(days=days)).isoformat()
        )
    assert continuity.read_marker(tmp_path)["count"] == 4

    # An archive batch (another process's Ops tick) removes rows and rewrites the marker.
    assert store._archive_journal_events(tmp_path) == 2
    assert continuity.read_marker(tmp_path)["count"] == 2

    # The writer that checked before the batch is not refused after it ...
    writer.append("t/k", {})
    # ... nor is a process started after it.
    writer_mod._continuity_checked.clear()
    JournalWriter(tmp_path).append("t/k", {})
    assert continuity.journal_matches_marker(tmp_path)


@verifies("COM-2383", note="an archive batch between a writer's commit and its")
def test_journal_continuity_archive_between_commit_and_record_write(tmp_path):
    """
    marker update never leaves the marker past the store."""
    _enabled(tmp_path)
    writer_mod._continuity_checked.clear()
    writer = JournalWriter(tmp_path)
    for days in (5, 4, 0):
        writer.append(
            "t/k", {}, ts=(datetime.now(UTC) - timedelta(days=days)).isoformat()
        )
    # Another writer's row is committed; its record_write has not run yet.
    pending = store.append_event(
        tmp_path, JournalEvent(seq=1, ts=datetime.now(UTC).isoformat(), kind="t/k")
    )
    assert store._archive_journal_events(tmp_path) == 2
    continuity.record_write(tmp_path, pending.seq)
    ok, marker, count, last_seq = continuity.continuity_judgement(tmp_path)
    assert ok, (marker, count, last_seq)
    writer_mod._continuity_checked.clear()
    JournalWriter(tmp_path).append("t/k", {})
    writer_mod._continuity_checked.clear()


@verifies("COM-2383", note="a marker save (a server stop) between another")
def test_journal_continuity_save_marker_between_commit_and_record_write(tmp_path):
    """
    writer's commit and its marker update never leaves the marker past the store,
    not even across a following archive batch."""
    _enabled(tmp_path)
    writer_mod._continuity_checked.clear()
    writer = JournalWriter(tmp_path)
    for days in (5, 4, 0):
        writer.append(
            "t/k", {}, ts=(datetime.now(UTC) - timedelta(days=days)).isoformat()
        )
    # Another writer's row is committed; its record_write has not run yet.
    pending = store.append_event(
        tmp_path, JournalEvent(seq=1, ts=datetime.now(UTC).isoformat(), kind="t/k")
    )
    continuity.save_marker(tmp_path)
    assert store._archive_journal_events(tmp_path) == 2
    continuity.record_write(tmp_path, pending.seq)
    ok, marker, count, last_seq = continuity.continuity_judgement(tmp_path)
    assert ok and marker == {"count": count, "last_seq": last_seq}
    writer.append("t/k", {})
    assert continuity.read_marker(tmp_path) == {"count": 3, "last_seq": 5}
    writer_mod._continuity_checked.clear()
    JournalWriter(tmp_path).append("t/k", {})
    writer_mod._continuity_checked.clear()


def test_journal_continuity_other_process_after_archive_refused_write_spilled(tmp_path):
    _enabled(tmp_path)
    writer_mod._continuity_checked.clear()
    JournalWriter(tmp_path).append("t/k", {})
    continuity._write_marker(tmp_path, 100, 100)  # a store shorter than its marker
    writer_mod._continuity_checked.clear()  # a process started now
    with pytest.raises(JournalContinuityError):
        JournalWriter(tmp_path).append("t/refused", {"n": 1})
    lines = store.spill_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert [JournalEvent.model_validate_json(ln).kind for ln in lines] == ["t/refused"]
    writer_mod._continuity_checked.clear()


@verifies("COM-2383", note="native and Python paths judge alike, under the marker")
def test_journal_continuity_native_python_same_judgement(tmp_path, monkeypatch):
    """
    lock, also while a concurrent writer appends."""
    import os
    import subprocess
    import sys
    import threading
    import time
    from types import SimpleNamespace

    from src.journal.reader import JournalReader

    _enabled(tmp_path)
    JournalWriter(tmp_path).append("t/k", {})
    # Native path stub: the store is counted through the receiver, not the reader.
    native = SimpleNamespace(
        enabled=lambda _p: True,
        continuity=lambda p: dict(zip(("count", "last_seq"), JournalReader(p).size())),
    )
    monkeypatch.setattr(continuity, "_native_receiver", None)

    def verdicts():
        """(Python verdict, native verdict) for the same journal and marker."""
        continuity._native_receiver = None
        python_verdict = continuity.journal_matches_marker(tmp_path)
        continuity._native_receiver = native
        native_verdict = continuity.journal_matches_marker(tmp_path)
        continuity._native_receiver = None
        return python_verdict, native_verdict

    # The marker matches the store: both paths accept.
    count, last_seq = JournalReader(tmp_path).size()
    assert continuity.read_marker(tmp_path) == {"count": count, "last_seq": last_seq}
    assert verdicts() == (True, True)
    # The marker is ahead of the store, also one entry ahead with the same
    # last_seq (F2): both paths refuse.
    for ahead in ((count + 5, last_seq + 5), (count + 1, last_seq)):
        continuity._write_marker(tmp_path, *ahead)
        assert verdicts() == (False, False), ahead
    continuity._write_marker(tmp_path, count, last_seq)
    assert verdicts() == (True, True)

    # Both paths read the marker and count the store under the marker lock: a
    # judgement started while the lock is held waits for it, then sees the row
    # and the marker update the holder made together. A marker or a count read
    # outside the lock would judge the marker 100 ahead, or the row missing.
    def judge(out):
        out.append(continuity.journal_matches_marker(tmp_path))

    for receiver in (None, native):
        continuity._native_receiver = receiver
        result = []
        checker = threading.Thread(target=judge, args=(result,))
        with continuity._marker_lock(tmp_path):
            count, last_seq = JournalReader(tmp_path).size()
            continuity._write_marker(tmp_path, count + 100, last_seq + 100)
            checker.start()
            checker.join(0.5)
            assert checker.is_alive() and result == [], receiver
            row = store.append_event(
                tmp_path,
                JournalEvent(seq=1, ts=datetime.now(UTC).isoformat(), kind="t/k"),
            )
            continuity._write_marker(tmp_path, count + 1, row.seq)
        checker.join(10)
        assert result == [True], receiver
    continuity._native_receiver = None
    assert verdicts() == (True, True)

    # A concurrent writer process appends: on both paths every judgement
    # accepts and never sees a marker newer than the store it counted.
    code = (
        "import sys,time\n"
        "from src import tracing\n"
        "tracing.bind_from_args_or_env(sys.argv[1])\n"
        "from src.journal.writer import JournalWriter\n"
        "w=JournalWriter(sys.argv[1]);end=time.time()+5\n"
        "while time.time()<end: w.append('t/k',{})\n"
    )
    count, _ = JournalReader(tmp_path).size()
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])}
    err_path = tmp_path / "writer.stderr"
    with err_path.open("w") as err:
        proc = subprocess.Popen(
            [sys.executable, "-c", code, str(tmp_path)],
            env=env,
            cwd=tmp_path,
            stderr=err,
        )
        try:
            deadline = time.time() + 120
            while JournalReader(tmp_path).size()[0] == count and proc.poll() is None:
                assert time.time() < deadline, "writer never appended"
                time.sleep(0.05)
            rounds = 0
            while proc.poll() is None:
                assert time.time() < deadline, "writer did not finish"
                judged = []
                for receiver in (None, native):
                    continuity._native_receiver = receiver
                    ok, marker, seen, seen_seq = continuity.continuity_judgement(
                        tmp_path
                    )
                    assert ok, (receiver, marker, seen, seen_seq)
                    assert marker["count"] <= seen and marker["last_seq"] <= seen_seq
                    judged.append(continuity.journal_matches_marker(tmp_path))
                continuity._native_receiver = None
                assert judged == [True, True]
                rounds += 1
        finally:
            from tests.installation_isolation import stop_process

            stop_process(proc)
    stderr = err_path.read_text(encoding="utf-8")
    assert proc.returncode == 0, stderr
    assert "JournalContinuityError" not in stderr
    assert rounds > 0 and JournalReader(tmp_path).size()[0] > count
    assert verdicts() == (True, True)


@verifies("COM-2384", note="a refusal reports the numbers it was decided on.")
def test_journal_continuity_refusal_numbers(tmp_path):
    """"""
    _enabled(tmp_path)
    writer_mod._continuity_checked.clear()
    JournalWriter(tmp_path).append("t/k", {})
    continuity._write_marker(tmp_path, 100, 100)
    writer_mod._continuity_checked.clear()
    # Read the numbers before the refusal: the refusal itself journals an error event.
    _, marker, count, last_seq = continuity.continuity_judgement(tmp_path)
    with pytest.raises(JournalContinuityError) as exc:
        JournalWriter(tmp_path).append("t/refused", {})
    assert f"count={count}, last_seq={last_seq}" in str(exc.value)
    assert str(marker) in str(exc.value)
    writer_mod._continuity_checked.clear()


@verifies("COM-1401", note="two writer processes never make a checker refuse.")
def test_journal_continuity_two_writers_one_checker(tmp_path):
    """"""
    import subprocess
    import sys

    _enabled(tmp_path)
    JournalWriter(tmp_path).append("t/k", {})
    code = (
        "import sys;from src import tracing;tracing.bind_from_args_or_env(sys.argv[1]);"
        "from src.journal.writer import JournalWriter;"
        "w=JournalWriter(sys.argv[1]);[w.append('t/k',{}) for _ in range(30)]"
    )
    check = (
        "import sys;from src.journal import continuity as c;"
        "sys.exit(0 if all(c.journal_matches_marker(sys.argv[1]) for _ in range(60)) else 1)"
    )
    env = {**__import__("os").environ, "PYTHONPATH": str(Path(__file__).parents[1])}
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", c, str(tmp_path)], env=env, cwd=tmp_path
        )
        for c in (code, code, check)
    ]
    try:
        assert [p.wait(timeout=120) for p in procs] == [0, 0, 0]
    finally:
        from tests.installation_isolation import stop_process

        for p in procs:
            stop_process(p)


@verifies("COM-2383", note="three processes append at once for 60 s (A1); no")
def test_journal_continuity_three_process_append_60s(tmp_path):
    """
    JournalContinuityError on the Python path or on the native path (stubbed)."""
    import os
    import subprocess
    import sys

    _enabled(tmp_path)
    JournalWriter(tmp_path).append("t/k", {})
    body = (
        "import sys,time\n"
        "from src import tracing\n"
        "tracing.bind_from_args_or_env(sys.argv[1])\n"
        "@SETUP@"
        "from src.journal.writer import JournalWriter\n"
        "w=JournalWriter(sys.argv[1]);end=time.time()+60\n"
        "while time.time()<end: w.append('t/k',{})\n"
    )
    python_path = body.replace("@SETUP@", "")
    # Native path stub: the count is read through the receiver, not the reader.
    native_path = body.replace(
        "@SETUP@",
        "from src.journal import continuity as c\n"
        "from src.journal.reader import JournalReader\n"
        "class N:\n"
        " enabled=staticmethod(lambda p: True)\n"
        " continuity=staticmethod(lambda p: dict(zip(('count','last_seq'),JournalReader(p).size())))\n"
        "c._native_receiver=N\n",
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])}
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(tmp_path)],
            env=env,
            cwd=tmp_path,
            stderr=subprocess.PIPE,
            text=True,
        )
        for code in (python_path, python_path, native_path)
    ]
    try:
        results = [(p.wait(timeout=180), p.stderr.read()) for p in procs]
    finally:
        from tests.installation_isolation import stop_process

        for p in procs:
            stop_process(p)
    assert [rc for rc, _ in results] == [0, 0, 0], results
    assert not any("JournalContinuityError" in err for _, err in results)
    assert continuity.journal_matches_marker(tmp_path)


@verifies("COM-2383", note="24 hours after delivery no live record of a journal")
def test_journal_continuity_live_no_shorter_than_marker(tmp_path):
    """
    shorter than its marker is in runtime/op_events.db (sqlite3 module only).

    Post-promotion: run in the live project root 24 hours after delivery; skips
    without a live store. A record is the writer's refusal message with its
    numbers, at any level; analysis events that only quote the phrase from a
    source or a criterion do not count.
    """
    import sqlite3

    refusal = (
        "*(source store: count=[0-9]*, last_seq=[0-9]*) is shorter than its marker {*"
    )
    # The pattern finds what the writer raises today: a changed message fails here.
    _enabled(tmp_path)
    writer_mod._continuity_checked.clear()
    JournalWriter(tmp_path).append("t/k", {})
    continuity._write_marker(tmp_path, 100, 100)
    writer_mod._continuity_checked.clear()
    with pytest.raises(JournalContinuityError) as exc:
        JournalWriter(tmp_path).append("t/refused", {})
    writer_mod._continuity_checked.clear()
    assert (
        sqlite3.connect(":memory:")
        .execute("SELECT ? GLOB ?", (str(exc.value), refusal))
        .fetchone()[0]
    )

    path = store.op_db_path(Path(__file__).resolve().parents[1])
    if not path.is_file():
        pytest.skip(f"no live operation store at {path}: run in the live project root")
    since = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        written = conn.execute(
            "SELECT COUNT(*) FROM op_events WHERE origin = 'live' AND ts >= ?",
            (since,),
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT ts, element_id, event FROM op_events "
            "WHERE origin = 'live' AND ts >= ? "
            "AND (message GLOB ? OR payload GLOB ?) ORDER BY seq",
            (since, refusal, refusal),
        ).fetchall()
    finally:
        conn.close()
    assert written, f"{path} holds no live row since {since}"
    assert not rows, (
        f"{len(rows)} records of a journal shorter than its marker since {since}, "
        f"first: {rows[:10]}"
    )
