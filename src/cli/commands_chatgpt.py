"""The ``account`` group: subscription accounts, their connection and shares; no credentials on stdout."""

import contextlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import click
import httpx

from src.cli.options import (
    dry_run_option,
    installation_path_option,
    json_output_option,
    yes_option,
)
from src.providers.chatgpt_auth import ChatGPTAuthError, login, logout
from src.providers.subscriptions import account_cli_providers, get_subscription_adapter
from src.tracing import implements, implements_module

implements_module("COM-2271", "COM-600")


@click.group("account")
def account_group() -> None:
    """Accounts: connect a subscription, set up an account, check status and quota."""


#: ``--provider`` of the account commands that speak to one subscription.
_SUBSCRIPTIONS = click.Choice(list(account_cli_providers()))


def _record_enabled(record: dict) -> bool:
    raw = str(record.get("disabled_until") or "").strip()
    if not raw:
        return True
    try:
        until = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return until <= datetime.now(UTC)
    except ValueError:
        return True


def _resolve_provider_and_account(
    project_path: str | Path | None,
    provider: str | None,
    account: str | None,
) -> tuple[str, str]:
    """Resolve ``--provider`` and ``--account`` from project settings when omitted."""
    valid_providers = list(account_cli_providers())
    data: dict = {}
    if project_path is not None:
        with contextlib.suppress(Exception):
            from src.config.layered_settings import read_project_settings

            data = read_project_settings(Path(project_path))
    raw_llm = data.get("llm") if isinstance(data, dict) else None
    llm = raw_llm if isinstance(raw_llm, dict) else {}
    raw_models = llm.get("models")
    raw_models_list = raw_models if isinstance(raw_models, list) else []
    models = sorted(
        (m for m in raw_models_list if isinstance(m, dict)),
        key=lambda m: (
            int(m.get("priority", 100) or 100),
            str(m.get("account_id") or ""),
        ),
    )

    resolved_provider = provider
    if not resolved_provider:
        cfg_provider = str(llm.get("provider") or "").strip()
        if cfg_provider in valid_providers:
            resolved_provider = cfg_provider
        else:
            for record in models:
                rec_prov = str(record.get("provider") or "").strip()
                if rec_prov in valid_providers and _record_enabled(record):
                    resolved_provider = rec_prov
                    break
        if not resolved_provider:
            for record in models:
                rec_prov = str(record.get("provider") or "").strip()
                if rec_prov in valid_providers:
                    resolved_provider = rec_prov
                    break
        if not resolved_provider:
            resolved_provider = (
                valid_providers[0] if valid_providers else "chatgpt-subscription"
            )

    resolved_account = account
    if not resolved_account:
        matching = [
            record
            for record in models
            if str(record.get("provider") or "").strip() == resolved_provider
            and str(record.get("account_id") or "").strip()
        ]
        for record in matching:
            if _record_enabled(record):
                resolved_account = str(record["account_id"]).strip()
                break
        if not resolved_account and matching:
            resolved_account = str(matching[0]["account_id"]).strip()
        if not resolved_account:
            resolved_account = "default"

    return resolved_provider, resolved_account


