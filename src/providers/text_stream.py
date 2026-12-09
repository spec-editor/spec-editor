"""A call-local text observer for interactive, cancellable Discuss turns."""

from collections.abc import Callable
from contextvars import ContextVar

text_observer: ContextVar[Callable[[str], None] | None] = ContextVar(
    "text_observer", default=None
)


def emit_text(delta: str) -> None:
    observer = text_observer.get()
    if observer is not None and delta:
        observer(delta)
