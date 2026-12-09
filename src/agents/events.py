"""Event Bus — Redis pub/sub for inter-agent communication.

Kept apart from the queue module to keep core independent of persistent
agent infrastructure. Used by storage layer to notify plugins of changes.

Channels (auto-prefixed with the project's queue_key_prefix, COM-530):
    elements:changed   — any element created/updated/deleted (storage layer)
    spec:created       — new requirement created by analysis-coordinator
    spec:refine        — vague requirement needs detailing
    spec:updated       — requirement refined by analysis-coordinator
    cycle:bug          — new SRC-BUG-* found by delivery-coordinator
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast

from src.tracing import implements


@implements("DSC-013")
class EventBus:
    """Redis pub/sub for inter-manager communication."""

    def __init__(self, redis_url: str, prefix: str = "") -> None:
        import redis

        self._redis = redis.from_url(redis_url, decode_responses=True)
        self._prefix = prefix + ":" if prefix else ""
        self._pubsub = self._redis.pubsub()

    def publish(self, channel: str, data: dict) -> None:
        """Publish an event to a channel."""
        import json

        self._redis.publish(f"{self._prefix}events:{channel}", json.dumps(data))

    def subscribe(self, *channels: str):
        """Subscribe to event channels. Yields (channel, data) tuples."""
        import json

        full_channels = [f"{self._prefix}events:{c}" for c in channels]
        self._pubsub.subscribe(*full_channels)
        for message in self._pubsub.listen():
            if message["type"] == "message":
                try:
                    data = json.loads(message["data"])
                except json.JSONDecodeError:
                    data = {"raw": message["data"]}
                # Strip prefix from channel name
                channel = message["channel"].replace(f"{self._prefix}events:", "")
                yield channel, data

    def close(self) -> None:
        self._pubsub.close()
        self._redis.close()


@implements("COM-530")
def get_event_bus(project_path: str | Path) -> EventBus:
    """Create an EventBus from project local.yaml config.

    Delegates to the pluggable ``src.events`` factory for backend selection
    (Redis, memory, NATS), which prefixes channel/queue keys using the same
    :func:`queue_key_prefix` rule as every other reader/writer (COM-530).


    """
    from src.events import create_event_bus as _create_bus

    bus = _create_bus(project_path)
    # Wrap in legacy EventBus-compatible interface
    import types

    wrapper = types.SimpleNamespace()
    wrapper._bus = bus
    wrapper.publish = bus.publish
    wrapper.subscribe = bus.subscribe
    wrapper.close = bus.close
    return cast(EventBus, wrapper)  # duck-typed — has publish/subscribe/close


#: Projects whose missing-queue_url warning was already shown in this process,
#: so a command that waits and polls the queue warns once, not on every poll.
_warned_missing_queue_url: set[str] = set()


@implements(
    "COM-529", "COM-2287", note="the missing-queue_url warning is shown once per"
)
def get_queue_url(
    project_path: str | Path, *, explicit_queue_url: str | None = None
) -> str:
    """Read queue URL from local.yaml or env. Adds project_slug prefix for Redis.



    A server started with ``E2E_*`` env (the e2e fixture project, see
    ``packages/e2e/global-setup.ts``) defaults to the file-based queue and
    never falls back to a shared queue address inherited from the process
    environment (``SPEC_EDITOR_QUEUE_URL``): that address is only honored
    when the caller passes it explicitly via ``explicit_queue_url``. If it
    is present only in the environment, this raises instead of silently
    connecting to whatever shared queue happens to be configured in the
    parent shell.


    project per process, not on every call while a command waits.
    """
    is_fixture = any(key.startswith("E2E_") for key in os.environ)
    proj = Path(project_path)

    if is_fixture and explicit_queue_url is None:
        inherited = os.environ.get("SPEC_EDITOR_QUEUE_URL", "")
        if inherited:
            raise RuntimeError(
                f"fixture project refuses to connect to queue address {inherited!r} "
                "inherited from the environment; pass explicit_queue_url to use it"
            )
        return f"file://{proj / 'tasks'}"

    url = explicit_queue_url or os.environ.get("SPEC_EDITOR_QUEUE_URL", "")

    if not url:
        local_yaml = proj / "local.yaml"
        if local_yaml.exists():
            from src.config.layered_settings import read_project_settings

            data = read_project_settings(local_yaml.parent)
            url = data.get("queue_url", "")

    if not url:
        import sys

        key = str(proj.resolve())
        if key not in _warned_missing_queue_url:
            _warned_missing_queue_url.add(key)
            print(
                "WARNING: No queue_url in local.yaml. "
                "Using file-based queue at tasks/. "
                "Run `spec-editor init` to recreate with Redis, or add "
                "'queue_url: redis://localhost:6379' to local.yaml.",
                file=sys.stderr,
            )
        return f"file://{proj / 'tasks'}"

    # Resolve relative file:// paths
    if url.startswith("file://") and not url.startswith("file:///"):
        rel = url[7:]  # strip file://
        url = f"file://{proj / rel}"

    # For Redis, add the project's queue-key prefix (COM-530)
    if "redis" in url:
        prefix = queue_key_prefix(proj)
        if "?" in url:
            url += f"&prefix={prefix}"
        else:
            url += f"?prefix={prefix}"
    return url


@implements("COM-530")
def queue_key_prefix(project_path: str | Path) -> str:
    """The one rule every reader/writer of task-queue keys uses to prefix
    them: the project key from ``project.yaml`` (never a path hash).

    Two projects on one shared queue address never share a role's task
    stream, consumer group or ``claim_at`` marks because project keys are
    unique per installation. The prefix does not depend on the path, so a
    moved project keeps its keys and no record ever has to move.


    """
    from src.config.project_identity import load_project_identity

    return load_project_identity(project_path, store_id=False).key
