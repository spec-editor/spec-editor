"""CLI: ``spec-editor memory`` — the owner's write_approval queue for role MEMORY.

COM-053 requires every role-MEMORY entry an agent writes to land ``pending``
and stay out of the role's prompt until an owner approves or rejects it, with
every applied change logged and revertible. :mod:`src.memory.role_memory`
holds that logic; this is the human interface to it::

    spec-editor memory pending coder
    spec-editor memory approve coder a1b2c3d4e5f6
    spec-editor memory reject coder a1b2c3d4e5f6 --reason "too specific to run"
    spec-editor memory log coder
    spec-editor memory rollback coder <audit-id>


"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from src.cli.options import dry_run_option, json_output_option
from src.memory.role_memory import MemoryAuditError, MemoryStatus, RoleMemoryStore
from src.tracing import implements_module

implements_module("COM-053")


console = Console()


def _store(path: str) -> RoleMemoryStore:
    return RoleMemoryStore(Path(path).resolve())


@click.group(name="memory")
def memory_group() -> None:
    """Owner write_approval queue for role MEMORY notes (COM-053)."""


@memory_group.command(name="rebuild-episodic")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@dry_run_option
@json_output_option
def rebuild_episodic(path: str, dry_run: bool = False) -> None:
    """Rebuild the episodic index while memory.episodic is false."""
    from src.memory.episodic import rebuild_episodic_index

    if dry_run:
        click.echo("Would rebuild the episodic index from the journal.")
        return
    try:
        count = rebuild_episodic_index(path)
    except (ValueError, OSError, sqlite3.Error) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Rebuilt episodic index: {count} events. Episodic memory remains off.")


@memory_group.command(name="pending")
@click.argument("role")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
def list_pending(role: str, path: str, as_json: bool) -> None:
    """List ``role``'s entries awaiting owner approval."""
    entries = _store(path).list(role, status=MemoryStatus.PENDING)

    if as_json:
        click.echo(
            json.dumps(
                [e.model_dump(mode="json") for e in entries],
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if not entries:
        console.print(f"[dim]No pending MEMORY entries for {role!r}.[/dim]")
        return

    table = Table(title=f"{role} — pending MEMORY entries")
    table.add_column("ID")
    table.add_column("Source")
    table.add_column("Statement")
    for entry in entries:
        table.add_row(entry.id, entry.source.value, entry.statement)
    console.print(table)


@memory_group.command(name="approve")
@click.argument("role")
@click.argument("entry_id")
@click.option("--actor", default=None, help="Owner identity to record on the audit log")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@dry_run_option
@json_output_option
def approve_entry(
    role: str, entry_id: str, actor: str | None, path: str, dry_run: bool = False
) -> None:
    """Approve a pending entry so it is applied into ``role``'s MEMORY."""
    if dry_run:
        console.print(f"[dim]Dry run — would approve {role}/{entry_id}.[/dim]")
        return
    try:
        entry = _store(path).approve(role, entry_id, actor=actor)
    except MemoryAuditError as error:
        raise click.ClickException(str(error)) from None
    console.print(
        f"[bold green]approved[/bold green] {role}/{entry.id}: {entry.statement}"
    )


@memory_group.command(name="reject")
@click.argument("role")
@click.argument("entry_id")
@click.option("--reason", default=None, help="Why the entry was rejected")
@click.option("--actor", default=None, help="Owner identity to record on the audit log")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@dry_run_option
@json_output_option
def reject_entry(
    role: str,
    entry_id: str,
    reason: str | None,
    actor: str | None,
    path: str,
    dry_run: bool = False,
) -> None:
    """Reject a pending entry; it never reaches ``role``'s MEMORY snapshot."""
    if dry_run:
        console.print(f"[dim]Dry run — would reject {role}/{entry_id}.[/dim]")
        return
    try:
        entry = _store(path).reject(role, entry_id, actor=actor, reason=reason)
    except MemoryAuditError as error:
        raise click.ClickException(str(error)) from None
    console.print(f"[bold red]rejected[/bold red] {role}/{entry.id}: {entry.statement}")


@memory_group.command(name="log")
@click.argument("role")
@click.option("--entry", "entry_id", default=None, help="Filter to one entry id")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
def show_audit_log(role: str, entry_id: str | None, path: str, as_json: bool) -> None:
    """Show ``role``'s append-only approve/reject/rollback audit log."""
    records: list[Any] = _store(path).audit_log(role, entry_id=entry_id)

    if as_json:
        click.echo(
            json.dumps(
                [r.model_dump(mode="json") for r in records],
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if not records:
        console.print(f"[dim]No audit log entries for {role!r}.[/dim]")
        return

    table = Table(title=f"{role} — MEMORY audit log")
    table.add_column("Audit ID")
    table.add_column("Entry")
    table.add_column("Action")
    table.add_column("Before → After")
    table.add_column("Actor")
    for record in records:
        before = record.before.status.value if record.before else "-"
        after = record.after.status.value if record.after else "-"
        table.add_row(
            record.id,
            record.entry_id,
            record.action.value,
            f"{before} -> {after}",
            record.actor or "-",
        )
    console.print(table)


@memory_group.command(name="rollback")
@click.argument("role")
@click.argument("audit_id")
@click.option("--actor", default=None, help="Owner identity to record on the audit log")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@dry_run_option
@json_output_option
def rollback_entry(
    role: str, audit_id: str, actor: str | None, path: str, dry_run: bool = False
) -> None:
    """Revert the change recorded by ``audit_id`` back to its prior state."""
    if dry_run:
        console.print(
            f"[dim]Dry run — would roll back {role} to before {audit_id}.[/dim]"
        )
        return
    try:
        entry = _store(path).rollback(role, audit_id, actor=actor)
    except MemoryAuditError as error:
        raise click.ClickException(str(error)) from None
    console.print(
        f"[bold yellow]rolled back[/bold yellow] {role}/{entry.id} to "
        f"{entry.status.value}: {entry.statement}"
    )
