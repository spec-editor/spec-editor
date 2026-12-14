"""CLI commands for Support spec-editor contribution mode (``spec-editor contribution``).

Installation-level settings and usage live under ``~/.spec-editor/``
(or ``$SPEC_EDITOR_HOME`` when set). Contribution mode is off by default.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from src.cli.options import (
    dry_run_option,
    installation_path_option,
    json_output_option,
)
from src.tracing import implements, implements_module

implements_module("COM-2987")

console = Console()

_HOURS_WINDOW_RE = re.compile(
    r"^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]|24):[0-5]\d$"
)


def contribution_home() -> Path:
    """The installation directory ``~/.spec-editor`` (``SPEC_EDITOR_HOME`` overrides)."""
    return Path(os.environ.get("SPEC_EDITOR_HOME") or Path.home() / ".spec-editor")


def contribution_config_path() -> Path:
    """Path to the installation's contribution settings JSON file."""
    return contribution_home() / "contribution.json"


def contribution_usage_path() -> Path:
    """Path to the installation's contribution usage JSON file."""
    return contribution_home() / "contribution_usage.json"


def contribution_queue_path() -> Path:
    """Path to the cached pre-approved contribution queue JSON file."""
    return contribution_home() / "contribution_queue.json"


def default_contribution_config() -> dict[str, Any]:
    """Return the default contribution configuration (off by default)."""
    return {
        "enabled": False,
        "limits": {
            "cpu_share_pct": 25.0,
            "disk_space_gb": 5.0,
            "usage_window_share_pct": 20.0,
            "allowed_hours": "00:00-06:00",
            "account": "",
        },
        "excluded_kinds": [],
    }


def _normalize_kinds(kinds: list[str] | tuple[str, ...]) -> list[str]:
    return sorted(
        {k.strip().lower() for k in kinds if isinstance(k, str) and k.strip()}
    )


@implements("COM-2987")
def load_contribution_config() -> dict[str, Any]:
    """Load persisted contribution settings, falling back to off-by-default values."""
    cfg = default_contribution_config()
    path = contribution_config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    cfg["enabled"] = bool(raw.get("enabled", False))
    raw_limits = raw.get("limits")
    if isinstance(raw_limits, dict):
        for key in cfg["limits"]:
            if key in raw_limits and raw_limits[key] is not None:
                cfg["limits"][key] = raw_limits[key]
    raw_excluded = raw.get("excluded_kinds")
    if isinstance(raw_excluded, list):
        cfg["excluded_kinds"] = _normalize_kinds(raw_excluded)
    return cfg


@implements("COM-2987")
def save_contribution_config(config: dict[str, Any]) -> Path:
    """Persist contribution settings to the installation directory."""
    path = contribution_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


@implements("COM-2987")
def load_contribution_usage() -> dict[str, Any]:
    """Load recorded contribution usage (runs, tokens, subscription window share)."""
    default: dict[str, Any] = {
        "runs": 0,
        "tokens": 0,
        "usage_window_share_pct": 0.0,
        "tasks": [],
    }
    path = contribution_usage_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if not isinstance(raw, dict):
        return default
    tasks = raw.get("tasks")
    return {
        "runs": int(raw.get("runs", 0) or 0),
        "tokens": int(raw.get("tokens", 0) or 0),
        "usage_window_share_pct": float(raw.get("usage_window_share_pct", 0.0) or 0.0),
        "tasks": tasks if isinstance(tasks, list) else [],
    }


@implements("COM-2987")
def load_contribution_queue(queue_path: Path | None = None) -> list[dict[str, Any]]:
    """Load pre-approved contribution tasks from ``queue_path`` or the default cache."""
    path = queue_path or contribution_queue_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("tasks", []) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    return [
        item
        for item in items
        if isinstance(item, dict) and bool(item.get("approved", False))
    ]


