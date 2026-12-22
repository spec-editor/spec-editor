"""CLI: ``spec-editor stats tools --since`` — export of the tool_usage figures.

spec-editor stats tools --since 2026-10-10T18:40:00Z [--until ...] [--json]




"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from src.cli.options import json_output_option
from src.journal.funnel import format_funnel_summary, funnel_summary
from src.journal.tool_usage import tool_usage
from src.tracing import implements, implements_module

implements_module("COM-1049", "COM-1048", "COM-1052", "COM-3077")


console = Console()


@click.group(name="stats")
def stats_group() -> None:
    """Usage statistics."""


@stats_group.command(name="tools")
@click.option(
    "--since",
    default=None,
    help="Window start, ISO-8601 (default: 24 hours ago)",
)
@click.option("--until", default=None, help="Window end, ISO-8601 (exclusive)")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@implements("COM-1052")
def stats_tools(since: str | None, until: str | None, path: str, as_json: bool) -> None:
    """Calls per role x tool next to tokens and $ for a window."""
    if since is None:
        since = (datetime.now(UTC) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = tool_usage(Path(path).resolve(), since=since, until=until)
    # Tokens and $ are known per role; each role x tool row carries its role's.
    spent = {r["role"]: r for r in data["roles"]}
    for row in data["tools"]:
        row["tokens"] = spent.get(row["role"], {}).get("tokens")
        row["cost_usd"] = spent.get(row["role"], {}).get("cost_usd")
    if as_json:
        click.echo(json.dumps(data, indent=2, default=str))
        return
    table = Table(title=f"Tool usage since {since}")
    for col in ("role", "tool", "calls", "errors", "p50 ms", "p95 ms", "tokens", "$"):
        table.add_column(col)
    for row in data["tools"]:
        table.add_row(
            row["role"],
            row["tool"],
            str(row["calls"]),
            str(row["errors"]),
            "-" if row["p50_ms"] is None else f"{row['p50_ms']:.0f}",
            "-" if row["p95_ms"] is None else f"{row['p95_ms']:.0f}",
            "-" if row["tokens"] is None else str(row["tokens"]),
            "-" if row["cost_usd"] is None else f"{row['cost_usd']:.2f}",
        )
    console.print(table)


@stats_group.command(name="funnel")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@json_output_option
@implements("COM-3077", "COM-600")
def stats_funnel(path: str) -> dict[str, Any]:
    """Anonymized first-run funnel and pipeline health summary from the journal."""
    summary = funnel_summary(Path(path).resolve())
    click.echo(format_funnel_summary(summary))
    return summary


@stats_group.command(name="kpis")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@click.option(
    "--since-hours",
    default=24.0,
    type=float,
    help="Lookback window in hours (default: 24)",
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable JSON output")
@implements("COM-3157", "COM-3166", "COM-3171", "COM-3178")
def stats_kpis(path: str, since_hours: float, as_json: bool) -> None:
    """Coding model, learning loop, Hermes Adaptives, hygiene, and trace-closure KPIs."""
    from src.journal.kpis import collect_all_kpis, format_all_kpis

    project = Path(path).resolve()
    payload = collect_all_kpis(project, since_hours=since_hours)
    if as_json:
        click.echo(json.dumps(payload, indent=2))
        return
    click.echo(format_all_kpis(payload, project_path=project))
