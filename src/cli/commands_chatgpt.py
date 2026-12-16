"""The ``account`` group: subscription accounts, their connection and shares; no credentials on stdout."""

import json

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
    """Accounts: connect a subscription, add an account, show shares."""


#: ``--provider`` of the account commands that speak to one subscription.
_SUBSCRIPTIONS = click.Choice(list(account_cli_providers()))


@account_group.command("login")
@click.option("--account", default="default", show_default=True, help="Account name")
@click.option(
    "--no-browser", is_flag=True, help="Print the sign-in URL without opening it."
)
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default="chatgpt-subscription",
    show_default=True,
    help="Subscription provider.",
)
@installation_path_option
@dry_run_option
@json_output_option
def login_command(
    account: str,
    no_browser: bool,
    dry_run: bool,
    provider: str = "chatgpt-subscription",
) -> None:
    """Authorize Spec Editor in your browser. Requests use your plan allowance."""
    adapter = get_subscription_adapter(provider)
    if adapter is not None and not getattr(adapter, "supports_browser_auth", False):
        click.echo(adapter.login_notice)
        return
    if dry_run:
        click.echo(f"Would sign in {account} and store its tokens.")
        return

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
    click.echo(f"Connected {account}: {result.get('email', '')}")


@account_group.command("status")
@click.option("--account", default="default", show_default=True, help="Account name")
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default="chatgpt-subscription",
    show_default=True,
    help="Subscription provider.",
)
@click.option(
    "--path",
    "-p",
    "project_path",
    default=".",
    type=click.Path(exists=True),
    help="Project path (subscription records).",
)
@json_output_option
def status_command(
    account: str, provider: str = "chatgpt-subscription", project_path: str = "."
) -> None:
    """Show connection metadata, quota windows (when available), and local records."""
    adapter = get_subscription_adapter(provider)
    if adapter is None:
        raise click.ClickException(f"Unknown subscription provider: {provider}")
    click.echo(json.dumps(adapter.status_summary(project_path, account)))


@account_group.command("logout")
@click.option("--account", default="default", show_default=True, help="Account name")
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default="chatgpt-subscription",
    show_default=True,
    help="Subscription provider.",
)
@installation_path_option
@dry_run_option
@json_output_option
def logout_command(
    account: str, dry_run: bool, provider: str = "chatgpt-subscription"
) -> None:
    """Revoke the renewable session and clear local tokens."""
    adapter = get_subscription_adapter(provider)
    if adapter is not None and not getattr(adapter, "supports_browser_auth", False):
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


@account_group.command("models")
@click.option("--account", default="default", show_default=True, help="Account name")
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default="chatgpt-subscription",
    show_default=True,
    help="Subscription provider.",
)
@installation_path_option
@json_output_option
def models_command(account: str, provider: str = "chatgpt-subscription") -> None:
    """List model IDs currently advertised for this connection."""
    adapter = get_subscription_adapter(provider)
    if adapter is None:
        raise click.ClickException(f"Unknown subscription provider: {provider}")
    try:
        result = adapter.list_models(account)
    except Exception as exc:  # noqa: BLE001 - one readable line
        raise click.ClickException(str(exc)) from None
    click.echo(json.dumps(result))


@account_group.command("probe")
@click.option("--account", default="default", show_default=True, help="Account name")
@click.option(
    "--model", default=None, help="Model ID; otherwise use the adapter's default."
)
@click.option(
    "--provider",
    type=_SUBSCRIPTIONS,
    default="chatgpt-subscription",
    show_default=True,
    help="Subscription provider.",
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
    account: str,
    model: str | None,
    provider: str = "chatgpt-subscription",
    effort: str = "low",
) -> None:
    """Verify a harmless connectivity probe. Consumes a small plan allowance."""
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
