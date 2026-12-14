"""CLI: ``spec-editor mcp install`` — register the project's MCP server in agent clients."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import cast

import click

from src.cli.mcp_clients import CLIENTS, Client, render
from src.cli.options import dry_run_option, json_output_option
from src.tracing import implements, implements_module

implements_module("COM-1321", "COM-600", "COM-1325", "COM-2983")

_INSTRUCTIONS_START = "<!-- spec-editor:agent-instructions:start -->"
_INSTRUCTIONS_END = "<!-- spec-editor:agent-instructions:end -->"
_INSTRUCTIONS_BLOCK_RE = re.compile(
    rf"{re.escape(_INSTRUCTIONS_START)}.*?{re.escape(_INSTRUCTIONS_END)}",
    re.DOTALL,
)


def _render_instruction_section(*, read_only: bool = False) -> str:
    """Return the marked coding-agent instruction section (without trailing newline)."""
    lines = [
        _INSTRUCTIONS_START,
        "## Spec Editor",
        "",
        "- Before changing code, read related model elements via `get_context_for_file`.",
    ]
    if not read_only:
        lines.append(
            "- After changing code, update the affected model elements and `@implements` markers, or report what is out of date."
        )
    lines.append(_INSTRUCTIONS_END)
    return "\n".join(lines)


def _upsert_instruction_section(current: str | None, *, read_only: bool = False) -> str:
    """Insert or replace the marked instruction section, leaving all other text intact."""
    block = _render_instruction_section(read_only=read_only)
    if current is None or current == "":
        return block + "\n"
    if _INSTRUCTIONS_BLOCK_RE.search(current):
        return _INSTRUCTIONS_BLOCK_RE.sub(lambda _m: block, current, count=1)
    if current.endswith("\n\n"):
        return current + block + "\n"
    if current.endswith("\n"):
        return current + "\n" + block + "\n"
    return current + "\n\n" + block + "\n"


def _remove_instruction_section(current: str | None) -> str | None:
    """Delete only the marked instruction section, leaving all other text intact."""
    if current is None:
        return None
    match = _INSTRUCTIONS_BLOCK_RE.search(current)
    if match is None:
        return current
    before = current[: match.start()]
    after = current[match.end() :]
    if after.startswith("\r\n"):
        after = after[2:]
    elif after.startswith("\n"):
        after = after[1:]
    if before and not after:
        if before.endswith("\r\n\r\n"):
            before = before[:-2]
        elif before.endswith("\n\n"):
            before = before[:-1]
    elif not before and after:
        if after.startswith("\r\n"):
            after = after[2:]
        elif after.startswith("\n"):
            after = after[1:]
    elif before and after:
        if before.endswith("\n") and after.startswith("\r\n"):
            after = after[2:]
        elif before.endswith("\n") and after.startswith("\n"):
            after = after[1:]
    return before + after


@implements("COM-2983", "COM-2983.sync_agent_instructions", silent=True)
def sync_agent_instructions(
    project: Path,
    names: list[str],
    *,
    consent: bool = False,
    read_only: bool = False,
    remove: bool = False,
    dry_run: bool = False,
) -> list[tuple[str, Path, str]]:
    """Manage the marked coding-agent instruction section in each client's project file."""
    project = project.resolve()
    out: list[tuple[str, Path, str]] = []
    seen: set[Path] = set()
    for name in names:
        client: Client = CLIENTS[name]
        target = client.instruction_path(project)
        if target is None or target in seen:
            continue
        seen.add(target)
        if not remove and not consent:
            continue
        current = target.read_bytes().decode("utf-8") if target.is_file() else None
        if remove:
            new = _remove_instruction_section(current)
            if current is None:
                out.append((name, target, "absent"))
            elif new == current:
                out.append((name, target, "unchanged"))
            else:
                if not dry_run:
                    if not new:
                        target.unlink()
                    else:
                        target.write_bytes(cast(str, new).encode("utf-8"))
                out.append((name, target, "would remove" if dry_run else "removed"))
            continue
        new = _upsert_instruction_section(current, read_only=read_only)
        if new == current:
            out.append((name, target, "unchanged"))
        else:
            if not dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(new.encode("utf-8"))
            out.append((name, target, "would write" if dry_run else "written"))
    return out


