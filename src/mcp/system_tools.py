"""System MCP tool — teams, agents, tasks, questions, chat.

Consolidates the growing set of "system/UI" operations into ONE MCP tool
(``spec_editor_system``) with subcommands, so the main tool list stays small
and agents don't get confused by dozens of UI-oriented tools.

Subcommands:
  list_teams        — teams with their agents (composed agents included,
                       marked composed/source_role/task — WID-035)
  list_agents       — flat agent list (same composed markers)
  get_agent         — agent details (skills, aspects, system prompt, stats)
  list_tasks        — incoming (queued) + outgoing (completed) tasks, plus
                       (task 9.4) a filterable, per-task ``items`` list
  task_log          — (task 9.4) one task's journal timeline + summary
  list_questions    — open questions from questions.jsonl
  chat              — send a message to an agent (LLM with agent context)
  set_agent_paused  — 2-state pause/resume toggle for an agent
  set_task_paused   — 2-state pause/resume toggle for a task
  list_composed_roles
                    — composed roles of agents.composed.yaml with their
                       team/composed journal, for the Agents tree, plus
                       caller_is_owner: may this caller flip the switch
                       below? (WID-042)
  set_composed_role_state
                    — owner-only switch/archive toggle for a composed role
                       (WID-042); agent callers are refused
  read_composed_journal
                    — the team/composed journal itself, filtered by role, task
                       and action and paged newest-first (COM-081)
  read_selection_records
                    — COM-107's selection record: method (reuse / internal
                       catalog / external search / new role), coverage and
                       distance for every performer selection, filtered by
                       role and task and paged newest-first
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any

from src.agents.teams import get_agent_details, list_agents, list_teams
from src.config import get_logger
from src.tracing import implements

logger = get_logger(__name__)

# Operator pauses are durable across both MCP and execution-loop restarts.
# Every reader refreshes from this file; only an explicit toggle changes it.
_PAUSE_STATE_FILE = "_pause_state.json"
_pause_state: dict[str, bool] = {}
_pause_lock = RLock()
# current role -> ISO ts the current pause began (persisted under "_since")
_pause_since: dict[str, str] = {}
# Who set each pause flag (``task:<id>`` -> actor), persisted under ``_actors``.
_pause_actor: dict[str, str] = {}
# current role -> pause reason (persisted under "_reasons")
_pause_reason: dict[str, str] = {}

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
        "chat_thread",
        "chat_new_thread",
        "chat_progress",
        "chat_stop",
        "chat_viewer",
        "chat_open",
        "chat_feedback",
        "chat_ask_owner",
        "capture_requirement",
        "relocate_elements",
        "convert_source_file",
        "set_agent_paused",
        "list_composed_roles",
        "set_composed_role_state",
        "read_composed_journal",
        "read_selection_records",
        "remote_control_session_url",
        "list_settings",
        "apply_setting",
        "storage_call",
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


@implements("COM-1854")
def _load_pause_state(project_path: str) -> None:
    """Restore this project's pause flags without interpreting old formats."""
    f = _pause_file(project_path)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"invalid pause state in {f}: expected an object")
    if any(
        key.startswith(("agent:", "task:")) and not isinstance(value, bool)
        for key, value in data.items()
    ):
        raise ValueError(f"invalid pause flag in {f}: expected a boolean")
    since = data.get("_since", {})
    actors = data.get("_actors", {})
    reasons = data.get("_reasons", {})
    if (
        not isinstance(since, dict)
        or not isinstance(actors, dict)
        or not isinstance(reasons, dict)
    ):
        raise ValueError(f"invalid pause metadata in {f}")
    _pause_state.clear()
    _pause_state.update({k: v for k, v in data.items() if isinstance(v, bool)})
    _pause_since.clear()
    _pause_since.update({k: v for k, v in since.items() if isinstance(v, str)})
    _pause_actor.clear()
    _pause_actor.update({k: v for k, v in actors.items() if isinstance(v, str)})
    _pause_reason.clear()
    _pause_reason.update({k: v for k, v in reasons.items() if isinstance(v, str)})


@implements("COM-1854")
def _save_pause_state(project_path: str) -> None:
    """Replace the complete state atomically; persistence failures propagate."""
    from src.storage.atomic_write import atomic_write_text

    atomic_write_text(
        _pause_file(project_path),
        json.dumps(
            {
                **_pause_state,
                "_since": _pause_since,
                "_actors": _pause_actor,
                "_reasons": _pause_reason,
            },
            indent=2,
        )
        + "\n",
    )


@contextmanager
def _update_pause_state(project_path: str):
    """Serialize toggles across threads and processes, retaining other pauses."""
    import fcntl

    path = _pause_file(project_path).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with _pause_lock, path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            _load_pause_state(project_path)
            yield
            _save_pause_state(project_path)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


# Task queue readers, unified task listing (task 9.4), and per-task
# journal log summarisation are plugin-owned (with list_tasks/task_log)
# — see that plugin module's own docstring.


# ──────────────────────────────────────────────────────────────────
# Question helpers
# ──────────────────────────────────────────────────────────────────


def _list_questions(
    project_path: str, status: str | None = "open"
) -> list[dict[str, Any]]:
    """Read questions from questions.jsonl through the single retrieval
    path shared with the agent-facing ``list_questions`` tool (REQ-060) --
    ``status=None`` for every question, otherwise only that status.
    """
    from src.agents.questions import QuestionList, question_to_dict

    ql = QuestionList(Path(project_path))
    return [question_to_dict(q) for q in ql.query(status=status)]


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
            parts.append(
                f"Methodology: {m.name} v{m.version}. Aspects: {aspects_desc}."
            )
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
        parts.append(
            "Current spec state (elements per aspect): "
            + ", ".join(f"{a}:{c}" for a, c in sorted(counts.items()))
        )

    # Open questions
    questions = _list_questions(project_path)
    if questions:
        q_desc = "; ".join(
            f"{q['id']} [{q['agent']}]: {q['question'][:80]}" for q in questions[:10]
        )
        parts.append(f"Open questions for the human: {q_desc}")

    return "\n".join(parts)