def _clear_account_cooldowns(project_path: str | Path, account: str) -> int:
    """Remove parked cooldown entries for ``account`` (and ``account@*``) so running agents resume."""
    import fcntl

    from src.storage.atomic_write import atomic_write_text

    root = Path(project_path).resolve()
    limits_path = root / ".spec-editor" / "provider_account_limits.json"
    cleared = 0
    if limits_path.exists():
        lock_path = limits_path.with_suffix(".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                raw = json.loads(limits_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            if isinstance(raw, dict):
                prefix = f"{account}@"
                kept = {}
                for k, v in raw.items():
                    ks = str(k)
                    if ks == account or ks.startswith(prefix):
                        cleared += 1
                    else:
                        kept[k] = v
                if cleared:
                    atomic_write_text(
                        limits_path, json.dumps(kept, indent=2, sort_keys=True) + "\n"
                    )
    pauses_path = root / ".spec-editor" / "provider_pauses.json"
    if pauses_path.exists():
        try:
            raw_p = json.loads(pauses_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw_p = {}
        if isinstance(raw_p, dict) and account in raw_p:
            raw_p.pop(account, None)
            atomic_write_text(
                pauses_path, json.dumps(raw_p, indent=2, sort_keys=True) + "\n"
            )
            cleared += 1
    return cleared


def _format_account_status(summary: dict[str, Any]) -> str:
    """Render ``account status`` summary as human-readable text."""
    lines: list[str] = []
    provider = summary.get("provider") or "unknown"
    active = summary.get("active_account") or summary.get("account") or "default"
    connected = bool(summary.get("connected"))
    cli_ver = summary.get("cli")
    state = "connected" if connected else "not connected"
    if cli_ver:
        state = f"{state} (cli {cli_ver})"
    lines.append(f"Provider: {provider}")
    lines.append(f"Account:  {active}")
    lines.append(f"Status:   {state}")
    if summary.get("email"):
        lines.append(f"Email:    {summary['email']}")
    if summary.get("plan"):
        lines.append(f"Plan:     {summary['plan']}")
    if summary.get("error"):
        lines.append(f"Error:    {summary['error']}")

    quota = summary.get("quota")
    if isinstance(quota, list) and quota:
        lines.append("Quota:")
        for group in quota:
            if not isinstance(group, dict):
                continue
            gname = group.get("name") or "Quota"
            windows = group.get("windows") or {}
            parts: list[str] = []
            for wname, wdata in windows.items():
                if not isinstance(wdata, dict):
                    continue
                used = wdata.get("used_percent")
                reset = wdata.get("resets_at")
                if isinstance(used, (int, float)):
                    rem = max(0.0, 100.0 - float(used))
                    part = f"{wname} {rem:.1f}% remaining ({float(used):.1f}% used)"
                else:
                    part = f"{wname} n/a"
                if reset:
                    part += f", resets {reset}"
                parts.append(part)
            lines.append(f"  {gname}: {'; '.join(parts) if parts else 'n/a'}")

    accounts = summary.get("accounts")
    if isinstance(accounts, list) and accounts:
        lines.append("Accounts:")
        for acc in accounts:
            if not isinstance(acc, dict):
                continue
            aid = acc.get("account_id") or "?"
            model = acc.get("model") or ""
            disabled = acc.get("disabled_until")
            suffix = f" [disabled until {disabled}]" if disabled else ""
            lines.append(f"  - {aid}" + (f" ({model})" if model else "") + suffix)

    if "probe" in summary:
        lines.append(f"Probe:    {json.dumps(summary['probe'])}")
    if summary.get("cooldowns_cleared"):
        lines.append(
            f"Refreshed: cleared {summary['cooldowns_cleared']} parked cooldown(s) for '{active}'"
        )
    if "models" in summary and isinstance(summary["models"], list):
        lines.append(f"Models:   {len(summary['models'])} available")
        for m in summary["models"][:20]:
            if isinstance(m, dict):
                lines.append(f"  - {m.get('id') or m.get('name')}")
    if "configured_accounts" in summary:
        lines.append("Configured accounts:")
        lines.append(json.dumps(summary["configured_accounts"], indent=2))
    return "\n".join(lines)


@account_group.command("login")
@click.option(
    "--account",
    default=None,
    help="Account alias (defaults to the project's active account for the provider).",
)
@click.option(
    "--no-browser", is_flag=True, help="Print the sign-in URL without opening it."
)
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default=None,
    help="Subscription provider (defaults to the project's configured subscription provider).",
)
@click.option(
    "--path",
    "-p",
    "project_path",
    default=".",
    type=click.Path(exists=True),
    help="Project path",
)
@dry_run_option
@json_output_option
def login_command(
    account: str | None,
    no_browser: bool,
    dry_run: bool,
    provider: str | None = None,
    project_path: str = ".",
) -> dict[str, Any] | None:
    """Authorize Spec Editor in your browser. Requests use your plan allowance."""
    provider, account = _resolve_provider_and_account(project_path, provider, account)
    adapter = get_subscription_adapter(provider)
    if adapter is not None and not getattr(adapter, "supports_browser_auth", False):
        run_cli_login = getattr(adapter, "run_cli_login", None)
        if dry_run:
            if callable(run_cli_login):
                click.echo(
                    f"Would run CLI login and clear parked cooldowns for {account}."
                )
            else:
                click.echo(adapter.login_notice)
                click.echo(f"Would clear parked cooldowns for {account}.")
            return {"provider": provider, "account": account, "dry_run": True}
        if callable(run_cli_login):
            try:
                rc = int(run_cli_login(no_browser=no_browser))
            except OSError as exc:
                raise click.ClickException(str(exc)) from None
            if rc != 0:
                raise click.ClickException(f"{provider} login failed (exit {rc})")
        else:
            click.echo(adapter.login_notice)
        if hasattr(adapter, "clear_status_cache"):
            adapter.clear_status_cache()
        cleared = _clear_account_cooldowns(project_path, account)
        if cleared:
            click.echo(
                f"Cleared {cleared} parked cooldown(s) for '{account}' — running agents will use the active login on their next call."
            )
        return {
            "provider": provider,
            "account": account,
            "cooldowns_cleared": cleared,
        }
    if dry_run:
        click.echo(f"Would sign in {account} and store its tokens.")
        return {"provider": provider, "account": account, "dry_run": True}

    # stderr: --json captures stdout, and the user needs the URL to sign in.
    def present(url: str) -> None:
        click.echo(
            "Continue with ChatGPT. This connection uses your ChatGPT plan allowance.",
            err=True,
        )
        if no_browser:
            click.echo(url, err=True)
        else:
            click.launch(url)

    try:
        result = login(account, present_url=present)
    except (ChatGPTAuthError, httpx.HTTPError) as exc:
        raise click.ClickException(str(exc)) from None
    cleared = _clear_account_cooldowns(project_path, account)
    click.echo(f"Connected {account}: {result.get('email', '')}")
    if cleared:
        click.echo(f"Cleared {cleared} parked cooldown(s) for '{account}'.")
    return {"provider": provider, "account": account, "cooldowns_cleared": cleared}


@account_group.command("status")
@click.option(
    "--account",
    default=None,
    help="Account alias (defaults to the project's active account for the provider).",
)
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default=None,
    help="Subscription provider (defaults to the project's configured subscription provider).",
)
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    help="Include all configured accounts from accounts.yaml and local.yaml.",
)
@click.option(
    "--models",
    "include_models",
    is_flag=True,
    help="Also list model IDs advertised for this connection.",
)
@click.option(
    "--probe",
    "run_probe",
    is_flag=True,
    help="Run a small live connectivity probe (consumes plan allowance).",
)
@click.option(
    "--model",
    "probe_model",
    default=None,
    help="Model ID for --probe.",
)
@click.option(
    "--effort",
    default="low",
    show_default=True,
    help="Reasoning effort for --probe.",
)
@click.option(
    "--path",
    "-p",
    "project_path",
    default=".",
    type=click.Path(exists=True),
    help="Project path (subscription records).",
)
@click.option(
    "--refresh",
    is_flag=True,
    help="Force-refresh subscription status cache and clear parked account cooldowns.",
)
@json_output_option
def status_command(
    account: str | None,
    provider: str | None = None,
    show_all: bool = False,
    include_models: bool = False,
    run_probe: bool = False,
    probe_model: str | None = None,
    effort: str = "low",
    project_path: str = ".",
    refresh: bool = False,
) -> dict[str, Any]:
    """Show connection metadata, quota windows (when available), and local records."""
    provider, account = _resolve_provider_and_account(project_path, provider, account)
    adapter = get_subscription_adapter(provider)
    if adapter is None:
        raise click.ClickException(f"Unknown subscription provider: {provider}")
    cleared = 0
    if refresh:
        if hasattr(adapter, "clear_status_cache"):
            adapter.clear_status_cache()
        cleared = _clear_account_cooldowns(project_path, account)
    summary = adapter.status_summary(project_path, account)
    if refresh:
        summary["cooldowns_cleared"] = cleared
    if include_models:
        try:
            summary["models"] = adapter.list_models(account)
        except Exception as exc:  # noqa: BLE001 - one readable line
            raise click.ClickException(str(exc)) from None
    if run_probe:
        try:
            summary["probe"] = adapter.probe(
                account, model=probe_model, strength=effort
            )
        except Exception as exc:  # noqa: BLE001 - one readable line
            raise click.ClickException(str(exc)) from None
    if show_all:
        from src.config.layered_settings import load_accounts, read_project_settings

        settings = read_project_settings(Path(project_path).resolve())
        raw_llm = settings.get("llm")
        llm = raw_llm if isinstance(raw_llm, dict) else {}
        raw_models = llm.get("models")
        local_models = (
            [
                {
                    k: v
                    for k, v in m.items()
                    if k not in {"credentials", "api_key", "token"}
                }
                for m in raw_models
                if isinstance(m, dict)
            ]
            if isinstance(raw_models, list)
            else []
        )
        summary["configured_accounts"] = {
            "accounts_yaml": load_accounts(),
            "local_yaml": local_models,
        }
    click.echo(_format_account_status(summary))
    return summary


