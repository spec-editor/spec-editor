"""CLI: ``spec-editor gate hold --tag T`` / ``spec-editor gate release --tag T``.

A direction (a tag) is held on the plan gate and lifted again; the held tags live
in ``runtime/held_tags.json`` of the project and every change is journalled as an
operator intervention.


"""

from __future__ import annotations

import json
from pathlib import Path

import click

from src.cli.commands import cli, console
from src.cli.options import dry_run_option, json_output_option
from src.tracing import implements_module

implements_module("COM-2272", "COM-600")


_path_option = click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
_tag_option = click.option("--tag", required=True, help="Tag of the direction")


def _held_path(project: Path) -> Path:
    return project / "runtime" / "held_tags.json"


def held_tags(project: Path) -> list[str]:
    """The tags held on the plan gate of ``project``."""
    try:
        return list(json.loads(_held_path(project).read_text(encoding="utf-8")))
    except FileNotFoundError:
        return []


def _save(project: Path, tags: list[str]) -> None:
    target = _held_path(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(sorted(tags)), encoding="utf-8")


def _journal(project: Path, action: str, tag: str) -> None:
    from src.dispatcher_journal import InstallationJournal

    InstallationJournal(project).record_intervention(action, tag=tag)


@cli.group(name="gate")
def gate_group() -> None:
    """Hold and release a direction on the plan gate."""


@gate_group.command(name="hold")
@_tag_option
@_path_option
@dry_run_option
@json_output_option
def gate_hold(tag: str, path: str, dry_run: bool) -> None:
    """Hold the direction TAG: its work waits on the plan gate."""
    project = Path(path).resolve()
    tags = held_tags(project)
    if dry_run:
        console.print(f"would hold {tag}" if tag not in tags else f"{tag} already held")
        return
    if tag not in tags:
        _save(project, [*tags, tag])
        _journal(project, "gate-hold", tag)
    console.print(f"held {tag}")


@gate_group.command(name="release")
@_tag_option
@_path_option
@dry_run_option
@json_output_option
def gate_release(tag: str, path: str, dry_run: bool) -> None:
    """Lift the hold of the direction TAG."""
    project = Path(path).resolve()
    tags = held_tags(project)
    if tag not in tags:
        raise click.ClickException(f"tag '{tag}' is not held")
    if dry_run:
        console.print(f"would release {tag}")
        return
    _save(project, [t for t in tags if t != tag])
    _journal(project, "gate-release", tag)
    console.print(f"released {tag}")
