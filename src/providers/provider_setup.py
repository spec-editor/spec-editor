"""Common provider/account setup, MCP probe and tool-role exclusion.

Every provider adapter renders the MCP access built by
:func:`~src.providers.mcp_access.build_mcp_access` in the way it declares in
:data:`RENDER_MODES`; an adapter with no mode is tool-less. The role's tool set
is always derived from that access by :func:`resolve_role_tool_set`.



"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from src.config.layered_settings import accounts_path, load_accounts
from src.providers.mcp_access import McpAccess, McpAccessError, build_mcp_access
from src.tracing import implements, implements_module

implements_module("COM-1695", "ENT-007")


#: How each provider adapter renders the MCP access; ``None`` = tool-less.
RENDER_MODES: dict[str, str | None] = {
    "claude-code": "cli_flags",
    "codex": "mcp_servers",
    "chatgpt-subscription": "remote_mcp",
    "litellm": "tool_loop",
    "ollama": None,
}

#: Roles that cannot run without tools.
TOOL_ROLES: tuple[str, ...] = ("coding", "analyst", "judge")

PROBE_TOOL = "get_methodology"


@implements("ENT-007")
def resolve_role_tool_set(access: McpAccess) -> tuple[str, ...]:
    """The role's tool names: the MCP allowlist built by ``build_mcp_access``."""
    if not access.available:
        return ()
    return tuple(access.allowed_tools)


@implements("COM-2729")
def probe_account_mcp(
    project_path: str | Path | None,
    role: str = "coding",
    *,
    access: McpAccess | None = None,
    call: Callable[[McpAccess, str], Any] | None = None,
    config_dir: str | Path | None = None,
) -> dict[str, str]:
    """One read-only ``get_methodology`` call with the role allowlist.

    Returns ``{"status": "passed"|"failed", "reason": ...}``.
    """
    try:
        access = access or build_mcp_access(project_path, role=role)
    except McpAccessError as exc:
        return {"status": "failed", "reason": str(exc)}
    if not access.available:
        return {"status": "failed", "reason": access.warning or "mcp unavailable"}
    if PROBE_TOOL not in resolve_role_tool_set(access):
        return {"status": "failed", "reason": f"{PROBE_TOOL} not in role allowlist"}
    try:
        if call is not None:
            call(access, PROBE_TOOL)
        else:
            _call_tool(access, PROBE_TOOL, config_dir=config_dir)
    except Exception as exc:  # noqa: BLE001 - the reason is stored on the account
        return {"status": "failed", "reason": str(exc) or type(exc).__name__}
    return {"status": "passed", "reason": ""}


@implements("COM-2729")
def _call_tool(
    access: McpAccess,
    tool: str,
    *,
    config_dir: str | Path | None = None,
) -> None:
    from src.providers.role_tools import McpRoleSession

    async def run() -> None:
        async with McpRoleSession(
            Path.cwd(), "probe", access, config_dir=config_dir
        ) as session:
            await session.rpc("tools/call", {"name": tool, "arguments": {}})

    asyncio.run(run())


@implements("COM-2729")
def setup_provider_account(
    alias: str,
    provider: str,
    project_path: str | Path | None = None,
    *,
    home: Path | None = None,
    probe: Callable[..., dict[str, str]] | None = None,
    config_dir: str | Path | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """Register a provider account with its MCP connection, then probe it.

    The record carries the adapter's ``render_mode`` (``None`` = tool-less)
    and the probe result; it is stored in the accounts file.
    """
    from src.providers.subscriptions import get_subscription_adapter

    if provider in RENDER_MODES:
        mode = RENDER_MODES[provider]
    elif (adapter := get_subscription_adapter(provider)) is not None:
        mode = adapter.render_mode
    else:
        raise ValueError(f"unknown provider {provider!r}")
    record = {**fields, "provider": provider, "render_mode": mode}
    if mode is None:
        record["mcp_probe"] = {"status": "failed", "reason": "provider is tool-less"}
    elif probe is not None:
        record["mcp_probe"] = (
            probe(project_path, config_dir=config_dir)
            if config_dir is not None
            else probe(project_path)
        )
    else:
        record["mcp_probe"] = probe_account_mcp(project_path, config_dir=config_dir)
    path = accounts_path(home)
    raw = yaml.safe_load(path.read_text()) if path.exists() else {}
    raw = raw or {}
    accounts = raw.get("accounts", raw)
    accounts[alias] = record
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"accounts": accounts}))
    return record


