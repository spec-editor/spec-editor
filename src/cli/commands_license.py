"""CLI commands for license management — spec-editor license.

The key is a personal setting: it lives in ``~/.spec-editor/license.json``
(read by every project of the installation) and never in a project's
``local.yaml``.

Commands:
    spec-editor license status          — Show current license status
    spec-editor license activate <key>  — Activate a license key
    spec-editor license deactivate      — Deactivate license on this machine



"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from src.cli.options import (
    dry_run_option,
    installation_path_option,
    json_output_option,
)
from src.tracing import implements, implements_module

implements_module("COM-600", "FIE-028", "FIE-029")


console = Console()

_CACHE_PATH = "~/.spec-editor/license.cache"


def license_key_path() -> Path:
    """The per-user licence file, resolved at call time from the home dir."""
    return Path.home() / ".spec-editor" / "license.json"


def read_license_config() -> dict:
    """The stored licence settings (empty when nothing is activated)."""
    try:
        data = json.loads(license_key_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_license_config(data: dict) -> None:
    path = license_key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


@implements("COM-3200")
def activate_offline_jwt_license(token: str, *, dry_run: bool = False):
    """Validate an Ed25519-signed offline JWT locally and store it in ~/.spec-editor/license.json."""
    from src.licensing.file_backend import FileLicenseProvider

    license_cfg = read_license_config()
    public_key = str(license_cfg.get("public_key", ""))
    provider = FileLicenseProvider(
        license_file=license_key_path(),
        public_key=public_key,
    )
    status = asyncio.run(provider.validate_key(token.strip()))
    if status.valid and not dry_run:
        license_cfg.update({"key": token.strip(), "backend": "file"})
        _write_license_config(license_cfg)
    return status


@click.group(name="license")
def license_group():
    """Manage the Spec Editor license."""
    pass


@license_group.command(name="status")
@json_output_option
@installation_path_option
@implements("COM-3200")
def license_status():
    """Show current license status, tier, and expiry info."""
    from src.licensing.file_backend import FileLicenseProvider, is_offline_jwt

    license_cfg = read_license_config()
    license_key = license_cfg.get("key", "")
    is_jwt = bool(license_key) and (
        license_cfg.get("backend") == "file" or is_offline_jwt(license_key)
    )
    backend = (
        license_cfg.get("backend", "file" if is_jwt else "noop")
        if license_key
        else "noop"
    )

    if not license_key:
        console.print(
            "[dim]No license key in ~/.spec-editor — running in Free tier.[/dim]"
        )
        _print_free_status()
        return

    table = Table(title="License Status")
    table.add_column("Field", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Backend", backend)
    table.add_row("License Key", _mask_key(license_key))
    table.add_row("Product ID", license_cfg.get("product_id", "(not set)"))
    console.print(table)

    console.print()
    console.print("[bold]Validating license...[/bold]")

    if is_jwt:
        try:
            provider = FileLicenseProvider(
                license_file=license_key_path(),
                public_key=str(license_cfg.get("public_key", "")),
            )
            status = asyncio.run(provider.validate_key(license_key))

            result_table = Table(title="Validation Result")
            result_table.add_column("Field", style="cyan")
            result_table.add_column("Value", style="white")
            color = "green" if status.valid else "red"
            result_table.add_row(
                "Status", f"[{color}]{'Valid' if status.valid else 'Invalid'}[/{color}]"
            )
            result_table.add_row("Tier", status.tier.value)
            result_table.add_row(
                "Packs", ", ".join(status.packs) if status.packs else "-"
            )
            result_table.add_row("Seats", str(status.seats))
            result_table.add_row("Offline Until", status.offline_until or "-")
            result_table.add_row("Product", status.product_name or "-")
            result_table.add_row("Email", status.email or "-")
            result_table.add_row("Purchased", status.purchase_date or "-")
            if status.message:
                result_table.add_row("Message", status.message)
            console.print(result_table)
        except Exception as exc:
            console.print(f"[red]Validation failed:[/red] {exc}")
        return

    try:
        from src.licensing.gumroad import GumRoadLicenseProvider
    except ImportError:
        console.print(
            "[yellow]GumRoad validation requires spec-editor-plugin.[/yellow]\n"
            "  Install: [cyan]pip install spec-editor-plugin[/cyan]"
        )
        return

    try:
        provider = GumRoadLicenseProvider(product_id=license_cfg.get("product_id", ""))
        status = asyncio.run(provider.validate_key(license_key, increment_uses=False))

        result_table = Table(title="Validation Result")
        result_table.add_column("Field", style="cyan")
        result_table.add_column("Value", style="white")
        color = "green" if status.valid else "red"
        result_table.add_row(
            "Status", f"[{color}]{'Valid' if status.valid else 'Invalid'}[/{color}]"
        )
        result_table.add_row("Tier", status.tier.value)
        result_table.add_row("Product", status.product_name or "-")
        result_table.add_row("Email", status.email or "-")
        result_table.add_row("Purchased", status.purchase_date or "-")
        result_table.add_row("Refunded", str(status.refunded))
        result_table.add_row("Chargebacked", str(status.chargebacked))
        if status.message:
            result_table.add_row("Message", status.message)
        console.print(result_table)

        asyncio.run(provider.close())
    except Exception as exc:
        console.print(f"[red]Validation failed:[/red] {exc}")


@license_group.command(name="activate")
@click.argument("license_key", required=True)
@dry_run_option
@json_output_option
@installation_path_option
@implements("COM-3200")
def license_activate(license_key: str, dry_run: bool = False):
    """Activate a license key or Ed25519-signed offline JWT.

    LICENSE_KEY: Your license key (format: XXXX-XXXX-XXXX-XXXX) or Ed25519 JWT.

    Validates the key locally (for offline JWT) or against GumRoad, then saves
    it to ~/.spec-editor/.
    """
    from src.licensing.file_backend import is_offline_jwt

    key = license_key.strip()
    if not key or len(key) < 10:
        console.print("[red]Error:[/red] Invalid license key format.")
        raise SystemExit(1)

    if dry_run:
        console.print(
            "[dim]Dry run — would validate the key and save it to ~/.spec-editor/.[/dim]"
        )
        return

    console.print("[bold]Activating license...[/bold]")

    if is_offline_jwt(key):
        status = activate_offline_jwt_license(key, dry_run=False)
        if not status.valid:
            console.print(f"[red]✗ License invalid:[/red] {status.message}")
            raise SystemExit(1)
        console.print(
            f"[green]✓ License valid![/green] "
            f"Tier: {status.tier.value}, "
            f"Product: {status.product_name}"
        )
        console.print(f"[green]✓[/green] License key saved to {license_key_path()}")
        return

    license_cfg = read_license_config()
    product_id = license_cfg.get("product_id", "")

    try:
        from src.licensing.gumroad import GumRoadLicenseProvider
    except ImportError:
        console.print(
            "[red]GumRoad validation requires spec-editor-plugin.[/red]\n"
            "  Install: [cyan]pip install spec-editor-plugin[/cyan]"
        )
        raise SystemExit(1)

    try:
        provider = GumRoadLicenseProvider(product_id=product_id)
        status = asyncio.run(
            provider.validate_key(key, product_id=product_id, increment_uses=True)
        )

        if not status.valid:
            console.print(f"[red]✗ License invalid:[/red] {status.message}")
            console.print(
                "[dim]Get a valid license at: "
                "https://gumroad.com/l/spec-editor-plugin[/dim]"
            )
            raise SystemExit(1)

        console.print(
            f"[green]✓ License valid![/green] "
            f"Tier: {status.tier.value}, "
            f"Product: {status.product_name}"
        )

        license_cfg.update({"key": key, "backend": "gumroad"})
        _write_license_config(license_cfg)
        console.print(f"[green]✓[/green] License key saved to {license_key_path()}")

        from src.licensing.cache import LicenseCache

        LicenseCache(license_cfg.get("cache_path", _CACHE_PATH)).invalidate(key)

        asyncio.run(provider.close())

    except SystemExit:
        raise
    except Exception as exc:
        console.print(f"[red]Activation failed:[/red] {exc}")
        console.print("[dim]Tip: Check your internet connection and license key.[/dim]")
        raise SystemExit(1)


@license_group.command(name="deactivate")
@dry_run_option
@json_output_option
@installation_path_option
def license_deactivate(dry_run: bool = False):
    """Deactivate and remove the license key from this machine."""
    license_cfg = read_license_config()
    old_key = license_cfg.get("key", "")

    if not old_key:
        console.print("[dim]No license key configured.[/dim]")
        return

    if dry_run:
        console.print(
            f"[dim]Dry run — would remove key {_mask_key(old_key)} from ~/.spec-editor/.[/dim]"
        )
        return

    license_cfg["key"] = ""
    _write_license_config(license_cfg)

    from src.licensing.cache import LicenseCache

    LicenseCache(license_cfg.get("cache_path", _CACHE_PATH)).invalidate(old_key)

    console.print(
        f"[green]✓[/green] License deactivated. Key {_mask_key(old_key)} removed."
    )


# ── Helpers ─────────────────────────────────────────────────────────


def _print_free_status() -> None:
    """Print information about the Free tier."""
    console.print()
    console.print("[bold]Spec Editor — Free Tier[/bold]")
    console.print()
    console.print("  [green]✓[/green] Requirements engineering (spec mode)")
    console.print("  [green]✓[/green] Methodology-driven development")
    console.print("  [green]✓[/green] MCP server for external editors")
    console.print("  [green]✓[/green] Ingestion from source documents")
    console.print()
    console.print("  [dim]Upgrade:[/dim]")
    console.print("  [cyan]https://gumroad.com/l/spec-editor-plugin[/cyan]")
    console.print()
    console.print("  [dim]Licensed features:[/dim]")
    console.print("  • Multi-agent code generation (cycle mode)")
    console.print("  • Automated bug detection from production logs")
    console.print("  • Persistent agent workers (coding, testing, devops)")
    console.print("  • Architecture pattern enforcement")


def _mask_key(key: str) -> str:
    """Mask a license key for display: XXXX-XXXX-...-XXXX."""
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "-" + key[5:9] + "-****-****"


# Register the license group on the main CLI
# This is imported in commands.py
