"""Ephemeral Redis pub/sub websocket room broker for active hosted published snapshots."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from plugins.publish_cloud.storage import ensure_utc, get_publish_cloud_config
from src.events import AbstractEventBus, RedisEventBus
from src.tracing import implements, implements_module

implements_module("COM-3241")

DEFAULT_VIEWER_CAP = 12
DEFAULT_CURSOR_HZ = 20.0
MIN_CURSOR_INTERVAL_MS = (
    1000.0 / DEFAULT_CURSOR_HZ
)  # 50 ms (20 Hz ceiling; 15-20 Hz range)
INTRA_REGION_LATENCY_BUDGET_MS = 200.0
ROOM_CHANNEL_PREFIX = "publish_room"
ALLOWED_EVENT_TYPES = frozenset({"presence", "cursor", "viewport", "focus"})

_ANONYMOUS_ADJECTIVES = (
    "Amber",
    "Brisk",
    "Cedar",
    "Coral",
    "Crisp",
    "Dusk",
    "Fern",
    "Frost",
    "Indigo",
    "Jade",
    "Loom",
    "Maple",
    "Ochre",
    "Pine",
    "Quartz",
    "Slate",
)

_ANONYMOUS_ANIMALS = (
    "Badger",
    "Condor",
    "Crane",
    "Falcon",
    "Finch",
    "Fox",
    "Heron",
    "Lynx",
    "Otter",
    "Owl",
    "Plover",
    "Robin",
    "Swift",
    "Tern",
    "Vireo",
    "Wren",
)

_ANONYMOUS_COLORS = (
    "#2563EB",
    "#0D9488",
    "#D97706",
    "#DC2626",
    "#7C3AED",
    "#059669",
    "#DB2777",
    "#0284C7",
    "#EA580C",
    "#4F46E5",
    "#65A30D",
    "#9333EA",
)


@implements("COM-3241")
class EphemeralPubSubBus(AbstractEventBus):
    """In-memory pub/sub bus with zero retained history or durable persistence."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, list[Callable[[str, dict[str, Any]], None]]] = {}

    @implements("COM-3241")
    def publish(self, channel: str, data: dict[str, Any]) -> None:
        with self._lock:
            callbacks = list(self._subscribers.get(channel, ()))
        for callback in callbacks:
            callback(channel, data)

    @implements("COM-3241")
    def add_subscriber(
        self,
        channel: str,
        callback: Callable[[str, dict[str, Any]], None],
    ) -> Callable[[], None]:
        with self._lock:
            self._subscribers.setdefault(channel, []).append(callback)

        def _unsubscribe() -> None:
            with self._lock:
                listeners = self._subscribers.get(channel)
                if not listeners:
                    return
                try:
                    listeners.remove(callback)
                except ValueError:
                    pass
                if not listeners:
                    del self._subscribers[channel]

        return _unsubscribe

    @implements("COM-3241")
    def subscribe(self, *channels: str) -> Iterator[tuple[str, dict[str, Any]]]:
        import queue

        inbox: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        unsubscribers = [
            self.add_subscriber(ch, lambda c, d: inbox.put((c, d))) for ch in channels
        ]
        try:
            while True:
                yield inbox.get()
        finally:
            for unsub in unsubscribers:
                unsub()

    @implements("COM-3241")
    def close(self) -> None:
        with self._lock:
            self._subscribers.clear()


@implements("COM-3241")
@dataclass
class _Participant:
    session_id: str
    display_name: str
    color: str
    joined_ms: float
    last_cursor_ms: float | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "display_name": self.display_name,
            "color": self.color,
            "anonymous": True,
        }


@implements("COM-3241")
@dataclass
class _RoomState:
    snapshot_id: str
    participants: dict[str, _Participant] = field(default_factory=dict)


_state_lock = threading.Lock()
_rooms: dict[str, _RoomState] = {}
_event_bus: AbstractEventBus | None = None


