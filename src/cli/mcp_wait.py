"""The one wait for a project's MCP server before agent work is queued."""

from __future__ import annotations

import shlex
import time

from src.tracing import implements, implements_module

implements_module("COM-2809")


#: Seconds between two health checks of a server that has not answered yet.
_POLL_SECONDS = 0.5


@implements("COM-2732")
def stop_command(path: str) -> str:
    """The command that stops the project's contour and services."""
    return f"spec-editor agents stop --services -p {shlex.quote(path)}"


@implements("COM-2809.wait_for_project_mcp", "COM-2784", "COM-2809")
def wait_for_project_mcp(path: str, bound_seconds: float) -> str:
    """Wait until the project's MCP server answers; "" then, else why it did not.

    The engine address comes from the project's registry record and is checked
    with the health check of an agent launch. The server is checked at least
    once, so a bound of 0 asks only whether it answers now. The reason names
    the URL and the stop command whether or not any process is seen alive: the
    server's supervisor may start it again.

    """
    from src.dispatcher import resolve_engine_url
    from src.providers.mcp_access import probe_http, registry_engine

    deadline = time.monotonic() + bound_seconds
    try:
        engine = registry_engine(path)
        url = f"{resolve_engine_url(path, engine[1] if engine else {})}/mcp"
    except Exception as exc:
        return (
            "the project's MCP server did not answer: its address is unknown "
            f"({exc}); stop with: {stop_command(path)}"
        )
    while not probe_http(url):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return (
                f"the project's MCP server did not answer on {url}; "
                f"stop with: {stop_command(path)}"
            )
        time.sleep(min(_POLL_SECONDS, remaining))
    return ""
