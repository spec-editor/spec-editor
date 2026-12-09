"""CLI: ``spec-editor mcp install`` — register the project's MCP server in agent clients."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import click

from src.cli.mcp_clients import CLIENTS, Client, render
from src.cli.options import dry_run_option, json_output_option
from src.tracing import implements, implements_module

implements_module("COM-1321", "COM-600", "COM-1325")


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
@dry_run_option
@json_output_option
@implements("COM-1321.mcp_install_cmd", silent=True)
def mcp_install_cmd(
    client_name: str | None, all_clients: bool, path: str, remove: bool, dry_run: bool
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