@implements("COM-2729")
def setup_account_login(
    project_path: str | Path,
    login: str,
    config_dir: str | Path,
    alias: str | None = None,
    model: str = "opus",
) -> dict[str, Any]:
    """Write a ``claude-code`` pool record into ``llm.models`` of ``local.yaml``.

    The record carries ``credentials.config_dir`` and the declared ``login``,
    so the model pool accepts it without a hand edit (``login_undeclared``).
    A record with the same ``account_id`` is replaced, the others are kept.

    """
    from src.config.layered_settings import (
        read_project_settings,
        write_project_settings,
    )

    login = login.strip()
    if not login:
        raise ValueError("login is required")
    if not str(config_dir).strip():
        raise ValueError("config_dir is required")
    record: dict[str, Any] = {
        "account_id": alias or login,
        "login": login,
        "provider": "claude-code",
        "model": model,
        "credentials": {"config_dir": str(Path(config_dir).expanduser().resolve())},
    }
    data = read_project_settings(project_path)
    llm = data.setdefault("llm", {})
    models = llm.get("models")
    if not isinstance(models, list):
        models = (
            []
            if models is None
            else [
                {"account_id": k, **v} for k, v in models.items() if isinstance(v, dict)
            ]
        )
    llm["models"] = [
        m for m in models if m.get("account_id") != record["account_id"]
    ] + [record]
    write_project_settings(project_path, data)
    return record


@implements("COM-2730")
def configured_account_record(project_path: str | Path) -> dict[str, Any] | None:
    """The first ``llm.models`` record of the shape :func:`setup_account_login`
    writes (``claude-code`` with ``credentials.config_dir``), else ``None``.

    """
    from src.config.layered_settings import read_project_settings

    llm = read_project_settings(project_path).get("llm")
    models = llm.get("models") if isinstance(llm, dict) else None
    if isinstance(models, dict):
        models = [
            {"account_id": k, **v} for k, v in models.items() if isinstance(v, dict)
        ]
    for record in models if isinstance(models, list) else ():
        if not isinstance(record, dict) or record.get("provider") != "claude-code":
            continue
        credentials = record.get("credentials")
        if isinstance(credentials, dict) and credentials.get("config_dir"):
            return record
    return None


def recheck_account(
    alias: str,
    project_path: str | Path | None = None,
    *,
    home: Path | None = None,
    probe: Callable[..., dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Health check after a restart or token renewal: re-probe and store."""
    record = dict(load_accounts(home)[alias])
    return setup_provider_account(
        alias,
        record.pop("provider"),
        project_path,
        home=home,
        probe=probe,
        **{k: v for k, v in record.items() if k not in ("render_mode", "mcp_probe")},
    )


def exclusion_reason(record: dict[str, Any]) -> str | None:
    """Why the account is kept out of tool roles, or ``None``."""
    from src.providers.subscriptions import get_subscription_adapter

    provider = str(record.get("provider") or "")
    known = provider in RENDER_MODES or get_subscription_adapter(provider) is not None
    if known and record.get("render_mode") is None:
        return "provider is tool-less"
    probe = record.get("mcp_probe") or {}
    if probe.get("status") == "failed":
        return f"last MCP probe failed: {probe.get('reason', '')}"
    return None


def exclude_tool_roles(accounts: dict[str, dict[str, Any]]) -> dict[str, str]:
    """``alias -> reason`` for accounts excluded from the tool roles.

    An account leaves the map as soon as its stored probe passes.
    """
    return {a: r for a, rec in accounts.items() if (r := exclusion_reason(rec))}
