"""Shared helper utilities, read coalescing, and tool wrappers for the MCP server."""

import asyncio as _asyncio
import json
import os
import sys
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.hooks import PluginRoute, ServerFacade, ServiceContext
from src.mcp.server_constants import (
    _FILES_ROOTS,
    _GZIP_LEVEL,
    _GZIP_MIN_BYTES,
    _PLUGIN_TOOL_CLASSES,
    _READ_THRESHOLD_MS,
    _READ_TOOLS,
    _SCALABILITY_THRESHOLD_MS,
    _SCALABILITY_TOOLS,
    _WRITE_THRESHOLD_MS,
    _WRITE_TOOLS,
    STARTUP_WAIT_TIMEOUT_S,
)
from src.storage.filesystem import shared_storage
from src.tracing import implements, implements_module
from src.ui.adapters.base import IEditorAdapter

implements_module(
    "COM-2932",
    note="Shared MCP server helpers extracted from src/mcp/server.py.",
)

logger = get_logger("src.mcp.server")


def _server_attr(name: str, default: Any) -> Any:
    """Resolve an attribute through ``src.mcp.server`` when loaded so test patches apply."""
    mod = sys.modules.get("src.mcp.server")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default


# Planka access token for the iframe proxy (auto-login). Never hardcoded:
# resolved per request from the environment (``SPEC_EDITOR_PLANKA_TOKEN``) or
# the project's ``local.yaml`` (``channels[]`` entry with ``type: plankanban``
# → ``config.token``). ``None`` disables the proxy with a 503.
def _planka_token(project_path: "str | Path | None") -> "str | None":
    env_token = os.environ.get("SPEC_EDITOR_PLANKA_TOKEN", "").strip()
    if env_token:
        return env_token
    if not project_path:
        return None
    try:
        loader = _server_attr("_load_local_yaml_dict", _load_local_yaml_dict)
        data = loader(project_path)
    except Exception:
        return None
    for ch in data.get("channels") or []:
        if isinstance(ch, dict) and ch.get("type") == "plankanban":
            token = (ch.get("config") or {}).get("token")
            if isinstance(token, str) and token.strip():
                return token.strip()
    return None


@implements("REQ-001")
def _log_perf(tool_name: str, elapsed_ms: float) -> None:
    """Log a performance warning if the tool exceeded its threshold (REQ-001/REQ-003).

    ``tool_name`` is classified read/write from the core's own
    ``_READ_TOOLS``/``_WRITE_TOOLS`` first; a name in neither falls back
    to ``_PLUGIN_TOOL_CLASSES`` (a plugin-owned tool) — and a tool name
    covered by neither gets no perf check at all.


    """
    log = _server_attr("logger", logger)
    tool_class: str | None
    if tool_name in _READ_TOOLS:
        tool_class = "read"
    elif tool_name in _WRITE_TOOLS:
        tool_class = "write"
    else:
        tool_class = _PLUGIN_TOOL_CLASSES.get(tool_name)

    if tool_class == "read" and elapsed_ms > _READ_THRESHOLD_MS:
        log.warning(
            "perf_slow_read",
            tool=tool_name,
            elapsed_ms=f"{elapsed_ms:.1f}",
            threshold_ms=_READ_THRESHOLD_MS,
        )
    elif tool_class == "write" and elapsed_ms > _WRITE_THRESHOLD_MS:
        log.warning(
            "perf_slow_write",
            tool=tool_name,
            elapsed_ms=f"{elapsed_ms:.1f}",
            threshold_ms=_WRITE_THRESHOLD_MS,
        )
    if tool_name in _SCALABILITY_TOOLS and elapsed_ms > _SCALABILITY_THRESHOLD_MS:
        log.warning(
            "perf_scalability_exceeded_req003",
            tool=tool_name,
            elapsed_ms=f"{elapsed_ms:.1f}",
            threshold_ms=_SCALABILITY_THRESHOLD_MS,
        )


def _is_read_tool(tool_name: str) -> bool:
    """True for tools whose result is safe to coalesce across concurrent callers.

    Same classification order as ``_log_perf``: core's own sets first,
    falling back to a plugin's declared class. A tool covered by
    neither is treated as non-coalescable (never state-changing by
    accident).
    """
    if tool_name in _READ_TOOLS:
        return True
    if tool_name in _WRITE_TOOLS:
        return False
    return _PLUGIN_TOOL_CLASSES.get(tool_name) == "read"


class _InFlightCall:
    """One in-progress execution shared by every waiter with the same key."""

    __slots__ = ("done", "result", "exc")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: Any = None
        self.exc: BaseException | None = None


