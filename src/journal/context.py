"""Ambient run context for journal producers.

Producers scattered across the codebase (agents, storage, task queues)
need to stamp events with ``run_id`` / ``parent_run_id`` / ``agent`` /
``env`` without threading those ids through every function signature.
This module holds them in :mod:`contextvars` so they flow naturally
through ``async``/``await`` call chains (each ``asyncio`` task gets its
own copy, and nested contexts restore the outer values on exit).

:func:`emit` is the single entry point producers should call: it fills
in any missing ids from the ambient context, resolves the project's
:class:`~src.journal.writer.JournalWriter` via
:func:`src.journal.get_journal`, and never raises — a journal failure
must never break the caller (agents, storage, queues).
"""

from __future__ import annotations

import contextvars
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypedDict

from src.config import get_logger
from src.journal.models import JournalEvent
from src.tracing import implements

logger = get_logger(__name__)

_project_path_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "spec_editor_journal_project_path", default=None
)
_run_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "spec_editor_journal_run_id", default=None
)
_parent_run_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "spec_editor_journal_parent_run_id", default=None
)
_agent_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "spec_editor_journal_agent", default=None
)
_env_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "spec_editor_journal_env", default=None
)

_VARS: dict[str, contextvars.ContextVar] = {
    "project_path": _project_path_var,
    "run_id": _run_id_var,
    "parent_run_id": _parent_run_id_var,
    "agent": _agent_var,
    "env": _env_var,
}


class RunContextToken:
    """Opaque handle from :func:`set_run_context`, for :func:`reset_run_context`."""

    __slots__ = ("_tokens",)

    def __init__(self, tokens: dict[str, contextvars.Token]) -> None:
        self._tokens = tokens


def set_run_context(
    *,
    project_path: str | Path | None = None,
    run_id: str | None = None,
    parent_run_id: str | None = None,
    agent: str | None = None,
    env: str | None = None,
) -> RunContextToken:
    """Set only the given fields of the ambient run context.

    Fields left as ``None`` are left untouched (not cleared). Returns a
    token to pass to :func:`reset_run_context` to restore the previous
    values — this makes nesting safe: an inner call only overrides what
    it explicitly sets, and reverts exactly that on exit.
    """
    tokens: dict[str, contextvars.Token] = {}
    if project_path is not None:
        tokens["project_path"] = _project_path_var.set(str(project_path))
    if run_id is not None:
        tokens["run_id"] = _run_id_var.set(run_id)
    if parent_run_id is not None:
        tokens["parent_run_id"] = _parent_run_id_var.set(parent_run_id)
    if agent is not None:
        tokens["agent"] = _agent_var.set(agent)
    if env is not None:
        tokens["env"] = _env_var.set(env)
    return RunContextToken(tokens)


def reset_run_context(token: RunContextToken) -> None:
    """Undo exactly the fields a matching :func:`set_run_context` call set."""
    for key, tok in token._tokens.items():
        try:
            _VARS[key].reset(tok)
        except Exception:
            logger.debug("journal_context_reset_failed", field=key)


def get_run_context() -> dict[str, str | None]:
    """Return the current ambient run context as a plain dict."""
    return {
        "project_path": _project_path_var.get(),
        "run_id": _run_id_var.get(),
        "parent_run_id": _parent_run_id_var.get(),
        "agent": _agent_var.get(),
        "env": _env_var.get(),
    }


@contextmanager
def run_context(
    *,
    project_path: str | Path | None = None,
    run_id: str | None = None,
    parent_run_id: str | None = None,
    agent: str | None = None,
    env: str | None = None,
) -> Iterator[None]:
    """Context manager wrapping :func:`set_run_context`/:func:`reset_run_context`."""
    token = set_run_context(
        project_path=project_path,
        run_id=run_id,
        parent_run_id=parent_run_id,
        agent=agent,
        env=env,
    )
    try:
        yield
    finally:
        reset_run_context(token)


def emit(
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    project_path: str | Path | None = None,
    run_id: str | None = None,
    parent_run_id: str | None = None,
    agent: str | None = None,
    elements: Iterable[str] = (),
    env: str | None = None,
    ts: str | None = None,
) -> JournalEvent | None:
    """Best-effort journal emit. Never raises.

    Any id not passed explicitly is filled in from the ambient run
    context (see :func:`get_run_context`); if no ``project_path`` is
    available even from the context, falls back to the
    ``SPEC_EDITOR_PROJECT`` env var. Returns ``None`` (rather than
    raising) if the journal is disabled, the project path cannot be
    resolved, or the write fails for any reason — producers must keep
    working even when the journal does not.

    ``ts`` lets a producer that already knows the moment its event
    belongs to (a simulated tick, a replay) stamp the event with that
    moment instead of the wall clock — the writer defaults to
    :func:`~src.journal.models.now_ts` only when ``ts`` is left out.
    """
    resolved_project_path = None
    try:
        # Local import: avoids a hard import-time dependency and lets the
        # kill switch / cache live in src.journal without a cycle.
        from src.journal import get_journal

        ctx = get_run_context()
        resolved_project_path = (
            project_path or ctx["project_path"] or os.environ.get("SPEC_EDITOR_PROJECT")
        )
        if not resolved_project_path:
            return None

        writer = get_journal(resolved_project_path)
        if writer is None:
            return None

        return writer.append(
            kind,
            payload,
            run_id=run_id or ctx["run_id"],
            parent_run_id=parent_run_id or ctx["parent_run_id"],
            agent=agent or ctx["agent"],
            elements=list(elements),
            env=env or ctx["env"],
            ts=ts,
        )
    except Exception as exc:
        from src.journal.store import (
            busy_deadline,
            record_dropped_event,
            report_error_once,
        )

        # A failing writer (not a bad kind/payload) is counted as journal_emit_failed (COM-955).
        # Under emit_op_event's bounded inline write the caller defers the event or
        # counts the drop under its own kind (COM-844, COM-1147).
        if busy_deadline.get() is None or isinstance(exc, ValueError):
            record_dropped_event(
                kind if isinstance(exc, ValueError) else "journal_emit_failed", exc
            )

        from src.journal.writer import (
            JournalContinuityError,
            report_journal_write_refused,
        )

        if isinstance(exc, JournalContinuityError) and resolved_project_path:
            report_journal_write_refused(resolved_project_path, exc)  # COM-1246
        report_error_once("emit", exc)
        return None


@implements("COM-2195")
class WriteProvenance(TypedDict):
    """Keyword arguments ``write_element`` takes for the ambient provenance."""

    actor: str | None
    run_id: str | None


@implements("COM-702")
def status_provenance(default_actor: str | None = None) -> WriteProvenance:
    """The ambient actor and run id, as ``write_element`` keyword arguments.

    Outside a run context the actor is ``default_actor`` (an explicit
    ``agent:<role>`` / ``human:cli``).


    """
    ctx = get_run_context()
    return {"actor": ctx["agent"] or default_actor, "run_id": ctx["run_id"]}