@implements("COM-051")
def _build_role_system_prompt(
    agent_key: str, project_path: str, system_prompt: str = "", discuss: bool = False
) -> str:
    """Assemble a role's system prompt — skills at level 1 only (COM-051).

    The skills block is ``skill_index_block`` of
    :func:`src.agents.tools_skills.skills_service`: the
    name and one-line summary of every skill in the catalog, and nothing
    else. Metadata and triggers (level 2) and the ``SKILL.md`` bodies
    (level 3) are deliberately not here — a role that needs them asks for a
    named skill — so this prompt's size follows the number of catalogued
    skills, never the size of their bodies.


    """
    from src.agents.tools_skills import skills_service
    from src.extensions.symbols import PluginUnavailableError

    # CON-043: core chat also runs when no plugin supplies a skills index.
    try:
        skills_block = skills_service(project_path).skill_index_block()
    except PluginUnavailableError:
        skills_block = ""
    context = _build_agent_context(agent_key, project_path)

    if discuss:
        # CON-144: code answers carry file:line references. CON-146: the
        # waiting-questions list comes only from the questions open now, and is
        # left out when none are.
        closing = (
            "Answer the user's message concisely. When you say where a rule is "
            "implemented, read and search the code (read-only) and cite each place "
            "as `path/to/file:line`. Add a list of waiting questions only from the "
            "questions listed as open in the context above; if none are open, "
            "leave the list out."
        )
        context = context.replace(
            "Open questions for the human:", "Open questions now:"
        )
    else:
        closing = (
            "Answer the user's message concisely. If there are open questions for "
            "the human, mention them and ask for clarification where needed."
        )
    return (
        f"{system_prompt}\n\n{skills_block}\n\n"
        f"## Current context\n{context}\n\n{closing}"
    ).strip()