def filter_contribution_queue(
    tasks: list[dict[str, Any]], excluded_kinds: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split approved queue tasks into ``(eligible, excluded)`` by excluded task kinds."""
    excluded_set = set(_normalize_kinds(excluded_kinds))
    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for task in tasks:
        kind = str(task.get("kind", "")).strip().lower()
        if kind and kind in excluded_set:
            excluded.append(task)
        else:
            eligible.append(task)
    return eligible, excluded


def _validate_limits(
    *,
    cpu_share: float | None,
    disk_space: float | None,
    usage_window_share: float | None,
    allowed_hours: str | None,
) -> None:
    if cpu_share is not None and not (0 < cpu_share <= 100):
        raise click.BadParameter(
            "CPU share must be greater than 0 and at most 100.",
            param_hint="'--cpu-share'",
        )
    if disk_space is not None and disk_space <= 0:
        raise click.BadParameter(
            "Disk space (GB) must be greater than 0.",
            param_hint="'--disk-space'",
        )
    if usage_window_share is not None and not (0 < usage_window_share <= 100):
        raise click.BadParameter(
            "Subscription usage window share must be greater than 0 and at most 100.",
            param_hint="'--usage-window-share'",
        )
    if allowed_hours is not None and allowed_hours.strip():
        if not _HOURS_WINDOW_RE.match(allowed_hours.strip()):
            raise click.BadParameter(
                "Allowed hours must use HH:MM-HH:MM format (e.g. 22:00-06:00).",
                param_hint="'--allowed-hours'",
            )


def _print_limits(limits: dict[str, Any]) -> None:
    table = Table(title="Contribution Limits")
    table.add_column("Limit", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("CPU share", f"{limits['cpu_share_pct']}%")
    table.add_row("Disk space", f"{limits['disk_space_gb']} GB")
    table.add_row(
        "Subscription usage window share", f"{limits['usage_window_share_pct']}%"
    )
    table.add_row("Allowed hours", limits["allowed_hours"] or "(unrestricted)")
    table.add_row("Account", limits["account"] or "(not set)")
    console.print(table)


@click.group(name="contribution")
def contribution_group() -> None:
    """Manage Support spec-editor contribution mode, limits, queue, and usage."""


@contribution_group.command(name="status")
@json_output_option
@installation_path_option
@implements("COM-2987")
def contribution_status() -> dict[str, Any]:
    """Show contribution mode state, configured limits, and excluded task kinds."""
    cfg = load_contribution_config()
    state = "on" if cfg["enabled"] else "off"
    click.echo(f"Contribution mode: {state}")
    _print_limits(cfg["limits"])
    excluded = ", ".join(cfg["excluded_kinds"]) if cfg["excluded_kinds"] else "(none)"
    click.echo(f"Excluded task kinds: {excluded}")
    return cfg


@contribution_group.command(name="on")
@dry_run_option
@json_output_option
@installation_path_option
@implements("COM-2987")
def contribution_on(dry_run: bool = False) -> dict[str, Any]:
    """Turn contribution mode on."""
    cfg = load_contribution_config()
    cfg["enabled"] = True
    if dry_run:
        click.echo("Dry run: would turn contribution mode on.")
        return {"dry_run": True, **cfg}
    save_contribution_config(cfg)
    click.echo("Contribution mode: on")
    return cfg


@contribution_group.command(name="off")
@dry_run_option
@json_output_option
@installation_path_option
@implements("COM-2987")
def contribution_off(dry_run: bool = False) -> dict[str, Any]:
    """Turn contribution mode off."""
    cfg = load_contribution_config()
    cfg["enabled"] = False
    if dry_run:
        click.echo("Dry run: would turn contribution mode off.")
        return {"dry_run": True, **cfg}
    save_contribution_config(cfg)
    click.echo("Contribution mode: off")
    return cfg


@contribution_group.command(name="limits")
@click.option(
    "--cpu-share",
    type=float,
    default=None,
    help="Maximum share of CPU to use (1-100%%).",
)
@click.option(
    "--disk-space",
    type=float,
    default=None,
    help="Maximum disk space in GB.",
)
@click.option(
    "--usage-window-share",
    type=float,
    default=None,
    help="Maximum share of subscription usage window (1-100%%).",
)
@click.option(
    "--allowed-hours",
    type=str,
    default=None,
    help="Allowed schedule window in HH:MM-HH:MM format (e.g. 22:00-06:00).",
)
@click.option(
    "--account",
    type=str,
    default=None,
    help="Account alias to use for contribution runs.",
)
@dry_run_option
@json_output_option
@installation_path_option
@implements("COM-2987")
def contribution_limits(
    cpu_share: float | None,
    disk_space: float | None,
    usage_window_share: float | None,
    allowed_hours: str | None,
    account: str | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Show or update contribution resource and schedule limits."""
    _validate_limits(
        cpu_share=cpu_share,
        disk_space=disk_space,
        usage_window_share=usage_window_share,
        allowed_hours=allowed_hours,
    )
    cfg = load_contribution_config()
    changed = False
    if cpu_share is not None:
        cfg["limits"]["cpu_share_pct"] = cpu_share
        changed = True
    if disk_space is not None:
        cfg["limits"]["disk_space_gb"] = disk_space
        changed = True
    if usage_window_share is not None:
        cfg["limits"]["usage_window_share_pct"] = usage_window_share
        changed = True
    if allowed_hours is not None:
        cfg["limits"]["allowed_hours"] = allowed_hours.strip()
        changed = True
    if account is not None:
        cfg["limits"]["account"] = account.strip()
        changed = True

    if changed and dry_run:
        click.echo("Dry run: would save contribution limits.")
        _print_limits(cfg["limits"])
        return {"dry_run": True, **cfg}
    if changed:
        save_contribution_config(cfg)
    _print_limits(cfg["limits"])
    return cfg


@contribution_group.command(name="queue")
@click.option(
    "--exclude-kind",
    "exclude_kinds",
    multiple=True,
    help="Exclude a task kind from the contribution queue (repeatable).",
)
@click.option(
    "--include-kind",
    "include_kinds",
    multiple=True,
    help="Re-include a previously excluded task kind (repeatable).",
)
@click.option(
    "--clear-excluded",
    is_flag=True,
    help="Clear all excluded task kinds.",
)
@click.option(
    "--queue-file",
    type=click.Path(path_type=Path),
    default=None,
    help="Path to a contribution queue JSON file.",
)
@dry_run_option
@json_output_option
@installation_path_option
@implements("COM-2987")
def contribution_queue(
    exclude_kinds: tuple[str, ...],
    include_kinds: tuple[str, ...],
    clear_excluded: bool,
    queue_file: Path | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Inspect the pre-approved contribution queue and manage excluded task kinds."""
    cfg = load_contribution_config()
    current = set(cfg["excluded_kinds"])
    changed = False
    if clear_excluded:
        current.clear()
        changed = True
    if exclude_kinds:
        current.update(_normalize_kinds(exclude_kinds))
        changed = True
    if include_kinds:
        current.difference_update(_normalize_kinds(include_kinds))
        changed = True

    updated_excluded = sorted(current)
    if changed and not dry_run:
        cfg["excluded_kinds"] = updated_excluded
        save_contribution_config(cfg)

    approved = load_contribution_queue(queue_file)
    eligible, excluded = filter_contribution_queue(approved, updated_excluded)

    excluded_label = ", ".join(updated_excluded) if updated_excluded else "(none)"
    click.echo(f"Excluded task kinds: {excluded_label}")
    if eligible:
        table = Table(title="Contribution Queue (Approved)")
        table.add_column("ID", style="cyan")
        table.add_column("Kind", style="magenta")
        table.add_column("Title", style="white")
        for task in eligible:
            table.add_row(
                str(task.get("id", "")),
                str(task.get("kind", "")),
                str(task.get("title", "")),
            )
        console.print(table)
    else:
        click.echo("No eligible approved tasks in the contribution queue.")

    result: dict[str, Any] = {
        "excluded_kinds": updated_excluded,
        "tasks": eligible,
        "excluded_count": len(excluded),
        "total_approved": len(approved),
    }
    if dry_run and changed:
        result["dry_run"] = True
    return result


@contribution_group.command(name="usage")
@json_output_option
@installation_path_option
@implements("COM-2987")
def contribution_usage() -> dict[str, Any]:
    """Display contribution activity and resource usage (runs, tokens, window share)."""
    usage = load_contribution_usage()
    table = Table(title="Contribution Usage")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Runs", str(usage["runs"]))
    table.add_row("Tokens", str(usage["tokens"]))
    table.add_row(
        "Subscription usage window share", f"{usage['usage_window_share_pct']}%"
    )
    console.print(table)
    return usage


@implements("COM-2987")
def configure_contribution_cli(cli_group: click.Group) -> click.Group:
    """Register the contribution CLI command group on ``cli_group``.

    Compatible with ``SpecEditorPlugin.register_cli_commands(self, cli_group)``.
    """
    cli_group.add_command(contribution_group)
    return contribution_group
