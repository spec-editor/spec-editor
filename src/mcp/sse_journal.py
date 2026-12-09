"""JournalSseBridge — republishes journal events over SSE.

Closes the gap between direct MCP writes (``write_element``/``delete_element``
call ``SseHub.notify(...)`` immediately, from ``src/mcp/server.py``) and every
other producer of a state change: plugins, CLI commands, the pipeline runner,
and agents all write straight to storage/the journal without touching the hub,
so the web UI never sees them and pages don't refresh live.

Every state change of interest is already durably appended to the project's
append-only journal (see :mod:`src.journal`). This module tails that journal
on a daemon thread and republishes each new event over an
:class:`~src.mcp.sse.SseHub`:

- events whose ``kind`` starts with ``"element/"`` also get a synthetic
  ``element_updated`` (mirroring the shape of the direct calls, so existing
  listeners need no changes), tagged ``"source": "journal"`` so a client that
  also gets the immediate direct notify can dedupe if it wants to;
- every event (including element ones) gets a ``journal_event``, carrying a
  small, generic subset of its payload — enough for a client to react to
  kinds it doesn't have bespoke handling for (``gate/decision``, ``task/*``,
  ``agent/heartbeat``, a plugin-registered kind, ...) without the bridge
  needing to know about any of them specifically.

The bridge never replays history: it seeds itself at the journal's current
tail ``seq`` when started (or when switched to a different project) and only
ever emits events written after that point. It tolerates a project that has
no ``journal/`` directory yet (keeps polling —
:class:`~src.journal.reader.JournalReader` already treats a missing
directory as "no events") and any read error while tailing (e.g. mid
file-rotation): both are logged at debug level and polling continues on
the next tick.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Protocol

from src.config import get_logger
from src.journal.models import JournalEvent
from src.journal.native_streams import sequence as _native_journal_sequence
from src.journal.native_streams import source_policy as _native_source_policy
from src.journal.reader import JournalReader
from src.tracing import implements

logger = get_logger(__name__)

_POLL_INTERVAL_SECONDS = 0.5
_MAX_PAYLOAD_KEYS = 12
_MAX_PAYLOAD_STRING_LEN = 200
_JOIN_TIMEOUT_SECONDS = 5.0


class _NotifyHub(Protocol):
    """The one method the bridge needs from an :class:`~src.mcp.sse.SseHub`."""

    def notify(self, event_type: str, data: dict[str, Any]) -> None: ...

    def notify_model(self, event_type: str, data: dict[str, Any]) -> None: ...


class JournalSseBridge:
    """Tails a project's journal and republishes new events over ``hub``.

    ``start()``/``stop()``/``switch_project()`` are all idempotent and safe to
    call from any thread; the polling itself runs on a single daemon thread
    owned by this instance.
    """

    def __init__(
        self,
        project_path: str | Path,
        hub: _NotifyHub,
        *,
        poll_interval: float = _POLL_INTERVAL_SECONDS,
    ) -> None:
        self._hub = hub
        self._poll_interval = poll_interval
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._project_path = Path(project_path)
        self._reader = JournalReader(self._project_path)
        # Seeded by start() — the first seq this bridge is willing to emit.
        self._next_seq = 1

    # ── Public API ──

    def start(self) -> None:
        """Start the tailing thread, seeded at the journal's current tail.

        A no-op if already running. Never replays history: only events
        appended after this call (or after the last ``switch_project()``)
        are ever emitted.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._next_seq = self._seed_next_seq(self._reader)
            self._stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run,
                name="journal-sse-bridge",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        """Stop the tailing thread and wait (bounded) for it to end."""
        with self._lock:
            stop_event = self._stop_event
            thread = self._thread
            self._thread = None
        stop_event.set()
        if thread is not None:
            thread.join(timeout=_JOIN_TIMEOUT_SECONDS)

    def switch_project(self, project_path: str | Path) -> None:
        """Restart tailing against a different project's journal.

        Stops the current thread (if running), rebinds to ``project_path``,
        and — if it was running — restarts, seeded at *that* project's
        current tail (its history is not replayed either).
        """
        was_running = self.is_running()
        self.stop()
        with self._lock:
            self._project_path = Path(project_path)
            self._reader = JournalReader(self._project_path)
        if was_running:
            self.start()

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    # ── Internals ──

    @staticmethod
    def _seed_next_seq(reader: JournalReader) -> int:
        try:
            return reader.last_seq() + 1
        except Exception:
            logger.debug("journal_sse_bridge_seed_failed", exc_info=True)
            return 1

    def _run(self) -> None:
        stop_event = self._stop_event
        while not stop_event.is_set():
            try:
                self._poll_once()
            except Exception as exc:
                # Tolerate journal rotation / transient read errors — the
                # bridge is best-effort and must never die from one bad tick.
                logger.debug("journal_sse_bridge_poll_failed", error=str(exc))
            stop_event.wait(self._poll_interval)

    def _poll_once(self) -> None:
        with self._lock:
            reader = self._reader
            min_seq = self._next_seq
        try:
            events = _native_journal_sequence(reader, min_seq=min_seq)
        except Exception as exc:
            logger.debug("journal_sse_bridge_read_failed", error=str(exc))
            return
        if not events:
            return
        highest_seq = min_seq - 1
        for event in events:
            self._publish(event)
            highest_seq = max(highest_seq, event.seq)
        with self._lock:
            if highest_seq >= self._next_seq:
                self._next_seq = highest_seq + 1

    @implements("COM-1510")
    def _publish_model(self, event: JournalEvent) -> None:
        """One ``patch`` or ``reload`` per revision (journal seq)."""
        kind = event.kind
        revision = event.seq
        if kind == "element/changed" and event.elements:
            aspect = event.payload.get("aspect", "")
            ops = [
                {
                    "op": "delete"
                    if event.payload.get("action") == "delete"
                    else "upsert",
                    "id": element_id,
                    "aspect": aspect if isinstance(aspect, str) else "",
                }
                for element_id in event.elements
            ]
            self._hub.notify_model("patch", {"revision": revision, "ops": ops})
        elif kind.startswith(("element/", "relationship/", "methodology/", "project/")):
            self._hub.notify_model("reload", {"revision": revision, "reason": kind})

    def _publish(self, event: JournalEvent) -> None:
        kind = event.kind
        self._publish_model(event)
        if kind.startswith("element/"):
            action = kind.split("/", 1)[1]
            aspect = event.payload.get("aspect", "")
            for element_id in event.elements:
                self._hub.notify(
                    "element_updated",
                    {
                        "action": action,
                        "elementId": element_id,
                        "aspect": aspect if isinstance(aspect, str) else "",
                        "seq": event.seq,
                        "source": "journal",
                    },
                )
        self._hub.notify(
            "journal_event",
            {
                "seq": event.seq,
                "kind": kind,
                "ts": event.ts,
                "elements": list(event.elements),
                "agent": event.agent,
                "run_id": event.run_id,
                "payload": _small_payload(event.payload),
            },
        )


def _small_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """A small, safe subset of ``payload``: scalars only, capped keys/length.

    ``journal_event`` is meant as a generic, low-risk signal for kinds the
    receiving client has no bespoke handling for — it must never become a
    way to leak an arbitrarily large or deeply-nested payload over SSE.  Only
    top-level ``str``/``int``/``float``/``bool`` values are kept (in
    insertion order, capped at :data:`_MAX_PAYLOAD_KEYS`); strings are
    truncated to :data:`_MAX_PAYLOAD_STRING_LEN` characters. Lists, dicts,
    and ``None`` values are dropped.
    """
    small: dict[str, Any] = {}
    for key, value in payload.items():
        if len(small) >= _MAX_PAYLOAD_KEYS:
            break
        if isinstance(value, (bool, int, float)):
            small[key] = value
        elif isinstance(value, str):
            small[key] = value[:_MAX_PAYLOAD_STRING_LEN]
    return small


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    JournalSseBridge._poll_once,
    "795ac8719dda4f1d0d16ffc8ad3e63fabfc04e37c7fc8b6600bd21c71359e0da",
    "20bd6843fc7cbe4e909a4b03db61da958a23177c5a637ba4d59eacd0c104a37b",
)
