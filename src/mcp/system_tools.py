"""System MCP tool — teams, agents, tasks, questions, chat.

Consolidates the growing set of "system/UI" operations into ONE MCP tool
(``spec_editor_system``) with subcommands, so the main tool list stays small
and agents don't get confused by dozens of UI-oriented tools.

Subcommands:
  list_teams        — teams with their agents
  list_agents       — flat agent list
  get_agent         — agent details (skills, aspects, system prompt, stats)
  list_tasks        — incoming (queued) + outgoing (completed) tasks, plus
                       (task 9.4) a filterable, per-task ``items`` list
  task_log          — (task 9.4) one task's journal timeline + summary
  list_questions    — open questions from questions.jsonl
  chat              — send a message to an agent (LLM with agent context)
  set_agent_paused  — 2-state pause/resume toggle for an agent
  set_task_paused   — 2-state pause/resume toggle for a task
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.agents.teams import get_agent_details, list_agents, list_teams
from src.config import get_logger

logger = get_logger(__name__)

# In-memory pause state, persisted to tasks/_pause_state.json so the
# VSCode extension can restart the MCP server without losing toggles.
_PAUSE_STATE_FILE = "_pause_state.json"
_pause_state: dict[str, bool] = {}
_pause_state_loaded: set[str] = set()  # project dirs already loaded

# Every ``command`` value handled by an explicit `if command == "..."`
# branch in `handle_system_command` below — kept in sync with that
# function by hand. Plugin-registered commands (see
# `_get_plugin_system_commands`) can never shadow one of these; core
# always wins.
_CORE_SYSTEM_COMMANDS: frozenset[str] = frozenset(
    {
        "list_teams",
        "list_agents",
        "get_agent",
        "list_questions",
        "chat",
        "capture_requirement",
        "convert_source_file",
        "set_agent_paused",
    }
)
# A number of administrative system commands are plugin-owned
# (registered via a plugin's own build_system_commands(), via
# SpecEditorPlugin.register_system_commands()) — no longer "core", so
# a plugin registering one of these names is a normal addition, not a
# collision.


def _get_plugin_system_commands() -> dict[str, Any]:
    """Merge every installed plugin's ``register_system_commands()`` into
    one ``command`` -> handler dispatch table.

    Core command names always win: a plugin command name that collides
    with a core command, or with another (earlier) plugin's command, is
    logged and skipped. A plugin whose ``register_system_commands()``
    itself raises is skipped (logged) too.
    """
    from src.hooks import get_plugins

    merged: dict[str, Any] = {}
    for plugin in get_plugins():
        try:
            plugin_commands = plugin.register_system_commands()
        except Exception:
            logger.warning(
                "plugin_register_system_commands_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )
            continue
        for name, fn in (plugin_commands or {}).items():
            if name in _CORE_SYSTEM_COMMANDS:
                logger.warning(
                    "plugin_system_command_shadows_core",
                    plugin=type(plugin).__name__,
                    command=name,
                )
                continue
            if name in merged:
                logger.warning(
                    "plugin_system_command_collision",
                    plugin=type(plugin).__name__,
                    command=name,
                )
                continue
            merged[name] = fn
    return merged




def _pause_file(project_path: str) -> Path:
    return Path(project_path) / "tasks" / _PAUSE_STATE_FILE


def _load_pause_state(project_path: str) -> None:
    """Load persisted pause state for a project (once per process)."""
    if project_path in _pause_state_loaded:
        return
    _pause_state_loaded.add(project_path)
    f = _pause_file(project_path)
    if not f.exists():
        return
    try:
        data = json.loads(f.read_text()) or {}
        for k, v in data.items():
            if isinstance(v, bool):
                _pause_state[k] = v
    except Exception:
        pass


def _save_pause_state(project_path: str) -> None:
    """Persist the in-memory pause state for a project."""
    f = _pause_file(project_path)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(_pause_state, indent=2))
    except Exception:
        pass


# Task queue readers, unified task listing (task 9.4), and per-task
# journal log summarisation are plugin-owned (with list_tasks/task_log)
# — see that plugin module's own docstring.





























# ──────────────────────────────────────────────────────────────────
# Question helpers
# ──────────────────────────────────────────────────────────────────

def _list_questions(project_path: str) -> list[dict[str, Any]]:
    """Read open questions from questions.jsonl."""
    from src.agents.questions import QuestionList

    ql = QuestionList(Path(project_path))
    return [
        {
            "id": q.id,
            "agent": q.agent,
            "question": q.question,
            "options": q.options,
            "status": q.status,
            "answer": q.answer,
            "timestamp": q.timestamp,
        }
        for q in ql.list_open()
    ]


# ──────────────────────────────────────────────────────────────────
# Chat
# ──────────────────────────────────────────────────────────────────

def _build_agent_context(agent_key: str, project_path: str) -> str:
    """Build current context for an agent chat: spec state + open questions."""
    from src.config.methodology import load_methodology

    parts: list[str] = []

    # Methodology summary
    method_path = Path(project_path) / "methodology.yaml"
    if method_path.exists():
        try:
            m = load_methodology(method_path)
            aspects_desc = ", ".join(a.name for a in m.aspects)
            parts.append(f"Methodology: {m.name} v{m.version}. Aspects: {aspects_desc}.")
        except Exception:
            pass

    # Element counts by aspect
    aspects_dir = Path(project_path) / "aspects"
    counts: dict[str, int] = {}
    if aspects_dir.is_dir():
        for md in aspects_dir.rglob("*.md"):
            if "_deleted" in md.parts:
                continue
            aspect = md.parent.name
            counts[aspect] = counts.get(aspect, 0) + 1
    if counts:
        parts.append("Current spec state (elements per aspect): " +
                     ", ".join(f"{a}:{c}" for a, c in sorted(counts.items())))

    # Open questions
    questions = _list_questions(project_path)
    if questions:
        q_desc = "; ".join(f"{q['id']} [{q['agent']}]: {q['question'][:80]}"
                           for q in questions[:10])
        parts.append(f"Open questions for the human: {q_desc}")

    return "\n".join(parts)


def _chat_with_agent(agent_key: str, message: str, project_path: str,
                     history: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Send a message to an agent LLM with current context.

    Stateless: no chat history is kept server-side (the caller passes
    `history` back on every call — the web UI keeps it in `localStorage`,
    never in the journal — see `AgentChat.tsx`). Works with any provider
    `_get_provider_for_project` can build, including `claude-code` (no
    tools — `supports_tools()` is False there, and `messages` here never
    includes a `tools=` list anyway) and `fake` (e2e/demo only — see
    `src/providers/fake_provider.py`).

    Returns `{status: "ok", reply, model, usage, cost_usd}` on success —
    `cost_usd` is the provider's own reported figure when it has one
    (e.g. `claude-code`'s `total_cost_usd`), else a `PriceTable` estimate
    from usage, same convention as `src.agents.base.BaseAgent`'s own LLM
    call loop — or `{status: "error", message}` on failure.
    """
    from src.agents.tools import _get_provider_for_project
    from src.providers.base import Message, MessageRole
    from src.providers.pricing import PriceTable

    agent = get_agent_details(agent_key, project_path)
    if agent is None:
        return {"status": "error", "message": f"Unknown agent '{agent_key}'"}

    system_prompt = agent.get("system_prompt", "")
    skill_prompts = "\n\n".join(
        f"## Skill: {s['name']}\n{s['prompt']}"
        for s in agent.get("skills", [])
        if s.get("prompt")
    )
    context = _build_agent_context(agent_key, project_path)

    system_text = (
        f"{system_prompt}\n\n{skill_prompts}\n\n"
        f"## Current context\n{context}\n\n"
        f"Answer the user's message concisely. If there are open questions for "
        f"the human, mention them and ask for clarification where needed."
    ).strip()

    messages = [Message(role=MessageRole.SYSTEM, content=system_text)]
    for h in (history or [])[-20:]:
        role = h.get("role", "user")
        content = h.get("content", "")
        if role == "user":
            messages.append(Message(role=MessageRole.USER, content=content))
        elif role == "assistant":
            messages.append(Message(role=MessageRole.ASSISTANT, content=content))
    messages.append(Message(role=MessageRole.USER, content=message))

    import asyncio

    provider = _get_provider_for_project(project_path)

    async def _run():
        return await provider.complete(messages=messages)

    try:
        response = asyncio.run(_run())
        model = getattr(provider, "model", None)
        cost_usd = response.cost_usd
        if cost_usd is None:
            try:
                cost_usd = PriceTable.load(project_path).estimate_cost(model, response.usage)
            except Exception:
                cost_usd = None
        return {
            "status": "ok",
            "reply": response.content or "",
            "reasoning": response.reasoning_content or "",
            "model": model,
            "usage": response.usage.model_dump() if response.usage else None,
            "cost_usd": cost_usd,
        }
    except Exception as exc:
        return {"status": "error", "message": str(exc)}


