"""EpisodicProvider — searchable recall over the project's journal.

Indexes journal events incrementally (by ``seq``) into a SQLite FTS5
table at ``<project>/journal/fts.sqlite``. If this Python's ``sqlite3``
build lacks FTS5, falls back to a plain-table LIKE scan and logs a
warning once — search still works, just without ranking.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from src.config import get_logger
from src.journal.reader import JournalReader
from src.memory.base import MemoryProvider

logger = get_logger(__name__)

_COLUMNS = "seq, ts, kind, agent, elements, payload_text"


def _fts5_available() -> bool:
    """Whether this Python's sqlite3 build was compiled with FTS5."""
    try:
        conn = sqlite3.connect(":memory:")
        try:
            options = [row[0] for row in conn.execute("pragma compile_options")]
        finally:
            conn.close()
        return any("FTS5" in opt for opt in options)
    except Exception:
        return False


def _fts5_query(query: str) -> str:
    """Turn free text into a safe FTS5 MATCH expression.

    Quoting each token as a phrase means punctuation in journal text
    (element ids like ``IMP-207``, etc.) can never be parsed as FTS5
    query-syntax operators (e.g. a leading ``-`` meaning NOT).
    """
    tokens = [t for t in query.replace('"', " ").split() if t]
    if not tokens:
        return '""'
    return " ".join(f'"{t}"' for t in tokens)


def _format_line(row: dict) -> str:
    """Compact one-line rendering, e.g. '2026-09-18 delegation/end coder-1 ok
    cost=0.42 elements=IMP-207'."""
    parts = [row["ts"][:10], row["kind"], row.get("agent") or "-"]
    payload = row.get("payload") or {}
    status = payload.get("status")
    if status:
        parts.append(str(status))
    for cost_key in ("cost_usd", "cost"):
        if cost_key in payload:
            parts.append(f"cost={payload[cost_key]}")
            break
    if row.get("elements"):
        parts.append("elements=" + ",".join(row["elements"]))
    return " ".join(parts)


class EpisodicProvider(MemoryProvider):
    """Episodic memory: FTS (or LIKE-scan) search over the journal."""

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)
        self._db_path = self._project_path / "journal" / "fts.sqlite"
        self._conn: sqlite3.Connection | None = None
        self._fts5 = _fts5_available()
        self._warned_fallback = False
        self._last_indexed_seq: int | None = None  # lazily seeded

    @property
    def name(self) -> str:
        return "episodic"

    def initialize(self, agent_key: str) -> None:
        self.index_new()

    # ── Storage ──────────────────────────────────────────────────────

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path))
        if self._fts5:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS events USING fts5("
                "seq UNINDEXED, ts UNINDEXED, kind, agent, elements, payload_text)"
            )
        else:
            if not self._warned_fallback:
                logger.warning(
                    "episodic_fts5_unavailable",
                    detail="sqlite3 build lacks FTS5 — falling back to a LIKE scan",
                )
                self._warned_fallback = True
            conn.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                "seq INTEGER PRIMARY KEY, ts TEXT, kind TEXT, agent TEXT, "
                "elements TEXT, payload_text TEXT)"
            )
        self._conn = conn
        return conn

    def _seed_last_seq(self, conn: sqlite3.Connection) -> int:
        try:
            row = conn.execute("SELECT MAX(seq) FROM events").fetchone()
        except sqlite3.OperationalError:
            return 0
        if not row or row[0] is None:
            return 0
        try:
            return int(row[0])
        except (TypeError, ValueError):
            return 0

    def index_new(self) -> int:
        """Index journal events since the last indexed ``seq``. Returns count."""
        conn = self._get_conn()
        if self._last_indexed_seq is None:
            self._last_indexed_seq = self._seed_last_seq(conn)

        reader = JournalReader(self._project_path)
        count = 0
        for event in reader.iter_events(min_seq=self._last_indexed_seq + 1):
            payload_text = json.dumps(
                event.payload, ensure_ascii=False, sort_keys=True, default=str
            )
            conn.execute(
                f"INSERT INTO events ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    event.seq,
                    event.ts,
                    event.kind,
                    event.agent or "",
                    ",".join(event.elements),
                    payload_text,
                ),
            )
            self._last_indexed_seq = event.seq
            count += 1
        if count:
            conn.commit()
        return count

    # ── Search ───────────────────────────────────────────────────────

    def search(self, query: str, k: int = 5) -> list[dict]:
        conn = self._get_conn()
        query = (query or "").strip()
        if not query:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM events ORDER BY seq DESC LIMIT ?", (k,)
            ).fetchall()
        elif self._fts5:
            try:
                rows = conn.execute(
                    f"SELECT {_COLUMNS} FROM events WHERE events MATCH ? "
                    "ORDER BY bm25(events) ASC, seq DESC LIMIT ?",
                    (_fts5_query(query), k),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        else:
            like = f"%{query}%"
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM events WHERE kind LIKE ? OR agent LIKE ? "
                "OR elements LIKE ? OR payload_text LIKE ? ORDER BY seq DESC LIMIT ?",
                (like, like, like, like, k),
            ).fetchall()

        results = []
        for seq, ts, kind, agent, elements, payload_text in rows:
            try:
                payload = json.loads(payload_text) if payload_text else {}
            except json.JSONDecodeError:
                payload = {}
            elements_list = [e for e in elements.split(",") if e] if elements else []
            results.append(
                {
                    "seq": seq,
                    "ts": ts,
                    "kind": kind,
                    "agent": agent or None,
                    "elements": elements_list,
                    "payload": payload,
                }
            )
        return results

    def prefetch(self, query: str, agent_key: str) -> str:
        try:
            self.index_new()
        except Exception:
            logger.warning("episodic_index_failed", exc_info=True)
        try:
            results = self.search(query, k=5)
        except Exception:
            logger.warning("episodic_search_failed", exc_info=True)
            return ""
        return "\n".join(_format_line(r) for r in results)
