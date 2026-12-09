"""``spec-editor update``: move the installation to the newer release."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import click

from src.cli.commands import cli
from src.services.release_check import read_release_status
from src.services.self_update import UpdateResult, apply_update
from src.tracing import implements, implements_module

implements_module("COM-2853")


@cli.command(name="update")
@click.option(
    "--path",
    "-p",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Project path",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON")
@implements("COM-2853.apply_update", note="the command behind the update.")
def update_cmd(path: str, as_json: bool) -> None:
    """Update spec-editor to the newer release."""
    from src.config.engine import resolve_project_path

    folder = Path(path).resolve()
    project = resolve_project_path(folder) or folder
    status = read_release_status(project, wait=True)
    if status.newer:
        if not as_json:
            click.echo(f"Updating spec-editor {status.installed} -> {status.newer} ...")
        result = apply_update(status.newer, project_path=project)
    else:
        result = UpdateResult(
            "current",
            f"No newer release than {status.installed} is known "
            "(or the release check is turned off).",
        )
    if as_json:
        click.echo(json.dumps(dataclasses.asdict(result)))
    else:
        if result.status == "failed" and result.output:
            click.echo(result.output, err=True)
        click.echo(result.message)
        for command in result.commands:
            click.echo(f"  {command}")
        if result.status == "updated":
            click.echo("Restart running Spec Editor servers to use the new version.")
    if result.status in ("refused", "failed"):
        raise SystemExit(1)
