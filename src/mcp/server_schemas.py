"""Tool schema builders and annotation helpers for the MCP server."""

from collections.abc import Callable

from src.mcp.server_constants import (
    _IDEMPOTENT_PREFIXES,
    _READ_ONLY_PREFIXES,
    _READ_ONLY_TOOLS,
)
from src.tracing import implements, implements_module

implements_module(
    "COM-2932",
    "COM-1452",
    "COM-2048",
    "COM-2974",
    "COM-3059",
    "CON-215",
    "WID-168",
    "WID-169",
    note="MCP tool schema builders and annotation helpers extracted from src/mcp/server.py.",
)

_PROFILE_TOOL_SCHEMAS: dict[str, dict] = {
    "profile_list": {
        "name": "profile_list",
        "description": "List persisted runtime profiles, newest first, optionally for one host and/or revision.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"host": {"type": "string"}, "revision": {"type": "string"}},
        },
    },
    "profile_get": {
        "name": "profile_get",
        "description": "Read a captured profile artifact.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"profile_id": {"type": "string"}},
            "required": ["profile_id"],
        },
    },
    "profile_summary": {
        "name": "profile_summary",
        "description": "Summarize a captured speedscope profile grouped by thread and by function.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"profile_id": {"type": "string"}},
            "required": ["profile_id"],
        },
    },
    "profile_capture": {
        "name": "profile_capture",
        "description": "Capture a CPU/GIL profile of a process target.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "target": {"type": "string"},
                "mode": {"type": "string", "enum": ["cpu", "gil"]},
                "duration": {"type": "integer", "minimum": 1, "maximum": 3600},
                "pid": {"type": "integer"},
            },
            "required": ["target"],
        },
    },
}


def declare_tool_annotations(schemas: list[dict]) -> list[dict]:
    """Give every listed tool a title and exactly one of readOnlyHint/destructiveHint."""
    for schema in schemas:
        name = schema["name"]
        read_only = name.startswith(_READ_ONLY_PREFIXES) or name in _READ_ONLY_TOOLS
        annotations = dict(schema.get("annotations") or {})
        annotations.setdefault("title", name.replace("_", " ").capitalize())
        annotations.pop("readOnlyHint", None)
        annotations.pop("destructiveHint", None)
        annotations["readOnlyHint" if read_only else "destructiveHint"] = True
        if read_only or name.startswith(_IDEMPOTENT_PREFIXES):
            annotations["idempotentHint"] = True
        schema["annotations"] = annotations
    return schemas


# ======================================================================
# Built-in tool schemas
# ======================================================================

_PROJECT_PATH_SCHEMA = {
    "project_path": {
        "type": "string",
        "description": "Path to spec-editor project (directory with methodology.yaml)",
    }
}


def _list_projects_schema() -> dict:
    return {
        "name": "list_projects",
        "description": (
            "[Project] List all discovered spec-editor projects with methodology summaries. "
            "Searches for directories containing methodology.yaml. "
            "Returns path, name, methodology name, version, aspects count, element count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "base_dir": {
                    "type": "string",
                    "description": "Base directory to search (optional)",
                }
            },
        },
    }


def _get_project_info_schema() -> dict:
    return {
        "name": "get_project_info",
        "description": (
            "[Project] Get full methodology + statistics for any project without loading it. "
            "Stateless — works across multiple projects. "
            "Returns methodology name, version, description, all aspects with "
            "element_types and relationship_types, plus element count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path to spec-editor project directory",
                }
            },
            "required": ["project_path"],
        },
    }


