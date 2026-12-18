"""Constants and shared state definitions for the MCP server."""

import contextvars
import re
from pathlib import Path

from src.tracing import implements_module

implements_module(
    "COM-2932",
    "COM-2974",
    "COM-3059",
    "COM-3066",
    "CON-215",
    "WID-168",
    "WID-169",
    note="MCP server constants extracted from src/mcp/server.py.",
)

# Performance thresholds (REQ-001)
_READ_THRESHOLD_MS = 200
_WRITE_THRESHOLD_MS = 500
# REQ-003: 1-second threshold for scalability-critical operations
_SCALABILITY_THRESHOLD_MS = 1000
_SCALABILITY_TOOLS = frozenset(
    {
        "list_all_elements",
        "list_aspect",
        "search_elements",
        "read_element",
    }
)
_READ_TOOLS = frozenset(
    {
        "read_element",
        "list_aspect",
        "list_all_elements",
        "element_attributes",
        "list_questions",
        "get_question",
        "search_elements",
        "search_module_library",
        "propose_start_methodology",
        "find_related",
        "get_methodology",
        "run_metrics",
        "coverage_divergence",
        "stale_code_paths",
        "code_bindings",
        "impact_report",
        "duplication_report",
        "git_history",
        "git_diff",
        "git_branches",
        "get_file_tree",
        "verify_traceability",
        "verify_implements",
        "generate_diagram",
        "list_diagram_types",
        "analyze_image",
        "is_run_active",
        "journal_query",
        "duty_summary_get",
        "tool_usage",
        "usage_sums_get",
        "read_operator_kpis",
        "projection_get",
        "list_hosts",
        "registry_get",
        "agent_health",
        "pipeline_status",
        "changeset_get",
        "element_at",
        "element_versions",
        "check_version_chain",
        "tree",
        "load_card",
        "element_view",
        "element_events",
        "runtime_summary",
        "inbox",
        "suggest_related_sources",
        "prerequisites_get",
        "delivery_board",
        "query_runtime",
        "summarize_runtime",
        "query_slowest_operations",
        "query_overlap",
        "trace_run",
        "run_transcript_get",
        "get_trace",
        "list_trace",
        "get_view_layout",
        "profile_list",
        "profile_get",
        "profile_summary",
    }
)

_WRITE_TOOLS = frozenset(
    {
        "write_element",
        "atlas_allocate_id",
        "atlas_write_element",
        "atlas_delete_element",
        "atlas_add_relationship",
        "atlas_remove_relationship",
        "write_elements",
        "add_relationship",
        "delete_element",
        "cleanup_deprecated_sources",
        "sync_code_locations",
        "remove_relationship",
        "confirm_relationship",
        "set_trace",
        "set_view_layout",
        "duplication_scan",
        "triage_incoming_signal",
    }
)

# Latency class ("read"/"write") for tool names owned by an installed
# plugin rather than core — populated from every plugin's
# ``SpecEditorPlugin.mcp_server_tool_classes()`` wherever a project's
# plugin-provided tools are registered (see ``_inject_project_tools``).
# Consulted by ``_log_perf`` after the core sets above; a tool name in
# neither gets no perf check at all. See ``docs/PLUGINS.md``.
_PLUGIN_TOOL_CLASSES: dict[str, str] = {}

_READ_ONLY_BLOCKED_TOOLS = frozenset(
    {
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
        "sync_code_locations",
        "set_view_layout",
        "triage_incoming_signal",
    }
)

#: Role / run / task of the HTTP request being served (COM-1047).
_session_header: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "_session_header", default=None
)

# Tool annotation classification (COM-2048).
_READ_ONLY_PREFIXES = ("get_", "list_", "read_", "search_", "find_")
_READ_ONLY_TOOLS = frozenset(
    {
        "element_attributes",
        "run_validate",
        "run_metrics",
        "code_bindings",
        "coverage_divergence",
        "stale_code_paths",
        "impact_report",
        "duplication_report",
        "search_module_library",
        "propose_start_methodology",
        "export_srs",
        "verify_traceability",
        "verify_implements",
        "view_skill",
        "check_analysis_doc",
        "analyze_image",
        "capabilities",
        "git_history",
        "git_diff",
        "git_branches",
        "generate_diagram",
        "is_run_active",
        "journal_query",
        "duty_summary_get",
        "tool_usage",
        "usage_sums_get",
        "read_operator_kpis",
        "projection_get",
        "registry_get",
        "agent_health",
        "pipeline_status",
        "changeset_get",
        "element_at",
        "element_versions",
        "check_version_chain",
        "tree",
        "load_card",
        "element_view",
        "element_events",
        "runtime_summary",
        "inbox",
        "suggest_related_sources",
        "prerequisites_get",
        "delivery_board",
        "query_runtime",
        "summarize_runtime",
        "query_slowest_operations",
        "query_overlap",
        "profile_list",
        "profile_get",
        "profile_summary",
        "run_transcript_get",
        "gate_status",
        "risk_assess",
        "breakpoints_list",
        "breakpoint_get",
        "breakpoint_binding_stats",
        "breakpoint_transcript",
        "code_at",
        "economy_get",
        "kpi_values",
        "pool_records_get",
        "source_cost_get",
        "validate_channel",
        "breakpoint_bind_candidates",
    }
)
_IDEMPOTENT_PREFIXES = ("delete_", "remove_", "set_", "atlas_delete_", "atlas_remove_")

#: Longest a start-up step may block before /capabilities is served (COM-1542).
STARTUP_WAIT_TIMEOUT_S = 30.0

_PLUGIN_MANIFEST_RE = re.compile(r"^/plugins/([^/]+)/manifest\.json$")
_PLUGIN_STATIC_RE = re.compile(r"^/plugins/([^/]+)/ui/(.+)$")

_PLUGIN_STATIC_CONTENT_TYPES: dict[str, str] = {
    ".js": "application/javascript",
    ".css": "text/css",
    ".map": "application/json",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".woff2": "font/woff2",
    ".wasm": "application/wasm",
    ".mjs": "application/javascript",
}

# ── File browser (WID-066): logs/ and e2e/ under the project root ──
_FILES_ROOTS = frozenset({"logs", "e2e", "media"})
_FILES_VIDEO_CONTENT_TYPES: dict[str, str] = {
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".png": "image/png",  # scenario demo poster (media/<scenario>/<run>/)
}

#: Below this a JSON-RPC answer goes out as is — gzip would not pay off.
_GZIP_MIN_BYTES = 1024
#: Fastest level: ~5x smaller JSON for ~5 ms per MB of answer; the higher
#: levels cost several times the CPU for a few percent more.
_GZIP_LEVEL = 1

_LOCALHOST_ONLY = "127.0.0.1"
_SPEC_EDITOR_DIR = Path(".spec-editor")
_PARENT_WATCHDOG_INTERVAL_SECONDS = 2.0
_MAX_RESTART_ATTEMPTS = 3
_RESTART_DELAY_SECONDS = 2
