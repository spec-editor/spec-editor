"""Provider-agnostic registry of subscription-account adapters (open-source core).

Every flat-plan subscription provider (Claude Code, ChatGPT/Codex, Antigravity
CLI, or any third-party adapter) implements :class:`SubscriptionAdapter` inside
``src/providers/`` and registers itself here.

All provider-specific business logic — CLI/API usage polling, credential and
identity validation, connection status, account record setup, rate-limit
normalization, and maintenance — lives inside each provider's own adapter under
``src/providers/`` so:

1. Open-source core supports every subscription provider directly without any
   optional plugin installed.
2. Higher layers (CLI commands, setup wizard, settings menu, provider factory,
   and any optional orchestration plugin's pool/usage-poll/UI layers) talk ONLY
   to this contract and never hardcode a vendor CLI binary, OAuth endpoint,
   credential file path, or quota group name.

Normalized shapes shared across every adapter:

- **Windows** (``poll_usage`` / ``normalize_rate_limits`` / ``connection_status["windows"]``)::

      {
          "five_hour": {"utilization": 0.04, "resets_at": "2026-12-04T13:32:51+00:00"},
          "seven_day": {"utilization": 0.015, "resets_at": "2026-12-11T08:32:51+00:00"},
      }

- **Connection status** (``connection_status``)::

      {
          "connected": True,
          "label": "Example",
          "reason": "",
          "allowance_percent": 4.0,
          "windows": {...},
      }
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from src.tracing import implements

_ADAPTERS: dict[str, SubscriptionAdapter] = {}
_ALIASES: dict[str, str] = {}
_BUILTINS_LOADED = False

HttpGetFn = Callable[[str, Mapping[str, str], float], Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class AccountValidation:
    """Provider-agnostic result of validating one subscription account record."""

    usable: bool
    reason: str = ""
    detail: str = ""
    isolation: Any = None


@implements("COM-1700", note="store a limit window as the used share (percent).")
def normalize_window_share(
    window: Mapping[str, Any], *, remaining: bool = False
) -> dict[str, Any]:
    """Normalize a limit window to ``used_percent`` (0-100) + optional ``resets_at``.

    A provider that reports the share remaining passes ``remaining=True`` and is
    converted here at its adapter (``used = 100 - remaining``). A provider that
    already reports ``used_percent`` is recorded unchanged.
    """
    if remaining:
        used = 100.0 - float(window["remaining_percent"])
    else:
        used = float(window["used_percent"])
    result: dict[str, Any] = {"used_percent": used}
    if window.get("resets_at") is not None:
        result["resets_at"] = window["resets_at"]
    return result


def should_park(
    windows: Mapping[str, Mapping[str, Any]], threshold: float = 97.0
) -> bool:
    """Whether any normalized window's ``used_percent`` has reached ``threshold``."""
    return any(float(w["used_percent"]) >= threshold for w in windows.values())


@implements("COM-297")
def verify_declared_identity(
    account_id: str, declared_login: str, actual_identity: str
) -> tuple[str, str] | None:
    """Compare a record's declared ``login`` against the actual signed-in identity.

    Returns ``None`` when admitted, or ``(reason_code, diagnostic)`` using the
    shared reason codes ``login_undeclared`` / ``identity_unknown`` /
    ``account_mismatch``.
    """
    declared = (declared_login or "").strip()
    actual = (actual_identity or "").strip()
    if not declared and not actual:
        return None
    if not declared:
        return (
            "login_undeclared",
            f"declared=<none> actual={actual} expected: add "
            f"login: {actual} to pool record {account_id!r}, or log "
            f"its config_dir in as the login it is meant for",
        )
    if not actual:
        return (
            "identity_unknown",
            f"declared={declared} actual=<unknown> expected: log the "
            f"config_dir of pool record {account_id!r} in as {declared}",
        )
    if declared.lower() == actual.lower():
        return None
    return (
        "account_mismatch",
        f"declared={declared} actual={actual} expected: login: {actual} "
        f"in pool record {account_id!r}, or log its config_dir in "
        f"as {declared}",
    )


