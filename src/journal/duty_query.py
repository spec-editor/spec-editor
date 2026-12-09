"""COM-356: the one read-only entry point the duty summary is served through.

The Inbox and the Ops sections of the web UI, and the owner asking for an
interval directly, all come here — and here does exactly one thing: it calls
the builder of COM-353 (:func:`src.journal.duty_summary.build_duty_summary`)
and hands back what it assembled, verbatim. No counting, no filtering, no
recomputation of its own, nothing added and nothing dropped.

That is the point of the module rather than an implementation detail: the UI
"counts nothing", so the interface and the owner's ad-hoc request cannot
disagree about an interval — there is one assembly and two readers of it. The
sections arrive in their fixed order, every row carries the journal reference it
was read off, and the empty-section and empty-interval markers travel with the
payload, so a view with nothing to show still has something to say instead of a
blank screen.

Read-only: nothing here writes to the journal or to the model.


"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from src.journal.duty_summary import DutySummary, build_duty_summary
from src.tracing import implements, implements_module

implements_module("COM-356")


__all__ = [
    "duty_summary_for_interval",
    "query_duty_summary",
]


@implements("COM-356")
def duty_summary_for_interval(
    project_path: str | Path,
    *,
    since: datetime | str,
    until: datetime | str,
) -> DutySummary:
    """The assembled summary of ``[since, until)`` — the builder's own object.

    The typed form, for a caller that wants the model rather than the payload
    (the owner's request over MCP, a renderer that walks the sections). It is
    the builder's result unchanged; this function adds nothing to it.


    """
    return build_duty_summary(project_path, since=since, until=until)


@implements("COM-356")
def query_duty_summary(
    project_path: str | Path,
    *,
    since: datetime | str,
    until: datetime | str,
) -> dict[str, Any]:
    """The summary of ``[since, until)`` serialised for the Inbox/Ops views.

    Equal, by construction, to
    ``build_duty_summary(...).payload()`` for the same interval: ordered
    sections, rows with their journal references, the explicit empty-section
    markers and the explicit no-events marker of an interval with no records.


    """
    return duty_summary_for_interval(project_path, since=since, until=until).payload()
