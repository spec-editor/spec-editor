"""Base projection contract: pure fold functions over the journal event stream."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Protocol, runtime_checkable

from src.journal.models import JournalEvent


@runtime_checkable
class Projection(Protocol):
    """A deterministic, pure reducer over the journal event stream.

    ``fold`` must depend only on ``state`` and the event's own fields —
    never on wall-clock time, and never on anything but ``seq`` for
    ordering — so that folding the same events (in the same ``seq``
    order) always produces the same state. It may mutate ``state`` in
    place and return it (for speed), or return a new dict; callers must
    always use the returned value.
    """

    key: str

    def initial(self) -> dict[str, Any]:
        """Return a fresh, empty projection state."""
        ...

    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        """Fold one event into ``state``, returning the (possibly same) state dict."""
        ...


def apply(
    projection: Projection,
    events: Iterable[JournalEvent],
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fold a sequence of events into a projection state.

    Events must be supplied in ascending ``seq`` order (as
    :class:`~src.journal.reader.JournalReader` yields them). Pass an
    existing ``state`` to resume folding from where it left off.
    """
    state = projection.initial() if state is None else state
    for event in events:
        state = projection.fold(state, event)
    finalize = getattr(projection, "finalize", None)
    if finalize is not None:
        state = finalize(state)
    return state
