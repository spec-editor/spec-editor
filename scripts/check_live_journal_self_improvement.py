#!/usr/bin/env python3
"""Live-journal check: self-improvement events from the last 2 hours.

Exits 0 only if the journal holds a config/version event with a soul_version
and an outcome/labeled event, both newer than 2 hours.

    .venv/bin/python scripts/check_live_journal_self_improvement.py [events.db]

@implements COM-2206
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "runtime" / "events.db"

_BASE = (
    "select count(*) from journal_events where ts > strftime('%Y-%m-%dT%H:%M:%S','now','-2 hours') "
    "and json_extract(data,'$.kind')=?"
)
CHECKS = (
    ("config/version", " and json_extract(data,'$.payload.soul_version') is not null"),
    ("outcome/labeled", ""),
)


def count_events(conn: sqlite3.Connection, kind: str, extra: str) -> int:
    return conn.execute(_BASE + extra, (kind,)).fetchone()[0]


def main(argv: list[str]) -> int:
    db = Path(argv[1]) if len(argv) > 1 else DEFAULT_DB
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        ok = True
        for kind, extra in CHECKS:
            n = count_events(conn, kind, extra)
            print(f"{kind}: {n}")
            ok = ok and n > 0
    finally:
        conn.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
