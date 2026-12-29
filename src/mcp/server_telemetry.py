"""MCP tool telemetry helpers extracted from ``src/mcp/server_handler.py``."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

from src.mcp.server_constants import _session_header
from src.mcp.server_helpers import (
    _is_read_tool,
    _reengineer_step_error_reason,
    _server_attr,
)


def emit_mcp_tool_runtime_event(
    tool_name: str,
    caller: dict[str, Any],
    duration_ms: float,
    outcome: str,
    project_path: str,
    *,
    logger: Any,
) -> None:
    """Record one MCP tool call in ``op_events.db`` under its own tool name and caller.

    Never raises: a store error must not fail the tool call.
    """
    if not tool_name:
        return
    try:
        from src.tracing import emit_op_event

        caller_in = caller if isinstance(caller, dict) else {}
        role = caller_in.get("role") or ""
        run = caller_in.get("run") or caller_in.get("run_id") or ""
        if caller_in.get("process") is not None:
            process = caller_in["process"]
        elif caller_in.get("pid") is not None:
            process = caller_in["pid"]
        else:
            process = os.getpid()
        connection = caller_in.get("connection") or ""
        normalized_caller = {
            **caller_in,
            "role": role,
            "run": run,
            "process": process,
            "connection": connection,
        }
        dur = round(float(duration_ms), 3)
        payload = {
            "tool": tool_name,
            "caller": normalized_caller,
            "role": role,
            "run": run,
            "run_id": run,
            "process": process,
            "connection": connection,
            "thread": threading.current_thread().name,
            "duration_ms": dur,
            "outcome": outcome,
        }
        emit_op_event(
            "mcp/tool_runtime",
            "error" if outcome == "error" else "info",
            f"mcp tool {tool_name}",
            payload,
            element_id="COM-3057",
            operation=tool_name,
            element_in_model=True,
            trace_level="info",
            project_path=project_path or None,
            run_id=run or None,
            duration_ms=dur,
            outcome=outcome,
        )
    except Exception:
        _server_attr("logger", logger).debug(
            "mcp_tool_runtime_emit_failed", exc_info=True
        )


def emit_mcp_tool_called(
    handler: Any,
    params: dict,
    result: dict,
    started: float,
    *,
    session: dict | None = None,
    logger: Any,
) -> None:
    """Emit the one ``mcp/tool_called`` event of a ``tools/call``."""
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
        project_path = str(handler._project_path or "")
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
            payload["error"] = _reengineer_step_error_reason(result)
            _server_attr("logger", logger).error(
                "mcp_tool_failed tool=%s role=%s run_id=%s error=%s",
                tool_name,
                payload["role"],
                payload["run_id"],
                payload["error"],
            )
        if project_path:
            handler._note_tool_outcome(project_path, payload)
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
            handler._call_bursts.report_call_burst(project_path, caller, tool_name)
    except Exception:
        _server_attr("logger", logger).debug(
            "mcp_tool_called_emit_failed", exc_info=True
        )


def note_mcp_tool_outcome(
    handler: Any,
    project_path: str,
    payload: dict[str, Any],
    threshold: int = 3,
) -> None:
    """Record consecutive per-(run, tool) failures at ``threshold``."""
    counts = handler.__dict__.setdefault("_tool_failure_counts", {})
    key = (project_path, payload["run_id"], payload["tool"])
    if payload["ok"]:
        counts.pop(key, None)
        return
    counts[key] = counts.get(key, 0) + 1
    if counts[key] == threshold:
        from src.roles.self_improvement import record_tool_finding

        record_tool_finding(
            project_path,
            payload["tool"],
            payload["role"],
            f"tool failed {counts[key]} times in a row: {payload.get('error', '')}",
        )


def list_mcp_prompts() -> dict[str, Any]:
    """List MCP prompt definitions from ``data/prompts/*.yaml`` without storage."""
    import re

    from src.config.prompt_loader import PromptLoader

    try:
        loader = PromptLoader()
    except Exception as exc:
        return {"_error": f"Prompt definitions unavailable: {exc}"}
    prompts = []
    for name in loader.list_keys():
        variables = sorted(set(re.findall(r"\{(\w+)\}", loader.get(name))))
        prompts.append(
            {
                "name": name,
                "arguments": [{"name": var, "required": False} for var in variables],
            }
        )
    return {"prompts": prompts}


def render_mcp_prompt(params: dict[str, Any]) -> dict[str, Any]:
    """Render one MCP prompt template with optional argument substitution."""
    import re

    from src.config.prompt_loader import PromptLoader

    name = params.get("name", "")
    arguments = params.get("arguments") or {}
    try:
        template = PromptLoader().get(name)
    except (FileNotFoundError, KeyError) as exc:
        return {"_error": f"Unknown prompt: {name} ({exc})"}
    text = re.sub(
        r"\{(\w+)\}",
        lambda m: str(arguments.get(m.group(1), m.group(0))),
        template,
    )
    return {"messages": [{"role": "user", "content": {"type": "text", "text": text}}]}


def emit_throttled_project_mismatch(
    handler: Any,
    call_key: str | None,
    *,
    element_id: str,
    operation: str,
) -> bool:
    """Emit ``server/project_mismatch`` with per-(engine_key, call_key) cooldown throttling."""
    import time

    if handler._project_path is None:
        return False
    engine_key = handler._project_key or ""
    normalized_call_key = call_key or ""
    pair = (engine_key, normalized_call_key)
    now = time.monotonic()
    with handler._project_mismatch_lock:
        entry = handler._project_mismatch_state.get(pair)
        if entry is not None:
            last_emitted, suppressed = entry
            if now - last_emitted < handler._project_mismatch_cooldown_s:
                handler._project_mismatch_state[pair] = (last_emitted, suppressed + 1)
                handler._project_mismatch_state.move_to_end(pair)
                return False
            suppressed_to_report = suppressed
        else:
            suppressed_to_report = 0
        handler._project_mismatch_state[pair] = (now, 0)
        handler._project_mismatch_state.move_to_end(pair)
        while len(handler._project_mismatch_state) > handler._PROJECT_MISMATCH_MAX_KEYS:
            handler._project_mismatch_state.popitem(last=False)

    payload: dict[str, Any] = {
        "engine_key": engine_key,
        "call_key": normalized_call_key,
    }
    if suppressed_to_report > 0:
        payload["suppressed"] = suppressed_to_report

    from src.tracing import emit_op_event

    emit_op_event(
        "server/project_mismatch",
        "info",
        "server/project_mismatch",
        payload,
        project_path=handler._project_path,
        element_id=element_id,
        operation=operation,
        delivery=True,
        outcome="ok",
    )
    return True
