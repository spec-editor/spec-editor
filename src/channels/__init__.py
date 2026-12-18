"""Channel framework — pluggable external integrations.

Channels are the unified abstraction for all external data sources
and sinks: chat (Telegram, Slack), trackers (Jira, Plankanban, Trello),
and log sources (Grafana Loki, Datadog).

All channel behaviour is data-driven — configured via methodology.yaml
(channel type declarations) and local.yaml (per-project instances).

Usage::

    from src.channels import create_channel
    from src.channels.models import ChannelConfig, ChannelKind

    cfg = ChannelConfig(type="telegram", kind=ChannelKind.CHAT)
    channel = create_channel(cfg)
    items = await channel.pull()
    await channel.push(event)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from src.channels.models import ChannelConfig, ChannelKind, LifecycleEvent


class ExternalChannel(ABC):
    """Abstract external channel — bidirectional data flow.

    Each subclass handles one channel KIND (chat, tracker, log).
    Specific backends (Telegram, Jira, Grafana Loki) are created
    via the :func:`create_channel` factory from config.
    """

    # Set by subclasses — chat, tracker, or log
    kind: str = ""

    def __init__(self, config: ChannelConfig) -> None:
        self._config = config
        self._type = config.type

    @property
    def channel_type(self) -> str:
        """Channel identifier from config — e.g. 'telegram', 'jira'."""
        return self._type

    @abstractmethod
    async def pull(self) -> list[Any]:
        """Fetch new items from the external source.

        Returns a list of typed items:
        - ChatChannel → list[ChatItem]
        - TrackerChannel → list[TrackerItem]
        - LogChannel → list[LogItem]
        """
        ...

    @abstractmethod
    async def push(self, event: LifecycleEvent) -> bool:
        """Push a lifecycle event to the external channel.

        Returns True if the event was successfully delivered.
        Implementations should be idempotent and never raise.
        """
        ...

    @abstractmethod
    async def validate_connection(self) -> dict[str, Any]:
        """Check connectivity and authentication.

        Returns:
            {"ok": True} or {"ok": False, "error": "..."}
        """
        ...


# ── Factory ─────────────────────────────────────────────────────────


def create_channel(
    config: ChannelConfig, project_path: str | None = None
) -> ExternalChannel | None:
    """Create a channel instance from configuration.

    Channel type → backend mapping is data-driven: we look up the
    channel kind and instantiate the appropriate backend class.
    Specific backends (telegram, jira, ...) are tried first; if no
    backend is found, a per-kind fallback is used for development.

    ``project_path``, when known, is forwarded to backend classes whose
    constructor accepts it (log-channel backends such as Grafana Loki or
    file_log — both plugin-provided — resolve default state-file
    paths and stamp journal events against the right project from it).
    This is duck-typed (``TypeError`` on the extra kwarg falls back to
    the no-``project_path`` constructor call) rather than an
    ``isinstance``/``issubclass`` check against a specific base class,
    so core never needs to import a log-channel base class that only
    plugin backends subclass.

    Returns None if the channel is disabled.
    """
    if not config.enabled:
        return None

    _ensure_backends()  # Lazy registration of built-in backends

    backend_class = _BACKEND_REGISTRY.get(config.type)
    if backend_class is None:
        # Fallback: use a per-kind noop channel for unrecognised types
        backend_class = _FALLBACKS.get(config.kind, _LogFallbackChannel)

    if project_path is not None:
        try:
            return backend_class(config, project_path=project_path)  # type: ignore[call-arg]  # only some backends accept project_path; TypeError handled below
        except TypeError:
            pass  # backend's constructor doesn't accept project_path

    return backend_class(config)


# ── Backend registry (populated by plugins) ─────────────────────────

_BACKEND_REGISTRY: dict[str, type[ExternalChannel]] = {}
"""Maps channel type string → channel backend class.

Plugins register themselves::

    from src.channels import register_backend
    register_backend("telegram", TelegramChannel)
"""

# Backend registration is lazy — call _ensure_backends() before first use.
_backends_loaded = False


def _ensure_backends() -> None:
    """Register built-in channel backends (lazy, one-shot).

    Called on first create_channel() or register_backend() to avoid
    circular imports during module initialisation.
    """
    global _backends_loaded
    if _backends_loaded:
        return
    _backends_loaded = True

    try:
        from src.channels.backends.telegram_chat import TelegramChatChannel

        register_backend("telegram", TelegramChatChannel)
    except ImportError:
        pass

    try:
        from src.channels.backends.jira_tracker import JiraTrackerChannel

        register_backend("jira", JiraTrackerChannel)
    except ImportError:
        pass

    # grafana_loki / file_log (log channels) and trello / plankanban
    # (tracker channels) are plugin-provided ops backends — they
    # self-register via ``register_backend()`` from the plugin's own
    # module when that plugin is installed, so core no longer imports
    # them directly here.

    try:
        from src.channels.backends.slack_discord_chat import (
            DiscordChatChannel,
            SlackChatChannel,
        )

        register_backend("slack", SlackChatChannel)
        register_backend("discord", DiscordChatChannel)
    except ImportError:
        pass

    try:
        from src.channels.backends.github_issues_tracker import (
            GitHubIssuesTrackerChannel,
        )

        register_backend("github_issues", GitHubIssuesTrackerChannel)
    except ImportError:
        pass

    try:
        from src.channels.backends.email_chat import EmailChatChannel

        register_backend("email", EmailChatChannel)
    except ImportError:
        pass


_FALLBACKS: dict[ChannelKind, type[ExternalChannel]] = {}
"""Fallback backends per kind — used when no real backend is registered."""


def register_backend(channel_type: str, backend_class: type[ExternalChannel]) -> None:
    """Register a channel backend implementation.

    Called by plugins during discovery.  Example::

        register_backend("jira", JiraChannel)
    """
    _BACKEND_REGISTRY[channel_type] = backend_class


# ── Fallback (noop) implementations for development ──────────────────
#
# No LOG fallback is registered here: ``LogChannel``/``NoopLogChannel``
# are plugin-owned, along with the ops log backends. An
# unconfigured/unrecognised LOG-kind channel falls through to the
# generic ``_LogFallbackChannel`` below via ``_FALLBACKS.get(kind,
# _LogFallbackChannel)`` in ``create_channel()``.

from src.channels.chat_channel import ChatChannel, LogChatChannel
from src.channels.tracker_channel import NoopTrackerChannel, TrackerChannel

_FALLBACKS[ChannelKind.CHAT] = LogChatChannel
_FALLBACKS[ChannelKind.TRACKER] = NoopTrackerChannel


class _LogFallbackChannel(ExternalChannel):
    """Catch-all fallback — logs pull/push to stderr."""

    async def pull(self) -> list[Any]:
        import sys

        print(f"[channel:{self._type}] pull() — no backend registered", file=sys.stderr)
        return []

    async def push(self, event: LifecycleEvent) -> bool:
        import sys

        print(
            f"[channel:{self._type}] push({event.event_type}) — no backend registered",
            file=sys.stderr,
        )
        return True

    async def validate_connection(self) -> dict[str, Any]:
        return {"ok": False, "error": f"No backend registered for '{self._type}'"}