@account_group.command("logout")
@click.option(
    "--account",
    default=None,
    help="Account alias (defaults to the project's active account for the provider).",
)
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default=None,
    help="Subscription provider (defaults to the project's configured subscription provider).",
)
@installation_path_option
@dry_run_option
@json_output_option
def logout_command(
    account: str | None, dry_run: bool, provider: str | None = None
) -> None:
    """Revoke the renewable session and clear local tokens."""
    provider, account = _resolve_provider_and_account(".", provider, account)
    adapter = get_subscription_adapter(provider)
    if adapter is not None and not getattr(adapter, "supports_browser_auth", False):
        run_cli_logout = getattr(adapter, "run_cli_logout", None)
        if dry_run:
            click.echo(f"Would sign out {account} via {provider} CLI.")
            return
        if callable(run_cli_logout):
            try:
                rc = int(run_cli_logout())
            except OSError as exc:
                raise click.ClickException(str(exc)) from None
            if rc != 0:
                raise click.ClickException(f"{provider} logout failed (exit {rc})")
            if hasattr(adapter, "clear_status_cache"):
                adapter.clear_status_cache()
            _clear_account_cooldowns(".", account)
        else:
            click.echo(adapter.logout_notice)
        return
    if dry_run:
        click.echo(f"Would sign out {account} and clear its local tokens.")
        return
    try:
        logout(account)
    except (ChatGPTAuthError, httpx.HTTPError) as exc:
        raise click.ClickException(str(exc)) from None
    click.echo(f"Signed out {account}.")


