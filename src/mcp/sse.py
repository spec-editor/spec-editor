"""SSE (Server-Sent Events) endpoint for real-time push notifications.

Adds /events endpoint to the MCP HTTP server. Clients (frontend,
VSCode Webview, JCEF browser) subscribe via EventSource.

Events:
    element_updated  — an element was created, updated, or deleted
    diagram_generated — a diagram was generated
    project_switched  — the project was switched

References:
    SSE spec: https://html.spec.whatwg.org/multipage/server-sent-events.html
"""

from __future__ import annotations

import collections
import json
import queue
import threading
import time
from typing import Any

from src.tracing import implements

# =============================================================================
# Event types
# =============================================================================


class SseEvent:
    """A server-sent event."""

    def __init__(
        self, event_type: str, data: dict[str, Any], channel: str = "events"
    ) -> None:
        self.event_type = event_type
        self.data = data
        self.channel = channel
        self.event_id: int | None = None
        self.timestamp = time.time()

    def to_sse_bytes(self) -> bytes:
        """Format as SSE message."""
        payload = json.dumps(self.data, ensure_ascii=False, default=str)
        lines = [f"id: {self.event_id}"] if self.event_id is not None else []
        lines += [
            f"event: {self.event_type}",
            f"data: {payload}",
            "",
            "",  # extra blank line terminates the message
        ]
        return "\n".join(lines).encode("utf-8")


# =============================================================================
# SSE connection (per-client)
# =============================================================================


class SseConnection:
    """A single SSE client connection, backed by a thread-safe queue."""

    def __init__(self, project_key: str | None = None, channel: str = "events") -> None:
        self.project_key = project_key
        self.channel = channel
        self._queue: queue.Queue[bytes] = queue.Queue()
        self._closed = False

    def send(self, event: SseEvent) -> None:
        """Enqueue an event for this client. Non-blocking."""
        if not self._closed:
            self._queue.put(event.to_sse_bytes())

    def close(self) -> None:
        """Close this connection."""
        self._closed = True
        # Push a sentinel to unblock the generator
        self._queue.put(b"")

    def is_closed(self) -> bool:
        return self._closed

    def read(self, timeout: float = 30.0) -> bytes:
        """Block until an event is available, or timeout."""
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            # Send a keep-alive comment to prevent proxy/client timeout
            return b": keepalive\n\n"


# =============================================================================
# SSE hub (manages all connections)
# =============================================================================


