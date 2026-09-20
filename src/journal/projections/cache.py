"""ProjectionCache — persists folded projection state and resumes incrementally."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from src.journal.models import JournalEvent
from src.journal.projections.base import Projection, apply
from src.journal.reader import JournalReader


class ProjectionCache:
    """Caches a projection's folded state at ``journal/.projections/<key>.json``."""

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)
        self._cache_dir = self._project_path / "journal" / ".projections"

    def get(self, projection: Projection, reader: JournalReader) -> dict[str, Any]:
        """Load the cached state, fold in only newer events, save, and return it.

        A missing, corrupt, or key-mismatched cache file is treated as
        empty: folding restarts from ``projection.initial()`` over the
        full event stream.

        The cache file is left untouched when there are no new events to
        fold in (nothing changed), rather than being unconditionally
        rewritten on every call.
        """
        state, cached_last_seq = self._load(projection)
        events = reader.iter_events(min_seq=cached_last_seq + 1)

        saw_new_event = False

        def _counting(evs: Iterable[JournalEvent]) -> Iterator[JournalEvent]:
            nonlocal saw_new_event
            for event in evs:
                saw_new_event = True
                yield event

        state = apply(projection, _counting(events), state)
        if not saw_new_event:
            return state

        new_last_seq = state.get("last_seq", cached_last_seq)
        if not isinstance(new_last_seq, int):
            new_last_seq = cached_last_seq
        self._save(projection, state, new_last_seq)
        return state

    # ── Internals ──

    def _cache_path(self, key: str) -> Path:
        return self._cache_dir / f"{key}.json"

    def _load(self, projection: Projection) -> tuple[dict[str, Any], int]:
        path = self._cache_path(projection.key)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return projection.initial(), 0

        if not isinstance(raw, dict) or raw.get("key") != projection.key:
            return projection.initial(), 0

        state = raw.get("state")
        last_seq = raw.get("last_seq")
        if not isinstance(state, dict) or not isinstance(last_seq, int):
            return projection.initial(), 0

        return state, last_seq

    def _save(
        self, projection: Projection, state: dict[str, Any], last_seq: int
    ) -> None:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._cache_path(projection.key)
        record = {"key": projection.key, "last_seq": last_seq, "state": state}
        text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        # A unique temp file per writer: two processes/threads folding the same
        # projection at once (MCP server + a CLI, or a first-write race on a
        # fresh project) used to share one ".json.tmp" name, and the loser hit
        # FileNotFoundError on replace() (seen 2026-09-19).
        import os
        import tempfile

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._cache_dir), prefix=f"{projection.key}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp_name, path)
        except FileNotFoundError:
            # The other writer won; its state is at least as fresh as ours.
            pass
        finally:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
