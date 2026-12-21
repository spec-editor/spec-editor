"""CLI: ``spec-editor source archive`` / ``spec-editor source unarchive <id>``."""

from pathlib import Path

import click

from src.cli.commands import console
from src.cli.options import dry_run_option, json_output_option
from src.cli.source_group import source_group
from src.config.engine import resolve_project_path
from src.storage.archive import DEFAULT_ARCHIVE_DAYS, archive_sources, unarchive
from src.tracing import implements_module

implements_module("COM-120", "COM-2271", "COM-600")


def _project(path: str) -> Path:
    p = Path(path).resolve()
    return resolve_project_path(p) or p


@source_group.command("archive", hidden=True)
@click.option("--path", "-p", default=".", help="Project path")
@click.option(
    "--days",
    default=DEFAULT_ARCHIVE_DAYS,
    show_default=True,
    help="Archive sources deprecated longer than this many days",
)
@dry_run_option
@json_output_option
def archive_sources_cmd(path: str, days: int, dry_run: bool) -> None:
    """Move old deprecated sources out of the active model into the archive."""
    moved = archive_sources(_project(path), days, dry_run=dry_run)
    verb = "would be archived" if dry_run else "archived"
    for element_id in moved:
        console.print(f"{verb} {element_id}")
    console.print(f"{len(moved)} source(s) {verb}")


@source_group.command("unarchive", hidden=True)
@click.argument("element_id")
@click.option("--path", "-p", default=".", help="Project path")
@dry_run_option
@json_output_option
def unarchive_cmd(element_id: str, path: str, dry_run: bool) -> None:
    """Return an archived source to the active model."""
    try:
        unarchive(_project(path), element_id, dry_run=dry_run)
    except (KeyError, FileExistsError) as exc:
        raise click.ClickException(str(exc))
    verb = "would unarchive" if dry_run else "unarchived"
    console.print(f"{verb} {element_id}")