def _capabilities_schema() -> dict:
    return {
        "name": "capabilities",
        "description": (
            "[System] Read-only capability discovery. Returns "
            "{core: {version}, plugins: [{name, version, features, "
            "ui: {manifest_url}, services: [status, ...], vscode}]} — "
            "core version plus every installed plugin's declared "
            "capabilities, frontend manifest URL (if any), its running "
            "services' status, and VS Code contribution path (if any). "
            "Stateless — no project_path needed."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    }


def _git_history_schema() -> dict:
    return {
        "name": "git_history",
        "description": (
            "[Export] Get git commit history for a spec element file. "
            "Returns author, date, message for each commit. Requires project_path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
                "file_path": {"type": "string", "description": "Path to file"},
                "element_id": {
                    "type": "string",
                    "description": "Element ID (resolves to file path)",
                },
                "max_count": {
                    "type": "integer",
                    "description": "Max commits (default 50)",
                },
            },
            "required": ["project_path"],
        },
    }


def _git_diff_schema() -> dict:
    return {
        "name": "git_diff",
        "description": (
            "[Export] Get current unstaged git diff for a spec element file. Requires project_path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
                "file_path": {"type": "string", "description": "Path to file"},
                "element_id": {
                    "type": "string",
                    "description": "Element ID (resolves to file path)",
                },
            },
            "required": ["project_path"],
        },
    }


def _git_branches_schema() -> dict:
    return {
        "name": "git_branches",
        "description": "[Export] List git branches. Requires project_path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
            },
            "required": ["project_path"],
        },
    }


@implements("COM-2974")
def _impact_report_schema() -> dict:
    return {
        "name": "impact_report",
        "description": (
            "[Code] Report model elements whose code changed between a git "
            "revision (default HEAD) and the working tree, resolved by "
            "@implements markers, symbol anchors, code_locations, and "
            "provenance, indicating whether each element changed too."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
                "since": {
                    "type": "string",
                    "description": (
                        "Git revision ref to compare the working tree against "
                        "(default: HEAD)."
                    ),
                },
            },
            "required": ["project_path"],
        },
    }


@implements("COM-3066")
def _duplication_scan_schema() -> dict:
    return {
        "name": "duplication_scan",
        "description": (
            "[Code] Scan the project codebase and active model elements for "
            "copied code blocks, duplicate model rules, and conflicts; "
            "idempotently upsert findings and record a metrics snapshot."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
                "min_lines": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Minimum significant lines per copied code block (default: 8)."
                    ),
                },
                "code_dir": {
                    "type": "string",
                    "description": (
                        "Optional code directory to scan (default: project_path)."
                    ),
                },
            },
            "required": ["project_path"],
        },
    }


@implements("CON-215")
def _duplication_report_schema() -> dict:
    return {
        "name": "duplication_report",
        "description": (
            "[Code] Read-only duplication report returning project-level and "
            "per-module duplication metrics (copy share, multi-place rule count, "
            "conflict count), structured duplication groups, metrics history, "
            "and formatted text report."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
                "module_id": {
                    "type": "string",
                    "description": "Optional module ID filter (default: all modules).",
                },
            },
            "required": ["project_path"],
        },
    }


@implements("WID-168")
def _search_module_library_schema() -> dict:
    from src.mcp.module_library_catalog import search_module_library_schema

    return search_module_library_schema()


@implements("WID-169")
def _propose_start_methodology_schema() -> dict:
    from src.mcp.methodology_wizard import propose_start_methodology_schema

    return propose_start_methodology_schema()


def _get_file_tree_schema() -> dict:
    return {
        "name": "get_file_tree",
        "description": (
            "[Code] Show project file structure. Returns sorted list of all files. "
            "Uses project_path as root directory."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
                "path": {
                    "type": "string",
                    "description": "Subdirectory path (default: project root)",
                },
            },
            "required": ["project_path"],
        },
    }


def _generate_diagram_schema() -> dict:
    return {
        "name": "generate_diagram",
        "description": (
            "[Export] Generate a Mermaid diagram for a specification aspect. "
            "Returns Mermaid syntax for graph/er/flowchart/class diagrams. Requires project_path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
                "aspect": {
                    "type": "string",
                    "description": "Aspect name (default: all aspects)",
                },
                "diagram_type": {
                    "type": "string",
                    "description": (
                        "Diagram type: graph, er, flowchart, class (default: graph)"
                    ),
                },
                "node_path": {
                    "type": "string",
                    "description": "Focus on a specific element ID (optional)",
                },
                "format": {
                    "type": "string",
                    "description": (
                        "mermaid (default) or plantuml: .puml text plus the "
                        "_theme.iuml theme text"
                    ),
                },
                "engine": {
                    "type": "string",
                    "description": (
                        "template (default) or local_llm (Ollama, offline; "
                        "ignores diagram_type)"
                    ),
                },
            },
            "required": ["project_path"],
        },
    }


