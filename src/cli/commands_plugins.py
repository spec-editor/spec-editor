"""CLI: ``spec-editor plugins`` — list/enable/disable/set over the module registry.

spec-editor plugins list
spec-editor plugins enable <name>
spec-editor plugins disable <name>
spec-editor plugins set <point> <implementation id>




"""

from __future__ import annotations

import click
from rich.console import Console
from rich.table import Table

from src.cli.options import dry_run_option, json_output_option
from src.modules import (
    ModuleChoiceError,
    list_modules,
    set_module_choice,
    set_plugin_enabled,
)
from src.tracing import implements_module

implements_module("COM-600", "COM-1022", "COM-1023", "COM-1024")


console = Console()
_path_opt = click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)


@click.group(name="plugins")
def plugins_group() -> None:
    """Inspect plugins and choose alternative implementations (local.yaml modules:)."""


@plugins_group.command(name="list")
@_path_opt
@json_output_option
def list_cmd(path: str) -> None:
    """List plugins and, per extension point, the alternatives and the active one."""
    inv = list_modules(project_path=path)
    table = Table("plugin", "enabled", "points", "alternatives", "version")
    for p in inv["plugins"]:
        alternatives = "; ".join(
            f"{point}: "
            + ", ".join(
                f"{impl}*" if impl == inv["points"][point]["active"] else impl
                for impl in inv["points"][point]["available"]
            )
            for point in p["points"]
        )
        table.add_row(
            p["name"],
            "enabled" if p["enabled"] else "disabled",
            ", ".join(p["points"]) or "-",
            alternatives or "-",
            p["version"] or "-",
        )
    console.print(table)


@plugins_group.command(name="enable")
@click.argument("name")
@_path_opt
@dry_run_option
@json_output_option
def enable_cmd(name: str, path: str, dry_run: bool = False) -> None:
    """Enable plugin NAME."""
    if dry_run:
        click.echo(f"Dry run: would enable plugin {name}")
        return
    _run(lambda: set_plugin_enabled(name, True, path))


@plugins_group.command(name="disable")
@click.argument("name")
@_path_opt
@dry_run_option
@json_output_option
def disable_cmd(name: str, path: str, dry_run: bool = False) -> None:
    """Disable plugin NAME."""
    if dry_run:
        click.echo(f"Dry run: would disable plugin {name}")
        return
    _run(lambda: set_plugin_enabled(name, False, path))


@plugins_group.command(name="set")
@click.argument("point")
@click.argument("implementation")
@_path_opt
@dry_run_option
@json_output_option
def set_cmd(point: str, implementation: str, path: str, dry_run: bool = False) -> None:
    """Choose IMPLEMENTATION for POINT (writes modules.<point>)."""
    if dry_run:
        click.echo(f"Dry run: would set modules.{point} = {implementation}")
        return
    _run(lambda: set_module_choice(point, implementation, path))


def _run(fn) -> None:
    try:
        fn()
    except ModuleChoiceError as exc:
        raise click.ClickException(str(exc)) from exc