# ──────────────────────────────────────────────────────────────────
# Workers (in-server AgentWorker lifecycle — task 10.1)
# ──────────────────────────────────────────────────────────────────






# ──────────────────────────────────────────────────────────────────
# Main dispatch
# ──────────────────────────────────────────────────────────────────

def handle_system_command(
    arguments: dict[str, Any],
    storage: Any = None,
) -> dict[str, Any]:
    """Handle a ``spec_editor_system`` subcommand. Returns content-ready dict."""
    command = arguments.get("command", "")
    project_path = arguments.get("project_path", "")

    # ── Stateless subcommands ──
    if command == "list_teams":
        return {"teams": list_teams()}

    if command == "list_agents":
        return {"agents": list_agents()}

    # ── Project-scoped subcommands ──
    if command == "get_agent":
        agent_key = arguments.get("agent", "")
        if not agent_key:
            return {"status": "error", "message": "agent is required"}
        details = get_agent_details(agent_key, project_path)
        return {"agent": details}

    # list_tasks/task_log are plugin-owned — see
    # SpecEditorPlugin.register_system_commands().

    if command == "list_questions":
        return {"questions": _list_questions(project_path)}

    # A number of additional administrative commands are plugin-owned
    # — see SpecEditorPlugin.register_system_commands().

    if command == "chat":
        agent_key = arguments.get("agent", "")
        message = arguments.get("message", "")
        if not agent_key or not message:
            return {"status": "error", "message": "agent and message are required"}
        history = arguments.get("history") or []
        return _chat_with_agent(agent_key, message, project_path, history)

    # ── Relocated internal tools ──
    if command == "capture_requirement":
        from src.agents.tools import capture_requirement_tool

        text = arguments.get("text", "")
        if not text:
            return {"status": "error", "message": "text is required"}
        if storage is None:
            return {"status": "error", "message": "storage unavailable (project not loaded)"}
        import asyncio

        return asyncio.run(
            capture_requirement_tool(
                storage, text, arguments.get("title", ""), project_path=project_path
            )
        )

    if command == "convert_source_file":
        from src.agents.tools_code import convert_source_file as _convert

        file_path = arguments.get("file_path", "")
        if not file_path:
            return {"status": "error", "message": "file_path is required"}
        import asyncio

        return asyncio.run(_convert(file_path))

    # ── Pause/resume toggles ──
    if command == "set_agent_paused":
        agent_key = arguments.get("agent", "")
        paused = bool(arguments.get("paused", False))
        if not agent_key:
            return {"status": "error", "message": "agent is required"}
        _load_pause_state(project_path)
        _pause_state[f"agent:{agent_key}"] = paused
        _save_pause_state(project_path)
        return {"status": "ok", "agent": agent_key, "paused": paused}

    # set_task_paused is plugin-owned. It reuses this module's own
    # _load_pause_state/_save_pause_state/_pause_state (imported back
    # from core) so both toggles keep sharing one pause-state file.

    # ── Plugin-registered commands (see SpecEditorPlugin.register_system_commands) ──
    plugin_commands = _get_plugin_system_commands()
    if command in plugin_commands:
        try:
            return plugin_commands[command](arguments)
        except Exception as exc:
            logger.warning(
                "plugin_system_command_failed", command=command, exc_info=True
            )
            return {
                "status": "error",
                "message": f"Plugin command '{command}' failed: {exc}",
            }

    return {"status": "error", "message": f"Unknown command '{command}'"}


