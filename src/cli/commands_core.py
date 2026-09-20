"""CLI subcommand."""

import os
import sys
from collections import defaultdict
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from src.cli.commands import _BUILTIN_METHODOLOGIES, cli, console
from src.config.methodology import load_methodology
from src.mcp.metrics import MetricsReport, compute_metrics
from src.mcp.validator import ValidationReport, validate
from src.storage.filesystem import FilesystemStorage

# ======================================================================
# check_environment — shared pre-flight validation
# ======================================================================


def check_environment(
    project_path: Path,
    *,
    require_redis: bool = False,
    require_spec_editor_bin: bool = True,
) -> bool:
    """Validate the environment before running commands.

    Checks that critical dependencies are available.  Prints ERROR for
    critical problems and WARN for non-critical ones.  Returns True if
    safe to proceed, False if ``SystemExit`` has already been raised.

    Callers that need different criticality can catch SystemExit and
    convert to a warning.
    """
    errors: list[str] = []
    warnings: list[str] = []

    # ── 1. spec-editor binary (needed to spawn agent subprocesses) ──
    if require_spec_editor_bin:
        spec_bin = Path(sys.executable).parent / "spec-editor"
        if not spec_bin.is_file():
            errors.append(
                f"spec-editor binary not found at {spec_bin} — "
                f"agent subprocesses cannot be spawned"
            )
        elif not os.access(spec_bin, os.X_OK):
            errors.append(
                f"spec-editor at {spec_bin} is not executable"
            )

    # ── 2. Redis connectivity ──
    redis_ok = False
    try:
        import redis

        r = redis.from_url("redis://127.0.0.1:6379", socket_connect_timeout=2)
        r.ping()
        r.close()
        redis_ok = True
    except Exception:
        pass

    if require_redis and not redis_ok:
        errors.append("Redis is not reachable at 127.0.0.1:6379 — agent task queues won't work")
    elif not redis_ok:
        warnings.append("Redis is not reachable at 127.0.0.1:6379 — agent task queues won't work")

    # ── 3. methodology.yaml ──
    from src.config.engine import resolve_project_path

    resolved = resolve_project_path(project_path)
    if resolved is not None:
        project_path = resolved
    method_path = project_path / "methodology.yaml"
    if not method_path.exists():
        warnings.append(f"methodology.yaml not found in {project_path}")

    # ── Report ──
    section = bool(errors) or bool(warnings)
    if section:
        console.print()
        console.print("[bold]Environment check[/bold]")

    for msg in errors:
        console.print(f"  [red]ERROR[/red]  {msg}")
    for msg in warnings:
        console.print(f"  [yellow]WARN[/yellow]   {msg}")

    if errors:
        console.print()
        console.print("[red]Critical errors found — cannot continue.[/red]")
        raise SystemExit(1)

    if section:
        console.print()

    return True


@cli.command()
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option("--strict", is_flag=True, help="Strict mode (warnings → errors)")
def validate_cmd(path: str, strict: bool) -> None:
    """Validate the specification."""
    from src.config.engine import resolve_project_path

    project_path = Path(path).resolve()
    resolved = resolve_project_path(project_path)
    if resolved is not None:
        project_path = resolved
    method_path = project_path / "methodology.yaml"

    if not method_path.exists():
        console.print(
            "[red]Error:[/red] methodology.yaml not found. Run 'spec-editor init'."
        )
        raise SystemExit(1)

    console.print(f"[bold]Validating specification[/bold] at {project_path}")
    console.print()

    # Step 1: Load methodology
    method = load_methodology(method_path)
    aspect_names = ", ".join(a.name for a in method.aspects)
    console.print(f"  [dim]Methodology:[/dim] {method.name} v{method.version}")
    console.print(f"  [dim]Aspects:[/dim] {aspect_names}")

    # Step 2: Read elements
    storage = FilesystemStorage(project_path)
    all_summaries = storage.list_all()
    elem_count = len(all_summaries)
    console.print(f"  [dim]Elements found:[/dim] {elem_count}")
    console.print()

    # Step 3: Run validation
    report: ValidationReport = validate(storage, method)

    # Categorise errors by what they check
    def _cat(field: str | None) -> str:
        if field is None:
            return "read"
        if field == "id":
            return "duplicates"
        if field in ("aspect", "element_type"):
            return "methodology types"
        if field == "title":
            return "required fields"
        if field in ("parent", "children"):
            return "parent/children refs"
        if field and field.startswith("relationships"):
            return "relationship types"
        return "other"

    err_by_cat: dict[str, list] = defaultdict(list)
    warn_by_cat: dict[str, list] = defaultdict(list)
    for e in report.errors:
        err_by_cat[_cat(e.field)].append(e)
    for w in report.warnings:
        warn_by_cat[_cat(w.field)].append(w)

    # Step 4: Show checklist
    checks = [
        ("read", "Elements readable"),
        ("duplicates", "No duplicate IDs"),
        ("required fields", "Required fields (aspect, type, title)"),
        ("parent/children refs", "Parent/children references"),
        ("relationship types", "Relationship types vs methodology"),
        ("methodology types", "Aspect & element types vs methodology"),
    ]

    for cat, label in checks:
        errors = err_by_cat.get(cat, [])
        warnings = warn_by_cat.get(cat, [])
        if not errors and not warnings:
            console.print(f"  [green]OK[/green]    {label}")
        elif errors:
            console.print(f"  [red]FAIL[/red]  {label} ({len(errors)} errors)")
        else:
            console.print(
                f"  [yellow]WARN[/yellow]  {label} ({len(warnings)} warnings)"
            )

    console.print()

    # Step 5: Show details for failures
    if report.errors:
        console.print("[red]Errors:[/red]")
        for err in report.errors:
            loc = f"{err.element_id}:{err.field}" if err.element_id else "-"
            console.print(f"  [red]X[/red] [{loc}] {err.message}")

    if report.warnings:
        console.print()
        console.print("[yellow]Warnings:[/yellow]")
        for warn in report.warnings:
            loc = f"{warn.element_id}:{warn.field}" if warn.element_id else "-"
            console.print(f"  [yellow]![/yellow] [{loc}] {warn.message}")

    console.print()
    if report.passed and not report.warnings:
        console.print(f"[green]Passed. {elem_count} elements, no errors.[/green]")
    elif report.passed:
        console.print(
            f"[yellow]Passed with {len(report.warnings)} warning(s).[/yellow]"
        )
    else:
        console.print(
            f"[red]Failed: {len(report.errors)} error(s), "
            f"{len(report.warnings)} warning(s).[/red]"
        )


