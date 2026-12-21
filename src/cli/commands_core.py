"""CLI subcommand."""

import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import click
from rich.table import Table

from src.cli.commands import cli, console
from src.cli.options import dry_run_option, json_output_option
from src.config.layered_settings import read_project_settings, write_project_settings
from src.config.methodology import load_methodology
from src.mcp.validator import ValidationReport, validate
from src.storage.filesystem import FilesystemStorage, shared_storage
from src.tracing import implements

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
            errors.append(f"spec-editor at {spec_bin} is not executable")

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
        errors.append(
            "Redis is not reachable at 127.0.0.1:6379 — agent task queues won't work"
        )
    elif not redis_ok:
        warnings.append(
            "Redis is not reachable at 127.0.0.1:6379 — agent task queues won't work"
        )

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


@implements("COM-410")
def _relocate_via_server_or_local(
    project_path: Path, storage: Any, aspect: str | None
) -> dict:
    """``validate --fix``: the running MCP server moves the files when one runs."""
    import http.client
    import json

    from src.cli.commands_ui import _find_mcp
    from src.storage.filesystem import relocate_summary

    port = _find_mcp(project_path)
    if port is not None:
        args = {"command": "relocate_elements", "project_path": str(project_path)}
        if aspect:
            args["aspect"] = aspect
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "spec_editor_system", "arguments": args},
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        try:
            conn.request("POST", "/mcp", body, {"Content-Type": "application/json"})
            payload = json.loads(conn.getresponse().read())
            result = payload.get("result") or {}
            if not result.get("isError"):
                return json.loads(result["content"][0]["text"])
        except (OSError, ValueError, KeyError, IndexError, http.client.HTTPException):
            pass
        finally:
            conn.close()
    return relocate_summary(storage, aspect=aspect)


@implements("COM-2898", "COM-2898.enforce_validate_strict")
def enforce_validate_strict(report: ValidationReport, strict: bool = False) -> int:
    """Return the CLI exit code for a validation report under ``--strict``."""
    if not report.passed or report.errors or (strict and report.warnings):
        return 1
    return 0