@implements("COM-3241")
def room_channel(snapshot_id: str) -> str:
    """Return the pub/sub channel name for a published snapshot room."""
    return f"{ROOM_CHANNEL_PREFIX}:{snapshot_id}"


@implements("COM-3241")
def configure_room_event_bus(bus: AbstractEventBus | None) -> AbstractEventBus:
    """Configure the pub/sub bus used for published-link room broadcasts."""
    global _event_bus
    with _state_lock:
        if bus is None:
            _event_bus = _create_default_bus()
        else:
            _event_bus = bus
        return _event_bus


def _create_default_bus() -> AbstractEventBus:
    redis_url = os.environ.get("SPEC_EDITOR_PUBLISH_REDIS_URL", "").strip()
    if redis_url:
        return RedisEventBus(redis_url, prefix=ROOM_CHANNEL_PREFIX)
    return EphemeralPubSubBus()


@implements("COM-3241")
def get_room_event_bus() -> AbstractEventBus:
    """Return the active pub/sub event bus for team rooms."""
    global _event_bus
    with _state_lock:
        if _event_bus is None:
            _event_bus = _create_default_bus()
        return _event_bus


@implements("COM-3241")
def get_room_participants(snapshot_id: str) -> list[dict[str, Any]]:
    """Return a snapshot of current ephemeral participants for a room."""
    with _state_lock:
        room = _rooms.get(snapshot_id)
        if room is None:
            return []
        return [p.to_public_dict() for p in room.participants.values()]


@implements("COM-3241")
def reset_team_rooms_state() -> None:
    """Clear all in-memory room state and reset the active event bus."""
    global _event_bus
    with _state_lock:
        _rooms.clear()
        bus = _event_bus
        _event_bus = None
    if bus is not None:
        bus.close()


