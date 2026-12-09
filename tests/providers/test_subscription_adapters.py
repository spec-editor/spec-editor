"""Open-source core tests for the unified SubscriptionAdapter layer.

Verifies that all built-in subscription providers (claude-code,
chatgpt-subscription, gemini-subscription) live in open-source ``src/providers/``
and work standalone without importing any optional plugin.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from src.agents.constants import CHATGPT_SUBSCRIPTION, GEMINI_SUBSCRIPTION
from src.providers.chatgpt_auth import PLAN_SCOPE, ChatGPTAccounts
from src.providers.subscriptions import (
    AccountValidation,
    SubscriptionAdapter,
    account_cli_providers,
    get_subscription_adapter,
    is_subscription_provider,
    normalize_window_share,
    should_park,
    subscription_providers,
    verify_declared_identity,
)


@dataclass
class _FakeCredentials:
    values: dict[str, str] = field(default_factory=dict)

    def raw(self, key: str) -> str:
        return self.values.get(key, "")

    def resolve(self, key: str, *, secrets: Any = None) -> str:
        return self.values.get(key, "")

    def reference(self, key: str) -> str:
        return "***" if self.values.get(key) else ""


@dataclass
class _FakeEntry:
    account_id: str
    provider: str
    model: str = "m"
    login: str = ""
    credentials: _FakeCredentials = field(default_factory=_FakeCredentials)


def test_builtin_subscription_adapters_register_in_core() -> None:
    providers = subscription_providers()
    assert {"claude-code", CHATGPT_SUBSCRIPTION, GEMINI_SUBSCRIPTION} <= set(providers)
    for key in ("claude-code", CHATGPT_SUBSCRIPTION, GEMINI_SUBSCRIPTION):
        adapter = get_subscription_adapter(key)
        assert adapter is not None
        assert isinstance(adapter, SubscriptionAdapter)
        assert is_subscription_provider(key)

    # Aliases resolve to the canonical Claude Code adapter without polluting keys.
    assert get_subscription_adapter("claude_code") is get_subscription_adapter(
        "claude-code"
    )
    assert get_subscription_adapter("claudecode") is get_subscription_adapter(
        "claude-code"
    )
    assert "claude_code" not in providers
    assert set(account_cli_providers()) >= {CHATGPT_SUBSCRIPTION, GEMINI_SUBSCRIPTION}


def test_claude_adapter_polls_usage_and_validates_isolation_in_core(
    tmp_path: Path,
) -> None:
    adapter = get_subscription_adapter("claude-code")
    assert adapter is not None

    cfg = tmp_path / "claude-a"
    cfg.mkdir()
    (cfg / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "tok-a"}})
    )
    (cfg / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "alice@example.test"}})
    )

    entry = _FakeEntry(
        account_id="c1",
        provider="claude-code",
        login="alice@example.test",
        credentials=_FakeCredentials({"config_dir": str(cfg)}),
    )
    claimed: dict[str, str] = {}
    outcome = adapter.validate_account(entry, claimed=claimed)
    assert isinstance(outcome, AccountValidation)
    assert outcome.usable is True
    assert outcome.isolation is not None
    assert outcome.isolation.config_dir == cfg

    # Duplicate config_dir is rejected as shared_config_dir.
    dup = _FakeEntry(
        account_id="c2",
        provider="claude-code",
        login="alice@example.test",
        credentials=_FakeCredentials({"config_dir": str(cfg)}),
    )
    dup_outcome = adapter.validate_account(dup, claimed=claimed)
    assert dup_outcome.usable is False
    assert dup_outcome.reason == "shared_config_dir"

    # Usage polling works directly through the open-source adapter.
    seen: list[str] = []

    def fake_get(url: str, headers: Any, timeout: float) -> dict[str, Any]:
        seen.append(headers["Authorization"])
        return {
            "five_hour": {"utilization": 0.42, "resets_at": "2026-12-04T15:00:00Z"},
            "seven_day": {"utilization": 0.10, "resets_at": "2026-12-10T00:00:00Z"},
        }

    snapshots = adapter.poll_usage([entry], http_get=fake_get)
    assert seen == ["Bearer tok-a"]
    assert snapshots["c1"]["five_hour"]["utilization"] == 0.42

    # Static pool config check catches missing credentials and duplicate config_dir.
    bad = _FakeEntry(account_id="bad", provider="claude-code")
    errors = adapter.validate_pool_config([bad], tmp_path / "local.yaml")
    assert (
        errors and "neither credentials.config_dir nor credentials.token" in errors[0]
    )


def test_chatgpt_adapter_validates_connection_and_normalizes_rate_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPEC_EDITOR_CHATGPT_AUTH_DIR", str(tmp_path / "auth"))
    adapter = get_subscription_adapter(CHATGPT_SUBSCRIPTION)
    assert adapter is not None

    entry = _FakeEntry(
        account_id="gpt-main",
        provider=CHATGPT_SUBSCRIPTION,
        login="u@example.test",
    )
    assert adapter.validate_account(entry).usable is False

    ChatGPTAccounts().write(
        "gpt-main",
        {
            "email": "u@example.test",
            "access_token": "tok",
            "scopes": [PLAN_SCOPE],
            "expires_at": time.time() + 3600,
        },
    )
    assert adapter.validate_account(entry).usable is True
    status = adapter.connection_status("gpt-main")
    assert status is not None
    assert status["connected"] is True
    assert status["label"] == "ChatGPT"

    wrong_login = _FakeEntry(
        account_id="gpt-main",
        provider=CHATGPT_SUBSCRIPTION,
        login="other@example.test",
    )
    mismatch = adapter.validate_account(wrong_login)
    assert mismatch.usable is False
    assert mismatch.reason == "account_mismatch"

    normalized = adapter.normalize_rate_limits(
        {
            "primary": {
                "used_percent": 98.0,
                "window_minutes": 300,
                "resets_at": 1796389200,
            },
            "secondary": {
                "used_percent": 15.0,
                "window_minutes": 10080,
                "resets_at": 1796900000,
            },
        }
    )
    assert normalized["five_hour"]["utilization"] == pytest.approx(0.98)
    assert normalized["seven_day"]["utilization"] == pytest.approx(0.15)


def test_shared_window_and_identity_helpers_in_subscriptions_module() -> None:
    w = normalize_window_share({"remaining_percent": 2.5}, remaining=True)
    assert w == {"used_percent": 97.5}
    assert should_park({"5h": w}) is True
    assert verify_declared_identity("a", "me@x.test", "me@x.test") is None
    assert (
        verify_declared_identity("a", "me@x.test", "other@x.test")[0]
        == "account_mismatch"
    )