def _validate_json(
    path: str,
    strict: bool,
    scope: str,
    fix: bool = False,
    aspect: str | None = None,
    dry_run: bool = False,
) -> None:
    import json

    from src.config.engine import resolve_project_path

    out: dict = {}
    code = 0
    project_path = Path(path).resolve()
    if scope in ("model", "all"):
        resolved = resolve_project_path(project_path)
        root = resolved if resolved is not None else project_path
        method_path = root / "methodology.yaml"
        if not method_path.exists():
            click.echo(json.dumps({"error": "methodology.yaml not found"}))
            raise SystemExit(1)
        storage = shared_storage(root)
        if fix and not dry_run:
            from src.storage.code_locations import sync_code_locations

            _relocate_via_server_or_local(root, storage, aspect)
            sync_summary = sync_code_locations(storage, root, drop_missing=False)
            out["repointed"] = sync_summary["repointed"]
        report = validate(storage, load_methodology(method_path))
        out["model"] = {
            "passed": report.passed,
            "errors": [
                {"element_id": e.element_id, "field": e.field, "message": e.message}
                for e in report.errors
            ],
            "warnings": [
                {"element_id": w.element_id, "field": w.field, "message": w.message}
                for w in report.warnings
            ],
        }
        if enforce_validate_strict(report, strict=strict):
            code = 1
    if scope in ("links", "all"):
        from src.link_drift import validate_links

        lr = validate_links(repo_root=project_path, strict=strict)
        out["links"] = [
            {"address": c.address, "reason": c.reason, "detail": c.detail}
            for c in lr.cases
        ]
        if strict and lr.cases:
            code = lr.exit_code
    click.echo(json.dumps(out, ensure_ascii=False))
    if code:
        raise SystemExit(code)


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
@click.option(
    "--scope",
    type=click.Choice(["model", "links", "all"]),
    default="model",
    show_default=True,
    help="What to validate: the model, @implements links, or both",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option(
    "--fix",
    is_flag=True,
    help="Move misplaced element files onto their parent-chain paths and repair moved code paths",
)
@click.option(
    "--aspect",
    default=None,
    help="With --fix: only move elements of this aspect",
)
@click.option(
    "--dry-run", is_flag=True, help="With --fix: list the moves and move nothing"
)
@implements("DSC-017", "COM-410", "COM-600", "COM-1803", "COM-2898")
def validate_cmd(
    path: str,
    strict: bool,
    scope: str,
    json_output: bool,
    fix: bool,
    aspect: str | None,
    dry_run: bool,
) -> None:
    """Validate the specification (model and/or code links)."""
    if aspect and not fix:
        raise click.UsageError("--aspect requires --fix")
    if json_output:
        _validate_json(path, strict, scope, fix=fix, aspect=aspect, dry_run=dry_run)
        return
    if scope in ("links", "all"):
        _validate_links(path, strict)
    if scope == "links":
        return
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
    storage = shared_storage(project_path)
    if fix:
        if dry_run:
            from src.storage.filesystem import relocate_summary

            summary = relocate_summary(storage, aspect=aspect, dry_run=True)
        else:
            summary = _relocate_via_server_or_local(project_path, storage, aspect)
        verb = "would move" if dry_run else "moved"
        for m in summary["moved"]:
            console.print(
                f"  [green]{verb}[/green] {m['id']}: {m['from']} -> {m['to']}"
            )
        console.print(f"  [dim]Files moved:[/dim] {len(summary['moved'])}")
        for k in summary["skipped"]:
            console.print(f"  [yellow]skipped[/yellow] {k['id']}: {k['reason']}")
        if summary["undo"]:
            console.print("  [dim]Undo (rename under aspects/):[/dim]")
            for u in summary["undo"]:
                console.print(f"    {u['from']} -> {u['to']}")
        if not dry_run:
            from src.storage.code_locations import sync_code_locations

            sync_summary = sync_code_locations(
                storage, project_path, drop_missing=False
            )
            for eid, mapping in sync_summary["repointed"].items():
                for old_path, new_path in mapping.items():
                    console.print(
                        f"  [green]repointed[/green] {eid}: {old_path} -> {new_path}"
                    )
            if sync_summary["repointed"]:
                repointed_count = sum(
                    len(m) for m in sync_summary["repointed"].values()
                )
                console.print(f"  [dim]Code paths repointed:[/dim] {repointed_count}")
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
    exit_code = enforce_validate_strict(report, strict=strict)
    if report.passed and not report.warnings:
        console.print(f"[green]Passed. {elem_count} elements, no errors.[/green]")
    elif exit_code == 0:
        console.print(
            f"[yellow]Passed with {len(report.warnings)} warning(s).[/yellow]"
        )
    else:
        console.print(
            f"[red]Failed: {len(report.errors)} error(s), "
            f"{len(report.warnings)} warning(s).[/red]"
        )
    if exit_code:
        raise SystemExit(exit_code)


# ======================================================================
# validate-links
# ======================================================================


def _validate_links(path: str, strict: bool) -> None:
    """Check @implements links for drift against the model and the code."""
    from src.link_drift import validate_links

    project_path = Path(path).resolve()
    report = validate_links(repo_root=project_path, strict=strict)

    if not report.cases:
        console.print("[green]No link drift found.[/green]")
        return

    for case in report.cases:
        console.print(
            f"  [red]DRIFT[/red] [{case.address}] {case.reason}: {case.detail}"
        )

    if strict:
        console.print(f"[red]Failed: {len(report.cases)} drift case(s).[/red]")
        raise SystemExit(report.exit_code)
    console.print(f"[yellow]{len(report.cases)} drift case(s) found.[/yellow]")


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
@click.option(
    "--aspect", "-a", default=None, help="With --list: only the specified aspect"
)
@click.option("--list", "list_elements", is_flag=True, help="List the elements")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def status_cmd(
    path: str,
    aspect: str | None,
    list_elements: bool,
    json_output: bool,
) -> None:
    """Show the state of the specification."""
    from src.cli.commands import suppress_cli_debug_logs
    from src.mcp.restart import format_pipeline_lifecycle, report_pipeline_lifecycle

    # Log lines carry element ids: keep them off the summary's stdout.
    suppress_cli_debug_logs()
    project_path = Path(path).resolve()
    lifecycle = report_pipeline_lifecycle(project_path)
    if not json_output:
        # COM-2621: the pipeline lifecycle state and the running warm-up step.
        console.print(format_pipeline_lifecycle(lifecycle), markup=False)
        # Pre-flight environment check (spec-editor binary is critical)
        check_environment(project_path, require_redis=False)
    storage = shared_storage(project_path)
    summary = _status_summary(project_path, lifecycle, storage)

    if json_output:
        import json

        if list_elements:
            summary["elements"] = _element_rows(storage, aspect)
        click.echo(json.dumps(summary, ensure_ascii=False, indent=2))
        return

    print_status_summary(summary)
    if list_elements:
        print_element_list(_element_rows(storage, aspect))
    print_ui_link(project_path)


@implements("COM-2996", "COM-2996.show_feedback_widget_status")
def show_feedback_widget_status(project_path: str | Path) -> dict[str, Any]:
    """Return the resolved product feedback widget setting (off by default)."""
    settings = read_project_settings(project_path)
    raw: Any = settings.get("feedback_widget")
    enabled = False
    location = "footer"
    public_endpoint = ""

    if isinstance(raw, bool):
        enabled = raw
    elif isinstance(raw, dict):
        enabled = bool(raw.get("enabled", False))
        raw_loc = raw.get("location") or raw.get("placement") or "footer"
        location = str(raw_loc).strip() or "footer"
        raw_ep = raw.get("public_endpoint") or raw.get("endpoint") or ""
        public_endpoint = str(raw_ep).strip().rstrip("/")
    elif raw is not None:
        enabled = bool(raw)

    return {
        "enabled": enabled,
        "state": "on" if enabled else "off",
        "location": location,
        "public_endpoint": public_endpoint,
    }


def _trigger_product_feedback_widget_sync(project_path: Path) -> Any:
    """Invoke the commercial plugin's widget sync command when registered."""
    from src.mcp.system_tools import _get_plugin_system_commands

    try:
        handler = _get_plugin_system_commands().get("sync_product_feedback_widget")
    except Exception:
        return None
    if callable(handler):
        return handler({"project_path": str(project_path)})
    return None


@cli.command("widget")
@click.argument(
    "state",
    required=False,
    default=None,
    type=click.Choice(["on", "off"], case_sensitive=False),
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
    "--location",
    default=None,
    help="Where to place the widget button (default: footer)",
)
@click.option(
    "--endpoint",
    "public_endpoint",
    default=None,
    help="Public endpoint URL for the product feedback widget",
)
@dry_run_option
@json_output_option
@implements("COM-2996", "COM-2996.toggle_product_feedback_widget", "COM-600")
def toggle_product_feedback_widget(
    state: str | None,
    path: str,
    location: str | None,
    public_endpoint: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    """Show or toggle the product feedback widget for this project."""
    from src.cli.commands_agents import (
        PLUGIN_MISSING_EXIT,
        PLUGIN_MISSING_NOTICE,
        commercial_plugin_present,
    )

    if not commercial_plugin_present():
        click.echo(PLUGIN_MISSING_NOTICE)
        raise SystemExit(PLUGIN_MISSING_EXIT)

    project_path = Path(path).resolve()
    current = show_feedback_widget_status(project_path)

    if state is None and location is None and public_endpoint is None:
        details = [f"location: {current['location']}"]
        if current["public_endpoint"]:
            details.append(f"endpoint: {current['public_endpoint']}")
        click.echo(
            f"Product feedback widget: {current['state']} ({', '.join(details)})"
        )
        click.echo("Turn on:  spec-editor widget on")
        click.echo("Turn off: spec-editor widget off")
        return current

    new_enabled = (state.lower() == "on") if state is not None else current["enabled"]
    new_location = (
        location.strip()
        if location is not None and location.strip()
        else current["location"]
    )
    new_endpoint = (
        public_endpoint.strip().rstrip("/")
        if public_endpoint is not None
        else current["public_endpoint"]
    )

    settings = read_project_settings(project_path)
    existing_raw = settings.get("feedback_widget")
    new_cfg: dict[str, Any] = (
        dict(existing_raw) if isinstance(existing_raw, dict) else {}
    )
    new_cfg["enabled"] = new_enabled
    new_cfg["location"] = new_location
    if public_endpoint is not None:
        if new_endpoint:
            new_cfg["public_endpoint"] = new_endpoint
        else:
            new_cfg.pop("public_endpoint", None)

    state_word = "on" if new_enabled else "off"
    if dry_run:
        click.echo(
            f"[dry-run] Would set product feedback widget to {state_word} "
            f"(location: {new_location})"
        )
        return {
            "enabled": new_enabled,
            "state": state_word,
            "location": new_location,
            "public_endpoint": new_cfg.get("public_endpoint", ""),
            "dry_run": True,
        }

    settings["feedback_widget"] = new_cfg
    write_project_settings(project_path, settings)
    sync_result = _trigger_product_feedback_widget_sync(project_path)
    click.echo(f"Product feedback widget: {state_word} (location: {new_location})")
    return {
        "enabled": new_enabled,
        "state": state_word,
        "location": new_location,
        "public_endpoint": new_cfg.get("public_endpoint", ""),
        "synced": sync_result is not None,
    }


def _fast_status_metrics(
    storage: FilesystemStorage,
) -> tuple[dict[str, int], dict[str, int], dict[str, Any]]:
    """Compute status summary counts and metrics from cached element summaries alone."""
    summaries = storage.list_all()
    total_elements = len(summaries)
    if total_elements == 0:
        return (
            {},
            {},
            {
                "total_elements": 0,
                "total_relationships": 0,
                "cross_aspect_relationships": 0,
                "connectivity_index": 0.0,
                "orphan_elements": 0,
                "coverage_ratio": 0.0,
            },
        )
    aspect_by_id = {s.id: s.aspect for s in summaries}
    by_status: dict[str, int] = defaultdict(int)
    by_aspect: dict[str, int] = defaultdict(int)
    total_relationships = 0
    cross_aspect_relationships = 0
    orphan_elements = 0
    for s in summaries:
        by_status[s.status.value] += 1
        by_aspect[s.aspect] += 1
        total_relationships += (
            int(bool(s.parent))
            + len(s.children)
            + sum(len(entries) for entries in s.relationships.values())
        )
        for entries in s.relationships.values():
            for entry in entries:
                target_aspect = aspect_by_id.get(entry.target)
                if target_aspect is not None and target_aspect != s.aspect:
                    cross_aspect_relationships += 1
        if (
            not s.id.startswith("SRC-")
            and s.status.value != "deprecated"
            and not s.parent
            and not s.children
            and not s.relationships
        ):
            orphan_elements += 1
    covered = (
        by_status.get("reviewed", 0)
        + by_status.get("tested", 0)
        + by_status.get("confirmed", 0)
    )
    return (
        dict(sorted(by_status.items())),
        dict(sorted(by_aspect.items())),
        {
            "total_elements": total_elements,
            "total_relationships": total_relationships,
            "cross_aspect_relationships": cross_aspect_relationships,
            "connectivity_index": round(cross_aspect_relationships / total_elements, 4),
            "orphan_elements": orphan_elements,
            "coverage_ratio": round(covered / total_elements, 4),
        },
    )


@implements("COM-2804", "COM-2804.print_status_summary")
def _status_summary(
    project_path: Path, lifecycle: dict[str, Any], storage: FilesystemStorage
) -> dict[str, Any]:
    """The status summary: counts and metrics only, never an element id."""
    elements_by_status, elements_by_aspect, metrics = _fast_status_metrics(storage)
    return {
        "project": str(project_path),
        "pipeline": lifecycle,
        "feedback_widget": show_feedback_widget_status(project_path),
        "elements_by_status": elements_by_status,
        "elements_by_aspect": elements_by_aspect,
        "metrics": metrics,
    }


@implements("COM-2804", "COM-2804.print_status_summary")
def print_status_summary(summary: dict[str, Any]) -> None:
    """Print the project, the metrics and the counts by status and by aspect."""
    console.print(
        f"Project: {summary['project']}",
        markup=False,
        highlight=False,
        soft_wrap=True,
    )
    widget = summary.get("feedback_widget")
    if isinstance(widget, dict):
        state = "on" if widget.get("enabled") else "off"
        details: list[str] = []
        if widget.get("enabled"):
            details.append(f"location: {widget.get('location') or 'footer'}")
            if widget.get("public_endpoint"):
                details.append(f"endpoint: {widget['public_endpoint']}")
        suffix = f" ({', '.join(details)})" if details else ""
        console.print(
            f"Product feedback widget: {state}{suffix}",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
    metrics = summary["metrics"]
    table = Table(title="Connectivity metrics")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Total elements", str(metrics["total_elements"]))
    table.add_row("Total relationships", str(metrics["total_relationships"]))
    table.add_row(
        "Cross-aspect relationships", str(metrics["cross_aspect_relationships"])
    )
    table.add_row("Connectivity index", f"{metrics['connectivity_index']:.4f}")
    table.add_row("Orphan elements", str(metrics["orphan_elements"]))
    by_status = summary.get("elements_by_status") or {}
    covered_statuses = [
        status
        for status in ("reviewed", "tested", "confirmed")
        if by_status.get(status, 0) > 0
    ]
    coverage_label = (
        f"Coverage ({', '.join(covered_statuses)})"
        if covered_statuses
        else "Coverage (reviewed+)"
    )
    table.add_row(coverage_label, f"{metrics['coverage_ratio']:.2%}")
    console.print(table)

    for label, key in (
        ("status", "elements_by_status"),
        ("aspect", "elements_by_aspect"),
    ):
        if not summary[key]:
            continue
        counts = Table(title=f"By {label}")
        counts.add_column(label.capitalize())
        counts.add_column("Elements")
        for name, count in summary[key].items():
            counts.add_row(name, str(count))
        console.print(counts)


@implements("COM-2805", "COM-2805.print_element_list")
def _element_rows(storage: FilesystemStorage, aspect: str | None) -> list[dict]:
    """The listed elements, narrowed to ``aspect``, sorted by aspect and id."""
    items = storage.list_aspect(aspect) if aspect else storage.list_all()
    return [
        {
            "id": e.id,
            "title": e.title,
            "aspect": e.aspect,
            "type": e.element_type,
            "status": e.status.value,
            "parent": e.parent,
        }
        for e in sorted(items, key=lambda e: (e.aspect, e.id))
    ]


@implements("COM-2805", "COM-2805.print_element_list")
def print_element_list(rows: list[dict]) -> None:
    """Print the element table requested with ``status --list``."""
    table = Table(title=f"Specification elements ({len(rows)})")
    table.add_column("ID", style="cyan")
    table.add_column("Title", style="white")
    table.add_column("Aspect", style="green")
    table.add_column("Type", style="blue")
    table.add_column("Status", style="yellow")
    table.add_column("Parent", style="dim")

    for row in rows:
        table.add_row(
            row["id"],
            row["title"],
            row["aspect"],
            row["type"],
            row["status"],
            row["parent"] or "-",
        )

    console.print(table)


UI_HOST = "127.0.0.1"


def _ui_running(port: int, host: str = UI_HOST) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def ui_port(project_path: str | Path) -> int:
    """The web UI port of ``project_path``, read from its registry record (COM-2056)."""
    from src.config.project_registry import project_ports

    return project_ports(project_path)["ui"]


@implements("COM-1349")
def print_ui_link(project_path: str | Path) -> None:
    """Print the web interface line with a running / not running state."""
    port = ui_port(project_path)
    state = "running" if _ui_running(port) else "not running"
    console.print(
        f"Web interface: spec-editor ui → http://{UI_HOST}:{port} ({state})",
        markup=False,
        highlight=False,
    )