@implements(
    "CON-044", "CON-145", note="`element_context` is rebuilt from the element id on; )."
)
def _chat_with_agent(
    agent_key: str,
    message: str,
    project_path: str,
    history: list[dict[str, str]] | None = None,
    element_context: str = "",
    element_id: str | None = None,
    thread: str | None = None,
    rung: int | None = None,
    turn_id: str | None = None,
) -> dict[str, Any]:
    """Send a message to an agent LLM with current context.


    every turn and prepended to the user message; each element turn is
    journaled on the element under role `discuss` (cost) and as a
    `discuss/turn` record (question, reply, thread, rung) that
    `chat_thread` reads back. A turn only journals: the element is never
    written, so its last-changed author and time stay (
    With `rung` the turn runs on that rung of the
    discuss ladder (`chat` + `ask_deeper`); `turn_id` lets `chat_stop` cancel it.

    Element threads live in the journal; other agent chats pass their own
    history. Works with any provider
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
    import time

    from src.agents.tools import _get_provider_for_project
    from src.journal.llm_calls import emit_llm_call, response_cost_usd
    from src.providers.base import Message, MessageRole

    agent = get_agent_details(agent_key, project_path)
    if agent is None:
        return {"status": "error", "message": f"Unknown agent '{agent_key}'"}

    system_text = _build_role_system_prompt(
        agent_key,
        project_path,
        agent.get("system_prompt", ""),
        discuss=bool(element_id or thread),
    )

    messages = [Message(role=MessageRole.SYSTEM, content=system_text)]
    for h in (history or [])[-20:]:
        role = h.get("role", "user")
        content = h.get("content", "")
        if role == "user":
            messages.append(Message(role=MessageRole.USER, content=content))
        elif role == "assistant":
            messages.append(Message(role=MessageRole.ASSISTANT, content=content))
    raw_message = message
    if element_context:
        message = f"{element_context}\n\n{message}"
    messages.append(Message(role=MessageRole.USER, content=message))

    import asyncio

    from src.mcp import element_discuss as discuss

    ladder = discuss.analyst_ladder(project_path) if element_id or thread else ()
    if rung is None and ladder:
        rung = 0
    if rung is not None:
        if not 0 <= rung < len(ladder):
            return {"status": "error", "message": f"no ladder rung {rung} for discuss"}
        provider = discuss.provider_for_rung(project_path, ladder[rung])
    else:
        provider = _get_provider_for_project(project_path)
    turn_id = turn_id or discuss.new_turn_id()
    turn = {
        "thread": thread or element_id,
        "turn_id": turn_id,
        "agent": agent_key,
        "question": raw_message,
        "rung": rung,
    }
    journal_element = element_id or ("@model" if thread else None)

    async def _run():
        return await discuss.complete_cancellable(
            turn_id, provider, messages, project_path
        )

    try:
        started = time.monotonic()
        try:
            response = asyncio.run(_run())
        except asyncio.CancelledError:
            partial = discuss.turn_progress(project_path, turn_id).get("reply", "")
            if journal_element:
                discuss.record_turn(
                    project_path,
                    journal_element,
                    **turn,
                    reply=partial,
                    status="stopped",
                )
            return {
                "status": "stopped",
                "turn_id": turn_id,
                "reply": partial,
                "rung": rung,
            }
        if journal_element:
            emit_llm_call(
                project_path,
                agent="discuss",
                provider=provider,
                response=response,
                duration_ms=discuss.elapsed_ms(started),
                elements=[journal_element],
            )
        model = getattr(provider, "model", None)
        cost_usd = response_cost_usd(response, model)
        if journal_element:
            discuss.record_turn(
                project_path,
                journal_element,
                **turn,
                reply=response.content or "",
                model=model,
                cost_usd=cost_usd,
                status="ok",
            )
        return {
            "status": "ok",
            "turn_id": turn_id,
            "rung": rung,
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
# The composed roles the Agents tree shows, and why they exist (WID-042)
# ──────────────────────────────────────────────────────────────────


@implements("WID-042", "COM-081", "COM-108")
def _composed_journal_entry_json(entry: Any) -> dict[str, Any]:
    """One ``team/composed`` decision, flattened for the widget.

    The author and the journal address are rendered here rather than in the
    widget: both are one token in the requirement's terms — «reference to a record
    of the journal team/composed» — and neither is a shape the UI should have to
    reassemble.

    The task the decision was taken over comes along with it (COM-081): it is
    what an escalation — the record naming no role — is read by, and what
    lets a reused role be shown beside the task that reused it.

    ``decision`` is COM-108's rule as it was applied — the condition that fired
    and its numbers (gap size, share, both thresholds, proximity, the
    conflicts) — passed through as the object the journal stores rather than
    flattened, so the widget shows the arguments the decision was taken on and
    a reader can check them against the prose. ``None`` for the decisions the
    rule did not take.




    """
    return {
        "seq": entry.seq,
        "ref": f"{entry.kind}#{entry.seq}" if entry.seq is not None else "",
        "ts": entry.ts,
        "action": str(entry.action),
        "author": str(entry.author) if entry.author is not None else "",
        "role_name": entry.role_name,
        "task": entry.task,
        "task_id": entry.task_id,
        "justification": entry.justification,
        "skills": list(entry.skills),
        "required_skills": list(entry.required_skills),
        "trigger": str(entry.trigger) if entry.trigger is not None else "",
        "decision": (
            entry.decision.to_json_dict() if entry.decision is not None else None
        ),
    }


@implements("COM-081")
def _read_composed_journal(arguments: dict[str, Any]) -> dict[str, Any]:
    """The ``team/composed`` journal itself, filtered and paged (COM-081).

    The reading API the Agents screen works from, as opposed to
    ``list_composed_roles``, which answers per role and only about roles that
    still exist: this one answers over the decisions — including the
    escalations, which belong to no role — and reaches the records rotation
    has moved into the archive when ``include_archived`` asks for it.

    ``role_name``, ``task`` and ``action`` narrow it (each optional, and
    ``action`` takes one value or a list); ``limit``/``offset`` page it,
    newest first, with ``total`` saying how many records matched so a caller
    can show the rest. An unknown action is a refusal rather than an empty
    page, so a typo is not read as «no such decisions».

    Reading is not a decision about a role, so this command is open to any
    caller.


    """
    from src.delegation.composed_journal import (
        JOURNAL_PAGE_LIMIT,
        ComposedAction,
        ComposedJournalError,
        read_journal_page,
    )

    project_path = arguments.get("project_path", "")
    if not project_path:
        return {"status": "error", "message": "project_path is required"}

    raw_actions = arguments.get("action") or []
    if isinstance(raw_actions, str):
        raw_actions = [raw_actions]
    try:
        actions = tuple(ComposedAction(str(value)) for value in raw_actions)
    except ValueError:
        return {
            "status": "error",
            "code": "unknown_action",
            "message": (
                f"unknown action in {list(raw_actions)!r}; the journal records: "
                + ", ".join(action.value for action in ComposedAction)
            ),
        }

    limit = arguments.get("limit")
    try:
        page = read_journal_page(
            project_path,
            role=str(arguments.get("role_name") or ""),
            task=str(arguments.get("task") or ""),
            actions=actions,
            include_archived=bool(arguments.get("include_archived", False)),
            limit=JOURNAL_PAGE_LIMIT if limit is None else int(limit),
            offset=int(arguments.get("offset") or 0),
        )
    except (ComposedJournalError, ValueError, TypeError) as exc:
        return {"status": "error", "message": str(exc)}

    return {
        "status": "ok",
        "total": page.total,
        "offset": page.offset,
        "limit": page.limit,
        "has_more": page.has_more,
        "include_archived": page.include_archived,
        "entries": [_composed_journal_entry_json(entry) for entry in page.entries],
    }


@implements("COM-107")
def _selection_record_json(record: Any) -> dict[str, Any]:
    """One COM-107 selection record, flattened for the widget."""
    return {
        "seq": record.seq,
        "ts": record.ts,
        "task": record.task,
        "task_id": record.task_id,
        "role": record.role,
        "outcome": record.outcome.value,
        "method": None if record.method is None else record.method.value,
        "coverage": record.coverage,
        "distance": record.distance,
        "distance_metric": (
            None if record.distance_metric is None else record.distance_metric.value
        ),
        "justification": record.justification,
    }


@implements("COM-107")
def _read_selection_records(arguments: dict[str, Any]) -> dict[str, Any]:
    """COM-107's selection record, filtered and paged, newest first by default.

    The reading API for the choice ``select`` made — which of reuse
    / catalog / external skill / new role closed the gap, and the coverage and
    the distance it was decided on — over every selection recorded by
    :func:`~src.agents.product_manager.team_revision.select_with_team_revision`,
    not only the ones that changed the team.

    ``role`` and ``task`` narrow it (each optional, matched canonically);
    ``limit``/``offset`` page it. Reading is not a decision, so this command is
    open to any caller.


    """
    from src.delegation.selection_record import (
        SelectionRecordError,
        read_selection_records,
    )

    project_path = arguments.get("project_path", "")
    if not project_path:
        return {"status": "error", "message": "project_path is required"}

    limit = arguments.get("limit")
    try:
        records = read_selection_records(
            project_path,
            role=str(arguments.get("role_name") or ""),
            task=str(arguments.get("task") or ""),
            limit=0 if limit is None else int(limit),
            offset=int(arguments.get("offset") or 0),
        )
    except (SelectionRecordError, ValueError, TypeError) as exc:
        return {"status": "error", "message": str(exc)}

    return {
        "status": "ok",
        "records": [_selection_record_json(item) for item in records],
    }


@implements("WID-042", "COM-082")
def _list_composed_roles(arguments: dict[str, Any]) -> dict[str, Any]:
    """The composed roles of ``agents.composed.yaml``, each with its journal.

    The read side of WID-042's widget: what the Agents tree lists, marked
    ``composed``, with the purpose and skills the requirement asks to be shown
    beside each role and the ``team/composed`` records justifying it.

    Archived roles are left out unless ``include_archived`` asks for them —
    that is the tree's own filter, and the hiding itself is
    :func:`~src.delegation.role_store.visible_roles`', not this tool's. A role
    the owner merely switched off is always listed: the tree is where the
    switch is flipped back.

    ``role_name`` turns the listing into a read by direct identifier, and that
    read reaches an archived role whatever the filter says (COM-082): the
    record was never deleted, so the role a restoration is about has to be
    readable by its own name — otherwise the owner would have to guess the
    state of a role before being allowed to see it. An unknown name is
    ``code: "unknown_role"`` rather than an empty list, so a typo does not read
    as «there is no such role».

    Reading is not a decision about a role, so — unlike the switch below — this
    command is open to any caller.

    It does, however, answer *who is reading*: ``caller_is_owner`` resolves the
    call's caller exactly as the switch below resolves it — same ``_caller``,
    same fail-closed :func:`~src.delegation.role_switch.author_for_caller` — so
    the widget can render the switch disabled for a caller the switch would
    refuse, instead of offering a button whose every use ends in
    ``code: "owner_only"``. Mirroring the switch's own resolution is the point:
    a caller told here that it may flip the switch is the caller the switch
    itself will accept.



    """
    from src.agents.tools import get_tool_caller
    from src.delegation.composed_journal import entries_for_role, read_journal
    from src.delegation.role_spec import Author, RoleSchemaError, normalise_skill
    from src.delegation.role_store import load_composed_roles, visible_roles
    from src.delegation.role_switch import author_for_caller

    project_path = arguments.get("project_path", "")
    if not project_path:
        return {"status": "error", "message": "project_path is required"}

    caller_is_owner = (
        author_for_caller(arguments.get("_caller") or get_tool_caller()) is Author.HUMAN
    )
    include_archived = bool(arguments.get("include_archived", False))
    wanted = normalise_skill(str(arguments.get("role_name") or ""))
    try:
        stored = load_composed_roles(project_path)
        journal = read_journal(project_path)
    except (RoleSchemaError, ValueError) as exc:
        return {"status": "error", "message": str(exc)}

    if wanted:
        role = stored.get(wanted)
        if role is None:
            return {
                "status": "error",
                "code": "unknown_role",
                "message": (
                    f"{project_path} holds no composed role {wanted!r}; "
                    f"known roles: {', '.join(sorted(stored)) or 'none'}"
                ),
            }
        # A read by name is not the tree's list: the filter narrows the
        # listing, it does not hide a role from whoever asked for that role.
        roles = {wanted: role}
        include_archived = True
    else:
        roles = visible_roles(stored, include_archived=include_archived)

    return {
        "status": "ok",
        "include_archived": include_archived,
        "caller_is_owner": caller_is_owner,
        "roles": [
            {
                "name": role.name,
                "purpose": role.purpose,
                "composed": role.is_composed,
                "origin": str(role.origin),
                "skills": [skill.name for skill in role.skills],
                "enabled": role.owner_enabled,
                "archived": role.archived,
                "selectable": role.selectable,
                "journal_ref": role.journal_ref,
                "provenance": {
                    "composed_by": role.provenance.composed_by,
                    "task": role.provenance.task,
                    "composed_at": role.provenance.composed_at,
                },
                "journal": [
                    _composed_journal_entry_json(entry)
                    for entry in entries_for_role(journal, role.name)
                ],
            }
            for role in roles.values()
        ],
    }


# ──────────────────────────────────────────────────────────────────
# The owner's switch over a composed role (WID-042)
# ──────────────────────────────────────────────────────────────────


@implements("WID-042", "COM-082")
def _set_composed_role_state(arguments: dict[str, Any]) -> dict[str, Any]:
    """Turn a composed role off/on or archive it — the project owner only.

    The tool-side half of WID-042's switch. Who is calling is taken from the
    call's caller identity (``_caller``, else the caller context the server
    set for this call) and resolved fail-closed by
    :func:`~src.delegation.role_switch.author_for_caller`: only the owner's own
    surfaces pass ``owner``, so an agent — including one reaching this tool
    through a delegation skill — resolves to an agent and is refused.

    A refused call changes nothing: the refusal happens in
    :func:`~src.delegation.role_switch.set_composed_role_state` before the
    composed file is read, and comes back as an explicit permission error
    (``status: error``, ``code: owner_only``) rather than as a silent success.

    An accepted one is journalled in ``team/composed`` before the record moves
    (COM-082). ``justification`` is the owner's own reason for the flip and is
    what the record carries; left out, the action's default reason is written,
    since a switched-off role with no line saying so is what the journal
    exists to prevent.



    """
    from src.agents.tools import get_tool_caller
    from src.delegation.composed_journal import ComposedJournalError
    from src.delegation.role_spec import OwnerOnlyError
    from src.delegation.role_switch import (
        UnknownComposedRoleError,
        author_for_caller,
        set_composed_role_state,
    )

    project_path = arguments.get("project_path", "")
    role_name = arguments.get("role_name", "")
    if not project_path:
        return {"status": "error", "message": "project_path is required"}
    if not role_name:
        return {"status": "error", "message": "role_name is required"}

    enabled = arguments.get("enabled")
    archived = arguments.get("archived")
    if enabled is None and archived is None:
        return {
            "status": "error",
            "message": "enabled and/or archived is required",
        }

    author = author_for_caller(arguments.get("_caller") or get_tool_caller())
    try:
        role = set_composed_role_state(
            project_path,
            role_name,
            enabled=None if enabled is None else bool(enabled),
            archived=None if archived is None else bool(archived),
            author=author,
            justification=str(arguments.get("justification") or ""),
        )
    except OwnerOnlyError as exc:
        return {"status": "error", "code": "owner_only", "message": str(exc)}
    except UnknownComposedRoleError as exc:
        return {"status": "error", "code": "unknown_role", "message": str(exc)}
    except ComposedJournalError as exc:
        # The journal is appended before the record moves, so a refused line
        # means the role was left as it was (COM-082).
        return {"status": "error", "code": "journal_failed", "message": str(exc)}

    return {
        "status": "ok",
        "role_name": role.name,
        "enabled": role.owner_enabled,
        "archived": role.archived,
        "selectable": role.selectable,
    }


# ──────────────────────────────────────────────────────────────────
# The Remote Control session URL, for the Workspace panel (WID-068)
# ──────────────────────────────────────────────────────────────────


@implements("WID-068")
def _remote_control_session_url(arguments: dict[str, Any]) -> dict[str, Any]:
    """The active Claude Code Remote Control session URL, or ``None``.

    Thin MCP wrapper over
    :func:`~src.services.remote_control_session.get_remote_control_session_url`
    — the single source of the URL the panel's link and QR code both render
    from. ``url: None`` is the "no active session" state, not an error.


    """
    from src.services.remote_control_session import get_remote_control_session_url

    project_path = arguments.get("project_path", "")
    return {"status": "ok", "url": get_remote_control_session_url(project_path or None)}


# ──────────────────────────────────────────────────────────────────
# The verifier of a task, and the independence its assignment needs (COM-109)
# ──────────────────────────────────────────────────────────────────


@implements("COM-109")
def _assign_task_validator(arguments: dict[str, Any]) -> dict[str, Any]:
    """Assign a task's verifier role, or refuse it with the reason (COM-109).

    The tool-side half of the independence rule. The decision itself is
    :func:`~src.delegation.validator_assignment.assign_task_validator`'s —
    the two roles are measured in the role space under the project's own
    ``delegation.role_space`` thresholds, and a verifier closer to the
    performer than ``independence_threshold``, or one sharing both deciding
    axes with it, may not take the job.

    A refusal comes back machine-readable, like every other refusal of this
    tool: ``status: error`` with ``code`` set to the
    :class:`~src.delegation.role_space.IndependenceCode`
    (``validator_too_close`` / ``validator_shares_soul_and_model``), the axes
    the two roles failed to differ on, the threshold and the distance actually
    measured — so a caller blocks on the code and shows the reason rather than
    parsing the sentence. The same values are on the
    ``delegation/validator-blocked`` journal line, which is how the web UI
    sees the block.


    """
    from src.delegation.role_space import RoleSpaceConfigError
    from src.delegation.role_switch import UnknownComposedRoleError
    from src.delegation.validator_assignment import assign_task_validator

    project_path = arguments.get("project_path", "")
    task = arguments.get("task", "")
    performer = arguments.get("performer", "")
    validator = arguments.get("validator", "")
    if not project_path:
        return {"status": "error", "message": "project_path is required"}
    if not task:
        return {"status": "error", "message": "task is required"}
    if not performer or not validator:
        return {
            "status": "error",
            "message": "performer and validator role names are required",
        }

    try:
        assignment = assign_task_validator(
            project_path, task, performer=performer, validator=validator
        )
    except UnknownComposedRoleError as exc:
        return {"status": "error", "code": "unknown_role", "message": str(exc)}
    except RoleSpaceConfigError as exc:
        # A threshold nobody could read must not come back as an assignment
        # that stands.
        return {"status": "error", "code": "role_space_config", "message": str(exc)}

    answer = {
        "task_id": assignment.task_id,
        "performer": assignment.performer,
        "validator": assignment.validator,
        "distance": assignment.verdict.distance.total,
        "threshold": assignment.verdict.distance.config.independence_threshold,
        "reason": assignment.reason,
    }
    violation = assignment.violation
    if violation is None:
        return {
            "status": "ok",
            "assigned": True,
            "differing_axes": list(assignment.verdict.distance.differing_axes),
            **answer,
        }
    return {
        "status": "error",
        "assigned": False,
        "code": violation.code.value,
        "message": violation.message,
        "violated_axes": list(violation.axes),
        **answer,
    }


# ──────────────────────────────────────────────────────────────────
# Main dispatch
# ──────────────────────────────────────────────────────────────────


@implements("COM-1648.receiver_status", note=").")
def _receiver_pause_lift_refusal(project_path: str) -> str:
    """Return the self-check's refusal ("""
    return _receiver_pause_lift_check(project_path)[1]


