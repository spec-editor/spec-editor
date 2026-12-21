"""CLI ``spec-editor config`` — project settings menu with a Hosts section.

Commands:
    spec-editor config                       — interactive menu (Hosts)
    spec-editor config host set <ID> ...     — non-interactive HOST-* write
    spec-editor config host test <ID>        — ssh reachability check


"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Literal

import click
import yaml
from rich.console import Console

from src.cli.options import dry_run_option, json_output_option, yes_option
from src.storage.filesystem import FilesystemStorage, shared_storage
from src.storage.models import Element
from src.tracing import implements, implements_module

implements_module("REQ-123", "COM-600")


console = Console()

_ROLES = ("devops", "tester")


def _read_host(storage: FilesystemStorage, host_id: str) -> Element | None:
    try:
        return storage.read_element(host_id)
    except Exception:
        return None


def _store_secret(project_path: Path, ref: str, value: str) -> None:
    """Put the secret into local.yaml ``secrets:`` — never into the element."""
    local = project_path / "local.yaml"
    data: dict[str, Any] = {}
    if local.exists():
        from src.config.layered_settings import read_project_settings

        data = read_project_settings(local.parent)
    secrets = data.get("secrets")
    secrets = secrets if isinstance(secrets, dict) else {}
    entries = secrets.get("entries")
    entries = entries if isinstance(entries, dict) else {}
    entries[ref] = value
    secrets["entries"] = entries
    data["secrets"] = secrets
    local.write_text(
        yaml.dump(data, allow_unicode=True, default_flow_style=False),
        encoding="utf-8",
    )


@implements("REQ-123")
def set_host(
    project_path: Path,
    host_id: str,
    *,
    kind: str = "test",
    address: str | None = None,
    checkout_path: str | None = None,
    sync: str | None = None,
    roles: str | None = None,
    capacity: str | None = None,
    secret_ref: str | None = None,
    secret: str | None = None,
) -> Element:
    """Write a HOST-* element through the storage API; the secret goes to local.yaml."""
    if not host_id.startswith("HOST-"):
        raise click.UsageError("Host id must start with HOST-")
    role_list = [r.strip() for r in roles.split(",") if r.strip()] if roles else None
    for r in role_list or []:
        if r not in _ROLES:
            raise click.UsageError(f"Role {r!r} not allowed (use {', '.join(_ROLES)})")
    if secret and not secret_ref:
        secret_ref = f"{host_id.lower()}-key"

    storage = shared_storage(project_path)
    element = _read_host(storage, host_id)
    intent: Literal["create", "update"] = "update"
    if element is None:
        intent = "create"
        element = Element(
            aspect="implementation",
            element_type="host",
            id=host_id,
            title=f"Remote stand {host_id}",
            attributes={"kind": kind},
        )
    attrs = dict(element.attributes)
    attrs["kind"] = kind if intent == "create" else attrs.get("kind", kind)
    for key, value in (
        ("address", address),
        ("checkout_path", checkout_path),
        ("sync", sync),
        ("runner_roles", role_list),
        ("capacity", capacity),
        ("secret_ref", secret_ref),
    ):
        if value is not None:
            attrs[key] = value
    element.attributes = attrs
    storage.write_element(element, dedupe_by_title=False, intent=intent, actor="config")
    if secret and secret_ref:
        _store_secret(project_path, secret_ref, secret)
    return element


@implements("REQ-123")
def test_host(project_path: Path, host_id: str) -> tuple[bool, str]:
    """Check that the host's ``address`` answers over ssh."""
    element = _read_host(shared_storage(project_path), host_id)
    address = (element.attributes.get("address") if element else None) or ""
    if not address:
        return False, "no address set"
    try:
        res = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", address, "true"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as exc:
        return False, str(exc)
    return res.returncode == 0, (res.stderr or "").strip()


def configure_hosts_interactive(
    project_path: Path, *, yes: bool = False, dry_run: bool = False
) -> None:
    """Hosts section dialog, shared by ``config`` and the optional init step.

    ``yes`` takes the dialog's default answer (add no host) without asking;
    ``dry_run`` asks as usual and names the host it would write instead.
    """
    console.print("\n[bold]Hosts[/bold]")
    if yes:
        return
    while click.confirm("  Add or edit a remote host?", default=False):
        host_id = click.prompt("  Host id")
        address = click.prompt("  Address (ssh user@host)")
        checkout = click.prompt("  Checkout path", default="")
        sync = click.prompt(
            "  Sync", type=click.Choice(["rsync", "git"]), default="rsync"
        )
        roles = click.prompt("  Runner roles", default="devops,tester")
        secret = click.prompt(
            "  ssh key/token secret (empty = none)",
            default="",
            hide_input=True,
            show_default=False,
        )
        if dry_run:
            console.print(f"  Dry run: would write {host_id}")
            continue
        set_host(
            project_path,
            host_id,
            address=address,
            checkout_path=checkout or None,
            sync=sync,
            roles=roles,
            secret=secret or None,
        )
        console.print(f"  [green]✓[/green] {host_id} written")
        if click.confirm("  Test connection?", default=True):
            ok, msg = test_host(project_path, host_id)
            console.print(
                "  [green]✓ reachable[/green]" if ok else f"  [red]✗ {msg}[/red]"
            )


