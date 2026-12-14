"""MCP operations for an interactive agent session working a plan task.

A session (Claude Code, Codex, Cursor) lists the open tasks of the plans,
claims one, hands it back through the coder_done gate, waits for another
task's event without model calls and asks who holds a task. Claims and their
events live in ``.spec-editor/session-claims.json`` and
``.spec-editor/session-events.jsonl`` of the project; plans and the gate come
from the delivery plugin when it is installed.

Contribution mode adds three operations over the very same claims file: a
pre-approved queue is narrowed to the task kinds this installation takes, one
contribution task is held at a time, a task on the commercial plugin's code is
offered only against a valid plugin licence, and finished work lands on the
project's public contributor list.



"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.cli.commands_contribution import (
    filter_contribution_queue,
    load_contribution_config,
    load_contribution_queue,
)
from src.tracing import implements, implements_module

implements_module("COM-2111", "COM-2112", "COM-2113", "COM-2988")


_LOCK = threading.Lock()
_POLL_SECONDS = 0.2
_MAX_WAIT_SECONDS = 600.0
_CONTRIBUTION_KEY_PREFIX = "contribution"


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


# ── Contribution mode over the very same claims file (COM-2988) ──────────


def _contribution_queue_path(project_path: str | Path) -> Path:
    """The project's pre-approved contribution queue."""
    return _state_dir(project_path) / "contribution-queue.json"


def _contributors_path(project_path: str | Path) -> Path:
    """The project's public contributor list."""
    return _state_dir(project_path) / "contributors.json"


def _contributors(project_path: str | Path) -> list[dict[str, Any]]:
    path = _contributors_path(project_path)
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return list(raw) if isinstance(raw, list) else []


def _add_contributor(project_path: str | Path, entry: dict[str, Any]) -> dict[str, Any]:
    path = _contributors_path(project_path)
    entries = _contributors(project_path) + [entry]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    return entry


def _contribution_key(task_id: str) -> str:
    return _key(_CONTRIBUTION_KEY_PREFIX, task_id)


def _contribution_claims(
    claims: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    return {
        k: v for k, v in claims.items() if k.startswith(f"{_CONTRIBUTION_KEY_PREFIX}::")
    }


def _plugin_license_holds(
    project_path: str | Path,
    license_key: str,
    checker: Callable[[str], bool] | None,
) -> bool:
    """Does the member's key unlock the commercial plugin's code? An injected
    ``checker`` answers instead of the configured license provider; without a
    key nothing is held, and the free tier opens no plugin code.
    """
    if checker is not None:
        return bool(checker(license_key))
    if not license_key:
        return False
    from src.licensing import create_license_provider
    from src.licensing.models import ProductTier

    provider = create_license_provider(project_path)
    status = asyncio.run(provider.validate_key(license_key, product="plugin"))
    return bool(status.valid and status.tier is not ProductTier.FREE)


@implements(
    "COM-2988",
    note=(
        "only maintainers approve queue entries; excluded kinds are never claimed;"
        " one contribution task at a time; plugin code asks for a valid license;"
        " closure lands on the public contributor list."
    ),
)
def claim_contribution_task(
    project_path: str,
    session: str,
    task_id: str = "",
    license_key: str = "",
    report: str = "",
    minutes_spent: float = 0.0,
    license_checker: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """View the approved queue (no ``task_id``), claim one task, or close the
    claimed one with its report.

    The queue holds only tasks maintainers approved in advance, each carrying
    its acceptance checks. Kinds the member excluded are never offered nor
    claimed here; a task on the commercial plugin's code is claimed only
    against a valid plugin license; closing releases the claim and records on
    the project's public contributor list who contributed and what it took.
    """
    config = load_contribution_config()
    if not config["enabled"]:
        return {"status": "refused", "reason": "contribution mode is off"}
    approved = load_contribution_queue(_contribution_queue_path(project_path))
    eligible, excluded = filter_contribution_queue(approved, config["excluded_kinds"])
    with _LOCK:
        claims = _claims(project_path)
        held = _contribution_claims(claims)
        if not task_id:
            return {
                "status": "ok",
                "excluded_kinds": sorted(e["kind"] for e in excluded),
                "held": next(iter(held.values()), {}).get("task", ""),
                "tasks": [
                    {
                        "id": t["id"],
                        "kind": t["kind"],
                        "title": t.get("title", ""),
                        "requires_license": bool(t.get("requires_license", False)),
                        "acceptance": t.get("acceptance", []),
                    }
                    for t in eligible
                ],
            }
        task = next((t for t in eligible if t["id"] == task_id), None)
        if task is None:
            dropped = next((t for t in excluded if t["id"] == task_id), None)
            reason = (
                f"kind '{dropped['kind']}' is excluded by this installation"
                if dropped
                else f"unknown or unapproved task {task_id}"
            )
            return {"status": "refused", "reason": reason}
        key = _contribution_key(task_id)
        claim = claims.get(key)
        if claim is not None:
            if claim["session"] != session:
                return {
                    "status": "refused",
                    "reason": f"{task_id} is already claimed",
                    "holder": claim["session"],
                }
            del claims[key]
            _save_claims(project_path, claims)
            _append_event(project_path, key, "closed", session)
            entry = _add_contributor(
                project_path,
                {
                    "task": task_id,
                    "kind": task["kind"],
                    "contributor": session,
                    "minutes_spent": minutes_spent,
                    "wall_clock_seconds": max(
                        0.0,
                        round(
                            (
                                datetime.now(UTC)
                                - datetime.fromisoformat(claim["claimed_at"])
                            ).total_seconds(),
                            1,
                        ),
                    ),
                    "accepted_by_review": bool(report),
                    "finished_at": datetime.now(UTC).isoformat(),
                },
            )
            return {"status": "closed", "task": task_id, "entry": entry}
        if held:
            other = next(iter(held.values()))
            return {
                "status": "refused",
                "reason": f"this installation already holds {other['task']}",
                "holder": other["session"],
            }
        if task.get("requires_license") and not _plugin_license_holds(
            project_path, license_key, license_checker
        ):
            return {
                "status": "refused",
                "reason": f"{task_id} touches the commercial plugin's code and needs a valid plugin license",
            }
        claims[key] = {
            "session": session,
            "task": task_id,
            "kind": task["kind"],
            "model_family": "",
            "path": task.get("path", ""),
            "claimed_at": datetime.now(UTC).isoformat(),
        }
        _save_claims(project_path, claims)
        _append_event(project_path, key, "claimed", session)
        return {
            "status": "claimed",
            "task": task_id,
            "kind": task["kind"],
            "goal": task.get("title", ""),
            "acceptance": task.get("acceptance", []),
            "paths": task.get("paths", []),
        }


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
        _schema(
            "claim_contribution_task",
            "[Contribution] View the approved queue (no task_id), claim one task, or close the claimed one with its report onto the public contributor list.",
            {
                "session": "string",
                "task_id": "string",
                "license_key": "string",
                "report": "string",
                "minutes_spent": "number",
            },
            ["session"],
        ),
    ]


SESSION_TASK_HANDLERS = {
    "claim_session_task": claim_session_task,
    "handback_session_task": handback_session_task,
    "wait_for_task_event": wait_for_task_event,
    "show_task_holder": show_task_holder,
    "claim_contribution_task": claim_contribution_task,
}