@implements("COM-1644", "COM-1645", "COM-1648", "COM-1648.receiver_status", "COM-1712")
def _receiver_pause_lift_check(project_path: str) -> tuple[str, str]:
    """Return the receiver mode and refusal (empty when the lift is allowed).

    Receiver mode lifts. Inactive mode lifts and journals once only without
    a descriptor or migration marker (the native ``events.sqlite``). Other
    modes refuse. An absent module or unreadable status does not block.






    """
    try:
        from spec_editor_core_bridge.receiver import receiver_status

        status = receiver_status(project_path)
        if status is None:
            return "", ""

        def _get(key: str) -> Any:
            return (
                status.get(key)
                if isinstance(status, Mapping)
                else getattr(status, key, None)
            )

        mode = _get("mode")
        if not isinstance(mode, str) or not mode:
            return "", ""
        if mode == "receiver":
            return mode, ""
        store = Path(project_path) / "runtime/tracestorage"
        migrated = (store / "events.sqlite").exists()
        # Decided only on the structured mode and the descriptor file, never
        # on the human-readable reason.
        has_descriptor = (store / "receiver.json").exists()
        since = _get("since")
    except Exception:
        return "", ""
    if mode == "inactive" and not has_descriptor and not migrated:
        _journal_not_migrated_once(project_path)
        return mode, ""
    way_out = "run ensure_receiver or follow the runbook step to restart the receiver"
    return mode, (
        f"cannot lift the agents' pause: tracestorage mode is {mode} "
        f"since {since or 'unknown'}; {way_out}"
    )


