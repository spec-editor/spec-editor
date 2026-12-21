"""Reengineer MCP step event journaling helpers (extracted from ``server_helpers``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.tracing import implements

_REENG_TOOLS = frozenset(
    {
        "get_file_tree",
        "search_code",
        "search_symbol",
        "search_semantic",
        "read_file",
        "search_elements",
        "write_element",
        "write_elements",
        "add_relationship",
    }
)


def _reengineer_step_error_reason(result: dict) -> str:
    """Extract a concise failure reason from a failing MCP tool result."""
    from src.mcp.server_helpers import _result_text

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
    if tool not in _REENG_TOOLS:
        return
    body: Any = {}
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
    name = (
        "write_element"
        if is_batch
        else ("file_tree" if tool == "get_file_tree" else tool)
    )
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
