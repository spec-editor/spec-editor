"""Transport-agnostic JSON-RPC request handler for the MCP server."""

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from src.agents.tools import (
    build_all_handlers,
    build_read_only_handlers,
    get_tool_definitions,
)
from src.config import get_logger
from src.config.engine import MethodologyEngine
from src.mcp.server_constants import (
    _PLUGIN_TOOL_CLASSES,
    _READ_ONLY_BLOCKED_TOOLS,
    _READ_TOOLS,
    _WRITE_TOOLS,
    _session_header,
)
from src.mcp.server_helpers import (
    _agent_health_sync,
    _analyze_image_async,
    _build_capabilities_payload,
    _changeset_get_sync,
    _check_version_chain_sync,
    _delivery_board_async,
    _delta_poll,
    _duty_summary_get_sync,
    _element_at_sync,
    _element_events_sync,
    _element_versions_sync,
    _element_view_sync,
    _generate_diagram_sync,
    _get_file_tree_sync,
    _get_trace_sync,
    _git_branches_sync,
    _git_diff_sync,
    _git_history_sync,
    _inbox_sync,
    _is_read_tool,
    _is_run_active_sync,
    _journal_query_sync,
    _list_diagram_types_async,
    _list_hosts_sync,
    _list_trace_sync,
    _load_card_sync,
    _pipeline_status_sync,
    _prerequisites_get_sync,
    _projection_get_sync,
    _query_runtime_sync,
    _read_operator_kpis_sync,
    _ReadCoalescer,
    _registry_get_sync,
    _result_text,
    _run_transcript_get_sync,
    _runtime_summary_sync,
    _server_attr,
    _set_trace_sync,
    _summarize_runtime_sync,
    _tool_usage_sync,
    _trace_run_sync,
    _tree_sync,
    _usage_sums_get_sync,
    _view_layout_sync,
    build_list_projects_payload,
    build_project_info_payload,
)
from src.mcp.server_schemas import (
    _PROFILE_TOOL_SCHEMAS,
    build_mcp_handler_schemas,
    declare_tool_annotations,
)
from src.mcp.sse import SseHub
from src.mcp.sse_journal import JournalSseBridge
from src.storage.filesystem import shared_storage
from src.tracing import implements, implements_module
from src.ui.adapters.base import IEditorAdapter
from src.ui.adapters.standalone import StandaloneAdapter

implements_module(
    "COM-1452",
    "CON-163",
    "REQ-227",
    "COM-2048",
    "COM-2932",
    note="Transport-agnostic MCPHandler extracted from src/mcp/server.py.",
)

logger = get_logger("src.mcp.server")


