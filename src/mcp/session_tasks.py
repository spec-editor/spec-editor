"""MCP operations for an interactive agent session working a plan task.

A session (Claude Code, Codex, Cursor) lists the open tasks of the plans,
claims one, hands it back through the coder_done gate, waits for another
task's event without model calls and asks who holds a task. Claims and their
events live in ``.spec-editor/session-claims.json`` and
``.spec-editor/session-events.jsonl`` of the project; plans and the gate come
from the delivery plugin when it is installed.




"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-2111", "COM-2112", "COM-2113")


_LOCK = threading.Lock()
_POLL_SECONDS = 0.2
_MAX_WAIT_SECONDS = 600.0


def _state_dir(project_path: str | Path) -> Path:
    return Path(project_path) / ".spec-editor"


def _claims(project_path: str | Path) -> dict[str, dict[str, Any]]:
    path = _state_dir(project_path) / "session-claims.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _save_claims(project_path: str | Path, claims: dict[str, dict[str, Any]]) -> None:
    directory = _state_dir(project_path)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "session-claims.json").write_text(
        json.dumps(claims, indent=1), encoding="utf-8"
    )


def _events_path(project_path: str | Path) -> Path:
    return _state_dir(project_path) / "session-events.jsonl"


def _events(project_path: str | Path) -> list[dict[str, Any]]:
    path = _events_path(project_path)
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _append_event(
    project_path: str | Path, key: str, kind: str, session: str
) -> dict[str, Any]:
    event = {
        "seq": len(_events(project_path)) + 1,
        "task": key,
        "kind": kind,
        "session": session,
    }
    _state_dir(project_path).mkdir(parents=True, exist_ok=True)
    with _events_path(project_path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event) + "\n")
    return event


def _key(plan_id: str, task_id: str) -> str:
    return f"{plan_id}::{task_id}"


def _provider() -> Any:
    """The installed plugin's plan tasks and done check, through the
    ``session_task_provider`` hook; ``None`` when no plugin keeps plans.

    The open core imports no plugin: plans and the coder_done gate live in a
    plugin, which hands them over through this hook.
    """
    from src.hooks import get_plugins

    for plugin in get_plugins():
        hook = getattr(plugin, "session_task_provider", None)
        provider = hook() if callable(hook) else None
        if provider is not None:
            return provider
    return None


def _plan_tasks(project_path: str | Path) -> list[dict[str, Any]]:
    """Every task of the loaded plans with its journal status; none without a plugin that keeps plans."""
    provider = _provider()
    return list(provider.plan_tasks(project_path)) if provider is not None else []


def _done_gate(
    project_path: str | Path, row: dict[str, Any], report: str, files_changed: list[str]
) -> str:
    """The coder_done gate of the pipeline's coders; ``""`` when the task passes or no plugin keeps plans."""
    provider = _provider()
    if provider is None:
        return ""
    return provider.done_gate(project_path, row, report, files_changed)


@implements(
    "COM-2111",
    "COM-2113",
    "COM-2758",
    note="``model_family`` is recorded, never checked.; the session's start is its claim.",
)
def claim_session_task(
    project_path: str,
    session: str,
    plan_id: str = "",
    task_id: str = "",
    model_family: str = "",
) -> dict[str, Any]:
    """List the open tasks, or claim ``task_id`` of ``plan_id`` for ``session``."""
    with _LOCK:
        claims = _claims(project_path)
        rows = _plan_tasks(project_path)
        if not task_id:
            return {
                "status": "ok",
                "open_tasks": [
                    {k: r[k] for k in ("plan_id", "task_id", "goal", "role")}
                    for r in rows
                    if r["status"] in ("pending", "queued")
                    and _key(r["plan_id"], r["task_id"]) not in claims
                ],
            }
        key = _key(plan_id, task_id)
        row = next((r for r in rows if _key(r["plan_id"], r["task_id"]) == key), None)
        if row is None:
            return {"status": "refused", "reason": f"unknown task {key}"}
        if key in claims:
            return {
                "status": "refused",
                "reason": f"{key} is already claimed",
                "holder": claims[key]["session"],
            }
        added = _provider().task_claimed(project_path, row)
        claims[key] = {
            "session": session,
            "model_family": model_family,
            "role": row["role"],
            "path": row["path"],
        }
        _save_claims(project_path, claims)
        _append_event(project_path, key, "claimed", session)
        return {
            "status": "claimed",
            "task": key,
            "goal": row["goal"],
            "paths": [row["path"]],
            "acceptance": row["acceptance"],
            **(added or {}),
            "files_of_other_claimed_tasks": {
                k: v["path"] for k, v in claims.items() if k != key
            },
        }


