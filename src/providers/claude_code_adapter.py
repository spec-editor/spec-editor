"""Claude Code CLI subscription adapter implementing
:class:`~src.providers.subscriptions.SubscriptionAdapter`.

All ``claude-code``-specific subscription logic — ``oauth/usage`` polling,
``CLAUDE_CONFIG_DIR`` / ``.credentials.json`` / ``.claude.json`` login and
identity inspection, static configuration rules, and client construction —
lives here in open-source core (``src/providers/``) rather than inside any
optional plugin.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.providers.account import AccountIsolation
from src.providers.subscriptions import (
    AccountValidation,
    HttpGetFn,
    verify_declared_identity,
)
from src.tracing import implements

logger = get_logger(__name__)

CLAUDE_CODE = "claude-code"

#: Anthropic OAuth usage endpoint polled for ``claude-code`` utilization.
USAGE_ENDPOINT = "https://api.anthropic.com/api/oauth/usage"

#: Files Claude Code leaves in a configuration directory once logged in.
LOGIN_MARKERS: tuple[str, ...] = (".credentials.json", ".claude.json")

_DEFAULT_TIMEOUT_S = 10.0


def has_claude_login(directory: Path) -> bool:
    """Whether a Claude Code configuration directory has ever been logged into.

    Checks only marker file existence — never reads credential content.
    """
    return any((directory / marker).exists() for marker in LOGIN_MARKERS)


def resolve_claude_identity(directory: Path) -> str:
    """The e-mail (or account UUID) recorded in ``.claude.json`` inside ``directory``."""
    try:
        raw = (directory / ".claude.json").read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return ""
    oauth = data.get("oauthAccount") if isinstance(data, dict) else None
    if not isinstance(oauth, dict):
        return ""
    email = str(oauth.get("emailAddress") or "").strip()
    if email:
        return email
    return str(oauth.get("accountUuid") or "").strip()


def config_dir_oauth_token(entry: Any) -> str:
    """The OAuth access token of a ``config_dir``-only ``claude-code`` record, or ``""``."""
    config_dir = entry.credentials.resolve("config_dir")
    if not config_dir:
        return ""
    try:
        login = json.loads(
            (Path(config_dir) / ".credentials.json").read_text(encoding="utf-8")
        )
        return str(login["claudeAiOauth"]["accessToken"] or "").strip()
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _http_get(
    url: str, headers: Mapping[str, str], timeout_s: float
) -> Mapping[str, Any]:
    import httpx

    response = httpx.get(url, headers=dict(headers), timeout=timeout_s)
    response.raise_for_status()
    return response.json()


def fetch_claude_usage(
    entry: Any,
    *,
    secrets: Any = None,
    http_get: HttpGetFn | None = None,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
) -> Mapping[str, Any] | None:
    """Poll Anthropic's ``oauth/usage`` endpoint for one ``claude-code`` record."""
    token = entry.credentials.resolve(
        "token", secrets=secrets
    ) or config_dir_oauth_token(entry)
    if not token:
        return None
    getter = http_get if http_get is not None else _http_get
    try:
        body = getter(USAGE_ENDPOINT, {"Authorization": f"Bearer {token}"}, timeout_s)
    except Exception:  # noqa: BLE001 - any transport failure degrades to None
        logger.warning("usage_poll_unavailable", account_id=entry.account_id)
        return None
    if not isinstance(body, Mapping):
        logger.warning("usage_poll_unreadable", account_id=entry.account_id)
        return None
    return body


@implements("COM-121", "COM-183", "COM-184", "COM-297")
def isolate_claude_account(
    entry: Any,
    *,
    secrets: Any = None,
    claimed: dict[str, str] | None = None,
) -> AccountValidation:
    """Resolve one ``claude-code`` record's ``AccountIsolation``, or report why it is unusable."""
    credentials = entry.credentials
    has_config_dir = bool(credentials.raw("config_dir"))
    has_token = bool(credentials.raw("token"))

    if not has_config_dir and not has_token:
        return AccountValidation(usable=False, reason="no_config_dir", detail="")

    token = credentials.resolve("token", secrets=secrets) if has_token else ""
    if has_token and not token:
        return AccountValidation(
            usable=False, reason="no_login", detail=credentials.reference("token")
        )

    home = credentials.resolve("home", secrets=secrets)

    if not has_config_dir:
        return AccountValidation(
            usable=True,
            isolation=AccountIsolation(
                account_id=entry.account_id,
                config_dir=None,
                home=Path(home) if home else None,
                token=token,
            ),
        )

    reference = credentials.reference("config_dir")
    resolved = credentials.resolve("config_dir", secrets=secrets)
    if not resolved:
        return AccountValidation(
            usable=False, reason="unresolved_config_dir", detail=reference
        )

    directory = Path(resolved)
    key = str(directory.resolve()) if directory.exists() else str(directory)
    if not directory.is_dir():
        return AccountValidation(
            usable=False, reason="missing_config_dir", detail=reference
        )
    if not os.access(directory, os.R_OK | os.X_OK):
        return AccountValidation(
            usable=False, reason="unreadable_config_dir", detail=reference
        )
    if not token and not has_claude_login(directory):
        return AccountValidation(usable=False, reason="no_login", detail=reference)
    if claimed is not None:
        owner = claimed.get(key)
        if owner is not None:
            return AccountValidation(
                usable=False, reason="shared_config_dir", detail=owner
            )

    rejected = verify_declared_identity(
        entry.account_id,
        getattr(entry, "login", ""),
        resolve_claude_identity(directory),
    )
    if rejected is not None:
        return AccountValidation(usable=False, reason=rejected[0], detail=rejected[1])

    if claimed is not None:
        claimed[key] = entry.account_id
    return AccountValidation(
        usable=True,
        isolation=AccountIsolation(
            account_id=entry.account_id,
            config_dir=directory,
            home=Path(home) if home else None,
            token=token,
        ),
    )