# ======================================================================
# status
# ======================================================================


@cli.command()
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option("--aspect", "-a", default=None, help="Show only the specified aspect")
@click.option("--metrics", "-m", is_flag=True, help="Show metrics")
def status_cmd(path: str, aspect: str | None, metrics: bool) -> None:
    """Show the state of the specification."""
    project_path = Path(path).resolve()

    # Pre-flight environment check (spec-editor binary is critical)
    check_environment(project_path, require_redis=False)
    storage = FilesystemStorage(project_path)

    if metrics:
        _show_metrics(storage)

    if aspect:
        elements = storage.list_aspect(aspect)
    else:
        elements = storage.list_all()

    table = Table(title=f"Specification elements ({len(elements)})")
    table.add_column("ID", style="cyan")
    table.add_column("Title", style="white")
    table.add_column("Aspect", style="green")
    table.add_column("Type", style="blue")
    table.add_column("Status", style="yellow")
    table.add_column("Parent", style="dim")

    for el in sorted(elements, key=lambda e: (e.aspect, e.id)):
        table.add_row(
            el.id,
            el.title,
            el.aspect,
            el.element_type,
            el.status.value,
            el.parent or "-",
        )

    console.print(table)


def _show_metrics(storage: FilesystemStorage) -> None:
    report: MetricsReport = compute_metrics(storage)

    table = Table(title="Connectivity metrics")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Total elements", str(report.total_elements))
    table.add_row("Total relationships", str(report.total_relationships))
    table.add_row("Cross-aspect relationships", str(report.cross_aspect_relationships))
    table.add_row("Connectivity index", f"{report.connectivity_index:.4f}")
    table.add_row("Orphan elements", str(report.orphan_elements))
    table.add_row("Coverage (confirmed)", f"{report.coverage_ratio:.2%}")
    console.print(table)

    if report.aspects:
        aspect_table = Table(title="By aspect")
        aspect_table.add_column("Aspect")
        aspect_table.add_column("Elements")
        for name, count in sorted(report.aspects.items()):
            aspect_table.add_row(name, str(count))
        console.print(aspect_table)




def _print_log(log_file: Path, lines: int = 0) -> None:
    """Print all (or last N) lines from a dialogue log file."""
    import json

    with open(log_file, encoding="utf-8") as f:
        if lines > 0:
            all_lines = f.readlines()
            for line in all_lines[-lines:]:
                try:
                    entry = json.loads(line)
                    _print_entry(entry)
                except json.JSONDecodeError:
                    console.print(line.rstrip())
        else:
            for line in f:
                try:
                    entry = json.loads(line)
                    _print_entry(entry)
                except json.JSONDecodeError:
                    console.print(line.rstrip())


def _print_entry(entry):
    """Print a single log entry."""
    ts = entry.get("timestamp", "")[:19]
    agent = entry.get("agent", "?")
    # Handle trace entries (detailed tool-call logging)
    if "trace" in entry:
        console.print(f"[dim]{ts}[/dim] {entry['trace']}")
        return

    if "decision" in entry:
        reason = entry.get("reason", "")
        decision = entry.get("decision", "")
        if decision == "TERMINATED":
            # Pretty completion summary
            console.print(f"\n[bold green]═══   ═══[/bold green]")
            for line in reason.split("\n"):
                console.print(f"  {line}")
            console.print()
        elif decision == "health_check":
            console.print(f"[dim]{ts}[/dim] [{agent}] {reason[:120]}")
        else:
            console.print(
                f"[yellow]{ts}[/yellow] [bold]{entry['agent']}: {entry['decision']}[/bold]"
                f" — {reason[:200]}"
            )
    else:
        content = entry.get("content", "") or ""
        tools = entry.get("tool_calls", [])
        # Format tool_calls compactly
        tool_parts = []
        for tc in tools:
            if isinstance(tc, dict):
                name = tc.get("name", "?")
                args = tc.get("args", {})
            else:
                name = str(tc)
                args = {}
            if args:
                # Show arguments inline: write_element(id=MOD-042, title=...)
                arg_str = ", ".join(f"{k}={v}" for k, v in args.items())
                tool_parts.append(f"{name}({arg_str})")
            else:
                tool_parts.append(name)

        # Main output: timestamp + agent + content
        content_short = content[:200].replace("\n", " ")
        console.print(f"[dim]{ts}[/dim] [{agent}] {content_short}")

        if tool_parts:
            # Tools on the next line with indentation
            tools_str = " | ".join(tool_parts[:8])  # max 8 tools
            if len(tool_parts) > 8:
                tools_str += f" | +{len(tool_parts) - 8} more"
            console.print(f"     [dim]↳ {tools_str}[/dim]")
