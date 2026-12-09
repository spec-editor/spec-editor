"""Durable single-flight validation requests (SRC-BUG-547).

The request identity is recorded before any fixes run. Disconnects only stop
waiting; they never cancel a mutation or cause it to be replayed. A failed or
interrupted execution stays pinned for a bounded hold (or until the operator
acknowledges it): writes and delivery queue changes cannot be rolled back as
one transaction. All state lives in one sqlite file; there is no lock file.






interactive request only polls and never holds the server's event loop.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from src.runtime_stores import VALIDATION_STORE_VERSION, ensure_store_version
from src.tracing import implements, implements_module

implements_module(
    "WID-058",
    "COM-1456",
    "CON-020",
    "REQ-048",
    note="one outstanding execution; a retry joins it.; the run table is the only single-flight.; callers wait a bounded time and reattach on retry.; validation runs on its own worker thread, so the",
)


class ValidationNotStartedError(RuntimeError):
    """Preparation failed before validation could apply any side effects."""


def failed_hold_seconds() -> float:
    """Configured hold of a failed run (SPEC_EDITOR_VALIDATION_FAILED_HOLD_SECONDS)."""
    return float(os.environ.get("SPEC_EDITOR_VALIDATION_FAILED_HOLD_SECONDS", "300"))


def wait_seconds() -> float:
    """Configured bounded wait of a call (SPEC_EDITOR_VALIDATION_WAIT_SECONDS)."""
    return float(os.environ.get("SPEC_EDITOR_VALIDATION_WAIT_SECONDS", "8"))


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@implements("COM-2040", "COM-2040.recreate_validation_store")
def recreate_validation_store(db: str | Path) -> None:
    """Create a missing validation store empty with the schema version recorded.

    A store at version 0 with tables gets the current version recorded in place;
    any other differing version is refused and the store is not written.
    """
    ensure_store_version(db, VALIDATION_STORE_VERSION)


class ValidationRequests:
    def __init__(self, project_path: str | Path, failed_hold: float | None = None):
        from src.runtime_stores import store_root

        root = store_root(Path(project_path).resolve()) / ".spec-editor"
        root.mkdir(parents=True, exist_ok=True)
        self.db = root / "validation-requests.sqlite3"
        self.failed_hold = (
            failed_hold if failed_hold is not None else failed_hold_seconds()
        )
        recreate_validation_store(self.db)
        with self.connect() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL, started REAL NOT NULL,
                    result TEXT, error TEXT, pid INTEGER, failed_at REAL
                );
                CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, run_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS active (slot INTEGER PRIMARY KEY, run_id TEXT);
                INSERT OR IGNORE INTO active VALUES (1, NULL);
            """)

    @contextmanager
    def connect(self):
        con = sqlite3.connect(self.db, timeout=5)
        try:
            with con:
                yield con
        finally:
            con.close()

    @staticmethod
    def _settle_dead(con: sqlite3.Connection, run_id: str) -> None:
        """A running row whose owner process is gone is interrupted."""
        con.execute(
            "UPDATE runs SET state='interrupted', failed_at=? WHERE id=? AND state='running'",
            (time.time(), run_id),
        )

    def start(
        self,
        request_id: str,
        execute: Callable[[], dict],
        acknowledge_failed: bool = False,
    ) -> str:
        """Atomically join the active run, whatever the request id, or start one.

        A failed/interrupted run holds the slot until the configured hold ends
        or ``acknowledge_failed`` releases it; that call then starts one run.
        """
        if not request_id or len(request_id) > 128:
            raise ValueError("Validation request_id must contain 1–128 characters")
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            active = con.execute("SELECT run_id FROM active WHERE slot=1").fetchone()[0]
            if active:
                state, pid, failed_at = con.execute(
                    "SELECT state, pid, failed_at FROM runs WHERE id=?", (active,)
                ).fetchone()
                if state == "running" and not _alive(pid):
                    self._settle_dead(con, active)
                    state, failed_at = "interrupted", time.time()
                if state in ("failed", "interrupted") and (
                    acknowledge_failed
                    or time.time() - (failed_at or 0) >= self.failed_hold
                ):
                    con.execute("UPDATE active SET run_id=NULL WHERE slot=1")
                    active = None
            row = con.execute(
                "SELECT r.run_id, u.state FROM requests r JOIN runs u ON u.id=r.run_id WHERE r.id=?",
                (request_id,),
            ).fetchone()
            if row and (row[1] in ("done", "not_started") or row[0] == active):
                return row[0]
            if active:
                con.execute(
                    "INSERT OR REPLACE INTO requests VALUES (?, ?)",
                    (request_id, active),
                )
                return active
            run_id = uuid.uuid4().hex
            con.execute(
                "INSERT INTO runs VALUES (?, 'running', ?, NULL, NULL, ?, NULL)",
                (run_id, time.time(), os.getpid()),
            )
            con.execute(
                "INSERT OR REPLACE INTO requests VALUES (?, ?)", (request_id, run_id)
            )
            con.execute("UPDATE active SET run_id=? WHERE slot=1", (run_id,))
        threading.Thread(
            target=self._execute, args=(run_id, execute), daemon=True
        ).start()
        return run_id

    @implements("COM-2447", note="even a failed recovery must not pin the")
    def _execute(self, run_id: str, execute: Callable[[], dict]) -> None:
        try:
            result = execute()
            with self.connect() as con:
                con.execute(
                    "UPDATE runs SET state='done', result=? WHERE id=?",
                    (json.dumps(result), run_id),
                )
                con.execute("UPDATE active SET run_id=NULL WHERE run_id=?", (run_id,))
        except BaseException as exc:
            from src.storage.filesystem import is_buffer_pool_exhausted

            self._report_failure(exc)
            with self.connect() as con:
                state = (
                    "not_started"
                    if isinstance(exc, ValidationNotStartedError)
                    else "failed"
                )
                con.execute(
                    "UPDATE runs SET state=?, error=?, failed_at=? WHERE id=?",
                    (state, str(exc), time.time(), run_id),
                )

                # hourly validation behind a human acknowledgement.
                if state == "not_started" or is_buffer_pool_exhausted(exc):
                    con.execute(
                        "UPDATE active SET run_id=NULL WHERE run_id=?", (run_id,)
                    )

    @implements("COM-2041.report_validation_failure")
    def _report_failure(self, exc: BaseException) -> None:
        """"""
        if isinstance(exc, ValidationNotStartedError):
            return
        try:
            from src.mcp.continuous_validation import report_validation_failure

            report_validation_failure(
                self.db.parent.parent, f"{type(exc).__name__}: {exc}"
            )
        except Exception:  # reporting must never hide the failed run
            pass

    def state(self, run_id: str) -> str:
        with self.connect() as con:
            return con.execute(
                "SELECT state FROM runs WHERE id=?", (run_id,)
            ).fetchone()[0]

    def result(self, run_id: str) -> dict | None:
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            state, result, error, pid = con.execute(
                "SELECT state, result, error, pid FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if state == "running":
                if _alive(pid):
                    return None
                self._settle_dead(con, run_id)
                state = "interrupted"
        if state == "done":
            return json.loads(result)
        if state == "not_started":
            raise ValidationNotStartedError(
                f"Validation did not start. Safe to try again: {error}"
            )
        raise RuntimeError(
            f"Validation {run_id} {state}: {error or 'execution stopped'}. "
            "Previous results are preserved. Review any applied fixes/refines before starting another run "
            "(run_validate with acknowledge_failed: true releases it); this request will not be replayed."
        )

    async def wait(self, run_id: str, timeout: float | None) -> dict:
        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            result = self.result(run_id)
            if result is not None:
                return result
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Validation {run_id} is still running. Previous results are preserved. "
                    "Retry reconnects to the same execution without applying fixes/refines again."
                )
            await asyncio.sleep(0.05)
