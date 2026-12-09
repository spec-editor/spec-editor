""""""

import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-2206")


SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "scripts"
    / "check_live_journal_self_improvement.py"
)


def _db(tmp_path, events):
    path = tmp_path / "events.db"
    c = sqlite3.connect(path)
    c.execute(
        "create table journal_events (seq integer primary key, ts text not null, data text not null)"
    )
    now = datetime.now(UTC)
    for i, (age_h, kind, payload) in enumerate(events):
        ts = (now - timedelta(hours=age_h)).strftime("%Y-%m-%dT%H:%M:%S")
        c.execute(
            "insert into journal_events values (?,?,?)",
            (i, ts, json.dumps({"kind": kind, "payload": payload})),
        )
    c.commit()
    c.close()
    return path


def _run(path):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True
    ).returncode


def test_passes_with_both_recent_events(tmp_path):
    p = _db(
        tmp_path,
        [
            (0.5, "config/version", {"soul_version": 3}),
            (0.5, "outcome/labeled", {"label": "ok"}),
        ],
    )
    assert _run(p) == 0


def test_fails_when_outcome_missing(tmp_path):
    assert _run(_db(tmp_path, [(0.5, "config/version", {"soul_version": 3})])) == 1


def test_fails_when_events_are_old_or_lack_soul_version(tmp_path):
    p = _db(
        tmp_path,
        [
            (3, "config/version", {"soul_version": 3}),
            (0.5, "config/version", {}),
            (0.5, "outcome/labeled", {}),
        ],
    )
    assert _run(p) == 1
