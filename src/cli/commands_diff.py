"""CLI subcommand: `spec-editor diff` — read-only ChangeSet inspection.

Mirrors ``src/cli/commands_deploy.py``'s flat ``@cli.command()`` pattern
(``--path``/``-p`` option, ``--json``, ``resolve_project_path`` +
``FilesystemStorage``). See ``src/diff/changeset.py`` for the underlying
spec-only (element/run/window) :func:`build_changeset` and the scope
semantics; :func:`_resolve_changeset` below prefers a Pro plugin's fuller,
7-scope, code-delta-unioning ``build_changeset`` when one is installed
(same ``changeset_get`` MCP tool override the server applies — see
``docs/PLUGINS.md``), reconstructing a :class:`ChangeSet` from its
``changeset_get`` server-only tool handler (``register_mcp_server_tools``)
so this CLI command behaves identically to the MCP tool for every scope,
not just the three core supports.

    spec-editor diff -p <path> (--run ID | --change IMP | --element ID |
                                 --since TS [--until TS]) [--agent KEY]
                                 [--code/--no-code] [--elements-only | --code-only] [--json]

``--code``/``--no-code`` (Phase 7.4) toggles whether code deltas are
computed at all (``build_changeset``'s ``include_code``). ``--elements-only``
is a shortcut for ``--no-code`` (code deltas are never computed, so
neither the human view nor ``--json`` ever has any); ``--code-only``
instead only filters the *human* view down to code deltas — element
deltas are still computed (needed either way, for ``linked_files``) and
still appear in ``--json``, so a caller that wants machine-readable
output back can always tell the two kinds apart via each delta's
``kind`` rather than losing one of them outright.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from src.cli.commands import cli, console
from src.config.engine import resolve_project_path
from src.diff.changeset import build_changeset
from src.diff.models import ChangeSet, ElementDelta
from src.storage.filesystem import FilesystemStorage


def _resolve_changeset(
    project_path: Path,
    storage: FilesystemStorage,
    scope_kind: str,
    scope_id: str | None,
    *,
    since_ts: str | None,
    until_ts: str | None,
    agent: str | None,
    include_content: bool,
    include_code: bool,
) -> ChangeSet:
    """Build a :class:`ChangeSet`, preferring an installed plugin's fuller
    ``changeset_get`` (see this module's own docstring) over core's
    spec-only :func:`build_changeset`.

    Raises ``ValueError`` (like :func:`build_changeset` itself) on an
    invalid scope — the caller already catches that.
    """
    from src.hooks import get_plugins

    for plugin in get_plugins():
        try:
            tools = plugin.register_mcp_server_tools(storage, str(project_path))
        except Exception:
            continue
        handler = (tools or {}).get("changeset_get")
        if handler is None:
            continue
        result = handler(
            scope_kind=scope_kind,
            scope_id=scope_id,
            since_ts=since_ts,
            until_ts=until_ts,
            agent=agent,
            include_content=include_content,
            include_code=include_code,
        )
        if "error" in result:
            raise ValueError(result["error"])
        return ChangeSet.model_validate(result)

    return build_changeset(
        project_path,
        scope_kind,
        scope_id,
        since_ts=since_ts,
        until_ts=until_ts,
        agent=agent,
        include_content=include_content,
        include_code=include_code,
        storage=storage,
    )


def _resolve(path: str) -> Path:
    project_path = Path(path).resolve()
    resolved = resolve_project_path(project_path)
    return resolved if resolved is not None else project_path


@cli.command(name="diff")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project (or SPEC_EDITOR_PROJECT)",
)
@click.option("--run", "run_id", default=None, help="Scope: one run's touched elements")
@click.option(
    "--change",
    "change_id",
    default=None,
    help="Scope: a change (IMP) — itself + its runs' elements + linked elements",
)
@click.option(
    "--element", "element_id", default=None, help="Scope: one element's full history"
)
@click.option(
    "--since",
    "since_ts",
    default=None,
    help="Scope: a time window since this ISO-8601 ts",
)
@click.option(
    "--until", "until_ts", default=None, help="Window upper bound (with --since)"
)
@click.option(
    "--agent", "agent_key", default=None, help="Filter to one agent's versions"
)
@click.option(
    "--code/--no-code",
    "include_code",
    default=True,
    help="Include code deltas, git-backed (default: on)",
)
@click.option(
    "--elements-only",
    is_flag=True,
    help="Human view: show only element deltas (shortcut for --no-code)",
)
@click.option(
    "--code-only", is_flag=True, help="Human view: show only code deltas"
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def diff_cmd(
    path: str,
    run_id: str | None,
    change_id: str | None,
    element_id: str | None,
    since_ts: str | None,
    until_ts: str | None,
    agent_key: str | None,
    include_code: bool,
    elements_only: bool,
    code_only: bool,
    json_output: bool,
) -> None:
    """Show a ChangeSet: what changed, in exactly one scope.

    \b
    spec-editor diff -p . --run run_abc123
    spec-editor diff -p . --change IMP-001 --json
    spec-editor diff -p . --element MOD-001
    spec-editor diff -p . --since 2026-09-01T00:00:00.000Z --agent coding
    spec-editor diff -p . --run run_abc123 --code-only
    """
    scopes_given = [
        (kind, value)
        for kind, value in (
            ("run", run_id),
            ("change", change_id),
            ("element", element_id),
        )
        if value
    ]

    if since_ts:
        if scopes_given:
            raise click.UsageError(
                "--since cannot be combined with --run/--change/--element"
            )
        scope_kind, scope_id = "window", None
    else:
        if until_ts:
            raise click.UsageError("--until requires --since")
        if len(scopes_given) != 1:
            raise click.UsageError(
                "Specify exactly one of --run, --change, --element, or --since"
            )
        scope_kind, scope_id = scopes_given[0]

    if elements_only and code_only:
        raise click.UsageError("--elements-only and --code-only are mutually exclusive")
    if elements_only:
        include_code = False
    if code_only:
        include_code = True  # --code-only always needs code deltas computed

    project_path = _resolve(path)
    storage = FilesystemStorage(project_path)
    try:
        changeset = _resolve_changeset(
            project_path,
            storage,
            scope_kind,
            scope_id,
            since_ts=since_ts,
            until_ts=until_ts,
            agent=agent_key,
            include_content=True,
            include_code=include_code,
        )
    except ValueError as exc:
        if json_output:
            click.echo(json.dumps({"error": str(exc)}))
        else:
            console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from exc

    if json_output:
        # --json always dumps the full, unfiltered ChangeSet — --elements-only
        # /--code-only only ever filter the human view below.
        click.echo(json.dumps(changeset.model_dump(mode="json"), indent=2))
        return

    _print_human(changeset, show_elements=not code_only, show_code=not elements_only)


def _print_human(
    changeset: ChangeSet, *, show_elements: bool = True, show_code: bool = True
) -> None:
    element_deltas = (
        [d for d in changeset.deltas if d.kind == "element"] if show_elements else []
    )
    code_deltas = [d for d in changeset.deltas if d.kind == "code"] if show_code else []

    if not element_deltas and not code_deltas:
        console.print("[dim]No changes in this scope.[/dim]")
        return

    for delta in element_deltas:
        console.print(f"[bold]{delta.action}[/bold] {delta.id} — {delta.title or ''}")

        for field, change in delta.fields_changed.items():
            console.print(f"  {field}: {change.before!r} -> {change.after!r}")
        for attr, change in delta.attributes_changed.items():
            console.print(f"  attr.{attr}: {change.before!r} -> {change.after!r}")
        for rel in delta.relationships_added:
            suffix = f" ({rel.role})" if rel.role and rel.role != rel.type else ""
            console.print(f"  + {rel.type} -> {rel.target}{suffix}")
        for rel in delta.relationships_removed:
            suffix = f" ({rel.role})" if rel.role and rel.role != rel.type else ""
            console.print(f"  - {rel.type} -> {rel.target}{suffix}")
        for op in delta.content_diff:
            if op.op == "add":
                console.print(f"  + {op.text}")
            elif op.op == "del":
                console.print(f"  - {op.text}")
            elif op.op == "skip":
                console.print(f"  ... ({op.count} unchanged lines)")
        if delta.linked_files:
            console.print(f"  linked_files: {', '.join(delta.linked_files)}")

        console.print("")

    if code_deltas:
        console.print("[bold]Code[/bold]")
        for delta in code_deltas:
            _print_code_delta(delta)

    stats = changeset.stats
    summary = (
        f"{len(element_deltas)} element(s): "
        f"{stats.created} created, {stats.updated} updated, "
        f"{stats.deleted} deleted, {stats.merged} merged"
    )
    if code_deltas:
        summary += (
            f"; {stats.code_files} code file(s): "
            f"+{stats.code_added}/-{stats.code_deleted}"
        )
        if stats.code_truncated:
            summary += " (truncated)"
    console.print(f"[dim]{summary}[/dim]")


def _print_code_delta(delta: ElementDelta) -> None:
    status = _field_after(delta, "status", "?")
    added = _field_after(delta, "added", 0)
    deleted = _field_after(delta, "deleted", 0)
    from_path = _field_after(delta, "from_path", None)
    rename_suffix = f" (from {from_path})" if from_path else ""
    console.print(f"  [{status}] {delta.title}{rename_suffix} (+{added}/-{deleted})")
    if delta.linked_elements:
        console.print(f"    linked_elements: {', '.join(delta.linked_elements)}")
    if _field_after(delta, "binary", False):
        console.print("    (binary — no hunks)")
    for op in delta.content_diff:
        if op.op == "add":
            console.print(f"    + {op.text}")
        elif op.op == "del":
            console.print(f"    - {op.text}")
        elif op.op == "skip":
            console.print(f"    ... ({op.count} unchanged lines)")
    console.print("")


def _field_after(delta: ElementDelta, key: str, default: Any) -> Any:
    change = delta.fields_changed.get(key)
    return change.after if change is not None else default