def _list_diagram_types_schema() -> dict:
    return {
        "name": "list_diagram_types",
        "description": (
            "[Export] List available diagram types for an aspect. "
            "Returns which diagram types are supported."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "aspect": {
                    "type": "string",
                    "description": "Aspect name (optional)",
                },
            },
        },
    }


def _spec_editor_system_schema() -> dict:
    from src.mcp.system_tools import spec_editor_system_schema

    return spec_editor_system_schema()


def _analyze_image_schema() -> dict:
    return {
        "name": "analyze_image",
        "description": (
            "[Export] Analyze an image (diagram, screenshot, mockup) using local vision LLM. "
            "Runs fully offline. Requires: ollama pull granite3.2-vision:2b"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Path to image file (PNG, JPG, GIF, WebP, BMP)",
                },
            },
            "required": ["file_path"],
        },
    }


def _usage_sums_get_schema() -> dict:
    from src.mcp.journal_tools import usage_sums_get_schema

    return usage_sums_get_schema()


def _read_operator_kpis_schema() -> dict:
    return {
        "name": "read_operator_kpis",
        "description": (
            "[Stats] Cost per confirmed source and median lead time per stage "
            "from recorded per-source cost and stage minutes. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "records": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "source_id, confirmed, cost_usd / equivalent_cost_usd, "
                        "stage_minutes {stage: minutes}"
                    ),
                }
            },
            "required": ["records"],
        },
    }


def _tool_usage_schema() -> dict:
    from src.mcp.journal_tools import tool_usage_schema

    return tool_usage_schema()


def _run_transcript_get_schema() -> dict:
    from src.mcp.runtime_tools import run_transcript_get_schema

    return run_transcript_get_schema()


def _view_layout_schemas() -> tuple[dict, dict]:
    from src.mcp.view_layout_tools import (
        get_view_layout_schema,
        set_view_layout_schema,
    )

    return get_view_layout_schema(), set_view_layout_schema()


def _check_version_chain_schema() -> dict:
    from src.mcp.diff_tools import check_version_chain_schema

    return check_version_chain_schema()


def _prerequisites_get_schema() -> dict:
    from src.mcp.journal_tools import prerequisites_get_schema

    return prerequisites_get_schema()


def _pipeline_status_schema() -> dict:
    from src.mcp.registry_tools import pipeline_status_schema

    return pipeline_status_schema()


def _is_run_active_schema() -> dict:
    return {
        "name": "is_run_active",
        "description": (
            "[Project] Check if an agent run is currently executing in the project. "
            "Returns active status and PID of the running process. Requires project_path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PROJECT_PATH_SCHEMA,
            },
            "required": ["project_path"],
        },
    }


def _session_task_schemas() -> list[dict]:
    from src.mcp.session_tasks import session_task_schemas

    return session_task_schemas()


def _journal_query_schema() -> dict:
    from src.mcp.journal_tools import journal_query_schema

    return journal_query_schema()


def _duty_summary_get_schema() -> dict:
    from src.mcp.journal_tools import duty_summary_get_schema

    return duty_summary_get_schema()


def _projection_get_schema() -> dict:
    from src.mcp.journal_tools import projection_get_schema

    return projection_get_schema()


def _query_runtime_schema() -> dict:
    from src.mcp.runtime_tools import query_runtime_schema

    return query_runtime_schema()


def _summarize_runtime_schema() -> dict:
    from src.mcp.runtime_tools import summarize_runtime_schema

    return summarize_runtime_schema()