@implements("CA-001")
class MCPHandler:
    """Handles JSON-RPC MCP requests independently of transport.

    Supports multiple projects simultaneously — each tool call includes
    a ``project_path`` argument to identify which project to operate on.
    State (storage, methodology, handlers) is cached per project path.


    """

    @implements("COM-1361", note="the one registered project this engine serves")
    def __init__(
        self,
        project_path: Path | None = None,
        writable: bool = True,
        adapter: IEditorAdapter | None = None,
        project_key: str | None = None,
    ) -> None:

        self._project_key = project_key
        self._project_path = project_path.resolve() if project_path else None
        self._writable = writable
        self._adapter = (
            adapter or _server_attr("StandaloneAdapter", StandaloneAdapter)()
        )
        self._sse_hub = _server_attr("SseHub", SseHub)()
        # Tails the journal for events written by producers that don't call
        # ``_sse_hub.notify(...)`` directly (plugins, CLI, pipeline runner,
        # agents) — see src/mcp/sse_journal.py. Only started for HTTP
        # transport, when a project path is known (mcp_server(), below);
        # left unset (no background thread) for stdio/tests.
        self._journal_bridge: JournalSseBridge | None = None
        self._storage: Any = None
        # ── Per-project state: key = resolved project path string ──
        self._states: dict[str, dict[str, Any]] = {}
        # ── Client info from initialize (used to filter agent-only tools) ──
        self._client_name: str = ""
        # ── In-flight coalescing for concurrent identical read-only calls ──
        self._read_coalescer = _ReadCoalescer()
        from src.mcp.call_bursts import CallBursts

        self._call_bursts = CallBursts()
        if project_path:
            self._get_state(str(project_path.resolve()))

    # ── Single-project guard ──

    @implements("COM-1361.serve_single_project")
    def check_project_key(self, call_key: str | None) -> bool:
        """True when the call may proceed; a foreign/missing key is journalled."""
        # A call that names no key addresses the engine's own project (REQ-010:
        # one project per engine until a foreign client exists): the web UI, the
        # operator tools and the stdio clients send none. Only a DIFFERENT key is
        # foreign (operator 2026-10-14, SRC-BUG-512: the strict form failed every
        # release smoke with 403 and would have broken the UI on promotion).
        if self._project_key is None or call_key == self._project_key:
            return True
        if not call_key and not self._registry_is_strict():
            return True
        if self._project_path is not None:
            from src.tracing import emit_op_event

            emit_op_event(
                "server/project_mismatch",
                "info",
                "server/project_mismatch",
                {"engine_key": self._project_key, "call_key": call_key or ""},
                project_path=self._project_path,
                element_id="COM-1361",
                operation="check_project_key",
                delivery=True,
                outcome="ok",
            )
        return False

    @implements("COM-1626.guard_write_project", "COM-2267")
    def guard_write_project(
        self, tool: str, call_key: str | None, call_path: str | None
    ) -> dict[str, Any] | None:
        """Refusal for a state-changing call whose project identity is missing/foreign.

        A write names its caller's project key and optionally its path; a
        supplied path must equal the engine's. Neither key nor path addresses the
        engine's own project when the engine resolves exactly one project
        (COM-1361, option A); it is refused when the registry holds several.
        Returns ``None`` when the call may proceed.



        """
        if (
            tool not in _server_attr("_WRITE_TOOLS", _WRITE_TOOLS)
            and tool != "allocate_id"
        ):
            return None
        if self._project_key is None and self._project_path is None:
            return None
        path_ok = bool(call_path) and (
            self._project_path is None
            or Path(call_path or "").resolve() == self._project_path
        )
        if (
            not call_key
            and (not call_path or path_ok)
            and not self._registry_is_strict()
        ):
            return None
        key_ok = bool(call_key) and (
            self._project_key is None or call_key == self._project_key
        )
        if key_ok and (not call_path or path_ok):
            return None
        if self._project_path is not None:
            from src.tracing import emit_op_event

            emit_op_event(
                "server/project_mismatch",
                "info",
                "server/project_mismatch",
                {"engine_key": self._project_key or "", "call_key": call_key or ""},
                project_path=self._project_path,
                element_id="COM-1626",
                operation="guard_write_project",
                delivery=True,
                outcome="ok",
            )
        return {
            "status": "error",
            "error": "project/mismatch",
            "message": (
                f"project/mismatch: caller key={call_key or ''!r} path={call_path or ''!r}; "
                f"engine key={self._project_key or ''!r} path={str(self._project_path or '')!r}"
            ),
            "caller": {"key": call_key or "", "path": call_path or ""},
            "engine": {
                "key": self._project_key or "",
                "path": str(self._project_path or ""),
            },
        }

    @staticmethod
    @implements("COM-1361.serve_single_project", "COM-2791.count_strict_projects")
    def _registry_is_strict() -> bool:
        """Strict mode: the registry holds more than one project with a path."""
        from src.config.project_registry import count_strict_projects, registry_home

        try:
            return count_strict_projects(registry_home()) > 1
        except Exception:
            return False

    # ── State management ──

    def _get_state(self, project_path: str) -> dict[str, Any]:
        """Get or lazily initialize state for a project path."""
        resolved = str(Path(project_path).resolve())
        if resolved not in self._states:
            self._init_state_for(Path(resolved))
        return self._states[resolved]

    @staticmethod
    def _resolve_project_path(host_path: str) -> Path | None:
        """Map a host fullpath to the container-accessible project path.

        Architecture:
          The extension passes host fullpaths (e.g. /Users/.../Documents/Droid/<project>)
          read from local.yaml's ``project_path`` field. The MCP server runs inside a
          Docker container where host paths do not exist — the host directory is mounted
          at a container path (e.g. /projects).

          This method applies a configured prefix mapping to convert host paths
          to container paths. The mapping is defined by two environment variables:

            SPEC_EDITOR_MOUNT_HOST      — host directory mounted into the container
            SPEC_EDITOR_MOUNT_CONTAINER — corresponding path inside the container

          Example:
            Host path:      /workspace/my-project
            Mount host:     /workspace
            Mount container: /projects
            Result:         /projects/my-project

          If no env vars are configured, falls back to legacy behaviour:
          /projects/<basename>.

          Also checks for a ``spec-editor`` subdirectory if methodology.yaml
          is not found in the given directory directly.

        Returns:
            Resolved Path if methodology.yaml is found, None otherwise.
        """
        from src.config.engine import resolve_project_path

        pp = Path(host_path)
        resolved = resolve_project_path(pp)
        if resolved is not None:
            return resolved

        mount_host = os.environ.get("SPEC_EDITOR_MOUNT_HOST", "")
        mount_container = os.environ.get("SPEC_EDITOR_MOUNT_CONTAINER", "")
        remapped = None
        if mount_host and mount_container and host_path.startswith(mount_host):
            rel = host_path[len(mount_host) :].lstrip("/")
            remapped = Path(mount_container) / rel
        if remapped is None:
            # Legacy fallback: try /projects/<basename>
            remapped = Path("/projects") / pp.name
        if resolve_project_path(remapped) is not None:
            return resolve_project_path(remapped)
        return None

    @implements("REQ-393", note="the shared sidebar list uses this tool, not tree.")
    def _init_state_for(self, pp: Path) -> None:
        """Load storage, methodology, and build handlers for a project."""
        original_key = str(pp)
        resolved = self._resolve_project_path(str(pp))
        if resolved is None:
            raise FileNotFoundError(f"methodology.yaml not found in {pp}")
        pp = resolved

        storage = _server_attr("shared_storage", shared_storage)(pp)
        method_path = pp / "methodology.yaml"
        engine = (
            _server_attr("MethodologyEngine", MethodologyEngine).from_path(method_path)
            if method_path.exists()
            else None
        )
        if engine is None:
            raise FileNotFoundError(f"methodology.yaml not found in {pp}")
        source_dir = str(pp / "source")

        # ── Build agent tool handlers ──
        handlers: dict[str, Callable] = {}
        try:
            if self._writable:
                handlers = _server_attr("build_all_handlers", build_all_handlers)(
                    storage, cast(Any, engine), source_dir
                )
            else:
                handlers = _server_attr(
                    "build_read_only_handlers", build_read_only_handlers
                )(storage, cast(Any, engine), source_dir)
        except Exception:
            pass

        # Inject project-level tools
        self._inject_project_tools(handlers, pp, storage, engine)

        list_elements = handlers.get("list_all_elements")
        if list_elements is not None:
            handlers["list_all_elements"] = lambda **kw: _delta_poll(
                str(pp), "list_all_elements", kw, lambda a: list_elements(**a)
            )

        state = {
            "storage": storage,
            "methodology": engine,
            "handlers": handlers,
            "source_dir": source_dir,
            "project_path": str(pp),
        }
        # Store under original host key so _get_state can find it
        self._states[original_key] = state
        # Also store under resolved container path for direct lookups
        if str(pp) != original_key:
            self._states[str(pp)] = state

        _server_attr("logger", logger).info(
            "mcp_project_loaded", path=str(pp), elements=len(storage.list_all())
        )

    @implements(
        "COM-1532",
        "COM-2111",
        "COM-1454",
        "COM-1951",
        note="the methodology is handed in by the caller, so; @implements COM-2112 -- session task operations.; open-core analysis tools; a plugin's own override below.",
    )
    def _inject_project_tools(
        self, handlers: dict, pp: Path, storage: Any, methodology: Any = None
    ) -> None:
        """Inject project-level tools into the handler dict.


        the open-core analysis tools no longer raise NameError at start-up and
        the e2e stand's MCP server comes up.
        """
        adapter = self._adapter

        handlers["get_file_tree"] = lambda path="", code_dir="", **kw: (
            _get_file_tree_sync(adapter, str(Path(code_dir or pp) / path))
        )
        handlers["git_history"] = (
            lambda file_path="", element_id="", max_count=50, **kw: _git_history_sync(
                adapter, storage, str(pp), file_path, element_id, max_count
            )
        )
        handlers["git_diff"] = lambda file_path="", element_id="", **kw: _git_diff_sync(
            adapter, storage, str(pp), file_path, element_id
        )
        handlers["git_branches"] = lambda **kw: _git_branches_sync(adapter)
        handlers["generate_diagram"] = (
            lambda aspect="", diagram_type="graph", node_path="", relation_scope="", engine="template", format="mermaid", **kw: (
                _generate_diagram_sync(
                    str(pp),
                    storage,
                    aspect,
                    diagram_type,
                    node_path,
                    relation_scope,
                    engine,
                    format,
                )
            )
        )
        handlers["is_run_active"] = lambda **kw: _is_run_active_sync(str(pp), storage)
        handlers["journal_query"] = lambda **kw: _journal_query_sync(str(pp), **kw)
        handlers["duty_summary_get"] = lambda **kw: _duty_summary_get_sync(
            str(pp), **kw
        )
        handlers["tool_usage"] = lambda **kw: _tool_usage_sync(str(pp), **kw)
        handlers["usage_sums_get"] = lambda **kw: _usage_sums_get_sync(str(pp), **kw)
        handlers["read_operator_kpis"] = lambda **kw: _read_operator_kpis_sync(**kw)
        handlers["projection_get"] = lambda **kw: _delta_poll(
            str(pp), "projection_get", kw, lambda a: _projection_get_sync(str(pp), **a)
        )
        handlers["list_hosts"] = lambda **kw: _list_hosts_sync(storage)

        from src.mcp.session_tasks import SESSION_TASK_HANDLERS

        for _name, _fn in SESSION_TASK_HANDLERS.items():
            handlers[_name] = lambda _fn=_fn, **kw: _fn(
                str(pp), **{k: v for k, v in kw.items() if k != "project_path"}
            )
        handlers["changeset_get"] = lambda **kw: _changeset_get_sync(
            str(pp), storage, **kw
        )
        handlers["element_at"] = lambda **kw: _element_at_sync(str(pp), storage, **kw)
        handlers["element_versions"] = lambda **kw: _element_versions_sync(
            str(pp), **kw
        )
        handlers["check_version_chain"] = lambda **kw: _check_version_chain_sync(
            str(pp), storage, **kw
        )
        handlers["tree"] = lambda **kw: _delta_poll(
            str(pp), "tree", kw, lambda a: _tree_sync(storage, **a)
        )
        handlers["load_card"] = lambda **kw: _load_card_sync(str(pp), storage, **kw)
        from src.mcp.journal_tools import warm_card_methodology

        warm_card_methodology(pp)
        handlers["element_view"] = lambda **kw: _element_view_sync(
            str(pp), storage, **kw
        )
        handlers["element_events"] = lambda **kw: _element_events_sync(
            str(pp), storage, **kw
        )
        handlers["runtime_summary"] = lambda **kw: _runtime_summary_sync(
            str(pp), storage, **kw
        )
        handlers["inbox"] = lambda **kw: _inbox_sync(str(pp), **kw)
        handlers["prerequisites_get"] = lambda **kw: _prerequisites_get_sync(
            str(pp), **kw
        )
        handlers["delivery_board"] = lambda **kw: _delivery_board_async(str(pp), **kw)
        handlers["query_runtime"] = lambda **kw: _query_runtime_sync(str(pp), **kw)
        handlers["summarize_runtime"] = lambda **kw: _summarize_runtime_sync(
            str(pp), **kw
        )
        handlers["profile_list"] = lambda **kw: __import__(
            "src.profiling", fromlist=["list_profiles"]
        ).list_profiles(str(pp), host=kw.get("host"), revision=kw.get("revision"))
        handlers["profile_get"] = lambda **kw: __import__(
            "src.profiling", fromlist=["read_profile"]
        ).read_profile(str(pp), kw["profile_id"])
        handlers["profile_capture"] = lambda **kw: __import__(
            "src.profiling", fromlist=["capture_profile"]
        ).capture_profile(str(pp), **kw)
        handlers["trace_run"] = lambda **kw: _trace_run_sync(str(pp), **kw)
        handlers["run_transcript_get"] = lambda **kw: _run_transcript_get_sync(
            str(pp), **kw
        )
        handlers["set_trace"] = lambda **kw: _set_trace_sync(str(pp), **kw)
        handlers["get_trace"] = lambda **kw: _get_trace_sync(str(pp), storage, **kw)
        handlers["list_trace"] = lambda **kw: _list_trace_sync(str(pp), storage, **kw)
        handlers["get_view_layout"] = lambda **kw: _view_layout_sync(
            "get_view_layout", str(pp), **kw
        )
        handlers["set_view_layout"] = lambda **kw: _view_layout_sync(
            "set_view_layout", str(pp), **kw
        )

        # ── Registry (src/agents/registry.py) — read-only ──
        handlers["registry_get"] = lambda **kw: _registry_get_sync(str(pp), **kw)
        handlers["agent_health"] = lambda **kw: _agent_health_sync(str(pp), **kw)
        handlers["pipeline_status"] = lambda **kw: _delta_poll(
            str(pp),
            "pipeline_status",
            kw,
            lambda a: _pipeline_status_sync(str(pp), **a),
        )

        from src.agents.open_core_analysis import build_analysis_handlers

        handlers.update(build_analysis_handlers(storage, str(pp), methodology))

        # ── Plugin-provided server-only tools — plugin-owned
        # tools that must stay server-mediated-only (see
        # SpecEditorPlugin.register_mcp_server_tools's docstring and
        # docs/PLUGINS.md for which ones and why). Registered here (never
        # via build_all_handlers()'s plugin.register_mcp_tools() merge,
        # and never in get_tool_definitions()) so no AgentWorker/other
        # agent-facing tool set ever gains one of this plugin's own
        # write-only tools directly.
        # A name core already holds is refused (ToolNameShadowedError).
        try:
            from src.hooks import get_plugins, merge_plugin_tools

            for plugin in get_plugins():
                try:
                    extra = plugin.register_mcp_server_tools(storage, str(pp))
                except Exception:
                    _server_attr("logger", logger).warning(
                        "plugin_register_mcp_server_tools_failed",
                        plugin=type(plugin).__name__,
                        exc_info=True,
                    )
                    continue
                try:
                    classes = plugin.mcp_server_tool_classes() or {}
                except Exception:
                    _server_attr("logger", logger).warning(
                        "plugin_mcp_server_tool_classes_failed",
                        plugin=type(plugin).__name__,
                        exc_info=True,
                    )
                    classes = {}
                _plugin_classes = _server_attr(
                    "_PLUGIN_TOOL_CLASSES", _PLUGIN_TOOL_CLASSES
                )
                _plugin_classes.update(classes)
                for name, fn in (extra or {}).items():
                    # Core's own classification first; otherwise this
                    # plugin's own class, defaulting to "write" when it
                    # declared none (SpecEditorPlugin.mcp_server_tool_classes's
                    # documented default).
                    if name in _server_attr("_READ_TOOLS", _READ_TOOLS):
                        tool_class = "read"
                    elif name in _server_attr("_WRITE_TOOLS", _WRITE_TOOLS):
                        tool_class = "write"
                    else:
                        tool_class = _plugin_classes.setdefault(name, "write")
                    if not self._writable and tool_class == "write":
                        continue
                    merge_plugin_tools(handlers, {name: fn}, plugin)
        except ImportError:
            pass

    # ── Legacy compat (for code that references self._state directly) ──

    @property
    def _state(self) -> dict[str, Any]:
        """Return the first loaded project's state (backward compat)."""
        if self._states:
            return next(iter(self._states.values()))
        return {"storage": None, "handlers": {}, "source_dir": "", "project_path": ""}

    # ── Request dispatch ──

    @property
    def sse_hub(self) -> SseHub:
        """SSE hub for push notifications to connected clients."""
        return self._sse_hub

    @property
    def journal_bridge(self) -> JournalSseBridge | None:
        """The journal-tailing SSE bridge, if one has been started (HTTP only)."""
        return self._journal_bridge

    def start_journal_bridge(self, project_path: str) -> JournalSseBridge:
        """Create (if needed) and start the journal->SSE bridge for ``project_path``.

        Idempotent: calling this again just returns the existing bridge
        (started, if it wasn't already) rather than creating a second one —
        callers don't need to track whether they already called it.
        """
        from src.hooks import report_plugin_load_failure

        report_plugin_load_failure(project_path)
        if self._journal_bridge is None:
            self._journal_bridge = _server_attr("JournalSseBridge", JournalSseBridge)(
                project_path, self._sse_hub
            )
        self._journal_bridge.start()
        from src.config.project_identity import load_project_identity

        self._sse_hub.project_key = load_project_identity(project_path).key
        return self._journal_bridge

    def stop_journal_bridge(self) -> None:
        """Stop the journal->SSE bridge, if one was started. Safe to call always."""
        if self._journal_bridge is not None:
            self._journal_bridge.stop()

    def switch_journal_bridge_project(self, project_path: str) -> None:
        """Point the journal->SSE bridge at a different project.

        A no-op if the bridge was never started (nothing to switch). Called
        wherever this handler's active project changes for HTTP transport —
        see the ``project_switched`` SSE event in src/mcp/sse.py; the OSS
        core does not currently notify that event for any in-process
        project switch (each HTTP server process is bound to one project,
        started via ``mcp_server(path=...)``), so this exists as the hook a
        future/plugin call site would use rather than being exercised by
        core today.
        """
        if self._journal_bridge is not None:
            self._journal_bridge.switch_project(project_path)

    @implements(
        "COM-376",
        "COM-2267",
        "COM-1047",
        note="REQ-048's budget is met by the process; the role's session owns its project; even an interrupted call has an outcome.",
    )
    def handle_request(self, method: str, params: dict | None = None) -> dict:
        """Handle a single JSON-RPC method call. Returns result dict."""
        params = params or {}

        if method == "initialize":
            return self._do_initialize(params)

        if method == "ping":
            return {}

        if method == "tools/list":
            return {"tools": self._build_schemas()}

        if method == "tools/call":
            # boundary (COM-341: worker roles run in their own processes,
            # never this one), not by giving this call thread priority over
            # in-process work. The call is only bracketed so any in-process
            # worker's yield_to_interactive() backs off (bounded, no slot held);
            # concurrency stays capped by data.worker_permit.
            from src.mcp.interactive_priority import mark_interactive_call

            started = _server_attr("time", time).perf_counter()
            session = _session_header.get() or {
                "project_key": os.environ.get("SPEC_EDITOR_MCP_PROJECT_KEY", ""),
                "role": os.environ.get("SPEC_EDITOR_MCP_ROLE", ""),
                "run_id": os.environ.get("SPEC_EDITOR_MCP_RUN_ID", ""),
                "task_id": os.environ.get("SPEC_EDITOR_MCP_TASK_ID", ""),
                "code_dir": os.environ.get("SPEC_EDITOR_MCP_CODE_DIR", ""),
            }
            if not self.check_project_key(session.get("project_key")):
                result = self._error("project_mismatch")
                self._record_tool_call(params, result, started, session=session)
                return result

            # identity; model-supplied write arguments cannot change it.
            if session.get("role") and session.get("project_key") == self._project_key:
                params = {**params, "arguments": dict(params.get("arguments") or {})}
                if params.get("name") in {
                    "write_element",
                    "write_elements",
                    "allocate_id",
                    "delete_element",
                    "capture_requirement",
                }:
                    params["arguments"].update(
                        project_key=self._project_key,
                        project_path=str(self._project_path),
                    )
                    if params.get("name") == "write_elements":
                        params["arguments"]["elements"] = [
                            {
                                **item,
                                "project_key": self._project_key,
                                "project_path": str(self._project_path),
                            }
                            for item in params["arguments"].get("elements", [])
                        ]
            from src.journal.context import run_context
            from src.providers.mcp_access import is_reengineer_role

            with (
                run_context(
                    project_path=self._project_path,
                    agent=session.get("role") or None,
                    run_id=session.get("run_id") or session.get("task_id") or None,
                ),
                mark_interactive_call(),
            ):
                result = self._error("tool call interrupted")
                try:
                    result = self._dispatch_tool(params)
                    if is_reengineer_role(session.get("role", "")):
                        self._record_reengineer_step(params, result, session)
                except Exception as exc:
                    result = self._error(f"{type(exc).__name__}: {exc}")
                    raise
                finally:
                    self._record_tool_call(params, result, started, session=session)
            return result

        if method == "prompts/list":
            return self._handle_prompts_list()

        if method == "prompts/get":
            return self._handle_prompts_get(params)

        return self._error(f"Unknown method: {method}")

    @implements("COM-1702", "COM-2267")
    def _record_reengineer_step(
        self, params: dict, result: dict, session: dict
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
        arguments = params.get("arguments") or {}
        body = body if isinstance(body, dict) else {}
        records = body.get("results", []) if tool == "write_elements" else [body]
        name = "file_tree" if tool == "get_file_tree" else tool
        if tool == "write_elements":
            name = "write_element"
        for record in records:
            if name == "write_element" and (not ok or record.get("status") != "ok"):
                continue
            emit_op_event(
                f"reengineer/{name}",
                "info" if ok else "warning",
                f"reengineer/{name}",
                {
                    "task_id": session.get("task_id", ""),
                    "ok": ok,
                    "tool": tool,
                    "element_id": record.get("element_id") or arguments.get("id", ""),
                    "merged": bool(record.get("merged")),
                    "aspect": record.get("aspect") or arguments.get("aspect", ""),
                    "path": arguments.get("file_path") or arguments.get("path", ""),
                },
                element_id="COM-1702",
                delivery=True,
                operation=f"reengineer/{name}",
                project_path=self._project_path,
            )

    #: Consecutive failures of one tool in one run that make a finding.
    TOOL_FAILURE_FINDING_THRESHOLD = 3

    @implements("REQ-490")
    def _reengineer_write_refusal(self, records: list[dict]) -> str | None:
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

    @implements("REQ-490")
    def _note_tool_outcome(self, project_path: str, payload: dict) -> None:
        """Count consecutive failures per (run, tool); at the threshold record a
        finding in the installation's own store, never in the project's aspects.

        """
        counts = self.__dict__.setdefault("_tool_failure_counts", {})
        key = (project_path, payload["run_id"], payload["tool"])
        if payload["ok"]:
            counts.pop(key, None)
            return
        counts[key] = counts.get(key, 0) + 1
        if counts[key] == self.TOOL_FAILURE_FINDING_THRESHOLD:
            from src.roles.self_improvement import record_tool_finding

            record_tool_finding(
                project_path,
                payload["tool"],
                payload["role"],
                f"tool failed {counts[key]} times in a row: {payload.get('error', '')}",
            )

    @implements("COM-1047")
    def _record_tool_call(
        self, params: dict, result: dict, started: float, *, session: dict | None = None
    ) -> None:
        """Emit the one ``mcp/tool_called`` event of a ``tools/call``.

        Queued like every op event (COM-547), so the call pays only for
        enqueueing. Role, run and task come from the session header of the
        HTTP request (the one ``mcp/access_resolved`` carries its role from).
        Never raises: a missing event must not fail the call.


        """
        try:
            from src.tracing import emit_op_event

            tool_name = params.get("name", "")
            if (
                tool_name == "spec_editor_system"
                and (params.get("arguments") or {}).get("command") == "storage_call"
            ):
                return  # SRC-BUG-1792: internal storage calls; writes journal element/changed
            session = session if session is not None else (_session_header.get() or {})
            role = session.get("role") or ""
            caller = {
                "kind": "agent" if role else session.get("client_kind") or "unknown",
                "connection": session.get("connection") or "",
            }
            if role:
                caller.update(role=role, run_id=session.get("run_id") or "")
            elif session.get("screen"):
                caller["screen"] = session["screen"]
            project_path = str(self._project_path or "")
            kind = "read" if _is_read_tool(tool_name) else "write"
            payload = {
                "tool": tool_name,
                "role": role,
                "caller": caller,
                "run_id": session.get("run_id") or "",
                "task_id": session.get("task_id") or "",
                "duration_ms": round(
                    (_server_attr("time", time).perf_counter() - started) * 1000, 3
                ),
                "result_size": len(json.dumps(result, default=str)),
                "ok": not result.get("isError", False),
                "kind": kind,
            }
            if not payload["ok"]:
                payload["error"] = _result_text(result)[:300]
                _server_attr("logger", logger).error(
                    "mcp_tool_failed tool=%s role=%s run_id=%s error=%s",
                    tool_name,
                    payload["role"],
                    payload["run_id"],
                    payload["error"],
                )
            if project_path:
                self._note_tool_outcome(project_path, payload)
            emit_op_event(
                "mcp/tool_called",
                "info",
                "mcp/tool_called",
                payload,
                element_id="COM-1047",
                telemetry=True,  # queued, retried, spilled like delivery (COM-1147)
                batched=True,
                operation="record_tool_call",
                project_path=project_path or None,
                run_id=payload["run_id"] or None,
                agent=role or None,
                duration_ms=payload["duration_ms"],
                outcome="ok" if payload["ok"] else "error",
            )
            if project_path:
                self._call_bursts.report_call_burst(project_path, caller, tool_name)
        except Exception:
            _server_attr("logger", logger).debug(
                "mcp_tool_called_emit_failed", exc_info=True
            )

    @implements("DSC-015", note="served by ``PromptLoader`` alone, never touching")
    def _handle_prompts_list(self) -> dict:
        """MCP ``prompts/list`` — prompt definitions from data/prompts/*.yaml.


        project storage, so an empty/unset/partial project yields the same
        definitions instead of a storage error.
        """
        import re

        from src.config.prompt_loader import PromptLoader

        try:
            loader = PromptLoader()
        except Exception as exc:
            return self._error(f"Prompt definitions unavailable: {exc}")
        prompts = []
        for name in loader.list_keys():
            variables = sorted(set(re.findall(r"\{(\w+)\}", loader.get(name))))
            prompts.append(
                {
                    "name": name,
                    "arguments": [
                        {"name": var, "required": False} for var in variables
                    ],
                }
            )
        return {"prompts": prompts}

    @implements("DSC-015")
    def _handle_prompts_get(self, params: dict) -> dict:
        """MCP ``prompts/get`` — render one prompt template (storage-free)."""
        import re

        from src.config.prompt_loader import PromptLoader

        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            template = PromptLoader().get(name)
        except (FileNotFoundError, KeyError) as exc:
            return self._error(f"Unknown prompt: {name} ({exc})")
        # Substitute only supplied {vars}; leave others (and literal braces) intact.
        text = re.sub(
            r"\{(\w+)\}",
            lambda m: str(arguments.get(m.group(1), m.group(0))),
            template,
        )
        return {
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}]
        }

    def _do_initialize(self, params: dict | None = None) -> dict:
        """Return initialize response. Captures client name for tool filtering."""
        from importlib.metadata import version as get_version

        # Capture client name to filter agent-only tools from Copilot autocomplete
        if params:
            client_info = params.get("clientInfo", {})
            self._client_name = client_info.get("name", "")

        try:
            pkg_version = get_version("spec-editor")
        except Exception:
            # Fallback: read from VERSION file
            version_file = Path(__file__).parent.parent.parent / "VERSION"
            try:
                pkg_version = version_file.read_text().strip()
            except Exception:
                pkg_version = "1.4.0"

        return {
            "protocolVersion": "2024-11-05",
            "capabilities": {
                "tools": {},
                "resources": {},
                "prompts": {},
            },
            "serverInfo": {
                "name": "spec-editor-mcp",
                "version": pkg_version,
                "editor": self._adapter.editor_name(),
            },
        }

    @implements(
        "EVE-002",
        "REQ-002",
        "COM-1452",
        "REQ-200",
        "COM-1703",
        "COM-2295",
        "COM-1626",
        "COM-1514",
        "COM-398",
        "COM-1047",
        "COM-2787",
        "COM-2743",
        note="explicit --read-only enforcement for HTTP clients; schema-declared arguments only, refused by name; the atlas tools take no identity of their own;; every code tool of this run stays in the; one grading for the single and the batch; the write tools check the caller's path in their own; atlas_* tools share this one dispatch for MCP and HTTP.; model answers survive repeated calls;; the recording boundary logs this error.; write_recovered_status: whatever a skill; a write record stores link types unchecked;",
    )
    def _dispatch_tool(self, params: dict) -> dict:
        """Dispatch a tools/call request to the appropriate handler.

        All spec-level tools require ``project_path`` in arguments.
        Stateless tools (list_projects, analyze_image) are exempt.


        """
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})

        if not self._writable and tool_name in _server_attr(
            "_READ_ONLY_BLOCKED_TOOLS", _READ_ONLY_BLOCKED_TOOLS
        ):
            return self._error(
                f"Tool '{tool_name}' is disabled: server is running in --read-only mode"
            )

        if tool_name in _PROFILE_TOOL_SCHEMAS:
            _schema = _PROFILE_TOOL_SCHEMAS[tool_name]["inputSchema"]
            _unknown = sorted(
                set(arguments) - set(_schema["properties"]) - {"project_path"}
            )
            if _unknown:
                return self._error(
                    f"Tool '{tool_name}': unknown argument(s) {', '.join(_unknown)}; "
                    f"allowed: {', '.join(sorted(_schema['properties']))}"
                )
            _missing = [r for r in _schema.get("required", []) if r not in arguments]
            if _missing:
                return self._error(
                    f"Tool '{tool_name}': missing required argument(s) {', '.join(_missing)}"
                )

        # ── Stateless tools (no project needed) ──
        if tool_name == "list_projects":
            return self._handle_list_projects(arguments)
        if tool_name == "get_project_info":
            return self._handle_get_project_info(arguments)
        if tool_name == "analyze_image":
            return self._handle_analyze_image(arguments)
        if tool_name == "list_diagram_types":
            return self._handle_list_diagram_types(arguments)
        if tool_name == "spec_editor_system":
            return self._handle_system(arguments)
        if tool_name == "capabilities":
            return self._handle_capabilities_tool(arguments)

        # ── The engine serves its one project; project_path never loads another ──
        if self._project_path is None:
            return self._error("engine has no project: start it with a project key")
        project_path = str(self._project_path)

        try:
            state = self._get_state(project_path)
        except Exception as exc:
            return self._error(f"Failed to load project at '{project_path}': {exc}")

        handlers = state.get("handlers", {})

        # Strip project_path from arguments before passing to handlers
        tool_args = {k: v for k, v in arguments.items() if k != "project_path"}

        # guard_write_project has already checked the caller's key and path.
        if tool_name.startswith("atlas_"):
            tool_args.pop("project_key", None)

        # requested directory, including explicit paths and symlink targets.
        session = _session_header.get() or {
            "role": os.environ.get("SPEC_EDITOR_MCP_ROLE", ""),
            "code_dir": os.environ.get("SPEC_EDITOR_MCP_CODE_DIR", ""),
        }
        from src.providers.mcp_access import is_reengineer_role

        reengineer = is_reengineer_role(session.get("role", ""))
        if reengineer and tool_name in ("write_element", "write_elements"):
            # text says, a recovered element is stored as reviewed; the
            # evidence grade only sets its confidence (COM-2295).
            from src.journal.reader import JournalReader
            from src.providers.mcp_access import (
                REENGINEER_STATUS_REVIEWED,
                reengineer_evidence_grade,
            )

            records = (
                tool_args.get("elements") or []
                if tool_name == "write_elements"
                else [tool_args]
            )
            refusal = self._reengineer_write_refusal(records)
            if refusal is not None:
                return self._error(refusal)
            if not all(
                isinstance(r, dict) and r.get("provenance_source") for r in records
            ):
                return self._error(
                    "Reengineer elements require provenance_source=file:line"
                )
            # add_relationship checks them against the methodology.
            if any(r.get("relationships") for r in records):
                return self._error(
                    "Reengineer writes take no relationships; use add_relationship"
                )
            code_root = Path(session.get("code_dir") or project_path)
            read = {
                str(e.payload.get("path", ""))
                for e in JournalReader(project_path).iter_events(
                    kinds=["reengineer/read_file"]
                )
                if e.payload.get("task_id") == session.get("task_id", "")
            }
            from src.agents.reengineer_coverage import ensure_reengineer_source

            run_source_id = (
                ensure_reengineer_source(
                    state["storage"], state["methodology"], code_root
                )
                if state.get("storage") and state.get("methodology")
                else None
            )
            for record in records:
                record["provenance_confidence"] = reengineer_evidence_grade(
                    record["provenance_source"], read, code_root
                )[1]
                record["status"] = REENGINEER_STATUS_REVIEWED
                if run_source_id:
                    existing_derived = list(record.get("derived_from") or [])
                    if run_source_id not in existing_derived:
                        existing_derived.append(run_source_id)
                    record["derived_from"] = existing_derived
                record["require_estimate"] = False
        if reengineer and tool_name in {
            "get_file_tree",
            "search_code",
            "search_symbol",
            "search_semantic",
            "read_file",
        }:
            root = Path(session.get("code_dir") or project_path).resolve()
            supplied = Path(tool_args.get("code_dir") or root)
            supplied = (
                supplied if supplied.is_absolute() else root / supplied
            ).resolve()
            if not supplied.is_relative_to(root):
                return self._error(
                    "Code directory is outside the reengineer code directory"
                )
            tool_args["code_dir"] = str(supplied)
            if tool_name == "get_file_tree" and tool_args.get("path"):
                target = (supplied / tool_args["path"]).resolve()
                if not target.is_relative_to(root):
                    return self._error(
                        "Directory is outside the reengineer code directory"
                    )
                tool_args["path"] = str(target)

        # arguments; stripping it refused every write with ``path=''``.
        if (
            tool_name
            in ("write_element", "write_elements", "allocate_id", "delete_element")
            and "project_path" in arguments
        ):
            tool_args["project_path"] = arguments["project_path"]

        # Auto-fill code_dir from project_path for code tools that need it
        _code_tools = {
            "search_symbol",
            "search_semantic",
            "search_code",
            "read_file",
            "get_file_tree",
            "read_lints",
            "annotate_code",
        }
        if tool_name in _code_tools and not tool_args.get("code_dir") and project_path:
            tool_args["code_dir"] = project_path

        # Auto-fill project_path for tools that need it for internal resolution
        if tool_name in ("capture_requirement",) and not tool_args.get("project_path"):
            tool_args["project_path"] = project_path

        handler = handlers.get(tool_name)
        if handler:
            try:
                import asyncio

                # ── Auth: set caller context for write operations ──

                _WRITE_TOOLS = {
                    "write_element",
                    "atlas_allocate_id",
                    "atlas_write_element",
                    "atlas_delete_element",
                    "atlas_add_relationship",
                    "atlas_remove_relationship",
                    "write_elements",
                    "delete_element",
                    "add_relationship",
                    "remove_relationship",
                    "confirm_relationship",
                }
                if tool_name in _WRITE_TOOLS or tool_name == "set_trace":
                    from src.agents.tools import set_tool_caller

                    # Every MCP write has an identity for the project's
                    # authorization policy, including anonymous requests.
                    caller = arguments.get("_caller") or "mcp-anonymous"
                    set_tool_caller(caller, project_path)

                @implements("COM-1306.check_live_children")
                def _run_handler():
                    result = handler(**tool_args)
                    if asyncio.iscoroutine(result):
                        result = asyncio.run(result)
                    content = self._content(result)

                    if (
                        isinstance(result, dict)
                        and result.get("error_type")
                        == "live_child_of_deprecated_parent"
                    ):
                        content["isError"] = True
                    return content

                from src.mcp import gc_maintain

                gc_maintain.request_started()
                try:
                    if _is_read_tool(tool_name):
                        coalesce_key = (
                            f"{tool_name}:{project_path}:"
                            f"{json.dumps(tool_args, sort_keys=True, default=str)}"
                        )

                        # runtime answers also depend on the journal's current state.
                        revision = None
                        if tool_name in {
                            "list_all_elements",
                            "read_element",
                            "search_elements",
                            "tree",
                            "element_attributes",
                        }:
                            revision = state["storage"].current_revision()
                        elif tool_name in {
                            "list_environments",
                            "gates_pending",
                            "list_questions",
                            "breakpoints_list",
                            "projection_get",
                            "delivery_status",
                        }:
                            from src.journal.store import last_seq

                            revision = (
                                state["storage"].current_revision(),
                                last_seq(project_path),
                            )
                        elif tool_name == "economy_get":
                            from src.journal.store import last_seq

                            # COM-2877: no walk to wait for; a cached answer
                            # is renewed once the background refresh lands.
                            state["storage"].refresh_in_background()
                            revision = (
                                state["storage"].held_revision(),
                                last_seq(project_path),
                            )
                        from src.mcp.poll_delta import holds_answer_cursor

                        result = self._read_coalescer.run(
                            coalesce_key,
                            _run_handler,
                            revision,
                            usable=holds_answer_cursor
                            if tool_args.get("poll")
                            else None,
                        )
                    else:
                        result = _run_handler()
                finally:
                    gc_maintain.request_finished()

                # Fire SSE events for write operations
                if tool_name == "write_elements":
                    for item in tool_args.get("elements") or []:
                        self._sse_hub.notify(
                            "element_updated",
                            {
                                "action": "write_element",
                                "elementId": item.get("id", ""),
                                "aspect": item.get("aspect", ""),
                                "project_path": project_path,
                            },
                        )
                if tool_name in ("write_element", "delete_element"):
                    element_id = tool_args.get("element_id", "")
                    if tool_name == "write_element":
                        element_id = tool_args.get("id", "")
                    self._sse_hub.notify(
                        "element_updated",
                        {
                            "action": tool_name,
                            "elementId": element_id,
                            "aspect": tool_args.get("aspect", ""),
                            "project_path": project_path,
                        },
                    )
                elif tool_name in (
                    "add_relationship",
                    "remove_relationship",
                    "confirm_relationship",
                ):
                    self._sse_hub.notify(
                        "relationship_updated",
                        {
                            "action": tool_name,
                            "sourceId": tool_args.get("source_id", ""),
                            "targetId": tool_args.get("target_id", ""),
                            "relType": tool_args.get("rel_type", ""),
                            "project_path": project_path,
                        },
                    )
                elif tool_name == "request_clarification":
                    self._sse_hub.notify(
                        "question_asked",
                        {
                            "agent": tool_args.get("agent", ""),
                            "question": tool_args.get("question", ""),
                            "project_path": project_path,
                        },
                    )

                return result
            except Exception as exc:
                return self._error(f"{type(exc).__name__}: {exc}")
        else:
            return self._error(
                f"Unknown tool '{tool_name}' for project '{project_path}'."
            )

    # ── Stateless tool handlers (no project needed) ──

    def _handle_list_projects(self, arguments: dict) -> dict:
        """List discovered spec-editor projects with methodology summaries."""
        base_dir_str = arguments.get("base_dir", "")
        base_dir = Path(base_dir_str) if base_dir_str else None
        try:
            payload = build_list_projects_payload(self._adapter, base_dir)
        except Exception as exc:
            return self._error(str(exc))
        return self._content(payload)

    @implements("COM-563")
    def handle_public_api_read_element(self, key: str | None, element_id: str) -> dict:
        """Serve a public REST API element read, scoped to ``key``'s project.



        A missing or unknown key is rejected before ``_get_state`` (and so
        before any storage access) even runs. A recognized key's project
        is the only storage this ever reads from, so an element id from a
        different project is indistinguishable from one that never
        existed — this never falls back to searching other loaded states.
        """
        from src.mcp.public_api import (
            PublicApiAccessDeniedError,
            authorize_public_api_request,
        )

        try:
            project_path = authorize_public_api_request(key)
        except PublicApiAccessDeniedError:
            return {"error": "access_denied", "status": 401}

        try:
            state = self._get_state(project_path)
        except Exception:
            return {"error": "access_denied", "status": 401}

        storage = state["storage"]
        try:
            element = storage.read_element(element_id)
        except KeyError:
            return {"error": "not_found", "status": 404}

        return {"status": 200, "element": element.model_dump()}

    @implements("REQ-200", note="the browser's writes name this key (COM-1626).")
    def _handle_get_project_info(self, arguments: dict) -> dict:
        """Get full methodology + stats for any project (stateless)."""
        # The engine's own project only; a project_path argument loads nothing
        pp_str = str(self._project_path or "")
        if not pp_str:
            return self._error("engine has no project: start it with a project key")

        pp = self._resolve_project_path(pp_str)
        if pp is None:
            return self._error(
                f"Not a spec-editor project: {pp_str} — methodology.yaml not found"
            )

        return self._content(build_project_info_payload(pp, self._project_key or ""))

    def _handle_analyze_image(self, arguments: dict) -> dict:
        """Analyze an image using local vision LLM."""
        file_path = arguments.get("file_path", "")
        if not file_path:
            return self._error("file_path is required")

        import asyncio

        result = asyncio.run(
            _server_attr("_analyze_image_async", _analyze_image_async)(file_path)
        )
        return self._content(result)

    def _handle_list_diagram_types(self, arguments: dict) -> dict:
        """List available diagram types."""
        aspect = arguments.get("aspect", "")
        import asyncio

        result = asyncio.run(
            _server_attr("_list_diagram_types_async", _list_diagram_types_async)(aspect)
        )
        return self._content(result)

    def _handle_system(self, arguments: dict) -> dict:
        """Handle the consolidated spec_editor_system tool (subcommands)."""
        # The engine's own project always; a project_path argument never loads another
        arguments["project_path"] = str(self._project_path or "")

        from src.mcp.system_tools import handle_system_command

        # Resolve storage for project-scoped subcommands (capture_requirement)
        storage = None
        pp = str(self._project_path or "")
        if pp:
            try:
                state = self._get_state(pp)
                storage = state.get("storage")
            except Exception:
                pass

        try:
            result = handle_system_command(arguments, storage=storage)
        except Exception as exc:
            import traceback

            traceback.print_exc(file=sys.stderr)
            return self._error(str(exc))
        return self._content(result)

    def _handle_capabilities_tool(self, arguments: dict) -> dict:
        """MCP ``capabilities`` tool — read-only capability discovery.

        Same payload as ``GET /capabilities`` (see
        ``_build_capabilities_payload``), for MCP clients that can't reach
        the raw HTTP route.
        """
        return self._content(
            _server_attr("_build_capabilities_payload", _build_capabilities_payload)(
                self
            )
        )

    # ── Schema building ──

    @implements("COM-1954.apply_oss_boundary", "COM-1954", read_only=True)
    @implements("COM-534", note="a plugin's checker brings its own arguments")
    def _build_schemas(self) -> list:
        """The ``tools/list`` schemas: core's own, then each plugin's.

        Core lists no code index tool and no ``search_semantic``; only a plugin
        registers them here. The boundary covers this list, not the tools an
        agent run is allowed to read code with.

        """
        return build_mcp_handler_schemas(
            self._writable,
            self._client_name,
            get_tool_definitions_fn=_server_attr(
                "get_tool_definitions", get_tool_definitions
            ),
            declare_tool_annotations_fn=_server_attr(
                "declare_tool_annotations", declare_tool_annotations
            ),
        )

    # ── Response helpers ──

    @staticmethod
    @implements("COM-1047")
    def _content(data) -> dict:
        """Wrap tool data and expose error outcomes."""
        result: dict[str, Any] = {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(data, ensure_ascii=False, default=str),
                }
            ]
        }
        if isinstance(data, dict) and (
            data.get("isError") or data.get("error") or data.get("status") == "error"
        ):
            result["isError"] = True
        return result

    @staticmethod
    def _error(msg: str) -> dict:
        return {"content": [{"type": "text", "text": msg}], "isError": True}
