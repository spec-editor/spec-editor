"""CLI commands for installing Spec-Packs (pack.yaml)."""

from __future__ import annotations

import json
from pathlib import Path

import click

from src.config.spec_pack import SpecPackValidationError, install_spec_pack
from src.tracing import implements, implements_module

implements_module("COM-3216", "MOD-005")


def _resolve_project(ctx: click.Context, path: str | None) -> Path:
    resolved = (
        path or (ctx.find_root().obj or {}).get("project_path") or str(Path.cwd())
    )
    return Path(resolved)


@click.group("pack")
@implements("COM-3216", "MOD-005")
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
    "--json",
    "as_json",
    is_flag=True,
    help="Emit installation result as JSON.",
)
@click.pass_context
@implements("COM-3216", "MOD-005")
def pack_install(
    ctx: click.Context,
    name: str,
    path: str | None,
    catalog_dir: str | None,
    as_json: bool,
) -> None:
    """Validate and install a Spec-Pack manifest bundle into the target project."""
    project = _resolve_project(ctx, path)
    catalog_dirs = (Path(catalog_dir),) if catalog_dir else None
    try:
        result = install_spec_pack(
            name,
            project,
            catalog_dirs=catalog_dirs,
        )
    except (FileNotFoundError, SpecPackValidationError, ValueError) as exc:
        raise click.ClickException(str(exc)) from None

    if as_json:
        click.echo(json.dumps(result.model_dump()))
    else:
        click.echo(
            f"Installed Spec-Pack '{result.pack_name}' v{result.version} "
            f"into {result.project_path} ({len(result.installed_files)} files)."
        )