@implements("COM-2111")
def handback_session_task(
    project_path: str,
    session: str,
    plan_id: str,
    task_id: str,
    report: str = "",
    files_changed: list[str] | None = None,
) -> dict[str, Any]:
    """Hand the claimed task back with its report through the coder_done gate."""
    key = _key(plan_id, task_id)
    with _LOCK:
        claim = _claims(project_path).get(key)
        if claim is None or claim["session"] != session:
            return {"status": "refused", "reason": f"{key} is not claimed by {session}"}
        row = next(
            (
                r
                for r in _plan_tasks(project_path)
                if _key(r["plan_id"], r["task_id"]) == key
            ),
            None,
        )
        reason = (
            _done_gate(project_path, row, report, list(files_changed or []))
            if row
            else f"unknown task {key}"
        )
        if reason:
            return {"status": "refused", "reason": reason, "checked_report": report}
        claims = _claims(project_path)
        del claims[key]
        _save_claims(project_path, claims)
        _append_event(project_path, key, "handed_back", session)
        return {"status": "accepted", "task": key}


@implements("COM-2112", note="no model call while waiting; only the new events return.")
def wait_for_task_event(
    project_path: str,
    task_id: str,
    since: int = 0,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    """Block, polling the event file only, until ``task_id`` has an event after ``since``."""
    deadline = time.monotonic() + min(max(timeout_seconds, 0.0), _MAX_WAIT_SECONDS)
    while True:
        fresh = [
            e
            for e in _events(project_path)
            if e["seq"] > since and e["task"].split("::")[-1] == task_id
        ]
        if fresh or time.monotonic() >= deadline:
            return {"status": "event" if fresh else "timeout", "events": fresh}
        time.sleep(_POLL_SECONDS)


@implements("COM-2112")
def show_task_holder(project_path: str, task_id: str = "") -> dict[str, Any]:
    """Which session holds which task."""
    holders = [
        {
            "task": key,
            "session": claim["session"],
            "model_family": claim.get("model_family", ""),
        }
        for key, claim in _claims(project_path).items()
        if not task_id or key.split("::")[-1] == task_id
    ]
    return {"status": "ok", "holders": holders}


def _schema(
    name: str, description: str, properties: dict[str, Any], required: list[str]
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "project_path": {"type": "string", "description": "Path to spec-editor project"}
    }
    props.update(
        {
            k: {"type": v, **({"items": {"type": "string"}} if v == "array" else {})}
            for k, v in properties.items()
        }
    )
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": props,
            "required": ["project_path", *required],
        },
    }


def session_task_schemas() -> list[dict[str, Any]]:
    return [
        _schema(
            "claim_session_task",
            "[Session] List open plan tasks (no task_id) or claim one; a claimed task is refused.",
            {
                "session": "string",
                "plan_id": "string",
                "task_id": "string",
                "model_family": "string",
            },
            ["session"],
        ),
        _schema(
            "handback_session_task",
            "[Session] Hand a claimed task back; runs the coder_done gate and quotes the report when refused.",
            {
                "session": "string",
                "plan_id": "string",
                "task_id": "string",
                "report": "string",
                "files_changed": "array",
            },
            ["session", "plan_id", "task_id"],
        ),
        _schema(
            "wait_for_task_event",
            "[Session] Wait without model calls for a new event of a task.",
            {"task_id": "string", "since": "integer", "timeout_seconds": "number"},
            ["task_id"],
        ),
        _schema(
            "show_task_holder",
            "[Session] Show which session holds which task.",
            {"task_id": "string"},
            [],
        ),
    ]


SESSION_TASK_HANDLERS = {
    "claim_session_task": claim_session_task,
    "handback_session_task": handback_session_task,
    "wait_for_task_event": wait_for_task_event,
    "show_task_holder": show_task_holder,
}
