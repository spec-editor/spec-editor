"""Signatures of warning/error log records.

A signature is ``logger|event|template``: the logger key, the event name and
the message with numbers, ids, paths and hashes replaced by placeholders, so
two records of one template share one signature. Debug/info records get none.


"""

from __future__ import annotations

import re
from collections.abc import MutableMapping
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-956")


__all__ = ["SIGNATURE_KEY", "log_signature", "normalise_message", "stamp_signature"]

#: The key the signature is stored under on the record.
SIGNATURE_KEY = "signature"

_SIGNED_LEVELS = frozenset({"warning", "warn", "error", "critical", "fatal"})

# Order matters: the longer, more specific shapes go first.
_PLACEHOLDERS = (
    (re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w.\-~@+]+){2,}[\\/]?"), "<path>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"), "<id>"),
    (re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,64}\b"), "<hash>"),
    (re.compile(r"\b[A-Z]{2,5}-[A-Za-z]*-?\d+\b"), "<id>"),
    (re.compile(r"\b\d+(?:[.,:]\d+)*\b"), "<n>"),
)


def normalise_message(message: str) -> str:
    """Replace paths, ids, hashes and numbers of ``message`` with placeholders."""
    for pattern, placeholder in _PLACEHOLDERS:
        message = pattern.sub(placeholder, message)
    return " ".join(message.split())


# The event writer calls this helper while constructing every operation event.
@implements("COM-956.log_signature", "COM-2554", silent=True)
def log_signature(
    logger: str, event: str, message: str = "", level: str = "warning"
) -> str | None:
    """``logger|event|template`` for a warning/error record; ``None`` below that."""
    if str(level).lower() not in _SIGNED_LEVELS:
        return None
    return f"{logger}|{event}|{normalise_message(message or event)}"


@implements("COM-956")
def stamp_signature(
    logger: Any, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: store the signature on warning/error records.

    Debug/info records are left untouched.


    """
    level = str(event_dict.get("level") or method_name)
    event = str(event_dict.get("event", ""))
    signature = log_signature(
        str(event_dict.get("logger") or getattr(logger, "name", "") or ""),
        event,
        str(event_dict.get("message") or event),
        level,
    )
    if signature is not None:
        event_dict[SIGNATURE_KEY] = signature
    return event_dict