def get_pause_state(project_path: str) -> dict[str, bool]:
    """Return the full pause state (for decorating list_tasks/list_agents)."""
    _load_pause_state(project_path)
    return dict(_pause_state)


# ──────────────────────────────────────────────────────────────────
# Schema
# ──────────────────────────────────────────────────────────────────

def spec_editor_system_schema() -> dict[str, Any]:
    """JSON Schema for the consolidated spec_editor_system tool."""
    return {
        "name": "spec_editor_system",
        "description": (
            "[System] Teams, agents, tasks, questions, chat, capture, convert, "
            "pause toggles, and the pipeline runner. Use `command` to select "
            "the operation. Commands: "
            "list_teams, list_agents, get_agent, list_tasks, task_log, "
            "list_questions, chat, capture_requirement, convert_source_file, "
            "set_agent_paused, set_task_paused, pipeline_status, "
            "pipeline_advance, report_bug, worker_status, worker_start, "
            "worker_stop, enqueue_task, run_agent. "
            "Installed plugins may add further commands (see "
            "SpecEditorPlugin.register_system_commands) — unknown commands "
            "return {status: error}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Operation to perform (see tool description).",
                },
                "project_path": {
                    "type": "string",
                    "description": "Path to the spec-editor project (optional for stateless commands).",
                },
                "agent": {
                    "type": "string",
                    "description": "Agent key (for get_agent, chat, set_agent_paused).",
                },
                "message": {
                    "type": "string",
                    "description": "Chat message (for chat).",
                },
                "history": {
                    "type": "array",
                    "description": "Optional chat history: [{role: user|assistant, content: ...}].",
                },
                "text": {
                    "type": "string",
                    "description": "Requirement text (for capture_requirement).",
                },
                "title": {
                    "type": "string",
                    "description": "Short title (for capture_requirement, optional).",
                },
                "file_path": {
                    "type": "string",
                    "description": "File path (for convert_source_file).",
                },
                "task_id": {
                    "type": "string",
                    "description": "Task ID (for set_task_paused, task_log).",
                },
                "paused": {
                    "type": "boolean",
                    "description": "Pause state (for set_agent_paused / set_task_paused).",
                },
                "role": {
                    "type": "string",
                    "description": (
                        "Queue role, e.g. 'coding' — a filter for list_tasks, or the "
                        "target role for worker_start/worker_stop/enqueue_task."
                    ),
                },
                "status": {
                    "type": "string",
                    "description": (
                        "Filter by task status: queued|running|done|failed "
                        "(for list_tasks)."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Max number of tasks to return (for list_tasks).",
                },
                "element_id": {
                    "type": "string",
                    "description": "Element id, e.g. an SRC-BUG-*/IMP-* (for pipeline_advance).",
                },
                "stage": {
                    "type": "string",
                    "description": (
                        "Force this stage — trace|formulate|plan|implement|verify "
                        "(for pipeline_advance, optional — omit to auto-detect the "
                        "next applicable stage)."
                    ),
                },
                "description": {
                    "type": "string",
                    "description": "Bug description (for report_bug).",
                },
                "severity": {
                    "type": "string",
                    "enum": ["low", "medium", "high"],
                    "description": "Bug severity, default 'medium' (for report_bug).",
                },
                "screen": {
                    "type": "string",
                    "description": "Screen route/title where the bug was seen (for report_bug, optional).",
                },
                "element_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Related element ids this bug is about (for report_bug, optional)."
                    ),
                },
                "payload": {
                    "type": "object",
                    "description": (
                        "Arbitrary task payload, passed through verbatim to the queue "
                        "(for enqueue_task)."
                    ),
                },
                "agent_key": {
                    "type": "string",
                    "description": "Registry agent key, e.g. 'coding_agent' (for run_agent).",
                },
                "params": {
                    "type": "object",
                    "description": (
                        "Task params for run_agent: {goal, element_id?, acceptance?} for a "
                        "coding-role agent; {code_dir?, deep?, phases?} for reengineer; "
                        "{goal} for any other role. `start_worker: true` starts the role's "
                        "worker even when pipeline.workers.auto_start is false."
                    ),
                },
            },
            "required": ["command"],
        },
    }