@implements("COM-398", note="a call whose ``(tool_name, project_path,")
class _ReadCoalescer:
    """Share identical read-only tool calls, including completed versioned reads.


    arguments)`` key matches one already running attaches to that
    execution instead of running the handler again; every waiter gets
    the same result. Only used for tools classified "read" (see
    ``_dispatch_tool`` / ``_READ_TOOLS``) — write/state-changing tools
    always execute independently, and this never touches thread-pool
    sizing or the worker/interactive-process boundary (COM-376), it
    just avoids redundant handler calls within one process. Completed answers
    are bounded and keyed by the revision of the data they read.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[tuple, _InFlightCall] = {}
        self._answers: OrderedDict[str, tuple[Any, Any]] = OrderedDict()

    @implements("COM-398", note="retain successful answers until their inputs change.")
    @implements("COM-2687", note="list_all_elements built once per model revision")
    def run(
        self,
        key: str,
        fn: Callable[[], Any],
        revision: Any = None,
        usable: Callable[[Any], bool] | None = None,
    ) -> Any:
        """

        A revision belongs in the in-flight key too: a read after a write must
        never join an execution that started before that write. Unversioned
        reads (files, providers, clocks) share only while in flight.
        """
        flight_key = (key, revision)
        with self._lock:
            answer = self._answers.get(key)
            if (
                revision is not None
                and answer is not None
                and answer[0] == revision
                and (usable is None or usable(answer[1]))
            ):
                self._answers.move_to_end(key)
                return answer[1]
            call = self._inflight.get(flight_key)
            is_leader = call is None
            if is_leader:
                call = _InFlightCall()
                self._inflight[flight_key] = call

        assert call is not None
        if not is_leader:
            call.done.wait()
            if call.exc is not None:
                raise call.exc
            return call.result

        try:
            call.result = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised to every waiter
            call.exc = exc
        finally:
            with self._lock:
                if (
                    revision is not None
                    and call.exc is None
                    and not call.result.get("isError")
                ):
                    self._answers[key] = (revision, call.result)
                    self._answers.move_to_end(key)
                    while len(self._answers) > 128:
                        self._answers.popitem(last=False)
                del self._inflight[flight_key]
            call.done.set()

        if call.exc is not None:
            raise call.exc
        return call.result


# ======================================================================
# Sync wrappers for project tools (called from _inject_project_tools)
# ======================================================================


def _result_text(result: dict) -> str:
    """The text parts of a tool result, joined."""
    return " ".join(
        str(i.get("text", ""))
        for i in result.get("content", [])
        if i.get("type") == "text"
    )


def _get_file_tree_sync(adapter, path_str: str) -> dict:
    return _asyncio.run(_get_file_tree_async(adapter, path_str))


def _git_history_sync(
    adapter, storage, project_path: str, file_path: str, element_id: str, max_count: int
) -> dict:
    if not file_path and element_id and storage:
        elem_path = storage.element_location(element_id)
        if elem_path:
            file_path = elem_path
    if not file_path:
        return {"error": "file_path or element_id required"}
    result = _asyncio.run(_git_history_async(adapter, file_path, max_count))
    if "error" in result:
        return {"error": result["error"]}
    return result


def _git_diff_sync(
    adapter, storage, project_path: str, file_path: str, element_id: str
) -> dict:
    if not file_path and element_id and storage:
        elem_path = storage.element_location(element_id)
        if elem_path:
            file_path = elem_path
    if not file_path:
        return {"error": "file_path or element_id required"}
    result = _asyncio.run(_git_diff_async(adapter, file_path))
    if "error" in result:
        return {"error": result["error"]}
    return result


def _git_branches_sync(adapter) -> dict:
    result = _asyncio.run(_git_branches_async(adapter))
    if "error" in result:
        return {"error": result["error"]}
    return result


@implements("AE-007")
def _generate_diagram_sync(
    project_path: str,
    storage,
    aspect: str,
    diagram_type: str,
    node_path: str,
    relation_scope: str = "",
    engine: str = "template",
    output_format: str = "mermaid",
) -> dict:
    if engine == "local_llm":
        return _asyncio.run(
            _generate_local_diagram_async(project_path, storage, aspect, node_path)
        )
    result = _asyncio.run(
        _generate_diagram_async(
            project_path,
            aspect,
            diagram_type,
            node_path,
            relation_scope,
            output_format,
        )
    )
    if "error" in result:
        return {"error": result["error"]}
    return result


def _is_run_active_sync(project_path: str, storage: Any = None) -> dict:
    from src.mcp.tools_project import is_run_active_tool

    return _asyncio.run(is_run_active_tool(project_path=project_path, storage=storage))


def _journal_query_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import journal_query

    return journal_query(project_path, **kwargs)


def _tool_usage_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import tool_usage

    return tool_usage(project_path, **kwargs)


def _usage_sums_get_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import usage_sums_get

    return usage_sums_get(project_path, **kwargs)


@implements("COM-2341.read_operator_kpis")
def _read_operator_kpis_sync(records: list[dict] | None = None, **_: Any) -> dict:
    """"""
    from src.mcp.kpi import read_operator_kpis

    return read_operator_kpis(records or [])


def _duty_summary_get_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import duty_summary_get

    return duty_summary_get(project_path, **kwargs)


def _projection_get_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import projection_get

    return projection_get(project_path, **kwargs)


def _list_hosts_sync(storage: Any) -> dict:
    from src.mcp.journal_tools import list_hosts

    return list_hosts(storage)


def _query_runtime_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import query_runtime

    return query_runtime(project_path, **kwargs)


def _summarize_runtime_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import summarize_runtime

    return summarize_runtime(project_path, **kwargs)


def _query_slowest_operations_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import query_slowest_operations

    return query_slowest_operations(project_path, **kwargs)


def _query_overlap_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import query_overlap

    return query_overlap(project_path, **kwargs)


def _run_transcript_get_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import run_transcript_get

    return run_transcript_get(project_path, **kwargs)


def _trace_run_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import trace_run

    return trace_run(project_path, **kwargs)


def _set_trace_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import set_trace

    return set_trace(project_path, **kwargs)


def _view_layout_sync(tool: str, project_path: str, **kwargs: Any) -> dict:
    from src.mcp import view_layout_tools

    return getattr(view_layout_tools, tool)(project_path, **kwargs)


def _list_trace_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import list_trace

    return list_trace(project_path, storage, **kwargs)


def _get_trace_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.runtime_tools import get_trace

    return get_trace(project_path, storage, **kwargs)


def _changeset_get_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.diff_tools import changeset_get

    return changeset_get(project_path, storage, **kwargs)


def _element_at_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.diff_tools import element_at

    return element_at(project_path, storage, **kwargs)


def _element_versions_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.diff_tools import element_versions

    return element_versions(project_path, **kwargs)


def _check_version_chain_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.diff_tools import check_version_chain_tool

    return check_version_chain_tool(project_path, storage)


@implements("REQ-393", note="one delta protocol for every polled read.")
def _delta_poll(project: str, tool: str, kwargs: dict, answer: Any) -> Any:
    """"""
    from src.mcp.poll_delta import delta_poll

    return delta_poll(project, tool, kwargs, answer)


def _tree_sync(storage: Any, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import tree

    return tree(storage, **kwargs)


def _load_card_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import load_card

    return load_card(project_path, storage, **kwargs)


def _element_view_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import element_view

    return element_view(project_path, storage, **kwargs)


def _element_events_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import element_events

    return element_events(project_path, storage, **kwargs)


def _runtime_summary_sync(project_path: str, storage: Any, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import runtime_summary

    return runtime_summary(project_path, storage, **kwargs)


def _prerequisites_get_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import prerequisites_get

    return prerequisites_get(project_path, **kwargs)


def _inbox_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import inbox

    return inbox(project_path, **kwargs)


def _triage_incoming_signal_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import triage_incoming_signal

    return triage_incoming_signal(project_path, **kwargs)


def _suggest_related_sources_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.journal_tools import suggest_related_sources

    return suggest_related_sources(project_path, **kwargs)


@implements("COM-516")
async def _delivery_board_async(project_path: str, **kwargs: Any) -> dict:
    """"""
    import asyncio
    import inspect

    from src.extensions.registry import get_extension, registered_points
    from src.mcp.journal_tools import DELIVERY_BOARD_ROLE_LANES, delivery_board

    # The role queues belong to the delivery plugin; without it there are none.
    extension = get_extension("delivery")  # also triggers plugin discovery
    plugin = "delivery" in registered_points()
    entries = extension.role_queue_entries(
        project_path, list(DELIVERY_BOARD_ROLE_LANES)
    )
    if inspect.isawaitable(entries):
        entries = await entries

    def _board() -> dict:
        storage = shared_storage(Path(project_path))
        legacy = None
        try:  # the legacy lane belongs to the delivery plugin as well
            legacy = extension.legacy_elements(storage)
        except Exception:
            pass
        parked = None
        try:  # parked elements belong to the delivery plugin as well
            parked = extension.parked_elements(project_path, storage)
        except Exception:
            pass
        return delivery_board(
            project_path,
            storage=storage,
            queue_entries=entries,
            legacy_entries=legacy,
            parked_entries=parked,
            plugin=plugin,
            **kwargs,
        )

    # Model, journal and projection reads are blocking: keep them off the
    # event loop.
    return await asyncio.to_thread(_board)


def _registry_get_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.registry_tools import registry_get

    return registry_get(project_path, **kwargs)


def _pipeline_status_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.registry_tools import pipeline_status

    return pipeline_status(project_path, **kwargs)


def _agent_health_sync(project_path: str, **kwargs: Any) -> dict:
    from src.mcp.registry_tools import agent_health

    return agent_health(project_path, **kwargs)


# ======================================================================
# Async wrappers for project tools
# ======================================================================


async def _git_history_async(
    adapter: IEditorAdapter, file_path: str, max_count: int
) -> dict:
    from src.mcp.tools_project import git_history_tool

    return await git_history_tool(adapter, file_path=file_path, max_count=max_count)


async def _git_diff_async(adapter: IEditorAdapter, file_path: str) -> dict:
    from src.mcp.tools_project import git_diff_tool

    return await git_diff_tool(adapter, file_path=file_path)


async def _git_branches_async(adapter: IEditorAdapter) -> dict:
    from src.mcp.tools_project import git_branches_tool

    return await git_branches_tool(adapter)


async def _get_file_tree_async(adapter: IEditorAdapter, path: str) -> dict:
    from src.mcp.tools_project import get_file_tree_tool

    return await get_file_tree_tool(adapter, path=path)


async def _generate_diagram_async(
    project_path: str,
    aspect: str,
    diagram_type: str,
    node_path: str,
    relation_scope: str = "",
    output_format: str = "mermaid",
) -> dict:
    from src.mcp.tools_project import generate_diagram_tool

    return await generate_diagram_tool(
        project_path=project_path,
        aspect_name=aspect,
        diagram_type=diagram_type,
        node_path=node_path,
        relation_scope=relation_scope,
        output_format=output_format,
    )


async def _list_diagram_types_async(aspect: str) -> dict:
    from src.mcp.tools_project import list_diagram_types_tool

    return await list_diagram_types_tool(aspect=aspect)


async def _generate_local_diagram_async(
    project_path: str, storage, aspect: str, node_path: str
) -> dict:
    from src.export.local_diagram import LocalDiagramGenerator

    gen = LocalDiagramGenerator(storage)
    return await gen.generate(
        project_path=Path(project_path),
        aspect=aspect,
        node_path=node_path,
    )


async def _analyze_image_async(file_path: str) -> dict:
    from src.export.image_analyzer import ImageAnalyzer

    analyzer = ImageAnalyzer(storage=None)  # type: ignore[arg-type] # single-file analysis never touches storage
    return await analyzer.analyze(file_path)


# ======================================================================
# Version, revision, config, plugin, file-browser, and gzip helpers
# ======================================================================


def _server_version() -> str:
    """Package version, falling back to the ``VERSION`` file (mirrors
    ``MCPHandler._do_initialize``'s resolution, kept separate to avoid
    touching that method's behavior)."""
    from importlib.metadata import version as get_version

    try:
        return get_version("spec-editor")
    except Exception:
        version_file = Path(__file__).parent.parent.parent / "VERSION"
        try:
            return version_file.read_text().strip()
        except Exception:
            return "1.4.0"


@implements("COM-935")
def _read_code_revision(code_root: Path | None = None) -> str:
    """The revision of the code this module was loaded from, or ``""``: a
    promoted build's ``.blue-revision.json`` (the revision ``current`` is
    compared by), else git HEAD of a checkout.


    """
    import subprocess

    root = code_root or Path(__file__).resolve().parent.parent.parent
    try:
        marker = json.loads((root / ".blue-revision.json").read_text(encoding="utf-8"))
        if isinstance(marker, dict) and marker.get("revision"):
            return str(marker["revision"])
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return out.stdout.strip()
    except Exception:
        return ""


#: Resolved once at import: the revision this process loaded, not whatever
#: ``current`` points at later.
_LOADED_REVISION = _read_code_revision()


def _load_local_yaml_dict(project_path: str | Path) -> dict:
    """Read and parse a project's ``local.yaml`` in full.

    Missing file, unreadable file, or a YAML parse error all just mean
    "no config" (``{}``) — never raises — but returns the whole parsed
    document instead of one sub-key (for ``ServerFacade.local_yaml`` /
    ``ServiceContext.config``).
    """

    local_yaml = Path(project_path) / "local.yaml"
    if not local_yaml.exists():
        return {}
    try:
        from src.config.layered_settings import read_project_settings

        return read_project_settings(local_yaml.parent)
    except Exception:
        return {}


@implements("COM-124")
def _openai_api_config(project_path: str | None) -> dict:
    """Read a project's ``local.yaml`` → ``openai_api:`` section.



    Read directly from ``local.yaml`` (same pattern as ``_planka_token``)
    rather than via ``src.config.settings.Settings.openai_api`` — that
    pydantic model is env-only (no local.yaml merge step) today. Off
    (``enabled: False``) by default, with ``agents: ["spec-editor"]``,
    mirroring ``OpenAIApiSettings``'s own defaults.
    """
    if not project_path:
        return {"enabled": False, "agents": ["spec-editor"]}
    loader = _server_attr("_load_local_yaml_dict", _load_local_yaml_dict)
    raw = loader(project_path).get("openai_api")
    if not isinstance(raw, dict):
        raw = {}
    agents = raw.get("agents")
    if not isinstance(agents, list) or not agents:
        agents = ["spec-editor"]
    return {
        "enabled": bool(raw.get("enabled", False)),
        "agents": [str(a) for a in agents],
    }


def _build_server_facade(handler: Any, project_path: str | None) -> ServerFacade:
    """Build the small facade handed to plugin route handlers via
    ``RouteContext.server``."""

    def _local_yaml() -> dict:
        if not project_path:
            return {}
        loader = _server_attr("_load_local_yaml_dict", _load_local_yaml_dict)
        return loader(project_path)

    return ServerFacade(
        sse_hub=handler.sse_hub if handler is not None else None,
        project_writable=bool(handler._writable) if handler is not None else False,
        local_yaml=_local_yaml,
        version=_server_version(),
    )


def _plugin_routes_for_method(method: str) -> list[PluginRoute]:
    """Collect every plugin-registered HTTP route for ``method`` (GET/POST),
    across all installed plugins, in plugin-discovery order.

    Rebuilt from ``get_plugins()`` (itself cached) on every call rather
    than cached again here — plugin counts are small and
    ``register_http_routes()`` is expected to be a cheap, static list, so
    there is no real cost, and it keeps test-injected plugins
    (``src.hooks.register_test_plugin``) visible immediately. A plugin
    whose ``register_http_routes()`` raises is skipped (logged) so one
    broken plugin can't take down routing for every other plugin.
    """
    from src.hooks import get_plugins

    log = _server_attr("logger", logger)
    routes: list[PluginRoute] = []
    for plugin in get_plugins():
        try:
            plugin_routes = plugin.register_http_routes()
        except Exception:
            log.warning(
                "plugin_register_http_routes_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )
            continue
        for route in plugin_routes or []:
            if route.method.upper() == method:
                routes.append(route)
    return routes


def _match_plugin_route(method: str, path: str) -> PluginRoute | None:
    """Find the plugin route matching ``method`` + ``path`` (query string
    stripped before matching).

    An exact match always wins over a prefix match, regardless of
    registration order. Among prefix matches, the longest ``path`` wins
    (most specific first).
    """
    candidates = _plugin_routes_for_method(method.upper())
    path_only = path.split("?", 1)[0]

    for route in candidates:
        if not route.prefix and route.path == path_only:
            return route

    best: PluginRoute | None = None
    for route in candidates:
        if route.prefix and path_only.startswith(route.path):
            if best is None or len(route.path) > len(best.path):
                best = route
    return best


# ── Plugin services: started/stopped by mcp_server() ──

_ACTIVE_PLUGIN_SERVICES: list[tuple[Any, Any]] = []  # [(plugin, PluginService), ...]


def _is_green_copy() -> bool:
    """True when this process is the green (development) copy's stand."""
    return os.environ.get("SPEC_EDITOR_COPY") == "green"


@implements("COM-1542")
def _bounded_startup_call(
    target: str, func: Any, timeout_s: float | None = None
) -> Any:
    """Run ``func()`` for the start-up step ``target`` in a daemon thread and
    wait for it at most ``timeout_s``; log the target before waiting. A step
    that does not finish in time is abandoned (it keeps running in its thread)
    and raises ``TimeoutError``, so a blocked step cannot stop /capabilities.


    """
    log = _server_attr("logger", logger)
    default_timeout = _server_attr("STARTUP_WAIT_TIMEOUT_S", STARTUP_WAIT_TIMEOUT_S)
    limit = default_timeout if timeout_s is None else timeout_s
    log.info("startup_wait", target=target, timeout_s=limit)
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = func()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    thread = threading.Thread(target=run, name=f"startup:{target}", daemon=True)
    thread.start()
    thread.join(limit)
    if thread.is_alive():
        log.warning("startup_wait_timed_out", target=target, timeout_s=limit)
        raise TimeoutError(
            f"start-up step {target} did not finish within {limit:.0f} s"
        )
    if "error" in box:
        raise box["error"]
    return box.get("value")


@implements("COM-308", "COM-3106", note=").")
def _start_plugin_services(
    project_path: Path | None,
    storage: Any,
    transport: str,
    writable: bool,
    *,
    engine_process: bool = False,
) -> None:
    """Call every plugin's ``register_services()`` (unconditionally, not
    just in writable HTTP or engine-process mode) and start whatever services
    it returns.

    A plugin decides for itself, from ``ServiceContext``'s ``writable``/
    ``transport``/``storage``/``engine_process``, whether it has anything to
    actually start — background engine services start only in engine-process
    mode (``engine_process=True`` or ``transport == "engine"``), while
    ``register_services`` is still called in every other mode too, because a
    plugin may need the call itself as a hook (e.g. to record this
    project-server's writability for its own ``is_project_writable``
    bookkeeping) even when it starts nothing. A plugin whose
    ``register_services()``/a service's ``start()`` raises is skipped
    (logged) so one broken service can't prevent the others — or the
    server itself — from starting.
    """
    if project_path is None:
        return

    from src.hooks import get_plugins

    log = _server_attr("logger", logger)
    loader = _server_attr("_load_local_yaml_dict", _load_local_yaml_dict)
    config = loader(project_path)
    is_engine = bool(engine_process or transport == "engine")
    ctx = ServiceContext(
        project_path=Path(project_path),
        storage=storage,
        transport=transport,
        writable=writable,
        config=config,
        engine_process=is_engine,
    )

    # Only actually START a returned service in writable HTTP or engine-process
    # mode with a loaded project + storage — register_services() itself is still
    # called above this check for every plugin regardless (see the
    # docstring's "called for every plugin after core startup" note): a
    # plugin may want the call as a hook even when it starts nothing.
    # A green-copy stand process (SPEC_EDITOR_COPY=green) runs no engine
    # sweep, Ops tick, in-server workers or promotion (
    may_start = (
        (transport == "http" or is_engine)
        and writable
        and storage is not None
        and not _is_green_copy()
    )

    for plugin in get_plugins():
        try:
            services = _bounded_startup_call(
                f"register_services:{type(plugin).__name__}",
                lambda plugin=plugin: plugin.register_services(ctx),
            )
        except Exception:
            log.warning(
                "plugin_register_services_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )
            continue
        if not may_start:
            continue
        for service in services or []:
            try:
                _bounded_startup_call(
                    f"service_start:{type(plugin).__name__}.{getattr(service, 'name', '?')}",
                    service.start,
                )
            except Exception:
                log.warning(
                    "plugin_service_start_failed",
                    plugin=type(plugin).__name__,
                    service=getattr(service, "name", "?"),
                    exc_info=True,
                )
                continue
            _ACTIVE_PLUGIN_SERVICES.append((plugin, service))
            log.info(
                "plugin_service_started",
                plugin=type(plugin).__name__,
                service=getattr(service, "name", "?"),
            )


def _stop_plugin_services() -> None:
    """Stop every service started by :func:`_start_plugin_services`.

    Registered via ``atexit`` from ``mcp_server()`` — best-effort: one
    service's ``stop()`` raising never prevents the others from being
    asked to stop.
    """
    log = _server_attr("logger", logger)
    for plugin, service in _ACTIVE_PLUGIN_SERVICES:
        try:
            service.stop()
        except Exception:
            log.warning(
                "plugin_service_stop_failed",
                plugin=type(plugin).__name__,
                service=getattr(service, "name", "?"),
                exc_info=True,
            )
    _ACTIVE_PLUGIN_SERVICES.clear()


def _plugin_service_statuses(plugin: Any) -> list[dict]:
    """``status()`` of every currently-active service owned by ``plugin``.

    A service whose ``status()`` raises reports a synthetic error dict
    instead of breaking ``GET /capabilities`` for every other plugin.
    """
    log = _server_attr("logger", logger)
    statuses = []
    for owner, service in _ACTIVE_PLUGIN_SERVICES:
        if owner is not plugin:
            continue
        try:
            statuses.append(service.status())
        except Exception:
            log.warning(
                "plugin_service_status_failed",
                plugin=type(plugin).__name__,
                service=getattr(service, "name", "?"),
                exc_info=True,
            )
            statuses.append(
                {"name": getattr(service, "name", "?"), "error": "status() raised"}
            )
    return statuses


@implements("MOD-001.capabilities", note="``core.revision`` is the code revision")
def _build_capabilities_payload(handler: Any) -> dict:
    """Build the ``GET /capabilities`` / MCP ``capabilities`` tool payload.

    Shared by the raw HTTP route (``_MCPHTTPHandler._handle_capabilities``)
    and the MCP tool (``MCPHandler._handle_capabilities_tool``) so the two
    surfaces can never drift. A plugin whose ``capabilities()``,
    ``frontend_manifest()``, or ``vscode_contribution()`` raises is
    skipped (logged) for that plugin's entry only — never the whole route.


    the running process loaded.
    """
    from src.hooks import get_plugins

    log = _server_attr("logger", logger)
    plugins_info: list[dict] = []
    for plugin in get_plugins():
        try:
            caps = plugin.capabilities()
        except Exception:
            log.warning(
                "plugin_capabilities_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )
            continue
        if not caps:
            continue

        manifest_url = None
        try:
            manifest = plugin.frontend_manifest()
            if manifest and _servable_plugin_static_dir(plugin) is not None:
                manifest_name = manifest.get("name") or caps.get("name")
                if manifest_name:
                    manifest_url = f"/plugins/{manifest_name}/manifest.json"
        except Exception:
            log.warning(
                "plugin_frontend_manifest_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )

        vscode_info = None
        try:
            entry_path = plugin.vscode_contribution()
            if entry_path:
                vscode_info = {"entry_path": str(entry_path)}
        except Exception:
            log.warning(
                "plugin_vscode_contribution_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )

        plugins_info.append(
            {
                "name": caps.get("name"),
                "version": caps.get("version"),
                "features": list(caps.get("features") or []),
                "ui": {"manifest_url": manifest_url},
                "services": _plugin_service_statuses(plugin),
                "vscode": vscode_info,
            }
        )

    loaded_revision = _server_attr("_LOADED_REVISION", _LOADED_REVISION)
    return {
        "core": {
            "version": _server_version(),
            "revision": loaded_revision,
            "copy": "green" if _is_green_copy() else "blue",
        },
        "plugins": plugins_info,
        "project": {
            "path": str(handler._project_path or ""),
            "key": handler._project_key,
        }
        if handler is not None
        else None,
    }


def _plugin_build_root() -> Path:
    """The build root this server runs from (the pinned build)."""
    return Path(__file__).resolve().parents[2]


@implements("COM-1509")
def _pinned_plugin_static_dir(static_dir: Path) -> Path | None:
    """The UI bundle dir of a directory plugin, taken from the pinned build.



    A ``plugins/<name>/<rel>`` dir outside the build root (the working tree)
    maps to the same path under the build root; when the build lacks it the
    result is ``None``, never the working tree. A dir inside the build root
    is returned as is.
    """
    build_root_fn = _server_attr("_plugin_build_root", _plugin_build_root)
    root = build_root_fn().resolve()
    if static_dir.is_relative_to(root):
        return static_dir
    parts = static_dir.parts
    if "plugins" not in parts[:-1]:
        return static_dir
    idx = len(parts) - 1 - parts[::-1].index("plugins")
    if idx + 1 >= len(parts):
        return static_dir
    pinned = root / "plugins" / Path(*parts[idx + 1 :])
    return pinned if pinned.is_dir() else None


@implements("COM-1509")
def _servable_plugin_static_dir(plugin) -> Path | None:
    """Resolved UI bundle dir servable from this build, or ``None``."""
    try:
        static_dir = plugin.frontend_static_dir()
    except Exception:
        _server_attr("logger", logger).warning(
            "plugin_frontend_static_dir_failed",
            plugin=type(plugin).__name__,
            exc_info=True,
        )
        return None
    if static_dir is None:
        return None
    pin_static = _server_attr("_pinned_plugin_static_dir", _pinned_plugin_static_dir)
    pinned = pin_static(Path(static_dir).resolve())
    return pinned if pinned is not None and pinned.is_dir() else None


@implements("WID-066")
def _files_root_dir(project_path: "str | None", root_name: str) -> Path | None:
    """Resolve ``<project_path>/<root_name>`` for ``root_name in {"logs", "e2e"}``.

    Returns ``None`` for an unknown root, a missing ``project_path``, or a
    directory that doesn't exist (the frontend renders that as "no files").
    """
    if not project_path or root_name not in _FILES_ROOTS:
        return None
    base = (Path(project_path) / root_name).resolve()
    if not base.is_dir():
        return None
    return base


@implements("WID-066")
def _files_resolve_path(base: Path, rel_path: str) -> Path | None:
    """Resolve ``rel_path`` inside ``base``, rejecting any escape (``..``,
    absolute paths, or a symlink that resolves outside ``base``)."""
    if not rel_path:
        return None
    candidate = (base / rel_path).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate


@implements("WID-066")
def _files_list_tree(base: Path, rel: str = "") -> list[dict]:
    """List ``base/rel`` as a tree of ``{name, path, type, size, children?}``
    entries (dirs first, then files, alphabetically). Entries that escape
    ``base`` (symlinks) or can't be read are silently skipped."""
    current = base / rel if rel else base
    entries: list[dict] = []
    try:
        items = sorted(
            current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
        )
    except OSError:
        return entries
    for item in items:
        try:
            item.resolve().relative_to(base)
        except (OSError, ValueError):
            continue
        item_rel = f"{rel}/{item.name}" if rel else item.name
        if item.is_dir():
            entries.append(
                {
                    "name": item.name,
                    "path": item_rel,
                    "type": "dir",
                    "size": 0,
                    "children": _files_list_tree(base, item_rel),
                }
            )
        elif item.is_file():
            try:
                size = item.stat().st_size
            except OSError:
                size = 0
            entries.append(
                {"name": item.name, "path": item_rel, "type": "file", "size": size}
            )
    return entries


def _find_plugin_by_manifest_name(name: str):
    """Return the installed plugin whose ``frontend_manifest()['name']``
    equals ``name``, or ``None``.

    A plugin whose ``frontend_manifest()`` raises is skipped (logged).
    """
    from src.hooks import get_plugins

    log = _server_attr("logger", logger)
    for plugin in get_plugins():
        try:
            manifest = plugin.frontend_manifest()
        except Exception:
            log.warning(
                "plugin_frontend_manifest_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )
            continue
        if manifest and manifest.get("name") == name:
            return plugin
    return None


def _rewrite_manifest_urls(manifest: dict, plugin_name: str) -> dict:
    """Rewrite a plugin's raw ``frontend_manifest()`` dict so ``entry``/
    ``styles`` point at the URLs the core server actually serves them at
    (``GET /plugins/<name>/ui/<file>``) instead of bare filenames."""
    result = dict(manifest)
    entry = result.get("entry")
    if isinstance(entry, str) and entry:
        result["entry"] = f"/plugins/{plugin_name}/ui/{entry}"
    styles = result.get("styles")
    if isinstance(styles, list):
        result["styles"] = [
            f"/plugins/{plugin_name}/ui/{s}" if isinstance(s, str) and s else s
            for s in styles
        ]
    return result


def _accepts_gzip(accept_encoding: str | None) -> bool:
    """True when an ``Accept-Encoding`` value lists gzip with a non-zero q."""
    for part in (accept_encoding or "").split(","):
        name, _, params = part.partition(";")
        if name.strip().lower() != "gzip":
            continue
        q = params.strip()
        if q.startswith("q="):
            try:
                return float(q[2:]) > 0
            except ValueError:
                return False
        return True
    return False


def _maybe_gzip(body: bytes, accept_encoding: str | None) -> tuple[bytes, bool]:
    """``(body, gzipped)`` — compressed only when the client asked and the
    body is big enough to be worth it."""
    if len(body) < _GZIP_MIN_BYTES or not _accepts_gzip(accept_encoding):
        return body, False
    import gzip

    return gzip.compress(body, compresslevel=_GZIP_LEVEL), True


def _fake_methodology():
    from src.config.methodology import Methodology

    return Methodology(name="mcp", version="1.0")


def build_list_projects_payload(adapter: Any, base_dir: Path | None) -> dict[str, Any]:
    """Build project discovery summary list for ``list_projects``."""
    projects = adapter.find_projects(base_dir)
    enriched = []
    for p in projects:
        info: dict[str, Any] = {
            "path": str(p.path),
            "name": str(p.path),  # Full path — same value accepted as project_path
            "methodology": p.methodology,
            "element_count": p.element_count,
        }
        try:
            import yaml

            mpath = Path(p.path) / "methodology.yaml"
            if mpath.is_file():
                raw = yaml.safe_load(mpath.read_text()) or {}
                info["methodology_version"] = str(raw.get("version", "?"))
                info["aspects_count"] = len(raw.get("aspects", []))
        except Exception:
            pass
        enriched.append(info)
    return {"projects": enriched, "count": len(enriched)}


def build_project_info_payload(pp: Path, project_key: str) -> dict[str, Any]:
    """Read methodology metadata and element status counts for ``get_project_info``."""
    import yaml

    raw = yaml.safe_load((pp / "methodology.yaml").read_text()) or {}
    element_count = 0
    status_counts: dict[str, int] = {}
    aspects_dir = pp / "aspects"
    if aspects_dir.is_dir():
        for md_file in aspects_dir.rglob("*.md"):
            element_count += 1
            st = "draft"
            try:
                text = md_file.read_text()
                if text.startswith("---"):
                    end = text.find("---", 3)
                    if end > 0:
                        fm = yaml.safe_load(text[3:end]) or {}
                        st = str(fm.get("status", "draft"))
            except Exception:
                pass
            status_counts[st] = status_counts.get(st, 0) + 1
    return {
        "project_path": str(pp),
        "project_key": project_key,
        "name": str(pp),
        "methodology": raw.get("name", "?"),
        "methodology_version": str(raw.get("version", "?")),
        "description": raw.get("description", ""),
        "aspects": [
            {
                "name": a.get("name", "?"),
                "title": a.get("title", ""),
                "element_types": [
                    {"name": et.get("name", "?"), "title": et.get("title", "")}
                    for et in a.get("element_types", [])
                ],
                "relationship_types": [
                    {"name": rt.get("name", "?"), "title": rt.get("title", "")}
                    for rt in a.get("relationship_types", [])
                ],
            }
            for a in raw.get("aspects", [])
        ],
        "element_count": element_count,
        "status_breakdown": status_counts,
    }


@implements("REQ-490")
def reengineer_write_refusal(records: list[dict]) -> str | None:
    """Refuse any reengineer write that targets a tool-own element."""
    from src.roles.self_improvement import reengineer_tool_own_element_refusal

    for record in records:
        if not isinstance(record, dict):
            continue
        refusal = reengineer_tool_own_element_refusal(
            str(record.get("aspect") or ""),
            str(record.get("element_type") or ""),
            element_id=str(record.get("id") or ""),
            attributes=(
                record.get("attributes")
                if isinstance(record.get("attributes"), dict)
                else None
            ),
        )
        if refusal is not None:
            return refusal
    return None


@implements("COM-2967")
def anchor_reengineer_record(record: dict, code_root: Path) -> None:
    """Resolve and attach stable symbol anchors onto a reengineer MCP write record."""
    from src.agents.open_core_analysis import anchor_reengineer_element

    anchor = anchor_reengineer_element(
        code_dir=code_root,
        provenance_source=record.get("provenance_source"),
        provenance_sources=record.get("provenance_sources"),
        provenance_symbol=record.get("provenance_symbol"),
        provenance_symbols=record.get("provenance_symbols"),
        title=str(record.get("title") or ""),
        element_type=str(record.get("element_type") or ""),
    )
    if anchor["provenance_source"]:
        record["provenance_source"] = anchor["provenance_source"]
    if anchor["provenance_sources"]:
        record["provenance_sources"] = anchor["provenance_sources"]
    if anchor["provenance_symbol"]:
        record["provenance_symbol"] = anchor["provenance_symbol"]
    if anchor["provenance_symbols"]:
        record["provenance_symbols"] = anchor["provenance_symbols"]


def _reengineer_step_error_reason(result: dict) -> str:
    """Extract a concise failure reason from a failing MCP tool result."""
    text = _result_text(result).strip()
    if text:
        try:
            body = json.loads(text)
        except (ValueError, TypeError):
            body = None
        if isinstance(body, dict):
            reason = body.get("error") or body.get("message")
            if reason:
                return str(reason)[:300]
        return text[:300]
    reason = result.get("error") or result.get("message") or ""
    return str(reason)[:300]


@implements("COM-1702", "COM-2267", "COM-2654", "COM-1047")
def record_reengineer_step(
    params: dict,
    result: dict,
    session: dict,
    *,
    storage: Any = None,
    project_path: Path | str | None = "",
) -> None:
    """Journal scans and successful writes made by an MCP reengineer."""
    from src.tracing import emit_op_event

    tool = params.get("name", "")
    if tool not in {
        "get_file_tree",
        "search_code",
        "search_symbol",
        "search_semantic",
        "read_file",
        "search_elements",
        "write_element",
        "write_elements",
        "add_relationship",
    }:
        return
    body = {}
    for item in result.get("content", []):
        if item.get("type") == "text":
            try:
                body = json.loads(item["text"])
            except (ValueError, TypeError):
                pass
            break
    ok = (
        not result.get("isError")
        and isinstance(body, dict)
        and not body.get("error")
        and body.get("status") != "error"
    )
    error = "" if ok else _reengineer_step_error_reason(result)
    arguments = params.get("arguments") or {}
    body = body if isinstance(body, dict) else {}
    is_batch = tool == "write_elements"
    records = body.get("results", []) if is_batch else [body]
    batch_items = arguments.get("elements") if is_batch else None
    name = "file_tree" if tool == "get_file_tree" else tool
    if is_batch:
        name = "write_element"
    for idx, record in enumerate(records):
        if name == "write_element" and (not ok or record.get("status") != "ok"):
            continue
        item_args = (
            batch_items[idx]
            if isinstance(batch_items, list)
            and idx < len(batch_items)
            and isinstance(batch_items[idx], dict)
            else arguments
        )
        element_id = record.get("element_id") or item_args.get("id", "")
        aspect = record.get("aspect") or item_args.get("aspect", "")
        if (
            name == "write_element"
            and not aspect
            and element_id
            and storage is not None
        ):
            try:
                aspect = storage.read_element(element_id).aspect
            except Exception:
                pass
        step_payload = {
            "task_id": session.get("task_id", ""),
            "ok": ok,
            "tool": tool,
            "element_id": element_id,
            "merged": bool(record.get("merged")),
            "aspect": aspect,
            "path": arguments.get("file_path") or arguments.get("path", ""),
        }
        if not ok:
            step_payload["error"] = error
        emit_op_event(
            f"reengineer/{name}",
            "info" if ok else "warning",
            f"reengineer/{name}",
            step_payload,
            element_id="COM-1702",
            delivery=True,
            operation=f"reengineer/{name}",
            project_path=project_path,
            outcome="ok" if ok else "error",
        )
