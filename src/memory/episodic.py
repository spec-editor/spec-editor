"""Episodic recall facade, project-wide off switch and explicit rebuild."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from src.config import get_logger
from src.memory.base import MemoryProvider
from src.memory.episodic_index import project_indexer
from src.memory.episodic_policy import EpisodicPolicy
from src.tracing import implements, implements_module

implements_module("COM-1853")


logger = get_logger(__name__)
_COLUMNS = "seq, ts, kind, agent, elements, payload_text"


def _fts5_query(query: str) -> str:
    return " ".join(f'"{token}"' for token in query.replace('"', " ").split()) or '""'


def _format_line(row: dict) -> str:
    parts = [row["ts"][:10], row["kind"], row.get("agent") or "-"]
    payload = row.get("payload") or {}
    if payload.get("status"):
        parts.append(str(payload["status"]))
    for key in ("cost_usd", "cost"):
        if key in payload:
            parts.append(f"cost={payload[key]}")
            break
    if row.get("elements"):
        parts.append("elements=" + ",".join(row["elements"]))
    return " ".join(parts)


class EpisodicProvider(MemoryProvider):
    """Agent-facing handle to the project's single indexer.

    Initialization is inherited as a no-op: agent starts neither connect nor
    index. Explicit recall refreshes the shared index incrementally.
    """

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path).resolve()
        self._indexer = project_indexer(self._project_path)

    @property
    def name(self) -> str:
        return "episodic"

    @implements("COM-1851")
    def index_new(self) -> int:
        """"""
        policy = EpisodicPolicy.load(self._project_path)
        return self._indexer.index_new(policy) if policy.enabled else 0

    def seqs_for_elements(self, elements: Iterable[str]) -> set[int]:
        """Retained memory events touching these elements."""
        policy = EpisodicPolicy.load(self._project_path)
        elements = sorted({element for element in elements if element})
        if not policy.enabled or not elements:
            return set()
        with self._indexer.exclusive():
            if not EpisodicPolicy.load(self._project_path).enabled:
                return set()
            with self._indexer.connection(policy) as conn:
                rows = conn.execute(
                    f"SELECT DISTINCT seq FROM element_seq WHERE element IN ({','.join('?' for _ in elements)})",
                    elements,
                )
                return {row[0] for row in rows}

    def search(self, query: str, k: int = 5) -> list[dict]:
        policy = EpisodicPolicy.load(self._project_path)
        if not policy.enabled or k <= 0:
            return []
        with self._indexer.exclusive():
            if not EpisodicPolicy.load(self._project_path).enabled:
                return []
            with self._indexer.connection(policy) as conn:
                cutoff = policy.cutoff(datetime.now(UTC))
                query = (query or "").strip()
                if query:
                    rows = conn.execute(
                        "SELECT e.seq, e.ts, e.kind, e.agent, e.elements, e.payload_text "
                        "FROM events_fts JOIN events e ON e.seq=events_fts.rowid "
                        "WHERE events_fts MATCH ? AND e.ts >= ? "
                        "ORDER BY rank, e.seq DESC LIMIT ?",
                        (_fts5_query(query), cutoff, k),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT {_COLUMNS} FROM events WHERE ts >= ? ORDER BY seq DESC LIMIT ?",
                        (cutoff, k),
                    ).fetchall()
        results = []
        for seq, ts, kind, agent, elements, text in rows:
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                payload = {"excerpt": text}
            results.append(
                {
                    "seq": seq,
                    "ts": ts,
                    "kind": kind,
                    "agent": agent or None,
                    "elements": elements.split(",") if elements else [],
                    "payload": payload,
                }
            )
        return results

    def prefetch(self, query: str, agent_key: str) -> str:
        try:
            self.index_new()
            return "\n".join(_format_line(row) for row in self.search(query))
        except (sqlite3.Error, ValueError):
            logger.warning("episodic_recall_failed", exc_info=True)
            return ""


@implements("COM-1853", "COM-2136", "COM-2176")
def rebuild_episodic_index(project_path: str | Path) -> int:
    """Rebuild the search tables over the retained window in bounded batches."""
    project = Path(project_path).resolve()
    policy = EpisodicPolicy.load(project)
    if policy.enabled:
        raise ValueError("Set memory.episodic: false before rebuilding")
    indexer = project_indexer(project)
    with indexer.exclusive(), indexer.connection(policy) as conn:
        return indexer.rebuild_retained(policy, conn)
