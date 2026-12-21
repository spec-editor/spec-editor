"""Antigravity CLI (``agy``) subscription adapter implementing
:class:`~src.providers.subscriptions.SubscriptionAdapter`.

This module — together with :mod:`src.providers.antigravity_cli_provider` — is
the **only** layer that knows about ``agy``, its quota group names, its
conversation cleanup, or how ``gemini-subscription`` accounts are verified and
registered. Higher layers (the Cycle plugin's pool/usage_poll/MCP tools, CLI
commands, menus, and UI) interact only through
:mod:`src.providers.subscriptions`.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.agents.constants import GEMINI_SUBSCRIPTION
from src.config import get_logger
from src.providers.errors import ProviderError, ProviderErrorCode
from src.providers.subscriptions import AccountValidation, HttpGetFn
from src.tracing import implements

logger = get_logger(__name__)

#: ``disabled_until`` written on a Gemini account added while another one is
#: already enabled: one Google login is in rotation by default while keeping
#: multi-account support intact in code.
PARKED_UNTIL = "2999-01-01T00:00:00+00:00"

_STATUS_TTL_S = 300.0
_TRANSIENT_TTL_S = 30.0
_CLEANUP_INTERVAL = timedelta(hours=6)

_SIGN_IN_HINT = (
    "The Gemini subscription runs through the Antigravity CLI on your own Google "
    "login; Spec Editor never handles its tokens. Run `agy` once and sign in, "
    "then `spec-editor account setup ALIAS --provider gemini-subscription`."
)


def _llm_model_records(data: dict[str, Any]) -> list[dict[str, Any]]:
    llm = data.get("llm") if isinstance(data, dict) else None
    models = llm.get("models") if isinstance(llm, dict) else None
    if isinstance(models, dict):
        return [
            {"account_id": k, **v} for k, v in models.items() if isinstance(v, dict)
        ]
    return (
        [m for m in models if isinstance(m, dict)] if isinstance(models, list) else []
    )


def _record_enabled(record: dict[str, Any]) -> bool:
    until = record.get("disabled_until")
    if not until:
        return True
    try:
        moment = datetime.fromisoformat(str(until))
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment <= datetime.now(UTC)


def _normalize_agy_windows(
    groups: Sequence[Mapping[str, Any]], *, model: str = ""
) -> dict[str, dict[str, Any]]:
    """Map ``agy usage --json`` quota groups onto the provider-agnostic
    ``{"five_hour": {"utilization", "resets_at"}, "seven_day": ...}`` shape.

    Gemini models consume the ``Gemini Models`` group; Claude/GPT models served
    inside Antigravity consume the ``Claude and GPT models`` group.
    """
    want_third_party = str(model or "").lower().startswith(("claude", "gpt"))
    chosen: Mapping[str, Any] | None = None
    for group in groups:
        name = str(group.get("name") or "").lower()
        if want_third_party and ("claude" in name or "gpt" in name):
            chosen = group
            break
        if not want_third_party and "gemini" in name:
            chosen = group
            break
    if chosen is None:
        return {}
    raw_windows = chosen.get("windows")
    if not isinstance(raw_windows, Mapping):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for target, keys in (
        ("five_hour", ("5h", "five_hour")),
        ("seven_day", ("weekly", "seven_day")),
    ):
        bucket = next((raw_windows.get(k) for k in keys if raw_windows.get(k)), None)
        if not isinstance(bucket, Mapping):
            continue
        used = bucket.get("used_percent")
        resets_at = bucket.get("resets_at")
        if used is None or not resets_at:
            continue
        try:
            out[target] = {
                "utilization": float(used) / 100.0,
                "resets_at": str(resets_at),
            }
        except (TypeError, ValueError):
            continue
    return out


class AntigravitySubscriptionAdapter:
    """Subscription adapter backed by the unmodified local ``agy`` binary."""

    provider_key: str = GEMINI_SUBSCRIPTION
    aliases: tuple[str, ...] = ()
    display_name: str = "Gemini"
    render_mode: str = "agy_workspace"
    default_reasoning_model: str = "gemini-4-neon"
    default_chat_model: str = "gemini-4-neon"
    login_hint: str = (
        "run `agy` and sign in, then "
        "spec-editor account setup ALIAS --provider gemini-subscription"
    )
    init_hint: str = (
        "Uses your Google Gemini subscription through the Antigravity CLI: "
        "run `agy` once and sign in with your Google account, then "
        "`spec-editor account setup ALIAS --provider gemini-subscription`. "
        "No API key needed."
    )
    login_notice: str = _SIGN_IN_HINT
    logout_notice: str = (
        "The Gemini subscription is signed in through the Antigravity CLI. "
        "Run `agy` and use `/logout` to disconnect it."
    )
    supports_browser_auth: bool = False
    cli_selectable: bool = True
    uses_account_isolation: bool = False
    tracks_call_replay: bool = True
    supports_coding: bool = True

    def __init__(self) -> None:
        self._status_cache: tuple[float, tuple[Any, Any], dict[str, Any]] | None = None
        self._status_lock = threading.Lock()
        self._status_refreshing = False
        self._last_cleanup_at: datetime | None = None

    def clear_status_cache(self) -> None:
        """Drop the cached connection/quota snapshot (for tests/reloads)."""
        with self._status_lock:
            self._status_cache = None

    # ── raw CLI access (kept strictly inside the provider layer) ──

    def cli_status(self) -> tuple[bool, str]:
        from src.providers.antigravity_cli_provider import agy_available

        return agy_available()

    def fetch_usage(self) -> dict[str, Any]:
        from src.providers.antigravity_cli_provider import usage_report_sync

        return usage_report_sync(timeout_s=120)

    def run_cli_login(self, *, no_browser: bool = False) -> int:
        """Delegate interactive Google OAuth sign-in to ``agy login``."""
        import os
        import shutil
        import subprocess

        binary = shutil.which("agy")
        if not binary:
            raise FileNotFoundError("agy CLI not found on PATH")
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "ANTIGRAVITY_LS_ADDRESS",
                "ANTIGRAVITY_CSRF_TOKEN",
                "ANTIGRAVITY_AGENT",
            )
        }
        argv = [binary, "login"]
        if no_browser:
            argv.append("--no-browser")
        done = subprocess.run(argv, env=env, check=False)
        return int(done.returncode)

    def run_cli_logout(self) -> int:
        """Delegate credential sign-out to ``agy logout``."""
        import os
        import shutil
        import subprocess

        binary = shutil.which("agy")
        if not binary:
            raise FileNotFoundError("agy CLI not found on PATH")
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "ANTIGRAVITY_LS_ADDRESS",
                "ANTIGRAVITY_CSRF_TOKEN",
                "ANTIGRAVITY_AGENT",
            )
        }
        done = subprocess.run([binary, "logout"], env=env, check=False)
        return int(done.returncode)

    def clean_conversations(
        self, *, older_than: str = "24h", keep_recent: int = 20
    ) -> bool:
        from src.providers.antigravity_cli_provider import clean_agy_conversations

        return clean_agy_conversations(older_than=older_than, keep_recent=keep_recent)

    # ── local.yaml account records ──

    def account_records(self, project_path: str | Path | None) -> list[dict[str, Any]]:
        from src.config.layered_settings import read_project_settings

        try:
            data = read_project_settings(project_path or Path.cwd())
        except Exception:  # noqa: BLE001 - unreadable local.yaml means no records
            return []
        return [
            r
            for r in _llm_model_records(data)
            if r.get("provider") == self.provider_key
        ]

    def configured_account(self, project_path: str | Path | None) -> str:
        for record in self.account_records(project_path):
            if _record_enabled(record):
                return str(record.get("account_id") or record.get("login") or "")
        return ""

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
        from src.providers.clients import build_gemini_subscription_provider

        return build_gemini_subscription_provider(
            model,
            account_id=account_id,
            effort=effort or "",
            project_path=project_path,
            role=role,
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
        from src.providers.antigravity_coding_client import AntigravityCodingClient

        return AntigravityCodingClient(
            project_path,
            account_id=account_id,
            binary=binary,
            workspace_path=workspace_path,
            timeout_s=timeout_s,
            limits=limits,
            tool_policy=tool_policy,
            on_spawn=on_spawn,
            on_exit=on_exit,
            on_item=on_item,
        )

    def default_pool_record(self, *, model: str | None = None) -> dict[str, Any]:
        return {"model": model} if model else {}

    def validate_pool_config(
        self, entries: Sequence[Any], registry_path: Path
    ) -> list[str]:
        return []

    def write_pool_record(
        self,
        project_path: str | Path,
        alias: str,
        *,
        login: str = "",
        model: str | None = None,
        enable: bool = False,
    ) -> dict[str, Any]:
        from src.config.layered_settings import (
            read_project_settings,
            write_project_settings,
        )

        alias = alias.strip()
        if not alias:
            raise ValueError("an account alias is required")
        data = read_project_settings(project_path)
        models = _llm_model_records(data)
        others = [m for m in models if m.get("account_id") != alias]
        record: dict[str, Any] = {
            "account_id": alias,
            "provider": self.provider_key,
            "model": model or self.default_reasoning_model,
        }
        if login.strip():
            record["login"] = login.strip()
        another_enabled = any(
            m.get("provider") == self.provider_key and _record_enabled(m)
            for m in others
        )
        if another_enabled and not enable:
            record["disabled_until"] = PARKED_UNTIL
        data.setdefault("llm", {})["models"] = others + [record]
        local = Path(project_path) / "local.yaml"
        if local.is_file() and "#" in local.read_text(encoding="utf-8"):
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(local, local.with_name(f"local.yaml.bak-gemini-{stamp}"))
        write_project_settings(project_path, data)
        return record

    # ── SubscriptionAdapter protocol methods ──

    def _compute_raw_status(self) -> dict[str, Any]:
        available, detail = self.cli_status()
        if not available:
            return {
                "connected": False,
                "cli_available": False,
                "cli": detail,
                "reason": (
                    f"Install Antigravity CLI (`agy`) and run `agy` to sign in ({detail})."
                ),
                "allowance_percent": None,
                "groups": [],
            }

        try:
            groups = self.fetch_usage()["groups"]
        except ProviderError as err:
            if err.code is ProviderErrorCode.AUTH:
                return {
                    "connected": False,
                    "cli_available": True,
                    "cli": detail,
                    "reason": "Run `agy` and sign in with your Google account",
                    "allowance_percent": None,
                    "groups": [],
                }
            return {
                "connected": True,
                "cli_available": True,
                "cli": detail,
                "reason": "",
                "allowance_percent": None,
                "groups": [],
                "_transient": True,
            }
        except Exception:  # noqa: BLE001 - transient failure never blocks the pool
            return {
                "connected": True,
                "cli_available": True,
                "cli": detail,
                "reason": "",
                "allowance_percent": None,
                "groups": [],
                "_transient": True,
            }

        return self._status_from_groups(detail, groups)

    @staticmethod
    def _status_from_groups(
        detail: str, groups: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any]:
        used: list[float] = []
        for group in groups:
            if "gemini" in str(group.get("name", "")).lower():
                used.extend(
                    float(w["used_percent"])
                    for w in (group.get("windows") or {}).values()
                    if "used_percent" in w
                )
        return {
            "connected": True,
            "cli_available": True,
            "cli": detail,
            "reason": "",
            "allowance_percent": max(used) if used else None,
            "groups": list(groups),
        }

    def _refresh_status_in_background(self, probes: tuple[Any, Any]) -> None:
        try:
            status = self._compute_raw_status()
            with self._status_lock:
                if (self.cli_status, self.fetch_usage) == probes:
                    self._status_cache = (time.monotonic(), probes, status)
        finally:
            with self._status_lock:
                self._status_refreshing = False

    @implements("REQ-099", "REQ-409", silent=True)
    def _raw_status(
        self, *, force_refresh: bool = False, ttl_s: float = _STATUS_TTL_S
    ) -> dict[str, Any]:
        now = time.monotonic()
        probes = (self.cli_status, self.fetch_usage)
        with self._status_lock:
            entry = self._status_cache
            if entry is not None and entry[1] != probes:
                entry = None
                self._status_cache = None
            if not force_refresh and entry is not None:
                cached_at, _, cached = entry
                effective_ttl = _TRANSIENT_TTL_S if cached.get("_transient") else ttl_s
                if now - cached_at < effective_ttl:
                    return dict(cached)
                if not self._status_refreshing:
                    self._status_refreshing = True
                    threading.Thread(
                        target=self._refresh_status_in_background,
                        args=(probes,),
                        name="agy-status-refresh",
                        daemon=True,
                    ).start()
                return dict(cached)

        status = self._compute_raw_status()
        with self._status_lock:
            self._status_cache = (time.monotonic(), probes, status)
        return dict(status)

    def connection_status(
        self,
        account_id: str = "",
        *,
        model: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        raw = self._raw_status(force_refresh=force_refresh)
        groups = raw.get("groups") or []
        windows = (
            _normalize_agy_windows(groups, model=model)
            if raw.get("connected") and groups
            else {}
        )
        return {
            "connected": bool(raw.get("connected")),
            "label": self.display_name,
            "cli_available": bool(raw.get("cli_available")),
            "cli": str(raw.get("cli") or ""),
            "reason": str(raw.get("reason") or ""),
            "allowance_percent": raw.get("allowance_percent"),
            "windows": windows,
        }

    def validate_account(
        self,
        entry: Any,
        *,
        secrets: Any = None,
        claimed: dict[str, str] | None = None,
    ) -> AccountValidation:
        status = self.connection_status(
            getattr(entry, "account_id", ""),
            model=getattr(entry, "model", ""),
        )
        if not status["connected"]:
            return AccountValidation(
                usable=False,
                reason="no_login",
                detail=status["reason"]
                or "Run `agy` and sign in with your Google account",
            )
        return AccountValidation(usable=True)

    def poll_usage(
        self,
        entries: Sequence[Any],
        *,
        secrets: Any = None,
        http_get: HttpGetFn | None = None,
        timeout_s: float = 10.0,
    ) -> dict[str, Mapping[str, Any]]:
        """Poll ``agy usage --json`` once for all entries and return normalized
        ``five_hour`` / ``seven_day`` window dicts keyed by ``account_id``."""
        if not entries:
            return {}
        try:
            report = self.fetch_usage()
        except Exception:  # noqa: BLE001 - unavailable polling never stops the pipeline
            logger.warning(
                "subscription_usage_poll_unavailable", provider=self.provider_key
            )
            return {}
        groups = report.get("groups") if isinstance(report, Mapping) else None
        if not isinstance(groups, Sequence) or isinstance(groups, (str, bytes)):
            logger.warning(
                "subscription_usage_poll_unreadable", provider=self.provider_key
            )
            return {}
        with self._status_lock:
            detail = self._status_cache[2].get("cli", "") if self._status_cache else ""
            self._status_cache = (
                time.monotonic(),
                (self.cli_status, self.fetch_usage),
                self._status_from_groups(str(detail), groups),
            )
        snapshots: dict[str, Mapping[str, Any]] = {}
        for entry in entries:
            account_id = getattr(entry, "account_id", "")
            model = getattr(entry, "model", "")
            windows = _normalize_agy_windows(groups, model=model)
            if account_id and windows:
                snapshots[account_id] = windows
        return snapshots

    def normalize_rate_limits(
        self, snapshot: Mapping[str, Any]
    ) -> dict[str, dict[str, Any]]:
        return {}

    def maintain(
        self,
        *,
        now: datetime | None = None,
        interval: timedelta = _CLEANUP_INTERVAL,
    ) -> None:
        """Prune old ``agy`` conversations at most once per ``interval``."""
        moment = now.astimezone(UTC) if now is not None else datetime.now(UTC)
        if (
            self._last_cleanup_at is not None
            and moment - self._last_cleanup_at < interval
        ):
            return
        self._last_cleanup_at = moment
        try:
            self.clean_conversations()
        except Exception:  # noqa: BLE001 - best-effort maintenance
            logger.warning(
                "subscription_maintenance_failed", provider=self.provider_key
            )

    def _format_error(self, exc: Exception) -> RuntimeError:
        if isinstance(exc, ProviderError) and exc.code is ProviderErrorCode.AUTH:
            return RuntimeError(f"Not signed in to Antigravity. {_SIGN_IN_HINT}")
        return RuntimeError(str(exc))

    def list_models(self, account_id: str = "default") -> list[dict[str, str]]:
        from src.providers.antigravity_cli_provider import list_agy_models

        try:
            return list_agy_models()
        except Exception as exc:  # noqa: BLE001
            raise self._format_error(exc) from None

    def probe(
        self,
        account_id: str = "default",
        *,
        model: str | None = None,
        strength: str = "low",
    ) -> dict[str, Any]:
        from src.llm.gateway import LlmGateway
        from src.providers.base import Message, MessageRole
        from src.providers.clients import build_gemini_subscription_provider

        selected = model or self.default_reasoning_model

        async def run() -> dict[str, Any]:
            with tempfile.TemporaryDirectory(
                prefix="spec-editor-subscription-probe-"
            ) as directory:
                proj = Path(directory)
                (proj / "project.yaml").write_text(
                    "key: subscription-probe\nid: subscription-probe\nname: Subscription probe\n",
                    encoding="utf-8",
                )
                provider = build_gemini_subscription_provider(selected, effort=strength)
                with LlmGateway(project_path=proj).run(
                    "subscription-probe", provider=provider
                ) as gateway_run:
                    answer = await gateway_run.complete(
                        [
                            Message(
                                role=MessageRole.USER,
                                content="Reply with exactly: subscription-ok",
                            )
                        ]
                    )
            if (answer.content or "").strip() != "subscription-ok":
                raise RuntimeError(
                    "The Gemini subscription did not complete the probe."
                )
            return {
                "ok": True,
                "model": selected,
                "effort": strength,
                "tokens": answer.usage.total_tokens,
            }

        try:
            return asyncio.run(run())
        except Exception as exc:  # noqa: BLE001
            raise self._format_error(exc) from None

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
        available, detail = self.cli_status()
        if not available:
            raise RuntimeError(f"Antigravity CLI not found: {detail}. {_SIGN_IN_HINT}")
        try:
            usage = self.fetch_usage()
        except Exception as exc:  # noqa: BLE001
            raise self._format_error(exc) from None
        record = self.write_pool_record(
            project_path,
            alias,
            login=login,
            model=model,
            enable=enable,
        )
        result: dict[str, Any] = {
            "pool_record": record,
            "cli": detail,
            "quota": usage["groups"],
        }
        if record.get("disabled_until"):
            result["parked"] = True
            result["parked_note"] = (
                "Another gemini-subscription account is already enabled; this "
                "record was written with disabled_until set. Remove "
                "disabled_until in local.yaml (or pass --enable) to activate it."
            )
        return result

    def status_summary(
        self, project_path: str | Path, account_id: str = "default"
    ) -> dict[str, Any]:
        available, version = self.cli_status()
        result: dict[str, Any] = {
            "provider": self.provider_key,
            "cli": version,
            "cli_available": available,
        }
        if available:
            try:
                result.update(connected=True, quota=self.fetch_usage()["groups"])
            except Exception as exc:  # noqa: BLE001 - reported, not raised
                result.update(connected=False, reason=str(self._format_error(exc)))
        result["active_account"] = self.configured_account(project_path)
        result["accounts"] = [
            {
                "account_id": r.get("account_id"),
                "model": r.get("model"),
                "disabled_until": r.get("disabled_until"),
            }
            for r in self.account_records(project_path)
        ]
        return result
