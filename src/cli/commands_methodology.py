"""CLI: methodology catalog listing (6.5b) and standalone generation (6.5c).

``spec-editor methodologies`` prints the catalog table (name, domain,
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
from pathlib import Path

import click
from rich.panel import Panel
from rich.table import Table

from src.cli.commands import _BUILTIN_METHODOLOGIES, cli, console
from src.config.engine import resolve_project_path
from src.config.methodology import MethodologyManager
from src.config.methodology_catalog import describe_catalog
from src.config.methodology_gen import MethodologyGenerationError, MethodologyGenerator


@cli.command(name="methodologies")
def methodologies_cmd() -> None:
    """Print the methodology catalog (contract 6.5b).

    The same catalog ``spec-editor init``'s domain question ranks
    against — see ``src.config.methodology_catalog.describe_catalog``.
    """
    manager = MethodologyManager(_BUILTIN_METHODOLOGIES)
    entries = describe_catalog(manager)

    table = Table(title="Methodology catalog")
    table.add_column("Name", style="cyan")
    table.add_column("Domain", style="white")
    table.add_column("Tags", style="dim")
    table.add_column("Roles", justify="right")
    table.add_column("Aspects", style="dim")
    for entry in entries:
        if entry.error:
            table.add_row(entry.name, f"[red]error: {entry.error}[/red]", "-", "-", "-")
            continue
        table.add_row(
            entry.name,
            entry.domain or "-",
            ", ".join(entry.tags) or "-",
            str(entry.roles_count),
            ", ".join(entry.aspects) or "-",
        )
    console.print(table)


@cli.group(name="methodology")
def methodology_group() -> None:
    """Methodology generation/inspection commands (contract 6.5c)."""


@methodology_group.command(name="generate")
@click.option("--domain", required=True, help="Domain description to generate a methodology for")
@click.option(
    "--path", "-p", default=".", envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True), help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option(
    "-o", "--output", "output", default=None, type=click.Path(),
    help="Write the generated methodology.yaml here (default: print to stdout, write nothing)",
)
@click.option("--yes", is_flag=True, help="Write --output without an interactive confirmation")
@click.option("--role", default="", help="Registry role/agent to source the LLM provider from")
def methodology_generate_cmd(
    domain: str, path: str, output: str | None, yes: bool, role: str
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

    from src.providers import create_provider_for_role

    provider = create_provider_for_role(project_path, role or "methodology_generator")
    generator = MethodologyGenerator(provider, project_path=str(project_path))

    console.print(f"[bold]Generating a methodology for:[/bold] {domain}")
    try:
        result = asyncio.run(generator.generate(domain))
    except MethodologyGenerationError as exc:
        console.print(f"[red]Methodology generation failed:[/red] {exc}")
        raise SystemExit(1)

    console.print(f"  [green]Summary:[/green] {result.summary}")
    console.print(Panel(result.yaml_text, title="Generated methodology.yaml", expand=False))

    if output is None:
        return

    out_path = Path(output).resolve()
    if not yes and not click.confirm(f"Write to {out_path}?", default=False):
        console.print("[yellow]Aborted — nothing written.[/yellow]")
        return

    out_path.write_text(result.yaml_text, encoding="utf-8")
    console.print(f"[green]Written:[/green] {out_path}")