@implements("COM-1648", note=").")
def _journal_not_migrated_once(project_path: str) -> None:
    """Journal once, keeping the flag outside the store ("""
    flag = Path(project_path) / "runtime/.tracestorage-not-migrated-journaled"
    try:
        from src.tracing import emit_op_event

        flag.parent.mkdir(parents=True, exist_ok=True)
        # Claim the event atomically across simultaneous unpause requests.
        # Only runtime/ is created, never runtime/tracestorage/.
        flag.touch(exist_ok=False)
    except FileExistsError:
        return
    except Exception:
        return
    try:
        emit_op_event(
            "tracestorage/not-migrated",
            "info",
            "pause lifted: no tracestorage descriptor and the store is not migrated",
            {},
            project_path=project_path,
            element_id="COM-1648",
            operation="tracestorage/receiver",
            delivery=True,
            outcome="ok",
        )
    except Exception:
        # Allow the next lift to retry when journaling could not start.
        try:
            flag.unlink(missing_ok=True)
        except OSError:
            pass


@implements(
    "WID-035",
    "REQ-099",
    "COM-410",
    "COM-1854",
    "COM-812",
    "COM-1855",
    "COM-813",
    "COM-1662",
    "COM-393",
    "COM-2552",
    note='threads, agent registry and viewer in one call, however many cards open at once.; validate --fix through the running server; only an explicit paused=false resumes a role.; store and list the current role name; an old; "*" is one wildcard flag every worker and',
)
def handle_system_command(
    arguments: dict[str, Any],
    storage: Any = None,
) -> dict[str, Any]:
    """Handle a ``spec_editor_system`` subcommand. Returns content-ready dict."""
    command = arguments.get("command", "")
    project_path = arguments.get("project_path", "")

    # ── Agent/team listings ──
    #
    # `project_path` is optional (an empty one still answers from the
    # hardcoded defaults, as these two always did), but when given it is
    # what makes the project's own agents.yaml — and the composed agents
    # of agents.composed.yaml — part of the answer.
    #

    if command == "list_teams":
        return {"teams": list_teams(project_path)}

    if command == "list_agents":
        return {"agents": list_agents(project_path)}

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
        element_context = ""
        element_id = arguments.get("element_id")
        if arguments.get("thread"):
            from src.mcp.element_discuss import load_thread

            stored = load_thread(
                project_path, element_id or "@model", arguments["thread"]
            )
            history = [
                message
                for turn in stored
                for message in (
                    {"role": "user", "content": turn["question"]},
                    {"role": "assistant", "content": turn["reply"]},
                )
                if message["content"]
            ]
        if element_id:
            if storage is None:
                return {
                    "status": "error",
                    "message": "storage unavailable (project not loaded)",
                }
            try:
                el = storage.read_element(element_id)
            except Exception as exc:
                return {"status": "error", "message": f"element {element_id}: {exc}"}
            from src.mcp.element_discuss import build_element_context

            element_context = build_element_context(storage, element_id, project_path)
        elif arguments.get("context"):
            import json

            element_context = (
                "Current Atlas scope and lens:\n"
                + json.dumps(arguments["context"], ensure_ascii=False)[:6000]
            )
        rung = arguments.get("rung")
        if arguments.get("ask_deeper"):
            from src.mcp.element_discuss import next_rung

            step = next_rung(project_path, rung)
            if step is None:
                return {
                    "status": "error",
                    "message": "no stronger rung on the discuss ladder",
                }
            rung = step[0]
        return _chat_with_agent(
            agent_key,
            message,
            project_path,
            history,
            element_context,
            element_id or None,
            arguments.get("thread") or None,
            rung,
            arguments.get("turn_id") or None,
        )

    if command == "chat_thread":
        element_id = arguments.get("element_id") or "@model"
        from src.mcp.element_discuss import current_thread, load_thread

        thread = arguments.get("thread") or current_thread(project_path, element_id)

        return {
            "status": "ok",
            "thread": thread,
            "turns": load_thread(project_path, element_id, thread),
        }

    if command == "chat_viewer":
        from src.mcp.element_discuss import analyst_ladder, viewer_is_owner

        return {
            "status": "ok",
            "is_owner": viewer_is_owner(project_path),
            "ladder_size": len(analyst_ladder(project_path)),
        }

    if command == "chat_open":
        from src.mcp.element_discuss import (
            analyst_ladder,
            current_thread,
            load_thread,
            viewer_is_owner,
        )

        threads: dict[str, Any] = {}
        for eid in arguments.get("element_ids") or ["@model"]:
            thread = current_thread(project_path, eid)
            threads[eid] = {
                "thread": thread,
                "turns": load_thread(project_path, eid, thread),
            }
        return {
            "status": "ok",
            "threads": threads,
            "agents": list_agents(project_path),
            "is_owner": viewer_is_owner(project_path),
            "ladder_size": len(analyst_ladder(project_path)),
        }

    if command == "chat_ask_owner":
        from src.agents.questions import QuestionList
        from src.mcp.element_discuss import viewer_is_owner

        if viewer_is_owner(project_path):
            return {
                "status": "error",
                "message": "The project owner cannot ask themselves",
            }
        element_id = arguments.get("element_id")
        if not element_id or storage is None:
            return {"status": "error", "message": "An element is required"}
        storage.read_element(element_id)
        question = str(arguments.get("question") or "").strip()
        options = arguments.get("options") or [
            ""
        ]  # a blank option fails the check below
        if not question or not all(
            isinstance(option, str) and option.strip() for option in options
        ):
            return {
                "status": "error",
                "message": "A question and answer options are required",
            }
        result = QuestionList(Path(project_path)).ask_product_question(
            agent=arguments.get("agent") or "discuss",
            source=element_id,
            question=question,
            options=options,
            context={
                "element_ids": [element_id],
                "discuss_thread": arguments.get("thread"),
                "summary": str(arguments.get("summary") or "")[:12000],
            },
        )
        if result is None:
            return {
                "status": "error",
                "message": "Technical questions should be resolved by the team",
            }
        return {"status": "ok", "question_id": result.id}

    if command == "chat_new_thread":
        from src.journal import get_journal
        from src.mcp.element_discuss import new_turn_id

        thread = new_turn_id()
        writer = get_journal(project_path)
        if writer is None:
            return {"status": "error", "message": "Journal unavailable"}
        writer.append(
            "discuss/thread",
            {"thread": thread},
            agent="discuss",
            elements=[arguments.get("element_id") or "@model"],
        )
        return {"status": "ok", "thread": thread}

    if command == "chat_progress":
        from src.mcp.element_discuss import turn_progress

        return turn_progress(project_path, arguments.get("turn_id", ""))

    if command == "chat_feedback":
        from src.journal import get_journal
        from src.mcp.element_discuss import load_thread

        element_id = arguments.get("element_id") or "@model"
        turn_id, vote = arguments.get("turn_id"), arguments.get("vote")
        if vote not in ("up", "down") or not any(
            t["turn_id"] == turn_id for t in load_thread(project_path, element_id)
        ):
            return {
                "status": "error",
                "message": "A stored turn and an up/down vote are required",
            }
        writer = get_journal(project_path)
        if writer is None:
            return {"status": "error", "message": "Journal unavailable"}
        writer.append(
            "discuss/feedback",
            {"turn_id": turn_id, "vote": vote},
            agent="owner",
            elements=[element_id],
        )
        return {"status": "ok"}

    if command == "chat_stop":
        from src.mcp.element_discuss import stop_turn

        return {
            "status": "ok",
            "stopped": stop_turn(arguments.get("turn_id", ""), project_path),
        }

    if command == "storage_call":
        # SRC-BUG-1792: another process of the project runs a StorageAdapter
        # operation on this server's storage (the only model writer).
        from src.storage.remote import handle_storage_call

        return handle_storage_call(project_path, arguments, storage)

    if command == "relocate_elements":
        from src.storage.filesystem import relocate_summary, shared_storage

        store = storage if storage is not None else shared_storage(project_path)
        return relocate_summary(
            store,
            aspect=arguments.get("aspect") or None,
            dry_run=bool(arguments.get("dry_run")),
        )

    # ── Relocated internal tools ──
    if command == "capture_requirement":
        from src.agents.tools import capture_requirement_tool

        text = arguments.get("text", "")
        if not text:
            return {"status": "error", "message": "text is required"}
        if storage is None:
            return {
                "status": "error",
                "message": "storage unavailable (project not loaded)",
            }
        import asyncio

        return asyncio.run(
            capture_requirement_tool(
                storage,
                text,
                arguments.get("title", ""),
                project_path=project_path,
                project_key=arguments.get("project_key") or None,
                workspace_path=arguments.get("workspace_path") or None,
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
        if not agent_key:
            return {"status": "error", "message": "agent is required"}

        paused = arguments.get("paused")
        if not isinstance(paused, bool):
            return {
                "status": "error",
                "message": "paused is required and must be a boolean",
            }

        reason = arguments.get("reason")
        if reason is not None and not isinstance(reason, str):
            return {
                "status": "error",
                "message": "reason must be a string",
            }
        reason_text = reason.strip() if isinstance(reason, str) else ""

        forced_mode = ""
        if not paused:
            mode, refusal = _receiver_pause_lift_check(project_path)
            if refusal and arguments.get("force") is True:
                forced_mode = mode
            elif refusal:
                return {
                    "status": "error",
                    "code": "receiver_unavailable",
                    "mode": mode,
                    "message": refusal,
                }

        # name or a registry key (project-mgr) maps to its role.
        agent_key = _pause_role(project_path, agent_key)

        # manager checks next to its role key; it is never expanded.
        changed = []
        try:
            with _update_pause_state(project_path):
                was_paused = _pause_state.get(f"agent:{agent_key}", False)
                if was_paused != paused:
                    _pause_state[f"agent:{agent_key}"] = paused
                    if paused:
                        from src.journal.models import now_ts

                        _pause_since[agent_key] = now_ts()
                    else:
                        _pause_since.pop(agent_key, None)
                    changed.append(agent_key)
                if paused:
                    if reason_text:
                        _pause_reason[agent_key] = reason_text
                    elif not was_paused:
                        _pause_reason.pop(agent_key, None)
                else:
                    _pause_reason.pop(agent_key, None)
        except (OSError, ValueError) as exc:
            return {"status": "error", "message": f"Cannot persist agent pause: {exc}"}
        if forced_mode:
            try:
                from src.tracing import emit_op_event

                emit_op_event(
                    "pause/lifted-despite-receiver",
                    "warning",
                    "pause/lifted-despite-receiver",
                    {"mode": forced_mode, "actor": arguments.get("actor", "operator")},
                    project_path=project_path,
                    element_id="COM-1662",
                    operation="pause/lifted-despite-receiver",
                    delivery=True,
                )
            except Exception:
                pass
        try:
            from src.tracing import emit_op_event

            kind = "agent/paused" if paused else "agent/resumed"
            for key in changed:
                payload = {"agent": key, "actor": arguments.get("actor", "operator")}
                if paused and reason_text:
                    payload["reason"] = reason_text
                emit_op_event(
                    kind,
                    "info",
                    kind,
                    payload,
                    project_path=project_path,
                    agent=key,
                    elements=["COM-812"],
                    element_id="COM-812",
                    delivery=True,
                    operation=kind,
                    outcome="ok",
                )
        except Exception:
            pass
        paused_roles = effective_paused_roles(project_path)
        pause_result: dict[str, Any] = {
            "status": "ok",
            "agent": agent_key,
            "paused": paused if agent_key == "*" else agent_key in paused_roles,
            "paused_roles": paused_roles,
        }
        if paused and reason_text:
            pause_result["reason"] = reason_text
        return pause_result

    # ── The composed roles the Agents tree shows, and the owner's switch
    # over them (WID-042) ──
    if command == "list_composed_roles":
        return _list_composed_roles(arguments)

    if command == "set_composed_role_state":
        return _set_composed_role_state(arguments)

    # ── The team/composed journal itself, for the Agents screen (COM-081) ──
    if command == "read_composed_journal":
        return _read_composed_journal(arguments)

    # ── COM-107's selection record: method, coverage and distance per pick ──
    if command == "read_selection_records":
        return _read_selection_records(arguments)

    # ── The verifier of a task and its independence (COM-109) ──
    if command == "assign_task_validator":
        return _assign_task_validator(arguments)

    if command == "code_index_status":
        from src.mcp.code_index_status import code_index_status

        return code_index_status(project_path)

    # ── The web System screen shares the CLI Settings model (COM-2552) ──

    if command in ("list_settings", "apply_setting"):
        from src.config import settings_model

        if command == "list_settings":
            return {
                "status": "ok",
                "settings": settings_model.list_settings(
                    project_path, arguments.get("group")
                ),
            }
        try:
            applied = settings_model.apply_setting(
                project_path, arguments.get("path", ""), arguments.get("value")
            )
        except settings_model.SettingRefusedError as exc:
            return {"status": "refused", "message": str(exc)}
        return {"status": "ok", **applied}

    # ── The Remote Control session URL, for the Workspace panel (WID-068) ──
    if command == "remote_control_session_url":
        return _remote_control_session_url(arguments)

    # set_task_paused is plugin-owned. It reuses this module's own
    # _update_pause_state/_pause_state (imported back from core) so both
    # toggles keep sharing one locked, atomically written pause-state file.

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


def _agent_roles(project_path: str) -> dict[str, str]:
    """Registry agent key -> current role name (the key when it has none)."""
    from src.agents.registry import AgentRegistry

    return {
        a.key: a.role or a.key for a in AgentRegistry.load(project_path).list_agents()
    }


@implements("COM-1855")
def _pause_role(project_path: str, name: str) -> str:
    """Current role a pause on ``name`` is stored under."""
    from src.agents.role_alias import fold_role

    if name == "*":
        return name
    name = fold_role(name)
    return _agent_roles(project_path).get(name, name)


@implements("COM-813", "COM-1854")
def effective_paused_roles(project_path: str) -> list[str]:
    """Current roles with a saved pause, including roles covered by ``*``."""
    state = get_pause_state(project_path)
    roles = {
        key.removeprefix("agent:")
        for key, paused in state.items()
        if key.startswith("agent:") and key != "agent:*" and paused
    }
    if state.get("agent:*", False):
        roles.update(_agent_roles(project_path).values())
    return sorted(roles)


def get_pause_since(project_path: str) -> dict[str, str]:
    """Current role -> ISO timestamp its current pause began."""
    with _pause_lock:
        _load_pause_state(project_path)
        return dict(_pause_since)


@implements("COM-1854")
def get_pause_reasons(project_path: str) -> dict[str, str]:
    """Current role -> recorded reason for its current pause."""
    with _pause_lock:
        _load_pause_state(project_path)
        return dict(_pause_reason)


def get_pause_actor(project_path: str, key: str) -> str:
    """Actor that set the pause flag ``key``, ``operator`` when none was recorded."""
    with _pause_lock:
        _load_pause_state(project_path)
        return _pause_actor.get(key, "operator")


def get_pause_state(project_path: str) -> dict[str, bool]:
    """Return the full pause state (for decorating list_tasks/list_agents)."""
    with _pause_lock:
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
            "list_teams, list_agents, get_agent, list_tasks, queue_list, task_log, "
            "list_questions, chat, chat_thread, chat_new_thread, chat_progress, chat_stop, "
            "chat_viewer, chat_feedback, chat_ask_owner, capture_requirement, "
            "relocate_elements, convert_source_file, "
            "set_agent_paused, set_task_paused, list_composed_roles, "
            "set_composed_role_state, read_composed_journal, "
            "read_selection_records, "
            "assign_task_validator, remote_control_session_url, code_index_status, "
            "pipeline_status, "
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
                    "description": (
                        "Path to the spec-editor project (optional for "
                        "list_teams/list_agents — without it they answer from the "
                        "built-in defaults, with it from the project's agents.yaml "
                        "plus its composed agents)."
                    ),
                },
                "agent": {
                    "type": "string",
                    "description": (
                        "Agent key or current role (for set_agent_paused); agent key (for get_agent, chat; for "
                        "task_log without task_id — that agent's LLM runs)."
                    ),
                },
                "message": {
                    "type": "string",
                    "description": "Chat message (for chat).",
                },
                "history": {
                    "type": "array",
                    "description": "Optional chat history: [{role: user|assistant, content: ...}].",
                },
                "thread": {
                    "type": "string",
                    "description": "Journal thread identity for Discuss.",
                },
                "turn_id": {
                    "type": "string",
                    "description": "Client-generated Discuss turn identity for progress, Stop and feedback.",
                },
                "context": {
                    "type": "object",
                    "description": "Current Atlas scope and lens for a model discussion.",
                },
                "rung": {"type": "integer", "minimum": 0},
                "ask_deeper": {"type": "boolean"},
                "vote": {"type": "string", "enum": ["up", "down"]},
                "question": {
                    "type": "string",
                    "description": "Human-reviewed question to the owner.",
                },
                "options": {"type": "array", "items": {"type": "string"}},
                "summary": {
                    "type": "string",
                    "description": "Reviewed discussion summary for the owner.",
                },
                "text": {
                    "type": "string",
                    "description": "Requirement text (for capture_requirement).",
                },
                "title": {
                    "type": "string",
                    "description": "Short title (for capture_requirement, optional).",
                },
                "aspect": {
                    "type": "string",
                    "description": "Only this aspect (for relocate_elements, optional).",
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "Report the moves without making them (relocate_elements).",
                },
                "file_path": {
                    "type": "string",
                    "description": "File path (for convert_source_file).",
                },
                "task_id": {
                    "type": "string",
                    "description": "Task ID (for set_task_paused, task_log).",
                },
                "run_id": {
                    "type": "string",
                    "description": (
                        "LLM run id (for task_log with agent and role — that "
                        "run's attempts as llm_attempts)."
                    ),
                },
                "paused": {
                    "type": "boolean",
                    "description": (
                        "Pause state (for set_agent_paused / set_task_paused). "
                        "Required for set_agent_paused: true pauses; explicit false resumes."
                    ),
                },
                "force": {
                    "type": "boolean",
                    "description": "For set_agent_paused with paused=false: lift even when the receiver self-check refuses; journal mode and actor.",
                },
                "actor": {
                    "type": "string",
                    "description": "Who changed the agent pause state (default: operator); recorded with a forced lift.",
                },
                "reason": {
                    "type": "string",
                    "description": "Why the agent is paused (for set_agent_paused with paused=true); persisted and exposed in paused_roles.",
                },
                "role": {
                    "type": "string",
                    "description": (
                        "Queue role, e.g. 'coding' — a filter for list_tasks, the "
                        "queue to list for queue_list (required there), or the "
                        "target role for worker_start/worker_stop/enqueue_task."
                    ),
                },
                "roles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Execution roles to start when worker_start brings up the "
                        "contour for a scoped run (e.g. ['reengineer'])."
                    ),
                },
                "role_name": {
                    "type": "string",
                    "description": (
                        "Composed role name, e.g. 'physics_modeller' (for "
                        "set_composed_role_state; a filter for "
                        "read_composed_journal and read_selection_records; for "
                        "list_composed_roles a read by direct identifier, which "
                        "reaches an archived role whatever the archive filter says)."
                    ),
                },
                "action": {
                    "type": ["string", "array"],
                    "description": (
                        "Journal action(s) to read: created, reused, updated, "
                        "disabled, archived, restored, merged, escalated "
                        "(a filter for read_composed_journal — all of them by "
                        "default)."
                    ),
                },
                "offset": {
                    "type": "integer",
                    "description": (
                        "How many matching records to skip before the page "
                        "(for read_composed_journal, read_selection_records)."
                    ),
                },
                "enabled": {
                    "type": "boolean",
                    "description": (
                        "The owner's switch over a composed role: false takes it out "
                        "of the delegate skill's select step without deleting it "
                        "(for set_composed_role_state — the project owner only)."
                    ),
                },
                "archived": {
                    "type": "boolean",
                    "description": (
                        "Archive a composed role (hidden from the Agents tree unless "
                        "its filter asks for it) or bring it back "
                        "(for set_composed_role_state — the project owner only)."
                    ),
                },
                "include_archived": {
                    "type": "boolean",
                    "description": (
                        "List archived composed roles too — the Agents tree's own "
                        "filter, off by default (for list_composed_roles); for "
                        "read_composed_journal, read the records rotation moved "
                        "into the archive as well."
                    ),
                },
                "justification": {
                    "type": "string",
                    "description": (
                        "Why the composed role is switched off, archived or brought "
                        "back — recorded in the team/composed journal with the role "
                        "and its skills (for set_composed_role_state). Optional: the "
                        "action's default reason is written when it is left out."
                    ),
                },
                "task": {
                    "type": "string",
                    "description": (
                        "The task statement the verifier is being assigned to "
                        "(for assign_task_validator), or the task whose records "
                        "are wanted — matched canonically, so any wording of it "
                        "finds them (for read_composed_journal, "
                        "read_selection_records)."
                    ),
                },
                "performer": {
                    "type": "string",
                    "description": (
                        "Composed role that did the work (for assign_task_validator)."
                    ),
                },
                "validator": {
                    "type": "string",
                    "description": (
                        "Composed role proposed to verify it (for "
                        "assign_task_validator). Refused with code "
                        "validator_too_close or validator_shares_soul_and_model "
                        "when it is not independent enough of the performer."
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
                    "description": (
                        "Max number of tasks to return (for list_tasks), or of "
                        "records the page holds, newest first — 0 asks for "
                        "every match (for read_composed_journal, "
                        "read_selection_records)."
                    ),
                },
                "element_id": {
                    "type": "string",
                    "description": "Element id, e.g. an SRC-BUG-*/IMP-* (for pipeline_advance; for chat — "
                    "the element the chat is about, sent on every turn).",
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
