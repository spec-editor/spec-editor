"""Journal event models: typed, append-only, lossless JSON records.

Design principles:
  - The *producer* stamps the timestamp (``ts``); the writer only stamps
    it when the caller does not supply one. Never derive time from the
    reader/consumer side.
  - Projections (reducers) are deterministic pure functions of the event
    stream — no wall-clock reads, no hidden state.
  - Correlation across events is done only via ids (``run_id``,
    ``parent_run_id``, ``agent``, ``elements``) — never by timestamp
    proximity, since clocks and delivery order are not guaranteed to
    line up across processes.
  - Events are lossless JSON: the ``payload`` must always round-trip
    through ``json.dumps``/``json.loads`` unchanged.
  - LLM events NEVER contain prompt/response text — this is a hard
    privacy boundary enforced by :func:`check_privacy`.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

# ── Kind pattern & known kinds ──

_KIND_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*$")

KNOWN_KINDS: frozenset[str] = frozenset(
    {
        "run/start",
        "run/end",
        "agent/start",
        "agent/end",
        "agent/paused",
        "llm/call-finished",
        "llm/profile-decision",
        "tool/call",
        "tool/result",
        "element/changed",
        "status/transition",
        "memory/write",
        "prompt/assembled",
        "methodology/changed",
        # Which plugins (and which profile) produced the events that follow —
        # written once per process per project by src/journal/fingerprint.py.
        # Core's, not a plugin's: the whole value of the event is that it is
        # present even when no plugin is.
        "plugins/loaded",
    }
)
# Event kinds owned by a plugin (see docs/PLUGINS.md) are registered
# back in via ``SpecEditorPlugin.register_event_kinds()`` (see
# ``get_merged_known_kinds()`` below) when that plugin is installed;
# without it, the journal writer still *accepts* them (kind validation is
# just the ``<namespace>/<name>`` pattern — see ``_validate_kind_pattern``
# below), only ``is_known_kind()`` stops reporting them as known.


def get_merged_known_kinds() -> frozenset[str]:
    """:data:`KNOWN_KINDS` plus every plugin-registered event kind
    (``SpecEditorPlugin.register_event_kinds``).

    A plugin whose ``register_event_kinds()`` raises is skipped (logged)
    so one broken plugin can't break "known kind" checks for anyone else.
    """
    from src.hooks import get_plugins

    extra: set[str] = set()
    for plugin in get_plugins():
        try:
            kinds = plugin.register_event_kinds()
        except Exception:
            import logging

            logging.getLogger(__name__).warning(
                "Plugin %s.register_event_kinds() raised; skipping.",
                type(plugin).__name__,
                exc_info=True,
            )
            continue
        extra |= set(kinds or ())
    if not extra:
        return KNOWN_KINDS
    return KNOWN_KINDS | extra


def is_known_kind(kind: str) -> bool:
    """True if ``kind`` is one of the documented :data:`KNOWN_KINDS` or a
    kind a plugin registered via ``register_event_kinds()``.

    Unknown kinds that still match the ``<namespace>/<name>`` pattern are
    accepted by the writer/model for extensibility — this helper is for
    callers (e.g. UIs) that want to distinguish "known" from "custom".
    """
    return kind in get_merged_known_kinds()


# ── Privacy guard ──

LLM_FORBIDDEN_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "prompt",
        "prompts",
        "messages",
        "content",
        "response",
        "system_prompt",
        "completion",
        "text",
        "reasoning",
    }
)


class JournalPrivacyError(ValueError):
    """Raised when an LLM-related event payload contains prompt/response text."""


def check_privacy(kind: str, payload: dict[str, Any]) -> None:
    """Raise :class:`JournalPrivacyError` if ``payload`` leaks prompt/response text.

    Applies to any ``kind`` starting with ``"llm/"`` and to
    ``"prompt/assembled"``. Only top-level keys are checked, matched
    case-insensitively against :data:`LLM_FORBIDDEN_PAYLOAD_KEYS`.
    """
    if not (kind.startswith("llm/") or kind == "prompt/assembled"):
        return
    present = {str(key).lower() for key in payload} & LLM_FORBIDDEN_PAYLOAD_KEYS
    if present:
        raise JournalPrivacyError(
            f"Event kind {kind!r} payload contains forbidden key(s) "
            f"{sorted(present)!r}; LLM events must never carry prompt/response text."
        )


# ── Timestamp helper ──


def now_ts() -> str:
    """Return the current UTC time as canonical ISO-8601 with millisecond precision.

    Example: ``2026-09-18T10:31:02.114Z``
    """
    dt = datetime.now(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


# ── Event model ──


class JournalEvent(BaseModel):
    """A single append-only journal record.

    ``seq`` is assigned by the writer (global, monotonic across month
    files); ``ts`` is stamped by the producer. Consumers must correlate
    events only via ``run_id``/``parent_run_id``/``agent``/``elements``.
    """

    seq: int = Field(
        ge=1, description="Monotonic sequence number, assigned by the writer"
    )
    ts: str = Field(
        description="ISO-8601 UTC ts with ms, e.g. '2026-09-18T10:31:02.114Z'"
    )
    kind: str = Field(description="Event kind, '<namespace>/<name>', e.g. 'run/start'")
    run_id: str | None = Field(default=None, description="Run this event belongs to")
    parent_run_id: str | None = Field(default=None, description="Parent run id, if any")
    agent: str | None = Field(
        default=None, description="Agent key that produced this event"
    )
    elements: list[str] = Field(
        default_factory=list, description="Element ids this event touches"
    )
    env: str | None = Field(
        default=None, description="Environment label, e.g. 'staging'/'prod'"
    )
    payload: dict[str, Any] = Field(
        default_factory=dict, description="Event-specific, lossless JSON"
    )

    @field_validator("kind")
    @classmethod
    def _validate_kind_pattern(cls, value: str) -> str:
        if not _KIND_PATTERN.match(value):
            raise ValueError(
                f"Invalid event kind {value!r}: must match '<namespace>/<name>' "
                f"(pattern {_KIND_PATTERN.pattern!r})"
            )
        return value

    @field_validator("payload")
    @classmethod
    def _validate_payload_is_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            json.dumps(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"payload must be JSON-serializable: {exc}") from exc
        return value
