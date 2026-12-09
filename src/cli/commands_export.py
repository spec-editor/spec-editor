"""CLI subcommand."""

from pathlib import Path

import click

from src.cli.commands import cli
from src.cli.commands_export_helpers import (
    _export_compliance,
    _export_html,
    _export_jira,
    _export_openapi,
    _export_srs,
    _export_trlc,
)
from src.storage.filesystem import shared_storage
from src.tracing import implements


@cli.group(invoke_without_command=True)
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (default: current directory)",
)
@click.option(
    "--output",
    "-o",
    default=None,
    type=click.Path(),
    help="Output file (default: stdout)",
)
@click.option(
    "--template",
    default=None,
    type=click.Path(),
    help="SRS template YAML (default: built-in)",
)
@click.option(
    "--format",
    "-f",
    "format",
    default="srs",
    type=click.Choice(["srs", "html", "trlc", "openapi", "jira", "compliance"]),
    help="Export format",
)
@click.option(
    "--json", "json_output", is_flag=True, help="Output a JSON result summary"
)
@click.option(
    "--dry-run", is_flag=True, help="Name the export target and write nothing"
)
@click.pass_context
@implements("DSC-007", "COM-600", "COM-2896")
def export(
    ctx: click.Context,
    path: str,
    output: str | None,
    template: str,
    format: str = "srs",
    json_output: bool = False,
    dry_run: bool = False,
) -> None:
    """Export the specification to various formats.

    Supported formats:
      srs      — IEEE 830 SRS document (Markdown)
      html     — Styled HTML with relationships (srs_style.j2)
      trlc     — TRLC requirements-as-code (BMW-compatible)
      openapi  — OpenAPI 3.0 YAML (api-first methodology)
      jira     — Jira CSV for sprint backlog import (agile methodology)
      compliance — Compliance traceability matrix XLSX (regulatory methodology)


    """

    if ctx.invoked_subcommand:
        return
    if dry_run:
        target = str(Path(output).resolve()) if output else "stdout"
        if json_output:
            import json

            click.echo(
                json.dumps({"dry_run": True, "format": format, "would_write": target})
            )
        else:
            click.echo(f"Dry run: would export {format} to {target}")
        return
    project_path = Path(path).resolve()
    storage = shared_storage(project_path)

    if json_output:
        import contextlib
        import io
        import json as _json

        buf = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(buf):
            try:
                _run_export(storage, project_path, output, template, format)
            except SystemExit as exc:
                code = (
                    exc.code if isinstance(exc.code, int) else int(exc.code is not None)
                )
            except click.ClickException as exc:
                buf.write(f"Error: {exc.format_message()}\n")
                code = exc.exit_code
        click.echo(
            _json.dumps(
                {
                    "ok": code == 0,
                    "format": format,
                    "output": output,
                    "stdout": buf.getvalue(),
                },
                ensure_ascii=False,
            )
        )
        if code:
            raise SystemExit(code)
        return
    _run_export(storage, project_path, output, template, format)


def _run_export(storage, project_path, output, template, format) -> None:

    if format == "html":
        _export_html(storage, project_path, output)
    elif format == "trlc":
        _export_trlc(storage, project_path, output)
    elif format == "openapi":
        _export_openapi(storage, project_path, output)
    elif format == "jira":
        _export_jira(storage, project_path, output)
    elif format == "compliance":
        _export_compliance(storage, project_path, output)
    else:
        # Resolve SRS template: use provided, project-local, or built-in
        if not template:
            template = project_path / "srs_template.yaml"
            if not template.exists():
                from importlib import resources

                template = resources.files("data") / "srs_template.yaml"
        _export_srs(storage, project_path, output, str(template))