def _query_slowest_operations_schema() -> dict:
    from src.mcp.runtime_tools import query_slowest_operations_schema

    return query_slowest_operations_schema()


def _query_overlap_schema() -> dict:
    from src.mcp.runtime_tools import query_overlap_schema

    return query_overlap_schema()


def _set_trace_schema() -> dict:
    from src.mcp.runtime_tools import set_trace_schema

    return set_trace_schema()


def _list_trace_schema() -> dict:
    from src.mcp.runtime_tools import list_trace_schema

    return list_trace_schema()


def _get_trace_schema() -> dict:
    from src.mcp.runtime_tools import get_trace_schema

    return get_trace_schema()


def _trace_run_schema() -> dict:
    from src.mcp.runtime_tools import trace_run_schema

    return trace_run_schema()


def _tree_schema() -> dict:
    from src.mcp.journal_tools import tree_schema

    return tree_schema()


def _load_card_schema() -> dict:
    from src.mcp.journal_tools import load_card_schema

    return load_card_schema()


def _element_view_schema() -> dict:
    from src.mcp.journal_tools import element_view_schema

    return element_view_schema()


def _element_events_schema() -> dict:
    from src.mcp.journal_tools import element_events_schema

    return element_events_schema()


def _runtime_summary_schema() -> dict:
    from src.mcp.journal_tools import runtime_summary_schema

    return runtime_summary_schema()


def _inbox_schema() -> dict:
    from src.mcp.journal_tools import inbox_schema

    return inbox_schema()


def _triage_incoming_signal_schema() -> dict:
    from src.mcp.journal_tools import triage_incoming_signal_schema

    return triage_incoming_signal_schema()


def _suggest_related_sources_schema() -> dict:
    from src.mcp.journal_tools import suggest_related_sources_schema

    return suggest_related_sources_schema()


def _delivery_board_schema() -> dict:
    from src.mcp.journal_tools import delivery_board_schema

    return delivery_board_schema()


def _list_hosts_schema() -> dict:
    from src.mcp.journal_tools import list_hosts_schema

    return list_hosts_schema()


def _changeset_get_schema() -> dict:
    """``changeset_get``'s schema — spec-only (3 scopes)."""
    from src.mcp.diff_tools import changeset_get_schema

    return changeset_get_schema()


def _element_at_schema() -> dict:
    from src.mcp.diff_tools import element_at_schema

    return element_at_schema()


def _element_versions_schema() -> dict:
    from src.mcp.diff_tools import element_versions_schema

    return element_versions_schema()


def _registry_get_schema() -> dict:
    from src.mcp.registry_tools import registry_get_schema

    return registry_get_schema()


def _agent_health_schema() -> dict:
    from src.mcp.registry_tools import agent_health_schema

    return agent_health_schema()


_AGENT_ONLY_TOOLS = frozenset(
    {
        "write_element",
        "write_elements",
        "add_relationship",
        "delete_element",
        "remove_relationship",
        "confirm_relationship",
        "request_helper",
        "request_clarification",
        "report_complete",
        "notify_analysts_confirmed",
        "cleanup_fixed_bugs",
        "cleanup_deprecated_sources",
        "escalate",
        "compact_context",
        "set_log_config",
    }
)