@implements(
    "AE-002",
    "COM-1364.deliver_project_event",
    "COM-1511",
    note="every event is stamped with; every broadcast event carries a monotonic revision",
)
class SseHub:
    """Manages SSE connections and broadcasts events.



    the hub's project key and delivered only to subscribers of that project.

    as its SSE id; ``replay_since`` serves the missed deltas in revision order
    or a single ``reload`` when the id is stale.
    """

    HISTORY_LIMIT = 1000

    def __init__(self, project_key: str | None = None) -> None:
        self.project_key = project_key
        self._lock = threading.Lock()
        self._connections: list[SseConnection] = []
        self._revision = 0
        self._history: collections.deque[SseEvent] = collections.deque(
            maxlen=self.HISTORY_LIMIT
        )

    def add_connection(
        self, conn: SseConnection, last_event_id: str | None = None
    ) -> None:
        """Register a connection; with ``last_event_id`` first queue the replay.

        Replay and registration happen under one lock so no event is lost or
        duplicated between them.
        """
        with self._lock:
            if last_event_id is not None:
                for event in self._replay_since_locked(last_event_id):
                    conn.send(event)
            self._connections.append(conn)

    def replay_since(self, last_event_id: str) -> list[SseEvent]:
        """Missed events after ``last_event_id`` in revision order, or one reload."""
        with self._lock:
            return self._replay_since_locked(last_event_id)

    def _replay_since_locked(self, last_event_id: str) -> list[SseEvent]:
        try:
            last = int(last_event_id)
        except (TypeError, ValueError):
            last = -1
        if last == self._revision:
            return []
        first = self._history[0].event_id if self._history else None
        oldest = first if first is not None else self._revision + 1
        if last < 0 or last > self._revision or last + 1 < oldest:
            # the revision lands in ``channel`` (a str param); kept as is, the
            # replayed event goes straight to the reconnecting client
            return [SseEvent("reload", {"reason": "stale"}, self._revision)]  # type: ignore[arg-type]
        return [
            e for e in self._history if e.event_id is not None and e.event_id > last
        ]

    def remove_connection(self, conn: SseConnection) -> None:
        with self._lock:
            if conn in self._connections:
                self._connections.remove(conn)

    def broadcast(self, event: SseEvent) -> None:
        """Send event to the connected clients of this hub's project."""
        if self.project_key is not None:
            event.data = {**event.data, "project": self.project_key}
        with self._lock:
            self._revision += 1
            event.event_id = self._revision
            self._history.append(event)
            dead: list[SseConnection] = []
            for conn in self._connections:
                if conn.is_closed():
                    dead.append(conn)
                elif (
                    conn.channel != event.channel
                    or conn.project_key is not None
                    and conn.project_key != self.project_key
                ):
                    continue
                else:
                    conn.send(event)
            for conn in dead:
                self._connections.remove(conn)

    @implements("COM-1510")
    def notify_model(self, event_type: str, data: dict[str, Any]) -> None:
        """Broadcast a revisioned model event (``patch`` / ``reload``).


        Called from the single journal-bridge thread, so revisions arrive
        in strictly increasing order; ``id:`` carries the revision.
        """
        event = SseEvent(event_type, data, channel="model")
        event.event_id = data.get("revision")
        self.broadcast(event)

    def notify(self, event_type: str, data: dict[str, Any]) -> None:
        """Broadcast an event by type name."""
        self.broadcast(SseEvent(event_type, data))

    @property
    def connection_count(self) -> int:
        with self._lock:
            # Clean up dead connections
            alive = [c for c in self._connections if not c.is_closed()]
            self._connections[:] = alive
            return len(alive)


# =============================================================================
# SSE HTTP request handler
# =============================================================================


def handle_sse_request(sse_hub: SseHub) -> tuple[int, dict[str, str], bytes | None]:
    """Handle a GET /events request.

    Returns:
        (status_code, headers, body_bytes_or_None)

    The caller should use the headers and stream the body.
    Since stdlib http.server doesn't support streaming well,
    we return headers and the caller writes the SSE stream.
    """
    headers = {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "Access-Control-Allow-Origin": "*",
        "X-Accel-Buffering": "no",  # Disable nginx buffering
    }
    # body=None signals "streaming response" to the caller
    return 200, headers, None


def stream_sse_events(
    sse_hub: SseHub,
    write_fn,
    stop_event: threading.Event,
    project_key: str | None = None,
    channel: str = "events",
    last_event_id: str | None = None,
) -> None:
    """Stream SSE events to an HTTP response.

    This is called in a thread. It blocks until the connection is closed
    or stop_event is set.

    Args:
        sse_hub: The SSE hub to subscribe to.
        write_fn: A callable that writes bytes to the HTTP response.
        stop_event: Set when the connection should be closed.
    """
    conn = SseConnection(project_key, channel)
    sse_hub.add_connection(conn, last_event_id)

    # Send initial connection event
    init_event = SseEvent("connected", {"message": "SSE connection established"})
    write_fn(init_event.to_sse_bytes())
    if channel == "model" and last_event_id:
        # Resume (COM-1510): missed revisions are not replayed; the client
        # re-fetches the snapshot.
        write_fn(
            SseEvent(
                "reload", {"revision": None, "resume": True}, "model"
            ).to_sse_bytes()
        )

    try:
        while not stop_event.is_set() and not conn.is_closed():
            data = conn.read(timeout=30.0)
            try:
                write_fn(data)
            except (BrokenPipeError, OSError):
                break
    finally:
        conn.close()
        sse_hub.remove_connection(conn)
