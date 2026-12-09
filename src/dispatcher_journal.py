"""Installation journal: a separate event-store file in the home project's ``runtime/``.

The dispatcher is the only writer (:class:`InstallationJournal.append` is called by it
alone); reports (Ops, delivery) open the file read-only through :func:`read_events`.


"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.tracing import implements_module

implements_module("COM-1273", note="(installation journal, operator interventions KPI)")


JOURNAL_FILE = "installation.db"
INTERVENTION_KIND = "operator/intervention"


def journal_path(home_project: str | Path) -> Path:
    return Path(home_project) / "runtime" / JOURNAL_FILE


class InstallationJournal:
    """Writer side; instantiate in the dispatcher process only."""

    def __init__(
        self, home_project: str | Path, now: Callable[[], float] = time.time
    ) -> None:
        self.path = journal_path(home_project)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                " ts REAL NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)"
            )

    def append(self, kind: str, payload: dict[str, Any]) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
                (self._now(), kind, json.dumps(payload, default=str)),
            )

    def record_intervention(self, operator_action: str, **detail: Any) -> None:
        self.append(INTERVENTION_KIND, {"action": operator_action, **detail})


def read_events(
    home_project: str | Path, kind_prefix: str = ""
) -> list[dict[str, Any]]:
    """Read-only access for reports; empty when the journal does not exist yet."""
    p = journal_path(home_project)
    if not p.exists():
        return []
    with sqlite3.connect(f"file:{p}?mode=ro", uri=True) as db:
        rows = db.execute(
            "SELECT seq, ts, kind, payload FROM events WHERE kind LIKE ? ORDER BY seq",
            (kind_prefix + "%",),
        ).fetchall()
    return [
        {"seq": s, "ts": t, "kind": k, "payload": json.loads(p_)}
        for s, t, k, p_ in rows
    ]


def interventions_per_day(home_project: str | Path) -> dict[str, int]:
    """KPI: operator interventions per UTC day (``YYYY-MM-DD`` -> count)."""
    days = Counter(
        datetime.fromtimestamp(e["ts"], UTC).strftime("%Y-%m-%d")
        for e in read_events(home_project, INTERVENTION_KIND)
    )
    return dict(sorted(days.items()))