def build_mcp_handler_schemas(
    writable: bool,
    client_name: str,
    *,
    get_tool_definitions_fn: Callable | None = None,
    declare_tool_annotations_fn: Callable | None = None,
) -> list:
    """Assemble ``tools/list`` schemas for core, built-in, and plugin tools."""
    if get_tool_definitions_fn is None:
        from src.agents.tools import get_tool_definitions

        get_tool_definitions_fn = get_tool_definitions
    if declare_tool_annotations_fn is None:
        declare_tool_annotations_fn = declare_tool_annotations

    tools = get_tool_definitions_fn(writable=writable)

    # Hide agent-only tools from Copilot autocomplete (they're for LLM agents, not humans)
    lower_client = (client_name or "").lower()
    if "copilot" in lower_client or "github" in lower_client:
        tools = [t for t in tools if t.name not in _AGENT_ONLY_TOOLS]

    schemas = [
        {"name": t.name, "description": t.description, "inputSchema": t.parameters}
        for t in tools
    ]

    # Append built-in project tools (all require project_path except stateless)
    view_layout_schemas = _view_layout_schemas()
    builtin_tools = [
        _list_projects_schema(),  # stateless
        _get_project_info_schema(),  # stateless — full methodology for any project
        _analyze_image_schema(),  # stateless
        _list_diagram_types_schema(),  # stateless
        _spec_editor_system_schema(),  # stateless — teams/agents/tasks/chat
        _capabilities_schema(),  # stateless — core + plugin capabilities
        _git_history_schema(),
        _git_diff_schema(),
        _git_branches_schema(),
        _impact_report_schema(),
        _duplication_scan_schema(),
        _duplication_report_schema(),
        _search_module_library_schema(),
        _propose_start_methodology_schema(),
        _get_file_tree_schema(),
        _generate_diagram_schema(),
        _is_run_active_schema(),
        _journal_query_schema(),
        _duty_summary_get_schema(),
        _tool_usage_schema(),
        _usage_sums_get_schema(),
        _read_operator_kpis_schema(),
        _projection_get_schema(),
        _list_hosts_schema(),
        *_session_task_schemas(),
        _registry_get_schema(),
        _agent_health_schema(),
        _pipeline_status_schema(),
        _changeset_get_schema(),
        _element_at_schema(),
        _element_versions_schema(),
        _check_version_chain_schema(),
        _tree_schema(),
        _load_card_schema(),
        _element_view_schema(),
        _element_events_schema(),
        _runtime_summary_schema(),
        _inbox_schema(),
        _triage_incoming_signal_schema(),
        _suggest_related_sources_schema(),
        _prerequisites_get_schema(),
        _delivery_board_schema(),
        _query_runtime_schema(),
        _summarize_runtime_schema(),
        _query_slowest_operations_schema(),
        _query_overlap_schema(),
        *_PROFILE_TOOL_SCHEMAS.values(),
        _trace_run_schema(),
        _run_transcript_get_schema(),
        _set_trace_schema(),
        _get_trace_schema(),
        _list_trace_schema(),
        view_layout_schemas[0],
        view_layout_schemas[1],
    ]
    seen_names = {s["name"] for s in schemas}
    for t in builtin_tools:
        name = t["name"]
        if name in seen_names:
            continue
        schemas.append(
            {
                "name": name,
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
        )
        seen_names.add(name)

    # Append plugin-provided schemas, deduplicated by name; skip broken plugins.
    try:
        from src.hooks import get_plugins

        for plugin in get_plugins():
            try:
                plugin_schemas = plugin.register_mcp_tool_schemas()
            except Exception:
                continue
            for schema in plugin_schemas or []:
                name = schema.get("name")
                if not name or name in seen_names:
                    continue
                if not writable and not schema.get("readonly"):
                    continue
                schemas.append(
                    {
                        "name": name,
                        "description": schema.get("description", ""),
                        "inputSchema": schema.get(
                            "inputSchema", {"type": "object", "properties": {}}
                        ),
                    }
                )
                seen_names.add(name)
    except ImportError:
        pass

    # Extension point (COM-2028) for check_analysis_doc.
    try:
        from src.agents.open_core_analysis import plugin_check_analysis_doc_schema

        check_schema = plugin_check_analysis_doc_schema()
    except Exception:
        check_schema = None
    if check_schema:
        for schema in schemas:
            if schema["name"] == check_schema.get("name"):
                schema["description"] = check_schema.get(
                    "description", schema["description"]
                )
                schema["inputSchema"] = check_schema.get(
                    "inputSchema", schema["inputSchema"]
                )

    from src.mcp.poll_delta import declare_poll_arguments

    declare_poll_arguments(schemas)
    return declare_tool_annotations_fn(schemas)
