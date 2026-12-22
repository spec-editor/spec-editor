"""Question-id allocation and persistence, safe under concurrent escalation.

Every question id comes from a single persistent monotonic counter file
(``questions.counter``), incremented under the same exclusive ``fcntl``
lock used to append the question's line to ``questions.jsonl`` — never
from the number of lines already in that file or the number of currently
open questions, both of which drift out of sync with reality the moment
two managers escalate within the same lock-free window (SRC-BUG-083).

The append itself, still under that lock, independently re-checks that
the id it is about to write is not already present on disk. This is a
second guard, not the primary allocation mechanism: it protects against a
caller supplying its own pre-existing id (e.g. a ULID minted upstream) or
against a corrupted/stale counter file, so a collision can never reach
disk even if the counter is somehow wrong (REQ-032). Tripping this guard
is handled inside the store, not surfaced to the caller: the next free id
is issued instead, the question is appended exactly once under that id,
and the collision is journaled as an incident — the escalation that
triggered the write must reach a result, not fail on a storage detail
(REQ-052).

If ``questions.counter`` doesn't exist yet, the counter is seeded from the
highest question id already present in ``questions.jsonl`` (0 when that
file is empty or absent too), so the first id issued is always strictly
greater than anything already on disk — a fresh deployment onto an
existing ``questions.jsonl`` never has to have its counter hand-patched
(REQ-051). ``migrate()`` performs that same seeding explicitly and
journals the before/after counter value and how many questions were
considered, for operators who want it done up front rather than on first
use.

``QuestionStore`` is the single place that reads or writes
``questions.jsonl`` and ``questions.counter``; listing and per-id lookup
go through it as well, so a listing and an ``answer_question(question_id)``
call always agree on which row a given id names (REQ-033).

"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module(
    "REQ-031",
    "REQ-032",
    "REQ-033",
    "REQ-051",
    "REQ-052",
    "COM-2218",
    "COM-2219",
    "COM-2220",
)


#: Matches an id already present in questions.jsonl, to recover the
#: high-water mark when questions.counter is missing (REQ-051).
_ID_NUMBER_RE = re.compile(r"^Q-(\d+)$")

#: Best-effort spec-element-id token (e.g. "SRC-BUG-092", "REQ-051") found
#: in a question's text, logged alongside a collision incident so the
#: escalation it happened during is traceable (REQ-052). Purely
#: informational: an id that doesn't match costs nothing.
_ELEMENT_ID_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)*-\d+\b")


#: questions.jsonl path -> ((inode, mtime_ns, size), rows, {id: row}) -- see
#: QuestionStore._rows_cached.
_ROWS_CACHE: dict[
    str, tuple[tuple[int, int, int], list[dict[str, Any]], dict[str, dict[str, Any]]]
] = {}


#: questions.jsonl path -> ((inode, mtime_ns, size), rows it was built from,
#: {element_id: open rows}) -- see QuestionStore.open_rows_about (COM-1551).
_OPEN_INDEX_CACHE: dict[
    str,
    tuple[
        tuple[int, int, int] | None,
        list[dict[str, Any]],
        dict[str, list[dict[str, Any]]],
    ],
] = {}


#: questions.jsonl path -> (rows it was built from, open rows) -- see
#: QuestionStore.open_rows (COM-2127).
_OPEN_ROWS_CACHE: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}


#: How long a closed question stays in questions.jsonl: the window the inbox
#: feed shows (COM-2218).
INBOX_WINDOW = timedelta(days=7)

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL,
    status TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    record TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS questions_status ON questions (status);
CREATE INDEX IF NOT EXISTS questions_seq ON questions (seq);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _closed_at(row: dict[str, Any]) -> datetime | None:
    """When a closed row left ``open`` (``answered_at``, else ``timestamp``)."""
    value = row.get("answered_at") or row.get("timestamp")
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@implements("REQ-420")
def _stat_stamp(path: Path) -> tuple[int, int, int] | None:
    """The file's (inode, mtime_ns, size).

    The inode is part of it because every rewrite is an atomic rename of a
    new file: on Linux two rewrites inside one timestamp tick that keep the
    size ("answered" -> "consumed") share mtime and size, but not the inode.

    """
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


class QuestionIdCollisionError(RuntimeError):
    """A question id was already present on disk.

    Raised internally by :class:`QuestionStore` while it resolves the
    collision to the next free id — it never escapes ``allocate_and_append``
    (REQ-052).
    """

    def __init__(self, question_id: str) -> None:
        super().__init__(f"question id already used: {question_id!r}")
        self.question_id = question_id


@implements("REQ-031", "REQ-032", "REQ-033", "REQ-051", "REQ-052")
class QuestionStore:
    """Persistent, lock-protected store for question records.

    All records are plain ``dict``s; callers own their own schema. Every
    record must have a truthy ``"id"`` key once allocated.

    """

    def __init__(self, project_path: Path | str) -> None:
        self._project_path = Path(project_path)
        self._jsonl_path = self._project_path / "questions.jsonl"
        self._counter_path = self._project_path / "questions.counter"
        self._lock_path = self._project_path / "questions.jsonl.lock"
        self._archive_path = self._project_path / "questions.archive.jsonl"
        self._sqlite_path = self._project_path / "questions.sqlite"
        self._backup_dir = self._project_path / "questions.premigration"

    # ── Public API ──

    @property
    def project_path(self) -> Path:
        """The project directory this store's files live under."""
        return self._project_path

    def allocate_and_append(self, record: dict[str, Any]) -> dict[str, Any]:
        """Allocate a fresh id (unless ``record`` already carries one),
        append it to ``questions.jsonl``, and return the written record.

        The counter increment, the duplicate check, and the append all
        happen under one exclusive lock acquisition, so two callers
        racing to escalate can never both land on the same id.

        If the candidate id (auto-allocated, or supplied by the caller)
        already exists on disk, the next free id is issued instead, the
        collision is journaled as an incident, and the record is still
        appended exactly once under the replacement id — the caller
        always gets a written record back, never a
        :class:`QuestionIdCollisionError` (REQ-052).
        """
        with self._locked():
            if self._migrated():
                return self._allocate_row_locked(record)
            existing_ids = self._existing_ids_locked()
            counter = self._read_counter_locked()
            auto_allocated = not record.get("id")

            collided_id: str | None = None
            if auto_allocated:
                counter += 1
                candidate = f"Q-{counter:04d}"
            else:
                candidate = record["id"]

            while candidate in existing_ids:
                collided_id = candidate
                counter += 1
                candidate = f"Q-{counter:04d}"

            if auto_allocated or collided_id is not None:
                self._write_counter_locked(counter)

            record = dict(record, id=candidate)
            with open(self._jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")

            if collided_id is not None:
                self._log_collision_incident(collided_id, candidate, record)
        return record

    def migrate(self, *, dry_run: bool = False) -> dict[str, int]:
        """Explicitly (re)seed ``questions.counter`` from the current
        high-water mark in ``questions.jsonl`` (REQ-051).

        Idempotent: a no-op (and not journaled) when the stored counter
        already covers every id on disk. With ``dry_run=True`` computes
        and returns the values without writing the counter file or
        journaling anything, so a caller can preview the change.

        Returns ``{"old_value", "new_value", "questions_considered"}``.
        """
        if self._migrated():
            counter = self._sqlite_counter()
            return {
                "old_value": counter,
                "new_value": counter,
                "questions_considered": 0,
            }
        with self._locked():
            old_value = self._read_raw_counter_locked() or 0
            rows = self._read_all_locked()
            questions_considered = len(rows)
            new_value = max(old_value, self._max_existing_id_number(rows))
            changed = new_value != old_value
            if changed and not dry_run:
                self._write_counter_locked(new_value)

        result = {
            "old_value": old_value,
            "new_value": new_value,
            "questions_considered": questions_considered,
        }
        if changed and not dry_run:
            from src.tracing import emit_op_event

            emit_op_event(
                "question-counter/migrate",
                "info",
                "question-counter/migrate",
                payload=dict(result),
                element_id="REQ-051",
                operation="question_store.migrate",
                delivery=True,
                project_path=str(self._project_path),
            )
        return result

    def list_all(self, *, dirty: bool = False) -> list[dict[str, Any]]:
        """All records, in file order. One row per id.

        ``dirty`` reads for display without the store lock (COM-1012): the
        last complete state of the file, never a half-written one.
        """
        return [dict(row) for row in self._rows_cached(dirty=dirty)[0]]

    def get(self, question_id: str) -> dict[str, Any] | None:
        """The one record with this id, or ``None``."""
        row = self._rows_cached()[1].get(question_id)
        if row is None and not self._migrated():
            row = self._archived_by_id().get(question_id)
        return dict(row) if row is not None else None

    @implements("COM-2218")
    def list_history(self) -> list[dict[str, Any]]:
        """Every record ever stored: archived ones first, then the active file."""
        if self._migrated():
            return self.list_all()
        return [dict(r) for r in self._read_archive()] + self.list_all()

    @implements("COM-2127")
    def open_rows(self) -> list[dict[str, Any]]:
        """Every open record, in file order, from a list kept beside the cached
        rows: closed rows are not walked again until ``questions.jsonl``
        changes.

        """
        rows = self._rows_cached()[0]
        key = str(self._jsonl_path)
        cached = _OPEN_ROWS_CACHE.get(key)
        if cached is None or cached[0] is not rows:
            cached = (rows, [r for r in rows if r.get("status") == "open"])
            _OPEN_ROWS_CACHE[key] = cached
        return [dict(r) for r in cached[1]]

    @implements("COM-1551")
    def open_rows_about(self, element_id: str) -> list[dict[str, Any]]:
        """Open records whose context ``element_ids`` contain ``element_id``,
        in file order, from an index keyed by element id.

        The index is built from the cached raw rows and rebuilt only when
        ``questions.jsonl`` changes (mtime/size); closed rows cost nothing.

        """
        rows = self._rows_cached()[0]
        key = str(self._jsonl_path)
        stamp = _stat_stamp(self._jsonl_path)
        cached = _OPEN_INDEX_CACHE.get(key)
        if (
            cached is None
            or stamp is None
            or cached[0] != stamp
            or cached[1] is not rows
        ):
            index: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                if row.get("status") != "open":
                    continue
                ctx = row.get("context")
                ids = ctx.get("element_ids") if isinstance(ctx, dict) else None
                for eid in dict.fromkeys(ids or []):
                    index.setdefault(eid, []).append(row)
            cached = (stamp, rows, index)
            if stamp is not None:
                _OPEN_INDEX_CACHE[key] = cached
        return [dict(r) for r in cached[2].get(element_id, [])]

    @implements("COM-1012", note=") never takes the lock: rewrites are one")
    def _rows_cached(
        self, *, dirty: bool = False
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """All rows and an id index, re-read only when ``questions.jsonl``
        changed on disk.

        The engine asks "is this question open" per blocked element on every
        sweep; parsing the whole file under the exclusive lock each time was
        a third of the MCP server's CPU (operator profiling 2026-09-30). The
        stat is checked without the lock; only a changed file is re-read,
        under the lock, so a rewrite in progress is never read half-written
        (every write changes the file's mtime/size). Callers get copies.

        ``dirty`` (
        atomic rename of a complete file and appends add whole lines (a torn
        last line is skipped), so a lock-free read sees the last complete
        state and never waits behind a writer.
        """
        if self._migrated():
            rows = self._sqlite_rows()
            return rows, {r["id"]: r for r in rows}
        key = str(self._jsonl_path)
        stamp = _stat_stamp(self._jsonl_path)
        cached = _ROWS_CACHE.get(key)
        if cached is not None and stamp is not None and cached[0] == stamp:
            return cached[1], cached[2]
        if dirty:
            stamp = _stat_stamp(self._jsonl_path)
            rows = self._read_all_locked()
        else:
            with self._locked():
                stamp = _stat_stamp(self._jsonl_path)
                rows = self._read_all_locked()
        by_id: dict[str, dict[str, Any]] = {}
        for row in rows:
            row_id = row.get("id")
            if row_id and row_id not in by_id:
                by_id[row_id] = row
        if stamp is not None:
            _ROWS_CACHE[key] = (stamp, rows, by_id)
        return rows, by_id

    def update(self, question_id: str, **fields: Any) -> dict[str, Any] | None:
        """Merge ``fields`` into the record with this id and persist it.

        Returns the updated record, or ``None`` if no record has this id.
        """
        if self._migrated():
            return self.update_question_row(question_id, **fields)
        with self._locked():
            rows = self._read_all_locked()
            found = None
            for row in rows:
                if row.get("id") == question_id:
                    row.update(fields)
                    found = row
                    break
            if found is not None:
                self._rewrite_locked(rows)
        return found

    @implements("COM-2039")
    def update_many(
        self, updates: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Merge each ``{id: fields}`` into its record in ONE locked rewrite
        of ``questions.jsonl``. Unknown ids are skipped; the file is not
        rewritten when nothing matched. Returns the updated records by id.

        """
        updated: dict[str, dict[str, Any]] = {}
        if not updates:
            return updated
        if self._migrated():
            for question_id, fields in updates.items():
                row = self.update_question_row(question_id, **fields)
                if row is not None:
                    updated[question_id] = row
            return updated
        with self._locked():
            rows = self._read_all_locked()
            for row in rows:
                row_id: Any = row.get("id")  # raw JSON value, may be absent
                row_fields = updates.get(row_id)
                if row_fields is not None and row.get("id") not in updated:
                    row.update(row_fields)
                    updated[row["id"]] = row
            if updated:
                self._rewrite_locked(rows)
        return updated

    # ── Archive (COM-2218) ──

    @implements("COM-2218")
    def archive_closed_questions(
        self, *, window: timedelta = INBOX_WINDOW, now: datetime | None = None
    ) -> int:
        """Move closed questions older than ``window`` from questions.jsonl to
        ``questions.archive.jsonl``. Open questions and closed ones inside the
        window (or with no parseable close time) stay. Returns how many moved.

        The archive is appended first, then the active file is rewritten; a
        crash between the two leaves a copy in both, which the next call
        removes from the active file. No record is lost and none ends up in
        both files.

        """
        if self._migrated():
            return 0  # rows are keyed and indexed; there is no big file to shrink
        cutoff = (now or datetime.now(UTC)) - window
        with self._locked():
            rows = self._read_all_locked()
            archived_ids = {r.get("id") for r in self._read_archive()}
            keep: list[dict[str, Any]] = []
            move: list[dict[str, Any]] = []
            for row in rows:
                if row.get("id") in archived_ids:
                    continue  # already archived by an interrupted run
                closed = _closed_at(row)
                if (
                    row.get("status") != "open"
                    and closed is not None
                    and closed < cutoff
                ):
                    move.append(row)
                else:
                    keep.append(row)
            if move:
                with open(self._archive_path, "a", encoding="utf-8") as f:
                    for row in move:
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            if move or len(keep) != len(rows):
                self._rewrite_locked(keep)
        return len(move)

    def _read_archive(self) -> list[dict[str, Any]]:
        if not self._archive_path.exists():
            return []
        rows: list[dict[str, Any]] = []
        with open(self._archive_path, encoding="utf-8") as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows

    def _archived_by_id(self) -> dict[str, dict[str, Any]]:
        return {r["id"]: r for r in self._read_archive() if r.get("id")}

    # ── SQLite rows (COM-2219, COM-2220) ──

    def _migrated(self) -> bool:
        return self._sqlite_path.exists()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._sqlite_path, timeout=30, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SQLITE_SCHEMA)
        return conn

    def _sqlite_rows(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            return [
                json.loads(r[0])
                for r in conn.execute("SELECT record FROM questions ORDER BY seq")
            ]
        finally:
            conn.close()

    def _sqlite_counter(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='counter'").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()

    @implements("COM-2219")
    def update_question_row(
        self, question_id: str, **fields: Any
    ) -> dict[str, Any] | None:
        """Merge ``fields`` into one question's row, in one transaction that
        touches no other row. Returns the updated record or ``None``.

        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                found = conn.execute(
                    "SELECT record FROM questions WHERE id=?", (question_id,)
                ).fetchone()
                if found is None:
                    conn.execute("ROLLBACK")
                    return None
                record = json.loads(found[0])
                record.update(fields)
                conn.execute(
                    "UPDATE questions SET status=?, record=? WHERE id=?",
                    (
                        record.get("status"),
                        json.dumps(record, ensure_ascii=False),
                        question_id,
                    ),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return record
        finally:
            conn.close()

    def _allocate_row_locked(self, record: dict[str, Any]) -> dict[str, Any]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                got = conn.execute(
                    "SELECT value FROM meta WHERE key='counter'"
                ).fetchone()
                counter = int(got[0]) if got else 0
                auto_allocated = not record.get("id")
                collided_id: str | None = None
                if auto_allocated:
                    counter += 1
                    candidate = f"Q-{counter:04d}"
                else:
                    candidate = record["id"]
                while conn.execute(
                    "SELECT 1 FROM questions WHERE id=?", (candidate,)
                ).fetchone():
                    collided_id = candidate
                    counter += 1
                    candidate = f"Q-{counter:04d}"
                record = dict(record, id=candidate)
                seq = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM questions"
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO questions (id, seq, status, record) VALUES (?, ?, ?, ?)",
                    (
                        candidate,
                        seq,
                        record.get("status"),
                        json.dumps(record, ensure_ascii=False),
                    ),
                )
                number = _ID_NUMBER_RE.match(candidate)
                counter = max(counter, int(number.group(1)) if number else 0)
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('counter', ?)",
                    (str(counter),),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        if collided_id is not None:
            self._log_collision_incident(collided_id, record["id"], record)
        return record

    @implements("COM-2220")
    def migrate_questions_to_sqlite(self) -> dict[str, Any]:
        """Run once: move every question (active and archived), the id counter
        and each record into ``questions.sqlite``. Ids and records are copied
        verbatim; the stored counter is at least the highest id, so later ids
        stay greater than all existing ones. The original files are kept in
        ``questions.premigration/`` for :meth:`rollback_questions_migration`.

        Returns ``{"migrated", "records", "rows", "counter"}``; ``migrated`` is
        False (and nothing changes) when the store was already migrated. Any
        failure removes the half-built database and leaves the files as they
        were. The migration is journalled.

        """
        with self._locked():
            if self._migrated():
                return {
                    "migrated": False,
                    "records": 0,
                    "rows": 0,
                    "counter": self._sqlite_counter(),
                }
            records = self._read_archive() + self._read_all_locked()
            ids = [r.get("id") for r in records]
            if not all(ids) or len(set(ids)) != len(ids):
                raise ValueError(
                    "questions have a missing or duplicated id; not migrating"
                )
            counter = max(
                self._read_counter_locked(), self._max_existing_id_number(records)
            )
            archived_ids = {r.get("id") for r in self._read_archive()}
            try:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.executemany(
                        "INSERT INTO questions (id, seq, status, archived, record) VALUES (?, ?, ?, ?, ?)",
                        [
                            (
                                r["id"],
                                n,
                                r.get("status"),
                                int(r["id"] in archived_ids),
                                json.dumps(r, ensure_ascii=False),
                            )
                            for n, r in enumerate(records, 1)
                        ],
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO meta (key, value) VALUES ('counter', ?)",
                        (str(counter),),
                    )
                    rows = conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
                    if rows != len(records):
                        raise RuntimeError(
                            f"row count {rows} != record count {len(records)}"
                        )
                    conn.execute("COMMIT")
                finally:
                    conn.close()
                self._backup_dir.mkdir(exist_ok=True)
                for src in (self._jsonl_path, self._archive_path, self._counter_path):
                    if src.exists():
                        os.replace(src, self._backup_dir / src.name)
            except BaseException:
                self._remove_sqlite_files()
                for src in (self._jsonl_path, self._archive_path, self._counter_path):
                    saved = self._backup_dir / src.name
                    if saved.exists() and not src.exists():
                        os.replace(saved, src)
                raise
        result = {
            "migrated": True,
            "records": len(records),
            "rows": rows,
            "counter": counter,
        }
        from src.tracing import emit_op_event

        emit_op_event(
            "question-store/migrate-to-sqlite",
            "info",
            "question-store/migrate-to-sqlite",
            payload=dict(result),
            element_id="COM-2220",
            operation="question_store.migrate_to_sqlite",
            delivery=True,
            project_path=str(self._project_path),
        )
        return result

    @implements("COM-2220")
    def rollback_questions_migration(self) -> bool:
        """Undo :meth:`migrate_questions_to_sqlite`: restore questions.jsonl,
        the archive and questions.counter byte for byte and drop the database.
        Returns False when there is nothing to roll back.

        """
        with self._locked():
            if not self._backup_dir.is_dir():
                return False
            self._remove_sqlite_files()
            for saved in self._backup_dir.iterdir():
                os.replace(saved, self._project_path / saved.name)
            shutil.rmtree(self._backup_dir)
        return True

    def _remove_sqlite_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self._sqlite_path}{suffix}").unlink(missing_ok=True)

    # ── Internals — all require the exclusive lock to be held ──

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._project_path.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                self._remove_dead_tmp_files()
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    @implements("COM-2173")
    def _remove_dead_tmp_files(self) -> None:
        """Delete ``questions.jsonl.<pid>.tmp`` left by a process that no longer exists."""
        prefix = f"{self._jsonl_path.name}."
        for tmp in self._project_path.glob(f"{self._jsonl_path.name}.*.tmp"):
            pid_text = tmp.name[len(prefix) : -len(".tmp")]
            if not pid_text.isdigit() or int(pid_text) == os.getpid():
                continue
            try:
                os.kill(int(pid_text), 0)
            except ProcessLookupError:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _read_counter_locked(self) -> int:
        """The counter to allocate the next id from.

        Falls back to the high-water mark already in ``questions.jsonl``
        when ``questions.counter`` is missing, empty, or unparsable, so a
        store deployed onto an existing ``questions.jsonl`` never issues
        an id that undercuts what's already on disk (REQ-051).
        """
        raw = self._read_raw_counter_locked()
        if raw is not None:
            return raw
        return self._max_existing_id_number(self._read_all_locked())

    def _read_raw_counter_locked(self) -> int | None:
        """The literal value stored in ``questions.counter``, or ``None``
        if the file is absent, empty, or unparsable — unlike
        :meth:`_read_counter_locked`, this never falls back to
        ``questions.jsonl``."""
        try:
            text = self._counter_path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None

    @staticmethod
    def _max_existing_id_number(rows: list[dict[str, Any]]) -> int:
        """Highest numeric suffix among ``Q-NNNN`` ids in ``rows``, or 0."""
        highest = 0
        for row in rows:
            match = _ID_NUMBER_RE.match(row.get("id") or "")
            if match:
                highest = max(highest, int(match.group(1)))
        return highest

    def _log_collision_incident(
        self, collided_id: str, replacement_id: str, record: dict[str, Any]
    ) -> None:
        """Best-effort journal entry for a resolved id collision (REQ-052).

        Never raises: a journal failure must not undo the recovery that
        already happened (the record is already written under
        ``replacement_id`` by the time this runs).
        """
        from src.tracing import emit_op_event

        elements = _ELEMENT_ID_RE.findall(str(record.get("question", "")))
        emit_op_event(
            "question/id-collision",
            "warning",
            "question/id-collision",
            payload={
                "collided_id": collided_id,
                "replacement_id": replacement_id,
                "role": record.get("agent", ""),
                "elements": elements,
            },
            element_id="REQ-052",
            operation="question_store.collision",
            delivery=True,
            project_path=str(self._project_path),
            elements=elements,
        )

    def _write_counter_locked(self, value: int) -> None:
        tmp_path = self._counter_path.with_suffix(".counter.tmp")
        tmp_path.write_text(str(value), encoding="utf-8")
        tmp_path.replace(self._counter_path)

    def _read_all_locked(self) -> list[dict[str, Any]]:
        if not self._jsonl_path.exists():
            return []
        rows: list[dict[str, Any]] = []
        with open(self._jsonl_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows

    def _existing_ids_locked(self) -> set[str]:
        return {row["id"] for row in self._read_all_locked() if row.get("id")}

    @implements("COM-2173")
    def _rewrite_locked(self, rows: list[dict[str, Any]]) -> None:
        """Replace questions.jsonl by one atomic rename of a complete temp file."""
        tmp = self._jsonl_path.with_name(f"{self._jsonl_path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                for row in rows:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._jsonl_path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        finally:
            # REQ-420: an inode freed by an earlier rename can come back, so
            # this process never trusts its stamp across its own rewrite.
            _ROWS_CACHE.pop(str(self._jsonl_path), None)
