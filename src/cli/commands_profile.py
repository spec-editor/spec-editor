"""Profile selected spec-editor processes."""

import json

import click

from src.tracing import implements_module

implements_module("COM-1452", "COM-600")


_PATH = click.option(
    "--path",
    "-p",
    default=None,
    type=click.Path(exists=True),
    help="Project path (default: the detected project, else the current folder)",
)
_JSON = click.option(
    "--json", "as_json", is_flag=True, help="One compact JSON line on stdout"
)


def _project(ctx, path):
    from pathlib import Path

    return path or (ctx.find_root().obj or {}).get("project_path") or str(Path.cwd())


@click.group("profile")
def profile_group():
    """Capture CPU and GIL profiles."""


@profile_group.command("targets")
@_PATH
@_JSON
@click.pass_context
def profile_targets(ctx, path, as_json):
    """List the project's server processes with their role."""
    from src.profiling import list_profile_targets

    targets = list_profile_targets(_project(ctx, path))
    click.echo(json.dumps(targets, indent=None if as_json else 2))


@profile_group.command("capture")
@click.option("--target", default="control", help="Target label or command substring.")
@click.option("--pid", type=int, help="Explicit process id from profile targets.")
@click.option(
    "--mode", type=click.Choice(["cpu", "gil"]), default="cpu", help="Profile kind."
)
@click.option(
    "--duration", type=click.IntRange(1, 3600), default=30, help="Seconds to sample."
)
@_PATH
@_JSON
@click.option("--dry-run", is_flag=True, help="Show what would be captured")
@click.pass_context
def profile_capture(ctx, target, pid, mode, duration, path, as_json, dry_run):
    """Capture and persist a profile for one process."""
    from src.profiling import capture_profile

    project = _project(ctx, path)
    if dry_run:
        result = {
            "dry_run": True,
            "would_capture": {
                "project": project,
                "target": target,
                "pid": pid,
                "mode": mode,
                "duration": duration,
            },
        }
    else:
        result = capture_profile(project, target, mode, duration, pid)
    click.echo(json.dumps(result, indent=None if as_json else 2))