@runtime_checkable
class SubscriptionAdapter(Protocol):
    """Provider-specific account lifecycle, usage polling, and CLI metadata."""

    provider_key: str
    aliases: tuple[str, ...]
    display_name: str

    @property
    def render_mode(self) -> str | None: ...

    default_reasoning_model: str
    default_chat_model: str
    login_hint: str
    init_hint: str
    login_notice: str
    logout_notice: str
    cli_selectable: bool
    uses_account_isolation: bool
    tracks_call_replay: bool
    supports_coding: bool

    def configured_account(self, project_path: str | Path | None) -> str:
        """The ``account_id`` of the first enabled record in ``local.yaml``, or ``""``."""
        ...

    def build_provider(
        self,
        model: str,
        *,
        account_id: str = "",
        effort: str | None = None,
        project_path: str | Path | None = None,
        role: str = "",
        **kwargs: Any,
    ) -> Any:
        """Construct the ``LLMProvider`` client for this subscription."""
        ...

    def build_coding_client(
        self,
        project_path: str | Path,
        *,
        account_id: str,
        workspace_path: str | Path | None = None,
        binary: str | None = None,
        timeout_s: int = 600,
        limits: Any = None,
        tool_policy: dict[str, Any] | None = None,
        on_spawn: Any = None,
        on_exit: Any = None,
        on_item: Any = None,
    ) -> Any:
        """Construct an open-source coding transport client, or ``None`` if unsupported."""
        ...

    def default_pool_record(self, *, model: str | None = None) -> dict[str, Any]:
        """Provider-specific fields for a default single-account record in ``local.yaml``."""
        ...

    def validate_pool_config(
        self, entries: Sequence[Any], registry_path: Path
    ) -> list[str]:
        """Static configuration checks over this provider's pool records.

        Returns human-readable error strings (empty when valid).
        """
        ...

    def validate_account(
        self,
        entry: Any,
        *,
        secrets: Any = None,
        claimed: dict[str, str] | None = None,
    ) -> AccountValidation:
        """Runtime validation (credentials, login state, identity, isolation)."""
        ...

    def connection_status(
        self,
        account_id: str = "",
        *,
        model: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any] | None:
        """Cached connection metadata + optional normalized ``windows``, or ``None``."""
        ...

    def poll_usage(
        self,
        entries: Sequence[Any],
        *,
        secrets: Any = None,
        http_get: HttpGetFn | None = None,
        timeout_s: float = 10.0,
    ) -> dict[str, Mapping[str, Any]]:
        """Poll current utilization windows for ``entries``.

        Returns ``{account_id: {"five_hour": ..., "seven_day": ...}}`` in the
        normalized window shape.
        """
        ...

    def normalize_rate_limits(
        self, snapshot: Mapping[str, Any]
    ) -> dict[str, dict[str, Any]]:
        """Normalize a push-style per-turn rate-limit snapshot into
        ``{"five_hour": {"utilization", "resets_at"}, "seven_day": ...}``."""
        ...

    def maintain(self) -> None:
        """Optional throttled provider housekeeping (best-effort, never raises)."""
        ...

    def list_models(self, account_id: str = "default") -> list[dict[str, str]]:
        """Model slugs currently advertised for this subscription."""
        ...

    def probe(
        self,
        account_id: str = "default",
        *,
        model: str | None = None,
        strength: str = "low",
    ) -> dict[str, Any]:
        """Run one harmless connectivity probe through the LLM gateway."""
        ...

    def setup_account(
        self,
        project_path: str | Path,
        alias: str,
        *,
        login: str = "",
        model: str | None = None,
        enable: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Verify login and write the account record into ``local.yaml``.

        Returns ``{"pool_record": ..., ...extra fields for CLI output}``.
        """
        ...

    def status_summary(
        self, project_path: str | Path, account_id: str = "default"
    ) -> dict[str, Any]:
        """Machine-readable status payload for ``spec-editor account status``."""
        ...


def _register_raw(adapter: SubscriptionAdapter) -> None:
    _ADAPTERS[adapter.provider_key] = adapter
    for alias in getattr(adapter, "aliases", ()):
        _ALIASES[alias] = adapter.provider_key


def _ensure_builtin_adapters() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    from src.providers.antigravity_adapter import AntigravitySubscriptionAdapter
    from src.providers.chatgpt_adapter import ChatGPTSubscriptionAdapter
    from src.providers.claude_code_adapter import ClaudeCodeSubscriptionAdapter

    for cls in (
        ClaudeCodeSubscriptionAdapter,
        ChatGPTSubscriptionAdapter,
        AntigravitySubscriptionAdapter,
    ):
        adapter = cls()
        if adapter.provider_key not in _ADAPTERS:
            _register_raw(adapter)


def register_subscription_adapter(adapter: SubscriptionAdapter) -> None:
    """Register (or replace) the adapter for ``adapter.provider_key``."""
    _ensure_builtin_adapters()
    _register_raw(adapter)


def get_subscription_adapter(provider: str) -> SubscriptionAdapter | None:
    """The registered adapter for ``provider`` (canonical key or alias), or ``None``."""
    _ensure_builtin_adapters()
    canonical = _ALIASES.get(provider, provider)
    return _ADAPTERS.get(canonical)


def is_subscription_provider(provider: str) -> bool:
    """Whether ``provider`` is a flat-plan subscription provider."""
    return get_subscription_adapter(provider) is not None


def subscription_providers() -> tuple[str, ...]:
    """Every canonical registered subscription provider key."""
    _ensure_builtin_adapters()
    return tuple(_ADAPTERS.keys())


def subscription_adapters() -> tuple[SubscriptionAdapter, ...]:
    """Every registered subscription adapter instance."""
    _ensure_builtin_adapters()
    return tuple(_ADAPTERS.values())


def account_cli_providers() -> tuple[str, ...]:
    """Subscription providers selectable via ``spec-editor account --provider``."""
    _ensure_builtin_adapters()
    return tuple(
        key
        for key, adapter in _ADAPTERS.items()
        if getattr(adapter, "cli_selectable", False)
    )