@account_group.command("models", hidden=True)
@click.option(
    "--account",
    default=None,
    help="Account alias (defaults to the project's active account for the provider).",
)
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default=None,
    help="Subscription provider (defaults to the project's configured subscription provider).",
)
@installation_path_option
@json_output_option
def models_command(account: str | None, provider: str | None = None) -> None:
    """List model IDs currently advertised for this connection."""
    provider, account = _resolve_provider_and_account(".", provider, account)
    adapter = get_subscription_adapter(provider)
    if adapter is None:
        raise click.ClickException(f"Unknown subscription provider: {provider}")
    try:
        result = adapter.list_models(account)
    except Exception as exc:  # noqa: BLE001 - one readable line
        raise click.ClickException(str(exc)) from None
    click.echo(json.dumps(result))


@account_group.command("probe", hidden=True)
@click.option(
    "--account",
    default=None,
    help="Account alias (defaults to the project's active account for the provider).",
)
@click.option(
    "--model", default=None, help="Model ID; otherwise use the adapter's default."
)
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default=None,
    help="Subscription provider (defaults to the project's configured subscription provider).",
)
@click.option(
    "--effort",
    default="low",
    show_default=True,
    help="Reasoning effort (when supported).",
)
@installation_path_option
@json_output_option
def probe_command(
    account: str | None,
    model: str | None,
    provider: str | None = None,
    effort: str = "low",
) -> None:
    """Verify a harmless connectivity probe. Consumes a small plan allowance."""
    provider, account = _resolve_provider_and_account(".", provider, account)
    adapter = get_subscription_adapter(provider)
    if adapter is None:
        raise click.ClickException(f"Unknown subscription provider: {provider}")
    try:
        result = adapter.probe(account, model=model, strength=effort)
    except Exception as exc:  # noqa: BLE001 - one readable line
        raise click.ClickException(str(exc)) from None
    click.echo(json.dumps(result))