@implements("COM-1324.refresh_client_entries", silent=True)
def http_url(project: Path) -> str | None:
    """HTTP server address from the installation registry."""
    from src.config.project_registry import project_list, registry_home

    for rec in project_list(registry_home()).values():
        if rec.get("path") != str(project):
            continue
        if rec.get("engine_url"):
            return str(rec["engine_url"])
        port = (rec.get("ports") or {}).get("mcp") or rec.get("port")
        if port:
            return f"http://127.0.0.1:{port}/mcp"
    return None


def _workspace_defines_spec_editor(project: Path) -> bool:
    """True when the workspace ``.mcp.json`` already defines ``specEditor`` (COM-1000)."""
    import json

    f = project / ".mcp.json"
    try:
        return "specEditor" in (json.loads(f.read_text()).get("mcpServers") or {})
    except (OSError, ValueError, AttributeError):
        return False


@implements("COM-1321", "COM-1321.mcp_install_cmd", silent=True)
def install(
    project: Path, names: list[str], *, remove: bool = False, dry_run: bool = False
) -> list[tuple[str, Path, str]]:
    """Apply (or preview) our entry on each client; returns (client, file, status).

    The single implementation of the registration (COM-1321): init and the
    VS Code extension call this instead of writing a client entry themselves.

    """
    project = project.resolve()
    url = http_url(project)
    out = []
    for name in names:
        client: Client = CLIENTS[name]
        f = client.path(project)
        if name == "vscode" and not remove and _workspace_defines_spec_editor(project):
            out.append(
                (name, f, "skipped")
            )  # COM-1000: VS Code reads the workspace .mcp.json
            continue
        current = f.read_bytes().decode("utf-8") if f.is_file() else None
        entry = None if remove else client.entry(project, url)
        sname = client.server_name(project)
        new = render(client, current, entry, sname)
        click.echo(
            f"{name}: {f}\n  {sname} = {entry if entry is not None else 'remove'}"
        )
        if remove and current is None:
            out.append((name, f, "absent"))
        elif new == current or (current is None and new is None):
            out.append((name, f, "unchanged"))
        else:
            if not dry_run:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(cast(str, new).encode("utf-8"))
            out.append(
                (
                    name,
                    f,
                    "would " + ("remove" if remove else "write")
                    if dry_run
                    else ("removed" if remove else "written"),
                )
            )
    return out


@click.command(name="install")
@click.option(
    "--client", "client_name", type=click.Choice(sorted(CLIENTS)), help="One client"
)
@click.option("--all", "all_clients", is_flag=True, help="Every supported client")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project directory"
)
@click.option("--remove", is_flag=True, help="Remove only our entry")
@click.option(
    "--instructions/--no-instructions",
    "with_instructions",
    default=None,
    help="Add or update the coding-agent instruction section",
)
@click.option(
    "--read-only",
    is_flag=True,
    default=False,
    help="Write only the read-before-change instruction rule",
)
@dry_run_option
@json_output_option
@implements("COM-1321.mcp_install_cmd", "COM-2983", silent=True)
def mcp_install_cmd(
    client_name: str | None,
    all_clients: bool,
    path: str,
    remove: bool,
    with_instructions: bool | None,
    read_only: bool,
    dry_run: bool,
) -> None:
    """Register this project's spec-editor MCP server in agent environments."""
    if client_name and all_clients:
        raise click.UsageError("Use either --client or --all.")
    project = Path(path).resolve()
    if client_name:
        names = [client_name]
    elif all_clients:
        names = list(CLIENTS)
    else:
        names = [n for n, c in CLIENTS.items() if c.detected()]
        if not names:
            click.echo(
                "No supported agent environment detected; use --client or --all."
            )
            return
    for name, f, status in install(project, names, remove=remove, dry_run=dry_run):
        click.echo(f"{name}: {status} ({f})")
    if remove:
        for name, target, status in sync_agent_instructions(
            project, names, remove=True, dry_run=dry_run
        ):
            if status not in ("absent", "unchanged"):
                click.echo(f"{name} instructions: {status} ({target})")
        return
    if with_instructions is True:
        consent = True
    elif with_instructions is False:
        consent = False
    elif sys.stdin.isatty():
        targets = sorted(
            {
                str(p)
                for n in names
                if (p := CLIENTS[n].instruction_path(project)) is not None
            }
        )
        consent = bool(targets) and click.confirm(
            f"Add Spec Editor coding-agent instructions to {', '.join(targets)}?",
            default=False,
        )
    else:
        consent = False
    for name, target, status in sync_agent_instructions(
        project,
        names,
        consent=consent,
        read_only=read_only,
        dry_run=dry_run,
    ):
        click.echo(f"{name} instructions: {status} ({target})")
