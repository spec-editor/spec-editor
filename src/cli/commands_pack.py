"""CLI commands for installing Spec-Packs (pack.yaml)."""

from __future__ import annotations

import json
from pathlib import Path

import click

from src.config.spec_pack import (
    SpecPackConflictError,
    SpecPackValidationError,
    install_remote_spec_pack,
    install_spec_pack,
    list_spec_packs,
    remove_spec_pack,
)
from src.tracing import implements, implements_module

implements_module("COM-3216", "MOD-005")


def _resolve_project(ctx: click.Context, path: str | None) -> Path:
    resolved = (
        path or (ctx.find_root().obj or {}).get("project_path") or str(Path.cwd())
    )
    return Path(resolved)


@click.group("pack")
@implements("COM-3216", "COM-3225", "COM-3227", "MOD-005")
def pack_group():
    """Manage installable Spec-Packs."""


@pack_group.command("install")
@click.argument("name")
@click.option(
    "--path",
    "-p",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Target project path (default: detected project or current directory).",
)
@click.option(
    "--catalog-dir",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Directory to search for named Spec-Packs.",
)
@click.option(
    "--registry",
    default=None,
    type=str,
    help="Remote Spec-Pack registry URL.",
)
@click.option(
    "--version",
    default=None,
    type=str,
    help="Specific Spec-Pack version to install from the registry.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit installation result as JSON.",
)
@click.pass_context
@implements("COM-3216", "COM-3226", "COM-3227", "MOD-005")
def pack_install(
    ctx: click.Context,
    name: str,
    path: str | None,
    catalog_dir: str | None,
    registry: str | None,
    version: str | None,
    as_json: bool,
) -> None:
    """Validate and install a Spec-Pack manifest bundle into the target project."""
    project = _resolve_project(ctx, path)
    catalog_dirs = (Path(catalog_dir),) if catalog_dir else None
    try:
        if registry:
            result = install_remote_spec_pack(
                name,
                project,
                registry_url=registry,
                version=version,
            )
        else:
            result = install_spec_pack(
                name,
                project,
                catalog_dirs=catalog_dirs,
            )
    except (
        FileNotFoundError,
        SpecPackValidationError,
        SpecPackConflictError,
        ValueError,
    ) as exc:
        raise click.ClickException(str(exc)) from None

    if as_json:
        click.echo(json.dumps(result.model_dump()))
    else:
        click.echo(
            f"Installed Spec-Pack '{result.pack_name}' v{result.version} "
            f"into {result.project_path} ({len(result.installed_files)} files)."
        )


@pack_group.command("list")
@click.option(
    "--path",
    "-p",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Target project path (default: detected project or current directory).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit installed Spec-Packs as JSON.",
)
@click.pass_context
@implements("COM-3225", "COM-3227", "MOD-005")
def pack_list(
    ctx: click.Context,
    path: str | None,
    as_json: bool,
) -> None:
    """List installed Spec-Packs, versions, source, and active project binding."""
    project = _resolve_project(ctx, path)
    try:
        records = list_spec_packs(project)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from None

    if as_json:
        click.echo(json.dumps([r.model_dump() for r in records]))
    elif not records:
        click.echo("No Spec-Packs installed.")
    else:
        for rec in records:
            binding = "active" if rec.active_binding else "inactive"
            click.echo(
                f"{rec.pack_name} v{rec.version}  source={rec.source}  binding={binding}"
            )


@pack_group.command("remove")
@click.argument("name")
@click.option(
    "--path",
    "-p",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Target project path (default: detected project or current directory).",
)
@click.option(
    "--force",
    is_flag=True,
    help="Force removal even if files are shared with another installed pack.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit removal result as JSON.",
)
@click.pass_context
@implements("COM-3225", "COM-3227", "MOD-005")
def pack_remove(
    ctx: click.Context,
    name: str,
    path: str | None,
    force: bool,
    as_json: bool,
) -> None:
    """Cleanly uninstall a named Spec-Pack from the target project."""
    project = _resolve_project(ctx, path)
    try:
        result = remove_spec_pack(name, project, force=force)
    except (FileNotFoundError, SpecPackConflictError, ValueError) as exc:
        raise click.ClickException(str(exc)) from None

    if as_json:
        click.echo(json.dumps(result.model_dump()))
    else:
        click.echo(
            f"Removed Spec-Pack '{result.pack_name}' v{result.version} "
            f"from {result.project_path} ({len(result.removed_files)} files)."
        )
