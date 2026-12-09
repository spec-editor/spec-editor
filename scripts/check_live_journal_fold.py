"""Check that the live journal holds a fast ``journal_fold`` start-up event.

Queries ``runtime/events.db`` for a ``server/starting`` event of phase
``journal_fold`` from the last ``--hours`` hours whose ``duration_s`` is under
``--limit`` seconds, and prints the count and the durations found.

    python3 scripts/check_live_journal_fold.py [--db PATH] [--hours 2] [--limit 60]

Exit code 0 when at least one such event exists, 1 otherwise.

@implements COM-2299
"""

from __future__ import annotations

import argparse
import sqlite3
import sys

QUERY = (
    "SELECT ts, json_extract(data,'$.payload.duration_s') FROM journal_events "
    "WHERE json_extract(data,'$.kind')='server/starting' "
    "AND json_extract(data,'$.payload.phase')='journal_fold' "
    "AND ts > strftime('%Y-%m-%dT%H:%M:%S','now', ?) ORDER BY ts DESC"
)


def fast_folds(db: str, hours: float, limit: float) -> tuple[list, list]:
    """``(all journal_fold events in the window, those under limit seconds)``."""
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(QUERY, (f"-{hours} hours",)).fetchall()
    finally:
        conn.close()
    return rows, [r for r in rows if r[1] is not None and r[1] < limit]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="runtime/events.db")
    parser.add_argument("--hours", type=float, default=2)
    parser.add_argument("--limit", type=float, default=60)
    args = parser.parse_args()
    rows, fast = fast_folds(args.db, args.hours, args.limit)
    for ts, duration in rows:
        print(f"{ts} journal_fold duration_s={duration}")
    print(len(fast))
    return 0 if fast else 1


if __name__ == "__main__":
    sys.exit(main())
