"""CLI: methodology catalog listing (6.5b) and standalone generation (6.5c).

``spec-editor methodology list`` prints the catalog table (name, domain,
tags, roles, aspects) that ``spec-editor init``'s domain question ranks
against (see ``src.config.methodology_catalog``).

``spec-editor methodology generate`` exposes the generator
(``src.config.methodology_gen.MethodologyGenerator``) for an EXISTING
project, independent of `init`, so it's testable (and usable) without
going through the whole init flow — same "LLM proposes, host commits"
posture: nothing is written unless ``-o`` is given AND (``--yes`` or an
interactive confirmation).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import click
from rich.panel import Panel
from rich.table import Table

from src.cli.commands import _BUILTIN_METHODOLOGIES, cli, console
from src.cli.options import dry_run_option, json_output_option
from src.config.engine import resolve_project_path
from src.config.methodology import MethodologyManager, upgrade_project_methodology
from src.config.methodology_catalog import describe_catalog
from src.config.methodology_gen import MethodologyGenerationError, MethodologyGenerator
from src.tracing import implements


@cli.group(name="methodology")
def methodology_group() -> None:
    """Methodology generation/inspection commands (contract 6.5c)."""


@methodology_group.command(name="list")
@click.option(
    "-p",
    "--path",
    default=None,
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (unused, accepted for uniformity)",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def methodology_list(path: str | None, json_output: bool) -> None:
    """Print the methodology catalog (contract 6.5b).

    The same catalog ``spec-editor init``'s domain question ranks
    against — see ``src.config.methodology_catalog.describe_catalog``.
    """
    manager = MethodologyManager(_BUILTIN_METHODOLOGIES)
    entries = describe_catalog(manager)

    if json_output:
        click.echo(
            json.dumps([e.__dict__ for e in entries], ensure_ascii=False, default=str)
        )
        return

    table = Table(title="Methodology catalog")
    table.add_column("Name", style="cyan")
    table.add_column("Label", style="white")
    table.add_column("Domain", style="white")
    table.add_column("Tags", style="dim")
    table.add_column("Roles", justify="right")
    table.add_column("Aspects", style="dim")
    for entry in entries:
        if entry.error:
            table.add_row(
                entry.name, "-", f"[red]error: {entry.error}[/red]", "-", "-", "-"
            )
            continue
        table.add_row(
            entry.name,
            entry.label or entry.title,
            entry.domain or "-",
            ", ".join(entry.tags) or "-",
            str(entry.roles_count),
            ", ".join(entry.aspects) or "-",
        )
    console.print(table)


@methodology_group.command(name="generate")
@click.option(
    "--domain", required=True, help="Domain description to generate a methodology for"
)
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option(
    "-o",
    "--output",
    "output",
    default=None,
    type=click.Path(),
    help="Write the generated methodology.yaml here (default: print to stdout, write nothing)",
)
@click.option(
    "--yes", is_flag=True, help="Write --output without an interactive confirmation"
)
@click.option(
    "--role", default="", help="Registry role/agent to source the LLM provider from"
)
@dry_run_option
@json_output_option
@implements(
    "COM-600",
    "COM-2730",
    note="--dry-run prints the proposal and never writes --output; fail before any provider is routed or built.",
)
def methodology_generate_cmd(
    domain: str, path: str, output: str | None, yes: bool, role: str, dry_run: bool
) -> None:
    """Generate a domain-specific methodology proposal (contract 6.5c).

    Never writes anything unless ``-o/--output`` is given AND the write is
    confirmed (``--yes``, or an interactive prompt when not ``--yes``).
    Without ``-o``, only prints the proposal (summary + YAML) — nothing is
    written, so this is safe to run just to see what the model proposes.

    \b
    Preview only:  spec-editor methodology generate --domain "mobile banking"
    Write:         spec-editor methodology generate --domain "..." -o methodology.yaml --yes
    """
    project_path = Path(path).resolve()
    resolved = resolve_project_path(project_path)
    if resolved is not None:
        project_path = resolved

    from src.cli.commands_agents import require_usable_model_pool

    require_usable_model_pool(str(project_path))

    from src.llm.gateway import role_provider

    provider = role_provider(project_path, role or "methodology_generator")
    generator = MethodologyGenerator(provider, project_path=str(project_path))

    console.print(f"[bold]Generating a methodology for:[/bold] {domain}")
    try:
        result = asyncio.run(generator.generate(domain))
    except MethodologyGenerationError as exc:
        console.print(f"[red]Methodology generation failed:[/red] {exc}")
        raise SystemExit(1)

    console.print(f"  [green]Summary:[/green] {result.summary}")
    console.print(
        Panel(result.yaml_text, title="Generated methodology.yaml", expand=False)
    )

    if output is None:
        return

    out_path = Path(output).resolve()
    if dry_run:
        console.print(f"Dry run: would write {out_path}")
        return
    if not yes and not click.confirm(f"Write to {out_path}?", default=False):
        console.print("[yellow]Aborted — nothing written.[/yellow]")
        return

    out_path.write_text(result.yaml_text, encoding="utf-8")
    console.print(f"[green]Written:[/green] {out_path}")


@methodology_group.command(name="upgrade", hidden=True)
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option("--language", default=None, help="Template language (default: detected)")
@dry_run_option
@json_output_option
@implements("COM-2096", "COM-600", "COM-2744")
def methodology_upgrade_cmd(path: str, language: str | None, dry_run: bool) -> None:
    """Merge missing types and attributes into the project methodology.yaml (use ``spec-editor migrate``).



    Only adds; nothing the project copy declares is removed or redefined.
    """
    project_path = Path(path).resolve()
    resolved = resolve_project_path(project_path)
    if resolved is not None:
        project_path = resolved
    try:
        if dry_run:
            # The merge runs on a copy, so the project's file stays as it is.
            import shutil
            import tempfile

            with tempfile.TemporaryDirectory() as scratch:
                source = project_path / "methodology.yaml"
                if not source.is_file():
                    raise FileNotFoundError(source)
                shutil.copyfile(source, Path(scratch) / "methodology.yaml")
                merged = upgrade_project_methodology(
                    Path(scratch), _BUILTIN_METHODOLOGIES, language
                )
        else:
            merged = upgrade_project_methodology(
                project_path, _BUILTIN_METHODOLOGIES, language
            )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]Upgrade failed:[/red] {exc}")
        raise SystemExit(1)
    if not merged:
        console.print("Nothing to merge: methodology.yaml is current.")
        return
    for aspect, element_type, attr in merged:
        kind = {
            "relationship_types": "relationship type",
            "element_types": "element type",
        }.get(element_type, "attribute")
        verb = "Would merge" if dry_run else "Merged"
        console.print(f"{verb} {kind} {attr} into {aspect}.{element_type}")
