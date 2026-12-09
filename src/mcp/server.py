"""MCP Server — stdio/json-rpc and HTTP transports for external agents.

Launch: spec-editor mcp [-p <project>] [--transport stdio|http] [--port PORT] [--read-only]

Supports:
  - stdio transport (default): JSON-RPC via stdin/stdout, full read+write
  - http transport: HTTP POST /mcp JSON-RPC (binds to 127.0.0.1 by default), optional --read-only

Connects third-party MCP clients (Cursor, Claude Desktop, Zed) to storage.

IMPORTANT: structlog must be configured BEFORE any project imports,
because module-level get_logger() calls trigger auto-configuration.
"""

from src.tracing import implements, implements_module

implements_module(
    "COM-1452",
    "CON-163",
    "REQ-227",
    "COM-2048",
    "COM-2932",
    note="declared schemas of the profile tools; unknown arguments are refused against them.; guard the event's project identity.; the e2e stand sets SPEC_EDITOR_LOG_LEVEL so its mcp.log is not empty.; annotations are declared once per tool, here, for core; re-exports constants, shared helpers, schema builders, HTTP transport, and server lifecycle from src.mcp submodules.",
)

# ── Configure logging FIRST, before any project imports ──
import logging
import sys

for handler in logging.root.handlers[:]:
    logging.root.removeHandler(handler)

import os as _os

_log_level = getattr(
    logging, _os.environ.get("SPEC_EDITOR_LOG_LEVEL", "ERROR").upper(), logging.ERROR
)
logging.basicConfig(stream=sys.stderr, level=_log_level, format="%(message)s")

import structlog

from src.utils.log_signature import stamp_signature

structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        stamp_signature,  # COM-956
        structlog.dev.ConsoleRenderer(colors=False),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    logger_factory=structlog.stdlib.LoggerFactory(),
)

# ── Now safe to import project modules ──
import time

from src.config import get_logger

logger = get_logger(__name__)
import asyncio as _asyncio
import contextlib
import errno
import json
import os
import re
import signal
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, NoReturn, cast

