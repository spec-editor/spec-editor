"""Append-only journal of typed events, plus deterministic read-model projections.

Every component writes typed, lossless-JSON events to a single append-only
log (see :mod:`src.journal.writer`); pure, deterministic reducers
("projections", see :mod:`src.journal.projections`) fold those events into
read-models for the UI. Events correlate only by id (``run_id``,
``parent_run_id``, ``agent``, ``elements``) — never by timestamp proximity —
and LLM-related events never carry prompt/response text.
"""

from __future__ import annotations

import os
from pathlib import Path

from src.journal.models import (
    KNOWN_KINDS,
    LLM_FORBIDDEN_PAYLOAD_KEYS,
    JournalEvent,
    JournalPrivacyError,
    check_privacy,
    get_merged_known_kinds,
    is_known_kind,
    now_ts,
)
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.tracing import implements

# Class-level cache: resolved absolute project path (str) -> JournalWriter.
# Avoids re-scanning the journal directory for the last seq on every emit.
_journal_cache: dict[str, JournalWriter] = {}


@implements("COM-844", note="plugin discovery (needed by the fingerprint) runs")
def get_journal(project_path: str | Path) -> JournalWriter | None:
    """Return the cached :class:`JournalWriter` for ``project_path``, or ``None``.

    Honors the kill switch (env ``SPEC_EDITOR_JOURNAL=0`` disables all
    emits) and never raises — any error resolving the path or constructing
    the writer results in ``None``, since journal producers are
    best-effort and must never break the caller.
    """
    if os.environ.get("SPEC_EDITOR_JOURNAL", "").strip() == "0":
        return None
    try:
        resolved = str(Path(project_path).resolve())
    except Exception:
        return None
    cached = _journal_cache.get(resolved)
    if cached is not None:
        return cached
    from src.journal.fingerprint import record_plugin_set

    # here, not inside the first write, so a delivery write's bounded wait
    # covers the store lock only. Discovery reads no journal file.
    try:
        from src.hooks import get_plugins

        get_plugins()
    except Exception:
        pass
    try:
        # Armed, not fired: the fingerprint is written immediately before this
        # writer's first real event, and not at all if it never writes one.
        # Obtaining a writer must stay free of side effects — a read-only
        # server resolves one and then never uses it, and the journal has to
        # come back untouched.
        writer = JournalWriter(resolved, on_first_append=record_plugin_set)
    except Exception:
        return None
    _journal_cache[resolved] = writer
    return writer


def reset_journal_cache() -> None:
    """Clear cached :class:`JournalWriter` instances (test helper).

    Also re-arms the plugin-set fingerprint: the next :func:`get_journal`
    for a project writes a fresh ``plugins/loaded``, since dropping the
    cache is how a test says "start again".
    """
    _journal_cache.clear()


# Imported at the bottom (after get_journal is defined) since
# src.journal.context imports get_journal back from this package.
from src.journal.context import emit  # noqa: E402

__all__ = [
    "JournalEvent",
    "JournalWriter",
    "JournalReader",
    "JournalPrivacyError",
    "KNOWN_KINDS",
    "LLM_FORBIDDEN_PAYLOAD_KEYS",
    "check_privacy",
    "get_merged_known_kinds",
    "is_known_kind",
    "now_ts",
    "get_journal",
    "reset_journal_cache",
    "emit",
]
