"""CLI subcommand: ``spec-editor impact`` — report elements affected by code changes."""

from __future__ import annotations

import json
from pathlib import Path

import click

from src.cli.commands import cli
from src.code_index.impact import impact_report
from src.config.engine import resolve_project_path
from src.tracing import implements, implements_module

implements_module(
    "COM-2973",
    note="Open-core CLI impact command reporting code-vs-model drift.",
)


def _resolve_project(path: str) -> Path:
    project_path = Path(path).resolve()
    resolved = resolve_project_path(project_path)
    return resolved if resolved is not None else project_path


@cli.command(name="impact")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option(
    "--since",
    default="HEAD",
    show_default=True,
    help="Git revision to compare the working tree against (e.g. HEAD~1, main)",
)
@click.option(
    "--fail-on-unchanged",
    "--strict",
    "fail_on_unchanged",
    is_flag=True,
    help="Exit with a non-zero status when any affected element is unchanged",
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    help="Output the impact report as JSON",
)
@implements("COM-2973", "COM-2973.impact_cmd")
def impact_cmd(
    path: str,
    since: str,
    fail_on_unchanged: bool,
    json_output: bool,
) -> None:
    """Report model elements whose code changed since a git revision."""
    root = _resolve_project(path)
    report = impact_report(root, since=since)

    if "error" in report:
        if json_output:
            click.echo(json.dumps(report, ensure_ascii=False))
        else:
            click.echo(f"Error: {report['error']}", err=True)
        raise SystemExit(1)

    if json_output:
        click.echo(json.dumps(report, ensure_ascii=False))
    else:
        elements = report.get("elements") or []
        if not elements:
            click.echo(f"No affected elements since {report['since']}.")
        else:
            for row in elements:
                files = ", ".join(row.get("matched_files") or [])
                matched_by = ", ".join(row.get("matched_by") or [])
                title = row.get("title") or ""
                label = f"{row['id']} ({title})" if title else row["id"]
                if row.get("status") == "unchanged":
                    click.echo(
                        f"WARNING: {label}: code changed, element unchanged"
                        f" [{matched_by}: {files}]"
                    )
                else:
                    click.echo(
                        f"UPDATED: {label}: updated [{matched_by}: {files}]"
                    )
            summary = report["summary"]
            click.echo(
                f"Summary: {summary['affected']} affected"
                f" ({summary['unchanged']} unchanged, {summary['updated']} updated)"
                f" across {summary['changed_files']} changed files"
                f" since {report['since']}."
            )

    if fail_on_unchanged and report.get("unchanged"):
        raise SystemExit(1)
