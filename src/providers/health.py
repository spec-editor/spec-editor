"""SQLite-backed health store for LLM profile route suspension state.

Backs the circuit-breaker ("suspension policy") described in
``src/providers/profiles.py``: one row per ``(profile, route_index)``,
tracking a rolling window of failure timestamps, an optional
``suspended_until`` deadline, and a ``recovery_pending`` flag that makes
sure at most one recovery attempt is admitted once a suspension elapses.

All time-based logic takes an explicit ``now`` (epoch seconds, i.e. the
same clock as ``time.time()``) rather than reading the wall clock itself,
so callers (and tests) can drive time deterministically without sleeping.

Concurrency: every read-modify-write sequence runs inside a single
``BEGIN IMMEDIATE`` / ``COMMIT`` transaction, which takes SQLite's
RESERVED lock up front. That serializes concurrent writers (other
threads/processes sharing the same sqlite file) enough for this use case
— losing a race just means one extra failure gets counted or one recovery
attempt is deferred to the next call, never corrupted state.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Literal

_SCHEMA = """
CREATE TABLE IF NOT EXISTS route_health (
    profile TEXT NOT NULL,
    route_index INTEGER NOT NULL,
    failure_ts TEXT NOT NULL DEFAULT '[]',
    suspended_until REAL NOT NULL DEFAULT 0,
    recovery_pending INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile, route_index)
)
"""

_EMPTY_STATE: dict[str, Any] = {
    "suspended": False,
    "recovery_admitted": False,
    "failures_in_window": 0,
}


class LLMHealthStore:
    """Tracks per-route failure windows and suspension state in SQLite.

    Parameters:
        path: path to the sqlite file (e.g.
            ``<project>/.spec-editor/llm_health.sqlite``). The parent
            directory is created lazily on construction.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute(_SCHEMA)
        finally:
            conn.close()

    # ── connection helper ──

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._path), timeout=30, isolation_level=None)
        # Best-effort; BEGIN IMMEDIATE (used by every writer below) is
        # what actually matters for safety.
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _get_row(
        self, conn: sqlite3.Connection, profile: str, idx: int
    ) -> tuple[list[float], float, bool] | None:
        cur = conn.execute(
            "SELECT failure_ts, suspended_until, recovery_pending FROM route_health "
            "WHERE profile = ? AND route_index = ?",
            (profile, idx),
        )
        row = cur.fetchone()
        if row is None:
            return None
        try:
            failure_ts = json.loads(row[0]) if row[0] else []
        except (TypeError, ValueError):
            failure_ts = []
        return list(failure_ts), float(row[1]), bool(row[2])

    def _upsert(
        self,
        conn: sqlite3.Connection,
        profile: str,
        idx: int,
        failure_ts: list[float],
        suspended_until: float,
        recovery_pending: bool,
    ) -> None:
        conn.execute(
            "INSERT INTO route_health "
            "(profile, route_index, failure_ts, suspended_until, recovery_pending) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(profile, route_index) DO UPDATE SET "
            "failure_ts=excluded.failure_ts, "
            "suspended_until=excluded.suspended_until, "
            "recovery_pending=excluded.recovery_pending",
            (
                profile,
                idx,
                json.dumps(failure_ts),
                float(suspended_until),
                int(recovery_pending),
            ),
        )

    # ── public API ──

    def record_failure(
        self,
        profile: str,
        idx: int,
        now: float,
        window_s: float,
        failures: int,
        suspend_s: float,
    ) -> Literal["suspended", "counted"]:
        """Record one failed result for ``(profile, idx)``.

        If the route currently has a recovery attempt pending (see
        :meth:`state`), this failure re-suspends it immediately — a
        recovery attempt gets exactly one try, per the suspension
        semantics, so any failure during recovery bypasses the normal
        ``failures`` threshold and resets the window to just this one
        failure timestamp.

        Otherwise, prunes failure timestamps outside ``window_s`` of
        ``now``, appends this failure, and suspends (setting
        ``suspended_until = now + suspend_s``) once the pruned count
        reaches ``failures``.

        Returns ``"suspended"`` if this call caused (re-)suspension,
        else ``"counted"``.
        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = self._get_row(conn, profile, idx)
            failure_ts, suspended_until, recovery_pending = row or ([], 0.0, False)

            if recovery_pending:
                self._upsert(conn, profile, idx, [now], now + suspend_s, False)
                conn.execute("COMMIT")
                return "suspended"

            cutoff = now - window_s
            pruned = [t for t in failure_ts if t > cutoff]
            pruned.append(now)

            if len(pruned) >= failures:
                self._upsert(conn, profile, idx, pruned, now + suspend_s, False)
                conn.execute("COMMIT")
                return "suspended"

            self._upsert(conn, profile, idx, pruned, suspended_until, False)
            conn.execute("COMMIT")
            return "counted"
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def record_success(self, profile: str, idx: int, now: float) -> None:
        """Record a successful result for ``(profile, idx)``: clears the
        failure window, suspension, and any pending recovery flag —
        i.e. the route is fully "resumed"."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._upsert(conn, profile, idx, [], 0.0, False)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def state(self, profile: str, idx: int, now: float) -> dict[str, Any]:
        """Return ``{"suspended", "recovery_admitted", "failures_in_window"}``.

        This is the single admission-control checkpoint: when a route's
        suspension has elapsed (``now >= suspended_until``) and no
        recovery is already pending, this call atomically claims the
        recovery slot (sets ``recovery_pending = True``) and reports
        ``recovery_admitted = True`` — exactly once. Any concurrent or
        subsequent call before that recovery resolves (via
        :meth:`record_success` / :meth:`record_failure`) sees
        ``suspended = True, recovery_admitted = False`` instead, so only
        one caller ever gets to make the recovery attempt.
        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = self._get_row(conn, profile, idx)
            if row is None:
                conn.execute("COMMIT")
                return dict(_EMPTY_STATE)

            failure_ts, suspended_until, recovery_pending = row
            failures_in_window = len(failure_ts)

            if recovery_pending:
                conn.execute("COMMIT")
                return {
                    "suspended": True,
                    "recovery_admitted": False,
                    "failures_in_window": failures_in_window,
                }

            if suspended_until and now < suspended_until:
                conn.execute("COMMIT")
                return {
                    "suspended": True,
                    "recovery_admitted": False,
                    "failures_in_window": failures_in_window,
                }

            if suspended_until and now >= suspended_until:
                # Suspension has elapsed: admit exactly one recovery attempt.
                self._upsert(conn, profile, idx, failure_ts, suspended_until, True)
                conn.execute("COMMIT")
                return {
                    "suspended": False,
                    "recovery_admitted": True,
                    "failures_in_window": failures_in_window,
                }

            conn.execute("COMMIT")
            return {
                "suspended": False,
                "recovery_admitted": False,
                "failures_in_window": failures_in_window,
            }
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