class ClaudeCodeSubscriptionAdapter:
    """Subscription adapter backed by the local ``claude`` CLI."""

    provider_key: str = CLAUDE_CODE
    aliases: tuple[str, ...] = ("claude_code", "claudecode")
    display_name: str = "Claude"
    render_mode: str = "cli_flags"
    default_reasoning_model: str = "opus"
    default_chat_model: str = "sonnet"
    login_hint: str = ""
    init_hint: str = (
        "Uses your Claude Code login (run `claude login` if "
        "you haven't) — no API key needed."
    )
    login_notice: str = (
        "Run `claude login` to sign in to Claude Code, then "
        "`spec-editor account setup ALIAS --provider claude-code`."
    )
    logout_notice: str = "Run `claude /logout` inside Claude Code to sign out."
    supports_browser_auth: bool = False
    cli_selectable: bool = False
    uses_account_isolation: bool = True
    tracks_call_replay: bool = False
    supports_coding: bool = True

    def configured_account(self, project_path: str | Path | None) -> str:
        from src.providers.provider_setup import configured_account_record

        if project_path is None:
            return ""
        record = configured_account_record(project_path)
        return str(record.get("account_id") or "") if record else ""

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
        from src.providers.factory import build_claude_code_provider

        root = Path(project_path) if project_path else Path.cwd()
        return build_claude_code_provider(
            root,
            model=model or "sonnet",
            role=role,
            **kwargs,
        )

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
        return None

    def default_pool_record(self, *, model: str | None = None) -> dict[str, Any]:
        record: dict[str, Any] = {"credentials": {"config_dir": "~/.claude"}}
        if model:
            record["model"] = model
        return record

    def validate_pool_config(
        self, entries: Sequence[Any], registry_path: Path
    ) -> list[str]:
        errors: list[str] = []
        owners: dict[str, str] = {}
        for entry in entries:
            config_dir = entry.credentials.raw("config_dir")
            if not config_dir and not entry.credentials.raw("token"):
                errors.append(
                    f"{registry_path}: {CLAUDE_CODE} account {entry.account_id!r} "
                    f"declares neither credentials.config_dir nor "
                    f"credentials.token — it would run as the ambient login "
                    f"rather than as an account of the pool"
                )
                continue
            owner = (
                owners.setdefault(config_dir, entry.account_id) if config_dir else ""
            )
            if owner and owner != entry.account_id:
                errors.append(
                    f"{registry_path}: {CLAUDE_CODE} accounts {owner!r} and "
                    f"{entry.account_id!r} share one credentials.config_dir — one "
                    f"login written twice is one account, not two (COM-121)"
                )
        return errors

    def validate_account(
        self,
        entry: Any,
        *,
        secrets: Any = None,
        claimed: dict[str, str] | None = None,
    ) -> AccountValidation:
        return isolate_claude_account(entry, secrets=secrets, claimed=claimed)

    def connection_status(
        self,
        account_id: str = "",
        *,
        model: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any] | None:
        return None

    def poll_usage(
        self,
        entries: Sequence[Any],
        *,
        secrets: Any = None,
        http_get: HttpGetFn | None = None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
    ) -> dict[str, Mapping[str, Any]]:
        snapshots: dict[str, Mapping[str, Any]] = {}
        for entry in entries:
            body = fetch_claude_usage(
                entry, secrets=secrets, http_get=http_get, timeout_s=timeout_s
            )
            if body is not None:
                snapshots[entry.account_id] = body
        return snapshots

    def normalize_rate_limits(
        self, snapshot: Mapping[str, Any]
    ) -> dict[str, dict[str, Any]]:
        return {}

    def maintain(self) -> None:
        return None

    def list_models(self, account_id: str = "default") -> list[dict[str, str]]:
        return [
            {"id": "opus", "name": "Claude Opus"},
            {"id": "sonnet", "name": "Claude Sonnet"},
            {"id": "haiku", "name": "Claude Haiku"},
        ]

    def probe(
        self,
        account_id: str = "default",
        *,
        model: str | None = None,
        strength: str = "low",
    ) -> dict[str, Any]:
        from src.providers.claude_code_provider import claude_code_available

        available, detail = claude_code_available()
        return {"ok": available, "cli": detail}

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
        from src.providers.provider_setup import setup_account_login

        config_dir = kwargs.get("config_dir") or ""
        record = setup_account_login(
            project_path, login, config_dir, alias, model=model or "opus"
        )
        return {"pool_record": record}

    def status_summary(
        self, project_path: str | Path, account_id: str = "default"
    ) -> dict[str, Any]:
        from src.providers.claude_code_provider import claude_code_available

        available, detail = claude_code_available()
        return {
            "provider": self.provider_key,
            "cli_available": available,
            "cli": detail,
            "active_account": self.configured_account(project_path),
        }
