"""CLI: ``spec-editor trace`` (list/get/set) and ``spec-editor log``.

``trace set`` calls the same ``set_trace`` operation the MCP dispatcher does,
as the owner; ``trace list``/``trace get`` read through the same operations as
the MCP tools; ``log`` prints the operation events ``query_runtime`` returns::

    spec-editor trace set MOD-004 host-1 debug --ttl 600
    spec-editor log MOD-004 --host host-1 --level warn --follow




"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

import click

from src.mcp.runtime_tools import get_trace, list_trace, query_runtime, set_trace
from src.tracing import implements, implements_module

implements_module("COM-857", "COM-1329", "COM-1331")


_PATH = click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
_JSON = click.option(
    "--json", "as_json", is_flag=True, help="One compact JSON line on stdout"
)


@implements("COM-600")
def _emit(result: dict[str, Any], as_json: bool = False) -> None:
    click.echo(json.dumps(result, ensure_ascii=False, indent=None if as_json else 2))
    if "error" in result:
        sys.exit(1)


def _storage(path: str):
    from pathlib import Path

    from src.storage.filesystem import shared_storage

    return shared_storage(Path(path).resolve())


@click.group(name="trace")
def trace_group() -> None:
    """Host trace levels of elements (COM-857)."""


@trace_group.command(name="list")
@click.option("--host", default=None, help="Only records of this HOST-* id")
@_PATH
@_JSON
def trace_list(host: str | None, path: str, as_json: bool) -> None:
    """List elements whose level comes from a host record (COM-1329)."""
    _emit(list_trace(path, _storage(path), host=host), as_json)


@trace_group.command(name="get")
@click.argument("element")
@click.argument("host")
@_PATH
@_JSON
def trace_get(element: str, host: str, path: str, as_json: bool) -> None:
    """Show the effective trace level of ELEMENT on HOST with its origin."""
    _emit(get_trace(path, _storage(path), element=element, host=host), as_json)


@trace_group.command(name="set")
@click.argument("element")
@click.argument("host")
@click.argument("level")
@click.option(
    "--ttl", type=float, default=None, help="Seconds; required for debug/trace"
)
@_PATH
@_JSON
@click.option("--dry-run", is_flag=True, help="Show the level that would be set")
@implements("COM-1331", "COM-600")
def trace_set(
    element: str,
    host: str,
    level: str,
    ttl: float | None,
    path: str,
    as_json: bool,
    dry_run: bool,
) -> None:
    """Set the trace LEVEL of ELEMENT on HOST."""
    from src.delegation.role_switch import OWNER_CALLER

    if dry_run:
        would = {"element": element, "host": host, "level": level, "ttl": ttl}
        _emit({"dry_run": True, "would_set": would}, as_json)
        return
    _emit(
        set_trace(
            path, element=element, host=host, level=level, ttl=ttl, _caller=OWNER_CALLER
        ),
        as_json,
    )


def _format_event(event: dict[str, Any]) -> str:
    return f"{event['ts']} {event['level']:<5} {event['element_id']} {event['event']} {event['message']}"


@implements("COM-1329")
def print_element_log(
    path: str,
    element: str | None,
    *,
    host: str | None = None,
    level: str | None = None,
    since: str | None = None,
    follow: bool = False,
    as_json: bool = False,
    poll_seconds: float = 1.0,
) -> int:
    """Print operation events of ``element`` (and descendants) over ``query_runtime``.

    ``--host`` keeps events of one host; with ``follow`` it keeps polling for
    newer events until interrupted. Returns the exit code.


    """
    last_seq = 0
    while True:
        result = query_runtime(path, element=element, level=level, since=since)
        if "error" in result:
            click.echo(json.dumps(result, ensure_ascii=False), err=True)
            return 1
        for event in result["events"]:
            if event["seq"] <= last_seq or (host and event.get("host") != host):
                continue
            click.echo(
                json.dumps(event, ensure_ascii=False)
                if as_json
                else _format_event(event)
            )
        if result["events"]:
            last_seq = max(last_seq, max(e["seq"] for e in result["events"]))
        if not follow:
            return 0
        try:
            time.sleep(poll_seconds)
        except KeyboardInterrupt:
            return 0


@click.command(name="log")
@click.argument("element", required=False)
@click.option("--host", default=None, help="Only events of this host")
@click.option("--level", default=None, help="Keep events at least this severe")
@click.option("--since", default=None, help="ISO time, inclusive lower bound")
@click.option("--follow", "-f", is_flag=True, help="Keep printing new events")
@click.option("--json", "as_json", is_flag=True, help="One JSON event per line")
@_PATH
def log_cmd(
    element: str | None,
    host: str | None,
    level: str | None,
    since: str | None,
    follow: bool,
    as_json: bool,
    path: str,
) -> None:
    """Print the operation event log of ELEMENT and its descendants."""
    code = print_element_log(
        path,
        element,
        host=host,
        level=level,
        since=since,
        follow=follow,
        as_json=as_json,
    )
    if code:
        sys.exit(code)