@implements("COM-1024.config_modules_step")
def configure_modules_interactive(
    project_path: Path, *, yes: bool = False, dry_run: bool = False
) -> None:
    """Modules step: each point with its options and default; writes ``modules:``.

    ``yes`` takes each point's default without asking; ``dry_run`` names the
    choices and writes nothing.
    """
    from src.modules import default_module_choices, list_modules, set_module_choice

    points = list_modules(project_path=project_path)["points"]
    defaults = default_module_choices(project_path)
    if not points:
        if dry_run:
            console.print("Dry run: no module points configured.")
        return
    console.print("\n[bold]Modules[/bold]")
    for point, entry in sorted(points.items()):
        if not entry["available"]:
            continue
        choice = (
            defaults[point]
            if yes
            else click.prompt(
                f"  {point}",
                type=click.Choice(sorted(entry["available"])),
                default=defaults[point],
            )
        )
        if dry_run:
            console.print(f"  Dry run: would set modules.{point} = {choice}")
            continue
        set_module_choice(point, choice, project_path)


#: -p/--path of a config verb; without it the verb uses the group's -p.
_VERB_PATH = click.option(
    "--path", "-p", default=None, type=click.Path(), help="Project path"
)


def _verb_path(ctx: click.Context, path: str | None) -> Path:
    return Path(path).resolve() if path else ctx.obj["path"]


@click.group(name="config", invoke_without_command=True)
@click.option("--path", "-p", default=".", type=click.Path(), help="Project path")
@dry_run_option
@yes_option
@json_output_option
@click.pass_context
@implements("COM-600")
def config_group(ctx: click.Context, path: str, dry_run: bool, yes: bool) -> None:
    """Configure the project (Hosts, Modules)."""
    ctx.obj = {"path": Path(path).resolve()}
    if ctx.invoked_subcommand is None:
        configure_hosts_interactive(ctx.obj["path"], yes=yes, dry_run=dry_run)
        configure_modules_interactive(ctx.obj["path"], yes=yes, dry_run=dry_run)


@config_group.command(name="modules", hidden=True)
@_VERB_PATH
@dry_run_option
@yes_option
@json_output_option
@click.pass_context
def modules_step(ctx, path: str | None, dry_run: bool, yes: bool) -> None:
    """Choose an implementation per extension point (use ``spec-editor plugins set``)."""
    configure_modules_interactive(_verb_path(ctx, path), yes=yes, dry_run=dry_run)


@config_group.group(name="host")
def host_group() -> None:
    """Manage HOST-* elements."""


@host_group.command(name="set")
@click.argument("host_id")
@click.option(
    "--kind",
    default="test",
    type=click.Choice(["dev", "test", "prod"]),
    help="Host kind: dev, test or prod",
)
@click.option("--address", help="Network address of the host")
@click.option("--checkout-path", help="Project checkout path on the host")
@click.option(
    "--sync",
    type=click.Choice(["rsync", "git"]),
    help="How the checkout is synced to the host",
)
@click.option("--roles", help="Comma-separated runner roles (devops,tester)")
@click.option("--capacity", help="Number of parallel runs the host accepts")
@click.option("--secret-ref", help="Name of the secret holding the host credentials")
@click.option("--secret", help="Secret value; stored in local.yaml secrets:")
@_VERB_PATH
@dry_run_option
@json_output_option
@click.pass_context
def host_set(
    ctx,
    host_id,
    kind,
    address,
    checkout_path,
    sync,
    roles,
    capacity,
    secret_ref,
    secret,
    path,
    dry_run,
) -> None:
    """Create or update HOST_ID non-interactively."""
    if dry_run:
        console.print(f"Dry run: would write {host_id}")
        return
    set_host(
        _verb_path(ctx, path),
        host_id,
        kind=kind,
        address=address,
        checkout_path=checkout_path,
        sync=sync,
        roles=roles,
        capacity=capacity,
        secret_ref=secret_ref,
        secret=secret,
    )
    console.print(f"[green]✓[/green] {host_id} written")


@host_group.command(name="test")
@click.argument("host_id")
@_VERB_PATH
@json_output_option
@click.pass_context
def host_test(ctx, host_id, path) -> None:
    """Test the ssh connection to HOST_ID."""
    ok, msg = test_host(_verb_path(ctx, path), host_id)
    console.print(
        "[green]reachable[/green]" if ok else f"[red]unreachable: {msg}[/red]"
    )
    raise SystemExit(0 if ok else 1)