from src.agents.tools import (
    build_all_handlers,
    build_read_only_handlers,
    get_tool_definitions,
)
from src.config.engine import MethodologyEngine
from src.hooks import (
    PluginRoute,
    RouteContext,
    RouteResponse,
)
from src.mcp.http_server import BoundedHTTPServer
from src.mcp.restart import (
    EXIT_OK,
    check_supervisor_environment,
    hold_until_running,
    publish_server_started,
    start_pipeline_lifecycle,
)
from src.mcp.server_constants import (
    _FILES_ROOTS,
    _FILES_VIDEO_CONTENT_TYPES,
    _GZIP_LEVEL,
    _GZIP_MIN_BYTES,
    _IDEMPOTENT_PREFIXES,
    _LOCALHOST_ONLY,
    _MAX_RESTART_ATTEMPTS,
    _PARENT_WATCHDOG_INTERVAL_SECONDS,
    _PLUGIN_MANIFEST_RE,
    _PLUGIN_STATIC_CONTENT_TYPES,
    _PLUGIN_STATIC_RE,
    _PLUGIN_TOOL_CLASSES,
    _READ_ONLY_BLOCKED_TOOLS,
    _READ_ONLY_PREFIXES,
    _READ_ONLY_TOOLS,
    _READ_THRESHOLD_MS,
    _READ_TOOLS,
    _RESTART_DELAY_SECONDS,
    _SCALABILITY_THRESHOLD_MS,
    _SCALABILITY_TOOLS,
    _SPEC_EDITOR_DIR,
    _WRITE_THRESHOLD_MS,
    _WRITE_TOOLS,
    STARTUP_WAIT_TIMEOUT_S,
    _session_header,
)
from src.mcp.server_handler import MCPHandler
from src.mcp.server_helpers import (
    _ACTIVE_PLUGIN_SERVICES,
    _LOADED_REVISION,
    _accepts_gzip,
    _agent_health_sync,
    _analyze_image_async,
    _bounded_startup_call,
    _build_capabilities_payload,
    _build_server_facade,
    _changeset_get_sync,
    _check_version_chain_sync,
    _delivery_board_async,
    _delta_poll,
    _duty_summary_get_sync,
    _element_at_sync,
    _element_events_sync,
    _element_versions_sync,
    _element_view_sync,
    _fake_methodology,
    _files_list_tree,
    _files_resolve_path,
    _files_root_dir,
    _find_plugin_by_manifest_name,
    _generate_diagram_async,
    _generate_diagram_sync,
    _generate_local_diagram_async,
    _get_file_tree_async,
    _get_file_tree_sync,
    _get_trace_sync,
    _git_branches_async,
    _git_branches_sync,
    _git_diff_async,
    _git_diff_sync,
    _git_history_async,
    _git_history_sync,
    _inbox_sync,
    _InFlightCall,
    _is_green_copy,
    _is_read_tool,
    _is_run_active_sync,
    _journal_query_sync,
    _list_diagram_types_async,
    _list_hosts_sync,
    _list_trace_sync,
    _load_card_sync,
    _load_local_yaml_dict,
    _log_perf,
    _match_plugin_route,
    _maybe_gzip,
    _openai_api_config,
    _pinned_plugin_static_dir,
    _pipeline_status_sync,
    _planka_token,
    _plugin_build_root,
    _plugin_routes_for_method,
    _plugin_service_statuses,
    _prerequisites_get_sync,
    _projection_get_sync,
    _query_runtime_sync,
    _read_code_revision,
    _read_operator_kpis_sync,
    _ReadCoalescer,
    _registry_get_sync,
    _result_text,
    _rewrite_manifest_urls,
    _run_transcript_get_sync,
    _runtime_summary_sync,
    _server_version,
    _set_trace_sync,
    _start_plugin_services,
    _stop_plugin_services,
    _summarize_runtime_sync,
    _tool_usage_sync,
    _trace_run_sync,
    _tree_sync,
    _usage_sums_get_sync,
    _view_layout_sync,
    build_list_projects_payload,
    build_project_info_payload,
)
from src.mcp.server_http import _MCPHTTPHandler
from src.mcp.server_lifecycle import (
    _exit_on_startup_error,
    _name_port_holder,
    _pid_alive,
    _record_engine_url,
    _resolve_ui_port,
    _respond_stdio,
    _restore_projections,
    _run_socket_server,
    _run_startup_phases,
    _run_warmup_reporting_crash,
    _start_parent_watchdog,
    _startup_stream_store,
    _warmup_steps,
    _warn_wide_bind,
    bind_http_server,
    create_stack_dump_on_signal,
    mcp_server,
    remove_stale_stack_files,
    restore_projections_on_start,
    run_http_server,
    run_stdio_server,
    run_with_auto_restart,
)
from src.mcp.server_schemas import (
    _PROFILE_TOOL_SCHEMAS,
    _PROJECT_PATH_SCHEMA,
    _agent_health_schema,
    _analyze_image_schema,
    _capabilities_schema,
    _changeset_get_schema,
    _check_version_chain_schema,
    _delivery_board_schema,
    _duty_summary_get_schema,
    _element_at_schema,
    _element_events_schema,
    _element_versions_schema,
    _element_view_schema,
    _generate_diagram_schema,
    _get_file_tree_schema,
    _get_project_info_schema,
    _get_trace_schema,
    _git_branches_schema,
    _git_diff_schema,
    _git_history_schema,
    _inbox_schema,
    _is_run_active_schema,
    _journal_query_schema,
    _list_diagram_types_schema,
    _list_hosts_schema,
    _list_projects_schema,
    _list_trace_schema,
    _load_card_schema,
    _pipeline_status_schema,
    _prerequisites_get_schema,
    _projection_get_schema,
    _query_runtime_schema,
    _read_operator_kpis_schema,
    _registry_get_schema,
    _run_transcript_get_schema,
    _runtime_summary_schema,
    _session_task_schemas,
    _set_trace_schema,
    _spec_editor_system_schema,
    _summarize_runtime_schema,
    _tool_usage_schema,
    _trace_run_schema,
    _tree_schema,
    _usage_sums_get_schema,
    _view_layout_schemas,
    build_mcp_handler_schemas,
    declare_tool_annotations,
)
from src.mcp.sse import SseHub
from src.mcp.sse_journal import JournalSseBridge
from src.providers.shared_env_check import report_foreign_environment
from src.storage.filesystem import shared_storage
from src.ui.adapters.base import IEditorAdapter
from src.ui.adapters.standalone import StandaloneAdapter