def _assign_anonymous_identity(
    snapshot_id: str,
    session_id: str,
    existing: dict[str, _Participant],
) -> tuple[str, str]:
    seed = hashlib.sha256(f"{snapshot_id}:{session_id}".encode("utf-8")).digest()
    used_names = {p.display_name for p in existing.values()}
    used_colors = {p.color for p in existing.values()}

    adj_start = seed[0] % len(_ANONYMOUS_ADJECTIVES)
    ani_start = seed[1] % len(_ANONYMOUS_ANIMALS)
    total_names = len(_ANONYMOUS_ADJECTIVES) * len(_ANONYMOUS_ANIMALS)

    display_name = ""
    for offset in range(total_names):
        adj = _ANONYMOUS_ADJECTIVES[(adj_start + offset) % len(_ANONYMOUS_ADJECTIVES)]
        ani = _ANONYMOUS_ANIMALS[
            (ani_start + (offset // len(_ANONYMOUS_ADJECTIVES)) + offset)
            % len(_ANONYMOUS_ANIMALS)
        ]
        candidate = f"{adj} {ani}"
        if candidate not in used_names:
            display_name = candidate
            break
    if not display_name:
        display_name = f"Guest {len(existing) + 1}"

    color_start = seed[2] % len(_ANONYMOUS_COLORS)
    color = _ANONYMOUS_COLORS[color_start]
    for offset in range(len(_ANONYMOUS_COLORS)):
        candidate_color = _ANONYMOUS_COLORS[
            (color_start + offset) % len(_ANONYMOUS_COLORS)
        ]
        if candidate_color not in used_colors:
            color = candidate_color
            break

    return display_name, color


def _verify_active_link(snapshot_id: str) -> dict[str, Any] | None:
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        return {
            "ok": False,
            "status": 404,
            "error": "link_not_found",
            "snapshot_id": snapshot_id,
            "mode": "static_read_only",
            "fallback": "static_read_only",
            "persisted": False,
        }
    config = get_publish_cloud_config()
    now_utc = ensure_utc(config.clock())
    if config.store.is_link_active(snapshot_id, now_utc=now_utc):
        return None
    expired = config.store.get_expired_record(snapshot_id)
    meta = config.store.get_metadata(snapshot_id)
    is_expired = expired is not None or meta is not None
    return {
        "ok": False,
        "status": 410 if is_expired else 404,
        "error": "link_expired" if is_expired else "link_not_found",
        "snapshot_id": snapshot_id,
        "mode": "static_read_only",
        "fallback": "static_read_only",
        "persisted": False,
    }


@implements("COM-3241")
def join_published_room(
    snapshot_id: str,
    session_id: str,
    viewer_cap: int | None = None,
) -> dict[str, Any]:
    """Join an ephemeral room for an active published snapshot link without login."""
    if not isinstance(session_id, str) or not session_id.strip():
        return {
            "ok": False,
            "status": 400,
            "error": "invalid_session_id",
            "snapshot_id": snapshot_id,
            "persisted": False,
        }

    link_error = _verify_active_link(snapshot_id)
    if link_error is not None:
        return link_error

    cap = DEFAULT_VIEWER_CAP if viewer_cap is None else int(viewer_cap)
    if cap < 1:
        return {
            "ok": False,
            "status": 400,
            "error": "invalid_viewer_cap",
            "snapshot_id": snapshot_id,
            "persisted": False,
        }

    channel = room_channel(snapshot_id)
    now_ms = time.monotonic() * 1000.0
    broadcast_event: dict[str, Any] | None = None

    with _state_lock:
        room = _rooms.get(snapshot_id)
        if room is None:
            room = _RoomState(snapshot_id=snapshot_id)
            _rooms[snapshot_id] = room

        existing = room.participants.get(session_id)
        if existing is not None:
            participant_dict = existing.to_public_dict()
            participants = [p.to_public_dict() for p in room.participants.values()]
        elif len(room.participants) >= cap:
            return {
                "ok": False,
                "status": 429,
                "error": "room_full",
                "snapshot_id": snapshot_id,
                "session_id": session_id,
                "mode": "static_read_only",
                "fallback": "static_read_only",
                "viewer_cap": cap,
                "participant_count": len(room.participants),
                "persisted": False,
            }
        else:
            display_name, color = _assign_anonymous_identity(
                snapshot_id, session_id, room.participants
            )
            participant = _Participant(
                session_id=session_id,
                display_name=display_name,
                color=color,
                joined_ms=now_ms,
            )
            room.participants[session_id] = participant
            participant_dict = participant.to_public_dict()
            participants = [p.to_public_dict() for p in room.participants.values()]
            broadcast_event = {
                "snapshot_id": snapshot_id,
                "session_id": session_id,
                "event_type": "presence",
                "payload": {
                    "action": "join",
                    "participant": participant_dict,
                    "participants": participants,
                    "participant_count": len(participants),
                },
                "display_name": display_name,
                "color": color,
                "ts_ms": now_ms,
                "persisted": False,
            }

    if broadcast_event is not None:
        get_room_event_bus().publish(channel, broadcast_event)

    return {
        "ok": True,
        "status": 200,
        "snapshot_id": snapshot_id,
        "session_id": session_id,
        "channel": channel,
        "participant": participant_dict,
        "participants": participants,
        "participant_count": len(participants),
        "viewer_cap": cap,
        "mode": "live",
        "fallback": None,
        "anonymous": True,
        "persisted": False,
    }


@implements("COM-3241")
def publish_room_event(
    snapshot_id: str,
    session_id: str,
    event_type: str,
    payload: dict[str, Any],
    now_ms: float | None = None,
) -> dict[str, Any]:
    """Broadcast an ephemeral presence, cursor, viewport, or focus event to a room."""
    link_error = _verify_active_link(snapshot_id)
    if link_error is not None:
        return link_error

    if event_type not in ALLOWED_EVENT_TYPES:
        return {
            "ok": False,
            "status": 400,
            "error": "invalid_event_type",
            "snapshot_id": snapshot_id,
            "session_id": session_id,
            "persisted": False,
        }

    if not isinstance(payload, dict):
        return {
            "ok": False,
            "status": 400,
            "error": "invalid_payload",
            "snapshot_id": snapshot_id,
            "session_id": session_id,
            "persisted": False,
        }

    ts_ms = time.monotonic() * 1000.0 if now_ms is None else float(now_ms)
    channel = room_channel(snapshot_id)

    with _state_lock:
        room = _rooms.get(snapshot_id)
        if room is None or session_id not in room.participants:
            return {
                "ok": False,
                "status": 404,
                "error": "not_in_room",
                "snapshot_id": snapshot_id,
                "session_id": session_id,
                "persisted": False,
            }

        participant = room.participants[session_id]
        if event_type == "cursor":
            if (
                participant.last_cursor_ms is not None
                and (ts_ms - participant.last_cursor_ms) < MIN_CURSOR_INTERVAL_MS
            ):
                return {
                    "ok": True,
                    "status": 202,
                    "throttled": True,
                    "published": False,
                    "snapshot_id": snapshot_id,
                    "session_id": session_id,
                    "event_type": event_type,
                    "channel": channel,
                    "min_interval_ms": MIN_CURSOR_INTERVAL_MS,
                    "persisted": False,
                }
            participant.last_cursor_ms = ts_ms

        event = {
            "snapshot_id": snapshot_id,
            "session_id": session_id,
            "event_type": event_type,
            "payload": dict(payload),
            "display_name": participant.display_name,
            "color": participant.color,
            "ts_ms": ts_ms,
            "persisted": False,
        }

    start = time.perf_counter()
    get_room_event_bus().publish(channel, event)
    latency_ms = (time.perf_counter() - start) * 1000.0

    return {
        "ok": True,
        "status": 200,
        "throttled": False,
        "published": True,
        "snapshot_id": snapshot_id,
        "session_id": session_id,
        "event_type": event_type,
        "channel": channel,
        "event": event,
        "latency_ms": latency_ms,
        "persisted": False,
    }


@implements("COM-3241")
def leave_published_room(snapshot_id: str, session_id: str) -> dict[str, Any]:
    """Remove a viewer from ephemeral room state and notify remaining participants."""
    channel = room_channel(snapshot_id)
    now_ms = time.monotonic() * 1000.0
    broadcast_event: dict[str, Any] | None = None

    with _state_lock:
        room = _rooms.get(snapshot_id)
        if room is None or session_id not in room.participants:
            remaining = (
                [p.to_public_dict() for p in room.participants.values()]
                if room is not None
                else []
            )
            return {
                "ok": True,
                "status": 200,
                "snapshot_id": snapshot_id,
                "session_id": session_id,
                "channel": channel,
                "removed": False,
                "participants": remaining,
                "participant_count": len(remaining),
                "persisted": False,
            }

        removed = room.participants.pop(session_id)
        remaining = [p.to_public_dict() for p in room.participants.values()]
        if not room.participants:
            del _rooms[snapshot_id]
        broadcast_event = {
            "snapshot_id": snapshot_id,
            "session_id": session_id,
            "event_type": "presence",
            "payload": {
                "action": "leave",
                "participant": removed.to_public_dict(),
                "participants": remaining,
                "participant_count": len(remaining),
            },
            "display_name": removed.display_name,
            "color": removed.color,
            "ts_ms": now_ms,
            "persisted": False,
        }

    get_room_event_bus().publish(channel, broadcast_event)

    return {
        "ok": True,
        "status": 200,
        "snapshot_id": snapshot_id,
        "session_id": session_id,
        "channel": channel,
        "removed": True,
        "participants": remaining,
        "participant_count": len(remaining),
        "persisted": False,
    }