@account_group.command("setup")
@click.argument("alias")
@click.option(
    "--provider",
    required=True,
    help="Provider kind (see `src/config/settings_model.py::PROVIDERS`).",
)
@click.option(
    "--path",
    "-p",
    "project_path",
    default=None,
    help="Project whose MCP access is probed.",
)
@click.option(
    "--login",
    default=None,
    help="Account login (e-mail): required for isolated-dir providers, optional label for others.",
)
@click.option(
    "--config-dir",
    default=None,
    help="Configuration directory of that login (when isolated per directory).",
)
@click.option(
    "--model",
    default=None,
    help="Model slug written to llm.models (defaults to the provider adapter's default).",
)
@click.option(
    "--enable",
    is_flag=True,
    help="Keep this account enabled even if another account of the same provider is already enabled.",
)
@dry_run_option
@yes_option
@json_output_option
@implements("COM-1695", "COM-1696", "COM-2729", "COM-600")
def setup_account_command(
    alias: str,
    provider: str,
    project_path: str | None,
    login: str | None = None,
    config_dir: str | None = None,
    model: str | None = None,
    enable: bool = False,
    dry_run: bool = False,
    yes: bool = False,
) -> None:
    """Add an account of any provider with its MCP connection and probe it."""
    from src.providers.provider_setup import setup_provider_account

    if dry_run:
        click.echo(f"Would add account {alias} ({provider}) and probe it.")
        return

    login_record = None
    extra: dict = {}
    adapter = get_subscription_adapter(provider)
    if adapter is not None:
        if getattr(adapter, "uses_account_isolation", False):
            if yes and not (login and config_dir):
                raise click.UsageError("--yes needs --login and --config-dir")
            login = login or click.prompt(f"{adapter.display_name} login (e-mail)")
            config_dir = config_dir or click.prompt("Configuration directory")
        try:
            setup_result = adapter.setup_account(
                project_path or ".",
                alias,
                login=login or "",
                model=model,
                enable=enable,
                config_dir=config_dir or "",
            )
        except Exception as exc:  # noqa: BLE001 - one readable line
            raise click.ClickException(str(exc)) from None
        login_record = setup_result.get("pool_record")
        extra = {k: v for k, v in setup_result.items() if k != "pool_record"}
    try:
        record = setup_provider_account(
            alias, provider, project_path, config_dir=config_dir or None
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from None
    click.echo(
        json.dumps(
            {
                "account": alias,
                **record,
                **({"pool_record": login_record} if login_record else {}),
                **extra,
            }
        )
    )


_INDEFINITE_DISABLE_UNTIL = "2099-12-31T00:00:00+00:00"


def _match_model_records(
    models: list[dict[str, Any]], target: str
) -> list[dict[str, Any]]:
    """Match ``target`` against ``llm.models[]`` by account_id, then provider or model."""
    needle = target.strip()
    if not needle:
        return []
    needle_low = needle.lower()
    by_id = [
        rec
        for rec in models
        if str(rec.get("account_id") or rec.get("id") or "").strip().lower()
        == needle_low
    ]
    if by_id:
        return by_id
    by_provider = [
        rec
        for rec in models
        if str(rec.get("provider") or "").strip().lower() == needle_low
    ]
    if by_provider:
        return by_provider
    by_model = []
    for rec in models:
        raw_model = str(rec.get("model") or "").strip().lower()
        short_model = raw_model.rsplit("/", 1)[-1] if "/" in raw_model else raw_model
        if raw_model == needle_low or short_model == needle_low:
            by_model.append(rec)
    return by_model


def _write_local_yaml_atomic(project_path: str | Path, data: dict[str, Any]) -> Path:
    """Write ``<project>/local.yaml`` atomically so concurrent workers never read partial YAML."""
    import yaml

    from src.storage.atomic_write import atomic_write_text

    path = Path(project_path).resolve() / "local.yaml"
    atomic_write_text(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    return path


def _parse_disable_until(until: str | None, hours: float | None) -> str:
    if until and hours is not None:
        raise click.UsageError("Pass either --until or --hours, not both.")
    if hours is not None:
        if hours <= 0:
            raise click.UsageError("--hours must be greater than 0.")
        return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()
    if until:
        try:
            parsed = datetime.fromisoformat(until.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise click.UsageError(
                f"Invalid ISO-8601 timestamp for --until: {until}"
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()
    return _INDEFINITE_DISABLE_UNTIL


@account_group.command("list")
@installation_path_option
@json_output_option
@implements("COM-600", "COM-2271")
def list_accounts_command(path: str = ".") -> None:
    """List configured provider accounts and their enabled/disabled state."""
    from src.config.layered_settings import read_project_settings

    root = Path(path).resolve()
    settings = read_project_settings(root)
    raw_llm = settings.get("llm")
    llm = raw_llm if isinstance(raw_llm, dict) else {}
    default_provider = str(llm.get("provider") or "").strip()
    raw_models = llm.get("models")
    models = (
        [m for m in raw_models if isinstance(m, dict)]
        if isinstance(raw_models, list)
        else []
    )
    rows: list[dict[str, Any]] = []
    for rec in models:
        aid = str(rec.get("account_id") or rec.get("id") or "default").strip()
        prov = str(rec.get("provider") or default_provider or "unknown").strip()
        model = str(rec.get("model") or "-").strip()
        enabled = _record_enabled(rec)
        disabled_until = str(rec.get("disabled_until") or "").strip() or None
        rows.append(
            {
                "account_id": aid,
                "provider": prov,
                "model": model,
                "enabled": enabled,
                "disabled_until": disabled_until if not enabled else None,
                "allowed_roles": rec.get("allowed_roles"),
            }
        )
    if not rows:
        click.echo("No accounts configured in local.yaml.")
        return
    for row in rows:
        status = (
            "enabled" if row["enabled"] else f"disabled (until {row['disabled_until']})"
        )
        roles_note = (
            f" roles={','.join(row['allowed_roles'])}"
            if isinstance(row.get("allowed_roles"), list) and row["allowed_roles"]
            else ""
        )
        click.echo(
            f"{row['account_id']}: provider={row['provider']} model={row['model']} "
            f"status={status}{roles_note}"
        )


@account_group.command("disable")
@click.argument("target")
@click.option(
    "--until",
    default=None,
    help="ISO-8601 UTC timestamp until which the account stays disabled (default: indefinite).",
)
@click.option(
    "--hours",
    type=float,
    default=None,
    help="Disable the account for this many hours from now.",
)
@installation_path_option
@dry_run_option
@json_output_option
@implements("COM-600", "COM-2271")
def disable_account_command(
    target: str,
    until: str | None = None,
    hours: float | None = None,
    path: str = ".",
    dry_run: bool = False,
) -> None:
    """Disable a configured provider account (by account_id, provider, or model)."""
    from src.config.layered_settings import read_project_settings

    until_iso = _parse_disable_until(until, hours)
    root = Path(path).resolve()
    settings = read_project_settings(root)
    raw_llm = settings.get("llm")
    llm = raw_llm if isinstance(raw_llm, dict) else {}
    raw_models = llm.get("models")
    models = (
        [m for m in raw_models if isinstance(m, dict)]
        if isinstance(raw_models, list)
        else []
    )
    matched = _match_model_records(models, target)
    if not matched:
        available = [
            str(m.get("account_id") or m.get("id") or m.get("provider") or "?")
            for m in models
        ]
        avail_str = ", ".join(available) if available else "none"
        raise click.ClickException(
            f"No account matching {target!r} in local.yaml (available: {avail_str})."
        )
    ids = [str(m.get("account_id") or m.get("id") or target).strip() for m in matched]
    if dry_run:
        click.echo(f"Dry run: would disable {', '.join(ids)} until {until_iso}.")
        return
    for rec in matched:
        rec["disabled_until"] = until_iso
    _write_local_yaml_atomic(root, settings)
    for aid in ids:
        _clear_account_cooldowns(root, aid)
    click.echo(f"Disabled {', '.join(ids)} until {until_iso}.")


@account_group.command("enable")
@click.argument("target")
@installation_path_option
@dry_run_option
@json_output_option
@implements("COM-600", "COM-2271")
def enable_account_command(
    target: str,
    path: str = ".",
    dry_run: bool = False,
) -> None:
    """Re-enable a disabled provider account (by account_id, provider, or model)."""
    from src.config.layered_settings import read_project_settings

    root = Path(path).resolve()
    settings = read_project_settings(root)
    raw_llm = settings.get("llm")
    llm = raw_llm if isinstance(raw_llm, dict) else {}
    raw_models = llm.get("models")
    models = (
        [m for m in raw_models if isinstance(m, dict)]
        if isinstance(raw_models, list)
        else []
    )
    matched = _match_model_records(models, target)
    if not matched:
        available = [
            str(m.get("account_id") or m.get("id") or m.get("provider") or "?")
            for m in models
        ]
        avail_str = ", ".join(available) if available else "none"
        raise click.ClickException(
            f"No account matching {target!r} in local.yaml (available: {avail_str})."
        )
    ids = [str(m.get("account_id") or m.get("id") or target).strip() for m in matched]
    if dry_run:
        click.echo(f"Dry run: would enable {', '.join(ids)}.")
        return
    for rec in matched:
        rec.pop("disabled_until", None)
    _write_local_yaml_atomic(root, settings)
    cleared = sum(_clear_account_cooldowns(root, aid) for aid in ids)
    suffix = f" (cleared {cleared} runtime cooldown(s))" if cleared else ""
    click.echo(f"Enabled {', '.join(ids)}{suffix}.")
